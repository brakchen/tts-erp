"""Shop 7, fake phones and receipts. All actions go through the service boundary."""
from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyDeviceBinding,
    DailyShopRun,
)
from tts_erp_v2.publishing.daily import inventory_read, service
from tts_erp_v2.publishing.daily import inventory_service as inv
from tts_erp_v2.publishing.daily.inventory_scan import scan
from tts_erp_v2.publishing.daily.manifest import CAPTION_FILES
from tts_erp_v2.publishing.daily.repository import database_now

from .test_inventory_probes import online, params
from .test_inventory_recovery import fake_proof
from .test_inventory_scope import ACTOR, begin
from .test_submit_boundary import observe, permit

pytestmark = pytest.mark.domain_publishing


@pytest.mark.parametrize("overnight", [False, True])
def test_shop_seven(db_session, scope, tmp_path, monkeypatch, overnight):
    from tts_erp_v2.publishing.daily import dispatch_v2
    from tts_erp_v2.publishing.daily.domain import DailyError

    db = db_session
    monkeypatch.setenv("DAILY_INVENTORY_SHOPS", "7,97121,97122")
    monkeypatch.setenv("DAILY_INVENTORY_SUBMIT", "1")
    db.execute(text("INSERT INTO commerce.shops (id, platform, shop_id) OVERRIDING SYSTEM VALUE "
                    "VALUES (7, 'tiktok', 'TEST_seven')"))
    scope.shop_pks, scope.resources = [7, 97121, 97122], ["daily-shop:7", "daily-shop:97121", "daily-shop:97122"]
    db.flush()
    start = begin(db)
    batch = inv.begin_day(db, ACTOR, start)
    day = date.fromisoformat(batch["businessDate"])
    row = db.get(DailyShopRun, (UUID(batch["batchId"]), 7))
    for n in range(1, 11):
        folder = tmp_path / "TEST" / day.strftime("%Y%m%d") / f"{n:02}"
        folder.mkdir(parents=True)
        (folder / CAPTION_FILES[0]).write_text("1.\nTEST_A\n2.\nTEST_B")
        for i in (1, 2):
            (folder / f"{i}.mp4").write_bytes(bytes([n, i]))
    body = {"shopPk": 7, "batchId": batch["batchId"]}
    inv.scan_start(db, ACTOR, dict(body, requestId=str(uuid4()), expectedVersion=1))
    data = scan(day, 7, [{"sourceId": "TEST_source", "directoryTemplate": "{shop}/{date}/{spu}",
                         "allowedRoot": str(tmp_path), "datePattern": "%Y%m%d", "shopFolders": {"7": "TEST"}}])
    inv.inventory(db, ACTOR, dict(body, requestId=str(uuid4()), attempt=1,
                                  **{k: data[k] for k in ("schemaVersion", "items", "manifestHash")}))
    for pk in (97121, 97122):
        extra = {"shopPk": pk, "batchId": batch["batchId"]}
        inv.scan_start(db, ACTOR, dict(extra, requestId=str(uuid4()), expectedVersion=1))
        manifest = scan(day, pk, [{"sourceId": "TEST_source", "directoryTemplate": "{shop}/{date}/{spu}",
                                "allowedRoot": str(tmp_path), "datePattern": "%Y%m%d", "shopFolders": {str(pk): "TEST"}}])
        inv.inventory(db, ACTOR, dict(extra, requestId=str(uuid4()), attempt=1,
                      **{k: manifest[k] for k in ("schemaVersion", "items", "manifestHash")}))
        db.add(DailyDeviceBinding(device_serial=f"TEST{pk}", shop_pk=pk, machine_label="TEST",
                                  machine_index=1, created_by=ACTOR, updated_by=ACTOR))
        db.flush()
        if pk == 97121:
            online(db, f"TEST{pk}")
        other = db.get(DailyShopRun, (row.batch_id, pk))
        assert inv.open_probe(db, ACTOR, params(other))["state"] == ("probing" if pk == 97121 else "waiting_devices")
    assert [s["expected"] for s in inventory_read.overview(db, ACTOR)["shops"]] == [20, 20, 20]
    phones = ["TEST0001", "TEST0002", "TEST0003"]
    for i, serial in enumerate(phones, 1):
        db.add(DailyDeviceBinding(device_serial=serial, shop_pk=7, machine_label="TEST",
                                  machine_index=i, created_by=ACTOR, updated_by=ACTOR))
    db.flush()
    assert inv.open_probe(db, ACTOR, params(row))["state"] == "waiting_devices"
    workers = {}
    for serial in phones[:2]:
        online(db, serial)
        token = str(uuid4())
        session = service.register_execution_session(db, ACTOR, {"protocolVersion": 2, "sessionToken": token,
            "clientInstance": "TEST", "requestId": str(uuid4()), "resources": ["device:" + serial], "shopPks": [7],
            "operations": ["precheck_device", "publish_one"]})
        workers[serial] = {"sessionToken": token, "executionSessionId": session["executionSessionId"]}

    token = str(uuid4())
    other_session = service.register_execution_session(db, ACTOR, {
        "protocolVersion": 2, "sessionToken": token, "clientInstance": "TEST", "requestId": str(uuid4()),
        "resources": ["device:TEST97121"], "shopPks": [97121], "operations": ["precheck_device", "publish_one"]})
    workers["TEST97121"] = {"sessionToken": token, "executionSessionId": other_session["executionSessionId"]}

    def claim(serial):
        owner = workers[serial]
        action = service.claim_work(db, ACTOR, dict(owner, requestId=str(uuid4())))["action"]
        return {**owner, **{k: action[k] for k in ("actionId", "ownerGeneration", "inputHash", "controlVersion")}}, action["input"]

    idle = {"executorStopped": True, "noInFlight": True, "screenRestored": True}
    inv.open_probe(db, ACTOR, params(row))
    for serial, accounts in zip([*phones[:2], "TEST97121"], ("abc", "def", "ghi"), strict=True):
        owner, data = claim(serial)
        facts = dict(idle, observedSerial=serial, accounts=list(accounts), currentAccount=accounts[0], deviceReady=True)
        permit(db, owner, "roster")
        observe(db, owner, 1, "roster", facts)
        service.finish_action(db, ACTOR, dict(owner, requestId=str(uuid4()), facts=facts, outcome="precheck_passed",
                                             lastSequence=1, evidenceRefs=["TEST_roster"]))
    inv.commit_plan(db, ACTOR, dict(params(row), probeRound=row.probe_round))
    other = db.get(DailyShopRun, (row.batch_id, 97121))
    inv.commit_plan(db, ACTOR, dict(params(other), probeRound=other.probe_round))
    assert claim("TEST97121")[1]["productId"] == "01"
    digest = row.plan_hash
    assert digest

    def counts():
        result = inventory_read.overview(db, ACTOR, day.isoformat())["shops"][0]
        return [result[k] for k in ("confirmed", "pendingVerification", "unsent")]

    def publish(serial, product, index, account, disconnect=False):
        owner, data = claim(serial)
        assert data["relativePath"].endswith(f"{product:02}/{index}.mp4")
        assert data["expectedAccount"] == account and data["planHash"] == digest
        run = f"TEST_{product}_{index}"
        facts = dict(data, observedSerial=serial, observedAccount=account, runId=run, prepared=True)
        for seq, step in enumerate(("ensure_account", "prepare"), 1):
            permit(db, owner, step)
            observe(db, owner, seq, step, facts)
        grant = permit(db, owner, "submit")
        proof = fake_proof(facts, f"7123456789012345{product:02}{index}", int(database_now(db).timestamp()))
        receipt = dict(facts, **idle, **proof, clickReturned=True, grantId=grant["grantId"])
        if disconnect:
            action = db.get(DailyAction, UUID(owner["actionId"]))
            action.lease_expires_at = database_now(db) - timedelta(seconds=1)
            db.flush()
            service._expire(db, db.get(DailyBatch, row.batch_id))
            assert counts() == [14, 1, 5]
            online(db, phones[2])
            assert inv.begin_day(db, ACTOR, dict(start, requestId=str(uuid4())))["batchId"] == batch["batchId"]
            inv.commit_plan(db, ACTOR, dict(params(row), probeRound=row.probe_round))
            assert row.plan_hash == digest
            if overnight:
                tomorrow = day + timedelta(days=1)
                cutoff = database_now(db) + timedelta(days=1)
                monkeypatch.setattr(inv, "database_now", lambda _: cutoff)
                monkeypatch.setattr(dispatch_v2, "database_now", lambda _: cutoff)
                dispatch_v2.sweep(db, db.get(DailyBatch, row.batch_id))
                with pytest.raises(DailyError):
                    permit(db, owner, "submit")
                new = inv.begin_day(db, ACTOR, dict(begin(db), requestId=str(uuid4())))
                next_body = {"batchId": new["batchId"], "shopPk": 7}
                inv.scan_start(db, ACTOR, dict(next_body, requestId=str(uuid4()), expectedVersion=1))
                for n in range(1, 7):
                    folder = tmp_path / "TEST" / tomorrow.strftime("%Y%m%d") / f"{n:02}"
                    folder.mkdir(parents=True)
                    (folder / CAPTION_FILES[0]).write_text("1.\nTEST_A\n2.\nTEST_B")
                    for i in (1, 2):
                        (folder / f"{i}.mp4").write_bytes(bytes([n, i]))
                fresh = scan(tomorrow, 7, [{"sourceId": "TEST_source", "directoryTemplate": "{shop}/{date}/{spu}",
                              "allowedRoot": str(tmp_path), "datePattern": "%Y%m%d", "shopFolders": {"7": "TEST"}}])
                inv.inventory(db, ACTOR, dict(next_body, requestId=str(uuid4()), attempt=1,
                              **{k: fresh[k] for k in ("schemaVersion", "items", "manifestHash")}))
            service.reconcile_action(db, ACTOR, {"actionId": owner["actionId"], "requestId": str(uuid4()),
                                     "facts": dict(receipt, controlReturned=True), "evidenceRefs": proof["evidenceRefs"]})
            assert counts() == [15, 0, 5]
        else:
            observe(db, owner, 3, "submit", receipt)
            service.finish_action(db, ACTOR, dict(owner, requestId=str(uuid4()), lastSequence=3, facts=receipt,
                                                 outcome="published_verified", evidenceRefs=proof["evidenceRefs"]))

    for serial, groups, order in [(phones[0], [1, 7, 3, 9, 5], "aabbc"), (phones[1], [2, 8, 4, 10, 6], "ddeef")]:
        for product, account in zip(groups, order, strict=True):
            for index in (1, 2):
                publish(serial, product, index, account, (product, index) == (4, 1))
                if overnight and (product, index) == (4, 1):
                    today = inventory_read.overview(db, ACTOR, (day + timedelta(days=1)).isoformat())["shops"][0]
                    assert (today["expected"], today["confirmed"], today["unsent"]) == (12, 0, 12)
                    return
    assert counts() == [20, 0, 0]


def test_http_plan_and_detail(db_session, scope):
    from .test_api import client
    from .test_inventory_plan import probed

    row, request = probed(db_session)
    api = client(db_session, key_hash=ACTOR.removeprefix("key:"))
    path = f"/days/{row.batch_id}/shops/{row.shop_pk}"
    result = api.post("/v2/daily-video/executor" + path + "/commit-plan", json=request)
    assert result.status_code == 200, result.text
    assert result.json()["state"] == "assigned"
    detail = api.get("/v2/daily-video" + path)
    assert detail.status_code == 200, detail.text
    assert len(detail.json()["currentDevices"]) == 2
    assert api.get("/v2/daily-video" + path + "/items").status_code == 200
