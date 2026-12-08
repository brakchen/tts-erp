from __future__ import annotations

from types import SimpleNamespace

import pytest

from tts_erp_v2.publishing.daily.adapters import bridge
from tts_erp_v2.publishing.daily.adapters.phone_controls import (
    CaptchaStop,
    closeout,
    human_identity,
    publication_observation,
    restore_editor,
    screen_settings,
)
from tts_erp_v2.publishing.daily.execution_client import (
    DurableJournal,
    ExecutionError,
    UncertainEffect,
)

pytestmark = [pytest.mark.domain_publishing, pytest.mark.layer_unit]


def test_worker_steps_are_supported_by_actual_server_contract():
    from tts_erp_v2.publishing.daily.domain import STEPS
    for operation, steps in bridge.STEPS.items():
        assert steps <= STEPS[operation], operation


def context(tmp_path, operation="publish_one", generation=1):
    return SimpleNamespace(action={"operation": operation, "input": {"deviceSerial": "device", "command": "evil"}},
        scope=f"action:{generation}", client=SimpleNamespace(journal=DurableJournal(tmp_path / "journal.json")))


def test_dry_run_never_launches_child_or_writes_execution_intent(tmp_path, monkeypatch):
    monkeypatch.setattr(bridge, "_run_child", lambda *_: pytest.fail("must not execute"))
    ctx = context(tmp_path)
    assert bridge.execute(ctx, {})["reasonCode"] == "DRY_RUN_NO_EXTERNAL_ACTION"
    assert not ctx.client.journal.path.exists()


def test_unknown_child_is_not_relaunched_after_restart(tmp_path, monkeypatch):
    launches = []
    def lost(*_):
        launches.append(1)
        raise UncertainEffect("ADAPTER_RESULT_MISSING")
    monkeypatch.setattr(bridge, "_run_child", lost)
    config = {"allowExecution": True, "lockDirectory": str(tmp_path / "locks")}
    with pytest.raises(UncertainEffect):
        bridge.execute(context(tmp_path), config, dry_run=False)
    with pytest.raises(UncertainEffect, match="EXECUTION_RECONCILIATION_REQUIRED"):
        bridge.execute(context(tmp_path), config, dry_run=False)
    assert launches == [1]


def test_completed_child_replays_receipt_but_new_generation_can_run(tmp_path, monkeypatch):
    launches = []
    def observed(*_):
        launches.append(1)
        return {"outcome": "blocked", "facts": {"noInFlight": True}}
    monkeypatch.setattr(bridge, "_run_child", observed)
    config = {"allowExecution": True, "lockDirectory": str(tmp_path / "locks")}
    for _ in range(2):
        bridge.execute(context(tmp_path), config, dry_run=False)
    bridge.execute(context(tmp_path, generation=2), config, dry_run=False)
    assert launches == [1, 1]


def test_resource_lock_rejects_other_live_holder(tmp_path):
    with bridge.resource_lock(tmp_path, "device:d"):  # noqa: SIM117
        with pytest.raises(ExecutionError, match="LOCAL_RESOURCE_BUSY"):
            with bridge.resource_lock(tmp_path, "device:d"):
                pytest.fail("second holder")


def test_fixed_command_ignores_action_payload_and_rejects_unknown_operation():
    command = bridge._command("publish_one", {"command": "evil", "module": "evil"})
    assert command[1:] == ["-m", "tts_erp_v2.publishing.daily.adapters.phone_worker"]
    with pytest.raises(ExecutionError, match="OPERATION_UNSUPPORTED"):
        bridge._command("arbitrary_shell", {})


@pytest.mark.parametrize("exit_code", [0, 1])
def test_executor_stopped_fact_requires_a_consistent_finished_child(tmp_path, monkeypatch, exit_code):
    import sys
    script = "import sys,json; json.loads(sys.stdin.readline()); print(json.dumps({'type':'done','result':{'outcome':'blocked','facts':{}}}),flush=True); sys.exit(" + str(exit_code) + ")"
    monkeypatch.setattr(bridge, "_command", lambda *_: [sys.executable, "-c", script])
    ctx = context(tmp_path)
    ctx.check = lambda: None
    if exit_code:
        with pytest.raises(UncertainEffect, match="ADAPTER_EXIT_RESULT_CONFLICT"):
            bridge._run_child(ctx, {})
    else:
        assert bridge._run_child(ctx, {})["facts"]["executorStopped"] is True


def test_screen_capture_does_not_treat_failed_read_as_null():
    with pytest.raises(RuntimeError, match="SCREEN_ORIGINALS_UNREADABLE"):
        screen_settings(lambda *_: (1, "null"), "d")
    assert screen_settings(lambda *_: (0, "null\n"), "d") == {"timeout": "null", "stayOn": "null"}


