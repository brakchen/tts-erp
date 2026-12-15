"""Run with python -m tts_erp_v2.publishing.daily.client_cli --help."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any

from .adapters import execute
from .evidence_archive import archive, export_receipt, verify
from .execution_client import DurableJournal, ExecutionClient, ExecutionError
from .manifest import Source, build_manifest, build_store_plan


def _read(path: str) -> dict[str, Any]:
    value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise TypeError("CONFIG_MUST_BE_OBJECT")
    return value


def _public(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _public(item) for key, item in value.items()
                if key.lower() not in {"sessiontoken", "authorization", "token", "granttoken"}}
    if isinstance(value, list):
        return [_public(item) for item in value]
    return value


def _store_plans(config: dict[str, Any], business_date: str) -> list[dict[str, Any]]:
    date.fromisoformat(business_date)
    plans = []
    for store in config["stores"]:
        sources = [Source(s["sourceId"], Path(s["directory"]), Path(s["allowedRoot"])) for s in store["sources"]]
        devices = sorted({a["deviceSerial"] for a in store["accounts"] if a.get("enabled", True)})
        plans.append(build_store_plan(store["shopPk"], business_date, sources, devices))
    return plans


def _lookup_api(root: str):
    import importlib

    path = Path(root).resolve(strict=True)
    if not (path / "phone_api.py").is_file():
        raise ExecutionError("PHONE_API_UNAVAILABLE")
    sys.path.insert(0, str(path))
    try:
        api = importlib.import_module("phone_api")
        if (Path(api.__file__).resolve() != path / "phone_api.py" or api.API_VERSION != 1
                or api.capabilities().get("lookup_saved_proof") != 1):
            raise ExecutionError("PHONE_CAPABILITY_MISSING")
        return api
    except (ImportError, AttributeError) as exc:
        raise ExecutionError("PHONE_API_UNAVAILABLE") from exc
    finally:
        sys.path.pop(0)


def _lookup_proof(args):
    from uuid import UUID

    from .domain import published_evidence
    from .execution_client import input_hash

    if not args.journal or not args.journal.is_file():
        raise ExecutionError("JOURNAL_NOT_FOUND")
    journal = DurableJournal(args.journal)
    identity = str(UUID(args.action_id))
    with journal.transaction() as data:
        action = data["actions"].get(identity, {}).get("action") or {}
        prepare = data["steps"].get(f"{identity}:{action.get('ownerGeneration')}:prepare", {})
    snapshot = action.get("input", {})
    run = prepare.get("result", {}).get("runId")
    if (action.get("operation") != "publish_one" or snapshot.get("executionMode") != "inventory_v2"
            or action.get("inputHash") != input_hash(snapshot) or not run or prepare.get("status") != "finished"):
        raise ExecutionError("ORIGINAL_PUBLICATION_REQUIRED")
    if not args.live:
        return {"dryRun": True, "actionId": identity}
    api = _lookup_api(_read(args.config)["legacyPhoneRoot"])
    proof = api.lookup_saved_proof(snapshot["deviceSerial"], run, expected_account=snapshot["expectedAccount"],
                                   publication_marker=snapshot["publicationMarker"])
    if proof.get("status") != "verified":
        return {"ok": False, "status": "inconclusive", "reasonCode": proof.get("reasonCode")}
    if proof.get("serial") != snapshot["deviceSerial"]:
        raise ExecutionError("PROOF_IDENTITY_MISMATCH")
    facts = {**proof, "deviceSerial": proof["serial"], "verdict": "published"}
    published_evidence(facts, {**snapshot, "runId": run}, facts)
    return {"actionId": identity, "ref": journal.save_evidence(proof["platformProof"])}


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="ERP daily-video skill client; external execution defaults to dry-run")
    parser.add_argument("--journal", type=Path, help="private durable receipt file; retain across skill sessions")
    commands = parser.add_subparsers(dest="command", required=True)
    manifest = commands.add_parser("manifest", help="read materials without accessing a device or ERP")
    manifest.add_argument("--config", required=True)
    manifest.add_argument("--date", required=True)
    manifest.add_argument("--request-id")
    evidence = commands.add_parser("export-evidence", help="export an actual hash-checked observation from the local journal")
    evidence.add_argument("--ref", required=True)
    bundle = commands.add_parser("archive-evidence", help="archive selected receipts and hash-checked images; never export the journal")
    bundle.add_argument("--ref", action="append", required=True)
    bundle.add_argument("--output", type=Path, required=True)
    bundle.add_argument("--evidence-root", type=Path)
    bundle.add_argument("--attachments", help="JSON object with attachments list; explicitly selected operator images")
    verify_bundle = commands.add_parser("verify-evidence", help="verify a local evidence ZIP without API access or extraction")
    verify_bundle.add_argument("--archive", type=Path, required=True)
    lookup = commands.add_parser("lookup-proof", help="check the original journal, optionally query public videos")
    lookup.add_argument("--config", required=True, help="local adapter config")
    lookup.add_argument("--action-id", required=True)
    lookup.add_argument("--live", action="store_true", help="read only from Display API and save a local receipt")
    proof = commands.add_parser("submit-proof", help="send only a verified journal receipt, never release or publish")
    proof.add_argument("--ref", required=True)
    proof.add_argument("--action-id", required=True)
    register = commands.add_parser("register")
    register.add_argument("--config", required=True)
    register.add_argument("--key", required=True, help="stable request key; reuse after a lost response")
    for name in ("claim", "recover", "execute"):
        command = commands.add_parser(name)
        command.add_argument("--session", required=True)
        if name == "claim":
            command.add_argument("--key", required=True)
        else:
            command.add_argument("--action-id", required=True)
        if name == "execute":
            command.add_argument("--config", required=True)
            command.add_argument("--live", action="store_true", help="execute only a previously claimed action with server grants")
    run = commands.add_parser("run", help="claim and execute work for every phone on this host; one session per phone")
    run.add_argument("--planner", required=True, help="dated planner.json; declares the devices per shop")
    run.add_argument("--runner", required=True, help="dated runner.json; must declare the printable superset")
    run.add_argument("--adapter", required=True, help="dated adapter.json")
    run.add_argument("--devices", help="comma separated serials; default every phone in the planner")
    run.add_argument("--status-dir", type=Path, help="per-phone status files; default next to the journal")
    run.add_argument("--idle-exit-seconds", type=float, default=1800)
    run.add_argument("--max-runtime-seconds", type=float, default=21600)
    run.add_argument("--once", action="store_true", help="execute at most one action per phone")
    run.add_argument("--print-plan", action="store_true", help="print derived per-phone scopes and exit")
    inventory = commands.add_parser("inventory-run", help="scan offline or run the ERP coordinator")
    inventory.add_argument("--config", required=True)
    inventory.add_argument("--date")
    inventory.add_argument("--live", action="store_true")
    inventory.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    client: ExecutionClient | None = None
    try:
        if args.command == "lookup-proof":
            result = _lookup_proof(args)
        elif args.command == "inventory-run":
            from .coordinator import dry_run
            from .coordinator import run as coordinate
            settings = _read(args.config)
            if args.live:
                if args.journal is None or settings.get("allowCoordinator") is not True:
                    raise ValueError("COORDINATOR_DISABLED")
                result = coordinate(settings, args.journal, args.once)
            else:
                if not args.date:
                    raise ValueError("DRY_RUN_DATE_REQUIRED")
                result = dry_run(settings, args.date)
        elif args.command == "verify-evidence":
            result = verify(args.archive)
        elif args.command in {"export-evidence", "archive-evidence"}:
            if args.journal is None:
                raise ExecutionError("JOURNAL_REQUIRED")
            if not args.journal.is_file():
                raise ExecutionError("JOURNAL_NOT_FOUND")
            journal = DurableJournal(args.journal)
            if args.command == "export-evidence":
                result = export_receipt(journal, args.ref)
            else:
                result = archive(journal, args.ref, args.output, evidence_root=args.evidence_root,
                    attachments=_read(args.attachments)["attachments"] if args.attachments else None)
        elif args.command == "manifest":
            config = _read(args.config)
            plans = _store_plans(config, args.date)
            result = build_manifest(args.date, plans, request_id=args.request_id,
                                    policy_version=config.get("policyVersion", "v1"))
        elif args.command == "run":
            from .runner import device_scopes, run_devices
            planner, runner_config, adapter = _read(args.planner), _read(args.runner), _read(args.adapter)
            devices = [item.strip() for item in args.devices.split(",") if item.strip()] if args.devices else None
            if args.print_plan:
                result = {"devices": device_scopes(planner, runner_config, only=devices), "executed": False}
            else:
                if args.journal is None:
                    raise ExecutionError("JOURNAL_REQUIRED")
                result = run_devices(planner=planner, runner=runner_config, adapter=adapter,
                                     journal_path=args.journal, status_dir=args.status_dir, devices=devices,
                                     idle_exit=args.idle_exit_seconds, max_runtime=args.max_runtime_seconds,
                                     once=args.once)
        else:
            if args.journal is None:
                raise ExecutionError("JOURNAL_REQUIRED")
            journal = DurableJournal(args.journal)
            client = ExecutionClient(os.environ["TTS_ERP_URL"], os.environ["TTS_ERP_EXECUTOR_TOKEN"], journal)
            if args.command == "submit-proof":
                result = client.submit_proof(args.action_id, args.ref)
            elif args.command == "register":
                settings = _read(args.config)
                result = client.register(request_key=args.key,
                    clientInstance=settings["clientInstance"], protocolVersion="1",
                    resources=settings["resources"], operations=settings["operations"], shopPks=settings["shopPks"])
            elif args.command == "claim":
                result = client.claim(args.session, request_key=args.key)
            elif args.command == "recover":
                result = client.recover(args.action_id, args.session)
            else:
                with journal.transaction() as data:
                    stored = data["actions"].get(args.action_id)
                if not stored or stored["sessionId"] != args.session:
                    raise ExecutionError("ACTION_NOT_CLAIMED_BY_SESSION")
                context = client.context(args.session, stored["action"])
                config = _read(args.config)
                if not args.live:
                    result = execute(context, config, dry_run=True)
                else:
                    with context:
                        try:
                            observed = execute(context, config, dry_run=False)
                        except Exception as error:  # noqa: BLE001
                            code = error.code if isinstance(error, ExecutionError) else "ADAPTER_EXECUTION_UNKNOWN"
                            # The journal retains all preceding intents. Reporting
                            # unknown cannot authorize another publish/create.
                            facts = {"reasonCode": code}
                            cause = context.last_heartbeat_error
                            if code == "EXECUTION_CONTROL_LOST" and cause:
                                facts["controlLostCause"] = cause
                            context.event("progress", facts, event_key="execution_error")
                            result = context.finish("unknown", reason_code=code)
                        else:
                            result = context.finish(observed["outcome"], reason_code=observed.get("reasonCode"),
                                                    facts=observed.get("facts", {}), evidence_refs=observed.get("evidenceRefs", []))
        print(json.dumps(_public(result), ensure_ascii=False))
        return 0 if not isinstance(result, dict) or result.get("ok", True) else 2
    except ExecutionError as error:
        print(json.dumps({"error": {"code": error.code}}, ensure_ascii=False))
        return 2
    except (KeyError, TypeError, ValueError, OSError) as error:
        code = str(error) if isinstance(error, ValueError) and re.fullmatch(r"[A-Z_]+(:\S+)?", str(error)) else "LOCAL_CONFIGURATION_INVALID"
        print(json.dumps({"error": {"code": code}}, ensure_ascii=False))
        return 2
    finally:
        if client:
            client.close()


if __name__ == "__main__":
    raise SystemExit(main())
