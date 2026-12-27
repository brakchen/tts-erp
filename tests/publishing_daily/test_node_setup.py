from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path

import pytest

from tts_erp_v2.publishing.daily import node_setup

pytestmark = [pytest.mark.domain_publishing, pytest.mark.layer_unit]


def config_for(root: Path) -> dict:
    source = str(root / "materials" / "{businessDate}")
    return {"erpUrl": "https://erp.example.invalid/tts", "planner": {"policyVersion": "v1", "stores": [{
        "shopPk": 4, "sources": [{"sourceId": "TEST-shop4-{businessDate}", "directory": source,
                                   "allowedRoot": str(root / "materials")}],
        "accounts": [{"accountId": "TEST-account", "accountName": "TEST_username", "deviceSerial": "TEST-phone"}]}]},
        "runner": {"clientInstance": "TEST-node", "shopPks": [4], "operations": sorted(node_setup.OPERATIONS),
                   "resources": ["device:TEST-phone"]},
        "adapter": {"allowExecution": False, "lockDirectory": str(root / "locks"),
                    "sources": {"TEST-shop4-{businessDate}": source}, "legacyPhoneRoot": str(root / "legacy")}}


def test_prepare_dry_run_creates_nothing_and_apply_is_idempotent(tmp_path):
    config, output = config_for(tmp_path), tmp_path / "prepared"
    result = node_setup.prepare(config, "2026-11-30", output)
    assert result["mode"] == "dry-run" and result["changedFiles"]
    assert not output.exists()
    applied = node_setup.prepare(config, "2026-11-30", output, apply=True)
    paths = {p: p.read_bytes() for p in output.rglob("*.json")}
    assert applied["ntfsAclVerified"] is False
    assert node_setup.prepare(config, "2026-11-30", output, apply=True)["changedFiles"] == []
    assert {p: p.read_bytes() for p in paths} == paths
    planner = node_setup.read_json(output / "2026-11-30/planner.json")
    adapter = node_setup.read_json(output / "2026-11-30/adapter.json")
    source = planner["stores"][0]["sources"][0]
    assert Path(adapter["sources"][source["sourceId"]]) == Path(source["directory"])
    assert adapter["allowExecution"] is False


def test_prepare_new_day_retains_old_sources_and_old_day_still_replays(tmp_path):
    config, output = config_for(tmp_path), tmp_path / "prepared"
    node_setup.prepare(config, "2026-11-29", output, apply=True)
    old_bytes = (output / "2026-11-29/adapter.json").read_bytes()
    node_setup.prepare(config, "2026-11-30", output, apply=True)
    adapter = node_setup.read_json(output / "2026-11-30/adapter.json")
    assert set(adapter["sources"]) == {"TEST-shop4-2026-11-29", "TEST-shop4-2026-11-30"}
    assert node_setup.prepare(config, "2026-11-29", output, apply=True)["changedFiles"] == []
    assert (output / "2026-11-29/adapter.json").read_bytes() == old_bytes


def test_prepare_rebinding_or_changed_existing_config_is_rejected_without_write(tmp_path):
    config, output = config_for(tmp_path), tmp_path / "prepared"
    node_setup.prepare(config, "2026-11-30", output, apply=True)
    before = {p: p.read_bytes() for p in output.rglob("*.json")}
    changed = copy.deepcopy(config)
    path = str(tmp_path / "other" / "{businessDate}")
    changed["planner"]["stores"][0]["sources"][0].update(directory=path, allowedRoot=str(tmp_path))
    changed["adapter"]["sources"]["TEST-shop4-{businessDate}"] = path
    with pytest.raises(ValueError, match="SOURCE_REBIND_FORBIDDEN"):
        node_setup.prepare(changed, "2026-11-30", output, apply=True)
    changed = copy.deepcopy(config)
    changed["adapter"]["allowExecution"] = True
    with pytest.raises(ValueError, match="EXISTING_CONFIG_DIFFERS"):
        node_setup.prepare(changed, "2026-11-30", output, apply=True)
    assert {p: p.read_bytes() for p in before} == before


@pytest.mark.parametrize("mutation,error", [
    (lambda c: c.update(erpUrl="http://erp.example.invalid"), "HTTPS_REQUIRED"),
    (lambda c: c.update(TTS_ERP_EXECUTOR_TOKEN="TEST-secret"), "CONFIG_SECRET_FORBIDDEN"),
    (lambda c: c["runner"].update(resources=["device:TEST-other"]), "RUNNER_PLAN_SCOPE_MISMATCH"),
    (lambda c: c["adapter"]["sources"].clear(), "PLANNER_ADAPTER_SOURCE_MISMATCH"),
])
def test_configuration_rejects_unsafe_or_inconsistent_inputs(tmp_path, mutation, error):
    config = config_for(tmp_path)
    mutation(config)
    with pytest.raises(ValueError, match=error):
        node_setup.render_config(config, "2026-11-30")