def test_closeout_requires_originals_before_any_operation():
    calls = []
    with pytest.raises(RuntimeError, match="SCREEN_ORIGINALS_UNAVAILABLE"):
        closeout(lambda *args: calls.append(args), "d", None, lambda *_: None)
    assert calls == []


def test_closeout_uses_readback_instead_of_success_exit_codes():
    calls = []
    def adb(serial, args):
        calls.append(args)
        if args[:3] == ["shell", "settings", "get"]:
            return 0, "2147483647" if args[-1] == "screen_off_timeout" else "0"
        return 0, ""
    result = closeout(adb, "d", {"timeout": "30000", "stayOn": "0"}, lambda *_: pytest.fail("must not sleep"))
    assert result["screenRestored"] is False
    assert not any("force-stop" in args for args in calls)


def test_closeout_proves_app_home_settings_and_sleep():
    def adb(serial, args):
        if args[:3] == ["shell", "settings", "get"]:
            return 0, "30000" if args[-1] == "screen_off_timeout" else "0"
        if "pidof" in args:
            return 1, ""
        if "resolve-activity" in args:
            return 0, "com.launcher/.Home"
        if args[-2:] == ["activity", "activities"]:
            return 0, "mResumedActivity: ActivityRecord{a com.launcher/.Home}"
        if args[-1] == "power":
            return 0, "mWakefulness=Asleep"
        return 0, ""
    keys = []
    result = closeout(adb, "d", {"timeout": "30000", "stayOn": "0"}, lambda *args: keys.append(args))
    assert all(result.values()) and keys == [("d", "KEYCODE_SLEEP")]


def test_music_sheet_cleanup_preserves_captcha_scene():
    clicks = []
    ui = SimpleNamespace(_root=lambda: "captcha-and-music-sheet",
                         device=SimpleNamespace(press=lambda key: clicks.append(key)),
                         _click=lambda node: clicks.append(node))
    with pytest.raises(CaptchaStop):
        restore_editor(ui, lambda tree: True, lambda *args, **kwargs: ["sheet"], lambda _: None)
    assert clicks == []


def test_restore_editor_treats_requires_auth_read_as_captcha():
    def boom():
        raise Exception("auth")  # noqa: TRY002
    def failing_root():
        error = Exception("TikTok requires account authentication")
        error.requires_auth = True
        raise error
    clicks = []
    ui = SimpleNamespace(_root=failing_root,
                         device=SimpleNamespace(press=lambda key: clicks.append(key)),
                         _click=lambda node: clicks.append(node))
    with pytest.raises(CaptchaStop):
        restore_editor(ui, lambda tree: False, lambda *args, **kwargs: ["sheet"], lambda _: None)
    assert clicks == []
    plain = SimpleNamespace(_root=boom, device=SimpleNamespace(press=lambda key: None))
    with pytest.raises(Exception, match="auth"):
        restore_editor(plain, lambda tree: False, lambda *args, **kwargs: [], lambda _: None)


def test_auth_challenge_detection_matches_legacy_words():
    import xml.etree.ElementTree as ET

    from tts_erp_v2.publishing.daily.adapters.phone_controls import (
        tree_has_auth_challenge,
    )
    challenged = ET.fromstring('<node text=""><node content-desc="身份验证"/></node>')
    normal = ET.fromstring('<node text="For You"><node content-desc="Profile"/></node>')
    assert tree_has_auth_challenge(challenged) is True
    assert tree_has_auth_challenge(normal) is False


def test_read_tree_maps_requires_auth_to_captcha_flag():
    from tts_erp_v2.publishing.daily.adapters.phone_worker import read_tree
    def failing_root():
        error = Exception("TikTok requires account authentication")
        error.requires_auth = True
        raise error
    tree, captcha = read_tree(SimpleNamespace(tree=failing_root))
    assert tree is None and captcha is True
    import xml.etree.ElementTree as ET
    ok = ET.fromstring('<node text="For You"/>')
    again, captcha = read_tree(SimpleNamespace(tree=lambda: ok))
    assert again is ok and captcha is False
    with pytest.raises(Exception, match="boom"):
        read_tree(SimpleNamespace(tree=lambda: (_ for _ in ()).throw(Exception("boom"))))


def test_child_refuses_a_phone_tree_that_speaks_another_contract(tmp_path):
    import json
    import subprocess
    import sys

    tree = tmp_path / "phone"
    tree.mkdir()
    (tree / "phone_api.py").write_text("API_VERSION = 2\n", encoding="utf-8")
    request = {"operation": "precheck_device", "input": {"deviceSerial": "TEST-phone"},
               "config": {"legacyPhoneRoot": str(tree), "lockDirectory": str(tmp_path / "locks")}}
    result = subprocess.run([sys.executable, "-m", "tts_erp_v2.publishing.daily.adapters.phone_worker"],
                            check=False, input=json.dumps(request) + "\n",
                            capture_output=True, text=True, timeout=60)
    assert result.returncode != 0
    assert "PHONE_API_VERSION_MISMATCH" in result.stderr
    assert result.stdout == ""


