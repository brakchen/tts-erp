from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = [pytest.mark.domain_publishing]


def test_npm_cli_runs_without_shell_and_preserves_literal_arguments(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for the fixed link worker")
    script = tmp_path / "TEST cli & arguments.cjs"
    script.write_text("process.stdout.write(JSON.stringify(process.argv.slice(2)));", encoding="utf-8")
    module = (Path(__file__).parents[2] / "tts_erp_v2/publishing/daily/adapters/link_command.mjs").as_uri()
    program = """
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { cliCommand } from MODULE;
const script = SCRIPT;
const command = cliCommand({ ziniaoNodeScript: script });
assert.equal(command.executable, process.execPath);
const args = ['page', 'exec', '--script', 'TEST & echo injected; $(no); `no`'];
const result = spawnSync(command.executable, [...command.prefix, ...args], {shell:false, encoding:'utf8'});
assert.equal(result.status, 0);
assert.deepEqual(JSON.parse(result.stdout), args);
assert.throws(() => cliCommand({ziniaoNodeScript: script, ziniaoExecutable: script}), /CONFIGURATION_INVALID/);
assert.throws(() => cliCommand({ziniaoNodeScript: 'relative.js'}), /PATH_INVALID/);
assert.throws(() => cliCommand({}), /CONFIGURATION_INVALID/);
""".replace("MODULE", json.dumps(module)).replace("SCRIPT", json.dumps(str(script)))
    subprocess.run([node, "--input-type=module", "-e", program], check=True, timeout=10)


@pytest.mark.parametrize("suffix", [".cmd", ".bat", ".ps1"])
def test_shell_shims_are_rejected_instead_of_enabling_a_shell(tmp_path, suffix):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for the fixed link worker")
    shim = tmp_path / ("TEST_cli" + suffix)
    shim.write_text("unused", encoding="utf-8")
    module = (Path(__file__).parents[2] / "tts_erp_v2/publishing/daily/adapters/link_command.mjs").as_uri()
    program = f"""
import assert from 'node:assert/strict';
import {{ cliCommand }} from {json.dumps(module)};
assert.throws(() => cliCommand({{ziniaoExecutable:{json.dumps(str(shim))}}}), /NATIVE_EXECUTABLE_REQUIRED/);
"""
    subprocess.run([node, "--input-type=module", "-e", program], check=True, timeout=10)
