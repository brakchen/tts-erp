"""Persistent Windows daily coordinator. All dates and dispatch decisions come from ERP."""
from __future__ import annotations

import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path
from uuid import uuid4

from .adapters.bridge import resource_lock
from .execution_client import PREFIX, DurableJournal, ExecutionClient, ExecutionError
from .inventory_scan import _root, scan
from .runner import DeviceRunner, DeviceStatus

logger = logging.getLogger(__name__)


def sources(config: dict, shop: int) -> list:
    return [s for s in config["sources"] if str(shop) in s["shopFolders"]]


def dry_run(config: dict, business_date: str) -> dict:
    shops = []
    for pk in sorted({int(k) for s in config["sources"] for k in s["shopFolders"]}):
        manifest = scan(date.fromisoformat(business_date), pk, sources(config, pk))
        shops.append({"shopPk": pk, "expected": len(manifest["items"]), "manifestHash": manifest["manifestHash"],
                      "blocked": sum(bool(i["issueCode"]) for i in manifest["items"])})
    return {"dryRun": True, "businessDate": business_date, "shops": shops}


class Coordinator:
    def __init__(self, config: dict, directory: Path, api: ExecutionClient, *, scanner=scan, clock=time.monotonic):
        self.config, self.directory, self.api = config, directory, api
        self.scanner, self.clock = scanner, clock
        self.workers = {}
        self.due = {}
        self.scan_pool = ThreadPoolExecutor(max_workers=int(config.get("scanConcurrency", 2)))
        self.pool = ThreadPoolExecutor(max_workers=int(config.get("concurrency", 8)))

    def lock(self):
        return resource_lock(self.directory, "inventory-coordinator")

    def shop(self, day: dict, shop: dict) -> None:
        pk = shop["shopPk"]
        base = f"/executor/days/{day['batchId']}/shops/{pk}/"
        key = (day["batchId"], pk)
        if shop["nextAction"] == "wait" or shop.get("assignedAt"):
            return
        if shop["scanState"] != "ready":
            if shop.get("nextRetryAt") and datetime.fromisoformat(shop["nextRetryAt"]) > datetime.fromisoformat(day["serverNow"]):
                return
            if shop["scanState"] == "scanning":
                attempt = shop["attempt"]
            else:
                start = self.api._post(base + "scan-start", {"expectedVersion": shop["rowVersion"]}, str(uuid4()))
                if start["scanState"] == "ready":
                    return
                attempt = start["attempt"]
            try:
                data = self.scanner(date.fromisoformat(day["businessDate"]), pk, sources(self.config, pk))
            except (ValueError, OSError, KeyError):
                self.api._post(base + "scan-failed", {"attempt": attempt, "code": "SCAN_FAILED"}, str(uuid4()))
                return
            body = {k: data[k] for k in ("items", "schemaVersion", "manifestHash")}
            try:
                self.api._post(base + "inventory", {**body, "attempt": attempt},
                               f"inventory:{base}:{attempt}:{data['manifestHash']}")
            except ExecutionError as exc:
                if exc.code != "INVENTORY_TOO_LARGE":
                    raise
                self.api._post(base + "scan-failed", {"attempt": attempt, "code": exc.code}, str(uuid4()))
            return
        body = {"manifestHash": shop["manifestHash"]}
        if shop.get("probing"):
            result = self.api._post(base + "commit-plan", {**body, "probeRound": shop["probeRound"]}, str(uuid4()))
        else:
            result = self.api._post(base + "probes", body, str(uuid4()))
        if result["state"] == "waiting_devices":
            self.due[key] = self.clock() + 30

    def worker(self, day: dict, pk: int, serial: str) -> None:
        key = (day["batchId"], pk, serial)
        if key not in self.workers:
            scope = {"serial": serial, "resources": ["device:" + serial], "shopPks": [pk],
                     "operations": ["precheck_device", "publish_one", "verify_submission",
                                    "verify_human_resolution", "closeout_device"],
                     "clientInstance": f"{self.config['hostId']}:{pk}:{serial}:{day['businessDate']}", "protocolVersion": "2"}
            worker = DeviceRunner(scope=scope, client=self.api, journal=self.api.journal,
                                  adapter=self.config["adapter"].copy(), status=DeviceStatus(self.directory, serial),
                                  lock_directory=self.directory)
            worker.recover()
            worker._register(fresh=True)
            self.workers[key] = worker
        worker = self.workers[key]
        response = worker._request(lambda sid: self.api.claim(sid, request_key=str(uuid4())))
        if response["status"] == "action":
            action = response["action"]
            payload = action["input"]
            if payload.get("executionMode") != "inventory_v2" or payload["deviceSerial"] != serial:
                raise ExecutionError("WORKER_SCOPE_MISMATCH")
            if action["operation"] == "publish_one":
                source = next(s for s in sources(self.config, pk) if s["sourceId"] == payload["sourceId"])
                root = _root(date.fromisoformat(payload["businessDate"]), pk, source)
                worker.adapter["sources"] = {source["sourceId"]: str(root)}
            worker._execute_action(action)

    def run(self, once: bool = False) -> dict:
        active = {}
        with self.lock(), self.pool, self.scan_pool:
            while True:
                try:
                    response = self.api.http.get(PREFIX.lstrip("/") + "/executor/day-context")
                    response.raise_for_status()
                    day = response.json()
                    if not day["batchId"] and datetime.fromisoformat(day["startAt"]) <= datetime.fromisoformat(
                            day["serverNow"]) < datetime.fromisoformat(day["stopAt"]):
                        self.api._post("/executor/days/begin", {"businessDate": day["businessDate"], "protocolVersion": 2,
                                       "hostId": self.config["hostId"]}, "begin:" + day["businessDate"])
                    elif day.get("completed") and all(f.done() for f in active.values()):
                        with self.api.journal.transaction() as data:
                            pending = any("response" not in r and r["path"].endswith(("/events", "/finish"))
                                          for r in data["requests"].values())
                        if not pending:
                            result = self.api.http.get(PREFIX.lstrip("/") + "/days",
                                                       params={"businessDate": day["businessDate"]})
                            result.raise_for_status()
                            view = result.json()
                            return {k: view[k] for k in ("businessDate", "knownExpected", "unscanned")}
                        for worker in self.workers.values():
                            worker.recover()
                    elif day["batchId"]:
                        for shop in day["shops"]:
                            pk = shop["shopPk"]
                            jobs = [((day["batchId"], pk), self.shop, (day, shop))]
                            jobs.extend((("worker", serial), self.worker, (day, pk, serial))
                                        for serial in shop.get("workers", []))
                            for key, fn, args in jobs:
                                if key in active and not active[key].done() or self.due.get(key, 0) > self.clock():
                                    continue
                                if key in active and active[key].exception():
                                    logger.error("Daily operation failed: %s", type(active[key].exception()).__name__)
                                pool = self.pool if key[0] == "worker" else self.scan_pool
                                active[key] = pool.submit(fn, *args)
                    if once:
                        for future in active.values():
                            future.result()
                        return {"businessDate": day["businessDate"], "operations": len(active)}
                except Exception as exc:
                    if once:
                        raise
                    logger.error("Daily coordinator retry: %s", type(exc).__name__)
                time.sleep(5)


def run(config: dict, journal: Path, once: bool) -> dict:
    api = ExecutionClient(os.environ["TTS_ERP_URL"], os.environ["TTS_ERP_EXECUTOR_TOKEN"], DurableJournal(journal))
    try:
        return Coordinator(config, journal.parent, api).run(once)
    finally:
        api.close()