def test_ui_receipt_preserves_missing_platform_identity_without_losing_music_evidence():
    state = {"verify_receipt": {"posted": True, "account": "name", "verified_music": "Selected track"},
             "verified_at": "2026-11-29T00:01:00+00:00"}
    observed = publication_observation(state, "@name", 0)
    assert observed["verdict"] == "published" and observed["platformVideoId"] is None
    assert observed["musicStatus"] == "passed" and observed["noInFlight"] is True
    wrong_account = publication_observation(state, "other", 0)
    assert wrong_account["verdict"] == "inconclusive" and wrong_account["noInFlight"] is False


def test_human_identity_needs_only_the_inflight_proof():
    payload = {"noInFlight": True}
    assert human_identity(payload, set())["noInFlight"] is True
    assert human_identity({**payload, "noInFlight": False}, set())["noInFlight"] is False


def test_tree_is_idle_answers_about_the_phone_not_about_the_post():
    import xml.etree.ElementTree as ET

    from tts_erp_v2.publishing.daily.adapters.phone_controls import tree_is_idle
    profile = ET.fromstring('<hierarchy><node text="Profile" content-desc="Profile"/>'
                            '<node text="草稿: 1" content-desc=""/></hierarchy>')
    assert tree_is_idle(profile) is True
    composer = ET.fromstring('<hierarchy><node resource-id="com.zhiliaoapp.musically:id/h8e"/></hierarchy>')
    assert tree_is_idle(composer) is False
    uploading = ET.fromstring('<hierarchy><node text="正在上传"/></hierarchy>')
    assert tree_is_idle(uploading) is False
    challenged = ET.fromstring('<hierarchy><node content-desc="身份验证"/></hierarchy>')
    assert tree_is_idle(challenged) is False
    # An unread screen is never a proof of stillness.
    assert tree_is_idle(None) is False


def _fake_phone_tree(tmp_path, tree_xml, verify_body):
    """Write a phone tree that speaks API_VERSION 1 with a scripted verify."""
    tree = tmp_path / "phone"
    tree.mkdir()
    module = (
        "import xml.etree.ElementTree as ET\n"
        "API_VERSION = 1\n"
        "def configure(**kwargs):\n"
        "    return None\n"
        "def adb(serial, args, timeout=30):\n"
        "    return 0, ''\n"
        "class _Phone:\n"
        "    def tree(self):\n"
        f"        return ET.fromstring({tree_xml!r})\n"
        "    def verify(self, run_id):\n"
        f"        {verify_body}\n"
        "def open_phone(serial):\n"
        "    return _Phone()\n"
    )
    (tree / "phone_api.py").write_text(module, encoding="utf-8")
    return tree