def test_check_reads_only_files_and_metadata_and_validates_phone_api(tmp_path, monkeypatch):
    config = config_for(tmp_path)
    (tmp_path / "materials/2026-11-30").mkdir(parents=True)
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    # The phone tree is never imported: a module that raises on import still
    # passes, because the check only reads the declared contract version.
    (legacy / "phone_api.py").write_text(
        "API_VERSION = 1\nraise RuntimeError('must not import legacy modules')\n", encoding="utf-8")
    monkeypatch.setattr(node_setup, "WINDOWS", True)
    monkeypatch.setattr(node_setup.importlib.metadata, "version", lambda name: "3.7.0" if name == "uiautomator2" else "1.0")
    monkeypatch.setattr(node_setup.shutil, "which", lambda _: "TEST-adb")
    def forbidden(*_args, **_kwargs):
        raise AssertionError("check must not start tools")
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    result = node_setup.check(config, "2026-11-30")
    assert result["ok"] and not result["deviceActionsRun"] and not result["ntfsAclVerified"]
    # A tree that speaks another contract must be refused by the check, not by
    # the first phone action.
    (legacy / "phone_api.py").write_text("API_VERSION = 2\n", encoding="utf-8")
    mismatch = node_setup.check(config, "2026-11-30")
    assert not mismatch["ok"]
    assert [item for item in mismatch["checks"] if item["name"] == "phoneApiVersion"] == [
        {"name": "phoneApiVersion", "ok": False, "detail": "2"}]


def test_check_does_not_keep_a_phone_module_file_list(tmp_path, monkeypatch):
    # The check no longer compares a list of phone module file names: the
    # phone tree owns its own imports, and a tree that cannot import what it
    # needs fails at the first phone action, not in a maintained file list.
    config = config_for(tmp_path)
    (tmp_path / "materials/2026-11-30").mkdir(parents=True)
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "phone_api.py").write_text("API_VERSION = 1\n", encoding="utf-8")
    monkeypatch.setattr(node_setup, "WINDOWS", True)
    monkeypatch.setattr(node_setup.importlib.metadata, "version", lambda name: "3.7.0" if name == "uiautomator2" else "1.0")
    monkeypatch.setattr(node_setup.shutil, "which", lambda _: "TEST-adb")
    result = node_setup.check(config, "2026-11-30")
    assert result["ok"]
    assert not [item for item in result["checks"] if item["name"] == "legacyPhoneModules"]


def test_skill_package_installs_with_all_references_and_rejects_overwrite(tmp_path):
    source = Path(__file__).resolve().parents[2] / "skills/tiktok-daily-executor"
    destination = tmp_path / "installed/tiktok-daily-executor"
    assert node_setup.install_skill(source, destination)["changed"]
    assert not destination.exists()
    node_setup.install_skill(source, destination, apply=True)
    entry = (destination / "SKILL.md").read_text(encoding="utf-8")
    assert entry.startswith("---\nname: tiktok-daily-executor\n")
    assert "references/windows.md" in entry and "recover --help" in entry
    assert "node.example.json" in (destination / "references/windows.md").read_text(encoding="utf-8")
    assert json.loads((destination / "assets/node.example.json").read_text())["adapter"]["allowExecution"] is False
    assert not node_setup.install_skill(source, destination, apply=True)["changed"]
    (destination / "SKILL.md").write_text("operator content")
    with pytest.raises(ValueError, match="SKILL_DESTINATION_DIFFERS"):
        node_setup.install_skill(source, destination, apply=True)
    assert (destination / "SKILL.md").read_text() == "operator content"


def test_skill_rejects_a_reference_outside_the_install_package(tmp_path):
    source = tmp_path / "skill"
    source.mkdir()
    (tmp_path / "external.md").write_text("outside package")
    (source / "SKILL.md").write_text("[external](../external.md)")
    with pytest.raises(ValueError, match="SKILL_REFERENCE_NOT_PACKAGED"):
        node_setup.install_skill(source, tmp_path / "target", apply=True)
    assert not (tmp_path / "target").exists()


@pytest.mark.parametrize("extra,code", [
    ({"allowExecution": True}, "SKILL_EXAMPLE_UNSAFE"),
    ({"allowExecution": False, "sessionToken": "TEST_secret"}, "CONFIG_SECRET_FORBIDDEN"),
])
def test_installer_rejects_unsafe_executor_sample(tmp_path, extra, code):
    source = tmp_path / "tiktok-daily-executor"
    (source / "assets").mkdir(parents=True)
    (source / "assets/node.example.json").write_text(json.dumps({"adapter": extra}))
    destination = tmp_path / "installed"
    with pytest.raises(ValueError, match=code):
        node_setup.install_skill(source, destination, apply=True)
    assert not destination.exists()