def _drive_verify_submission(tmp_path, phone_tree):
    """Run the real child through one verify_submission action."""
    import json
    import subprocess
    import sys

    request = {"operation": "verify_submission",
               "input": {"deviceSerial": "TEST-phone", "runId": "TEST-run"},
               "config": {"legacyPhoneRoot": str(phone_tree),
                          "lockDirectory": str(tmp_path / "locks")}}
    child = subprocess.Popen([sys.executable, "-m",
                              "tts_erp_v2.publishing.daily.adapters.phone_worker"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, encoding="utf-8")
    assert child.stdin is not None and child.stdout is not None and child.stderr is not None
    child.stdin.write(json.dumps(request) + "\n")
    child.stdin.flush()
    assert json.loads(child.stdout.readline()) == {"type": "step", "stepId": "observe"}
    child.stdin.write(json.dumps({"allow": True, "stepId": "observe"}) + "\n")
    child.stdin.flush()
    observed = json.loads(child.stdout.readline())
    assert observed["type"] == "step_result" and observed["stepId"] == "observe"
    child.stdin.write(json.dumps({"continue": True}) + "\n")
    child.stdin.flush()
    done = json.loads(child.stdout.readline())
    child.stdin.close()
    child.wait(timeout=30)
    return observed["result"], done["result"]


IDLE_SCREEN = '<hierarchy><node text="Profile" content-desc="Profile"/></hierarchy>'
COMPOSER_SCREEN = '<hierarchy><node resource-id="com.zhiliaoapp.musically:id/h8e"/></hierarchy>'


def test_unverifiable_post_still_proves_an_idle_phone(tmp_path):
    tree = _fake_phone_tree(tmp_path, IDLE_SCREEN,
        "raise RuntimeError('Cannot verify publication without a submission attempt marker')")
    facts, result = _drive_verify_submission(tmp_path, tree)
    assert facts["verdict"] == "inconclusive"
    assert facts["reasonCode"] == "VERIFY_UNAVAILABLE"
    assert "submission attempt marker" in facts["verifyError"]
    assert facts["noInFlight"] is True and facts["idleReason"] is None
    assert result["outcome"] == "unknown" and result["facts"]["noInFlight"] is True


def test_missing_post_on_an_idle_phone_is_not_a_quarantine(tmp_path):
    tree = _fake_phone_tree(tmp_path, IDLE_SCREEN,
        "return 0, {'verify_receipt': {'posted': False}}")
    facts, result = _drive_verify_submission(tmp_path, tree)
    assert facts["verdict"] == "inconclusive" and facts["noInFlight"] is True
    assert result["outcome"] == "unknown"


def test_open_composer_keeps_the_device_quarantined(tmp_path):
    tree = _fake_phone_tree(tmp_path, COMPOSER_SCREEN,
        "raise RuntimeError('Cannot verify publication without a submission attempt marker')")
    facts, _ = _drive_verify_submission(tmp_path, tree)
    assert facts["noInFlight"] is False and facts["idleReason"] == "SCENE_NOT_SETTLED"


def test_publication_proof_is_never_downgraded_by_the_idle_check(tmp_path):
    tree = _fake_phone_tree(tmp_path, COMPOSER_SCREEN,
        "return 0, {'verify_receipt': {'posted': True, 'account': 'name'}}")
    facts, result = _drive_verify_submission(tmp_path, tree)
    assert facts["verdict"] == "published" and facts["noInFlight"] is True
    assert result["outcome"] == "published_verified"


def test_node_platform_store_identity_and_pagination_without_browser():
    import json
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for the fixed platform function contract")
    module = Path(bridge.__file__).with_name("link_platform.mjs").resolve().as_uri()
    script = "import {platform,verifyStoreBinding} from " + json.dumps(module) + ";\n" + r"""
const binding = {storeId:'42', expectedName:'Exact Shop'};
const listing = {data:{items:[{storeId:'42',storeName:'Exact Shop',platformName:'TikTok Shop'}]}};
if (verifyStoreBinding(listing,binding).storeId !== '42') throw new Error('identity not observed');
let refused = false;
try { verifyStoreBinding(listing,{...binding,expectedName:'Other Shop'}); } catch { refused = true; }
if (!refused) throw new Error('wrong store accepted');
function fakeBundle(total) {
  return 'data:text/javascript,' + encodeURIComponent(`
    export const h5 = x => ({identity_type:1,...x});
    export const tl = async () => ({accounts:[{username:'actual'}]});
    export const hc = async q => ({pagination:{total:${JSON.stringify(total)}},
      item_list:Array.from({length:q.offset===0?200:1},(_,i)=>({item_id:String(q.offset+i),text:'caption',spu_infos:[],identity_info:{username:'actual'}}))});
    export const h9 = async () => { globalThis.writes=(globalThis.writes||0)+1; throw new Error('lost reply'); };
  `);
}
const complete = JSON.parse(await platform('read',{},fakeBundle('201')));
if (!complete.scanComplete || complete.rows.length!==201) throw new Error('documented pagination rejected');
const truncated = JSON.parse(await platform('read',{},fakeBundle(202)));
if (truncated.scanComplete) throw new Error('truncated pool accepted');
const missingTotal = JSON.parse(await platform('read',{},fakeBundle(null)));
if (missingTotal.scanComplete) throw new Error('missing metadata accepted');
const write = JSON.parse(await platform('create_once',{itemId:'1',productId:'p',identity:{}},fakeBundle('201')));
if (write.error!=='PLATFORM_RESULT_UNKNOWN' || globalThis.writes!==1) throw new Error('write was retried');
"""
    result = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=10)  # noqa: PLW1510
    assert result.returncode == 0, result.stderr


@pytest.mark.slow
def test_owned_process_tree_stops_grandchild(tmp_path):
    import os
    import subprocess
    import sys
    import time

    from tts_erp_v2.publishing.daily.adapters.process_tree import ProcessTree

    marker = tmp_path / "grandchild-finished"
    grandchild_code = "import time,pathlib; time.sleep(1.5); pathlib.Path(" + repr(str(marker)) + ").write_text('bad')"
    worker_code = "import sys,subprocess; sys.stdin.readline(); subprocess.Popen([sys.executable,'-c'," + repr(grandchild_code) + "]); print('started',flush=True); sys.stdin.readline()"
    worker = subprocess.Popen([sys.executable, "-c", worker_code], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True, start_new_session=os.name != "nt",
                              creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    tree = ProcessTree(worker)
    try:
        worker.stdin.write("start\n")
        worker.stdin.flush()
        assert worker.stdout.readline().strip() == "started"
    finally:
        tree.close()
        worker.stdin.close()
        worker.stdout.close()
    time.sleep(1.7)
    assert not marker.exists()
