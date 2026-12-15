import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "envsetup"))
import adb_wifi as wifi


class BootTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.folder = self.base / "service.d"
        self.folder.mkdir()
        self.script = self.folder / "adb-wifi.sh"

    def run_action(self, action, secure="1", uid="0"):
        shell = (
            shutil.which("sh")
            if os.name != "nt"
            else "C:/Program Files/Git/bin/bash.exe"
        )
        fake = """
id(){ echo UID_VALUE; }
magisk(){ echo 27; }
getprop(){ case "$1" in ro.adb.secure) echo SECURE_VALUE;; service.adb.tcp.port) echo 5555;; init.svc.adbd) echo running;; esac; }
""".replace("SECURE_VALUE", secure).replace("UID_VALUE", uid)
        return subprocess.run(
            [shell, "-s"],
            cwd=self.base,
            input=fake + wifi.command(action).replace("/data/adb", "."),
            text=True,
            capture_output=True,
            check=False,
        )

    def test_lifecycle(self):
        self.assertEqual(self.run_action("check").returncode, 0)
        self.assertFalse(self.script.exists())
        for _ in range(2):
            result = self.run_action("install")
            self.assertEqual(result.returncode, 0, result)
            self.assertEqual(
                self.script.read_bytes(), wifi.BOOT.replace("/data/adb", ".").encode()
            )
        for _ in range(2):
            self.assertEqual(self.run_action("uninstall").returncode, 0)
            self.assertFalse(self.script.exists())

    def test_boot(self):
        shell = (
            shutil.which("sh")
            if os.name != "nt"
            else "C:/Program Files/Git/bin/bash.exe"
        )
        fake = """
getprop(){ case "$1" in ro.adb.secure|sys.boot_completed) echo 1;; service.adb.tcp.port) cat port;; init.svc.adbd) echo running;; esac; }
sleep(){ :; }
setprop(){ echo "$2" > port; }
stop(){ echo stop >> events; }
start(){ echo start >> events; }
"""
        for _ in range(2):
            subprocess.run(
                [shell, "-s"],
                check=True,
                cwd=self.base,
                input=fake + wifi.BOOT.replace("/data/adb", "."),
                text=True,
            )
        self.assertEqual(
            (self.base / "events").read_text().splitlines(), ["stop", "start"]
        )
        self.assertIn("tcp_port=5555", (self.base / "tts-adb-wifi.log").read_text())

    def test_foreign_script(self):
        self.script.write_text("existing")
        for action in ("install", "uninstall"):
            self.assertNotEqual(self.run_action(action).returncode, 0)
            self.assertEqual(self.script.read_text(), "existing")

    def test_guards(self):
        self.assertNotEqual(self.run_action("install", secure="0").returncode, 0)
        self.assertNotEqual(self.run_action("install", uid="2000").returncode, 0)
        self.assertFalse(self.script.exists())

    def test_current_boot(self):
        lines = [
            "secure=1",
            "script=managed",
            "executable=yes",
            "port=5555",
            "adbd=running",
            "listening=yes",
            "current_boot=yes",
        ]
        wifi.check_boot("\n".join(lines))
        for line in lines:
            with self.assertRaises(RuntimeError):
                wifi.check_boot("\n".join(x for x in lines if x != line))

    def test_wireless(self):
        with patch.object(
            wifi, "adb", side_effect=["connected", "device", "TESTPHONE1"]
        ) as run:
            wifi.verify("TESTPHONE1", "192.168.1.7")
            run.assert_called_with(
                "-s", "192.168.1.7:5555", "shell", "getprop", "ro.serialno"
            )
        with (
            patch.object(
                wifi, "adb", side_effect=["connected", "device", "TESTPHONE2"]
            ),
            self.assertRaises(RuntimeError),
        ):
            wifi.verify("TESTPHONE1", "192.168.1.7")
        for ip in ("127.0.0.1", "8.8.8.8", "example.com"):
            with self.assertRaises(ValueError):
                wifi.verify("TESTPHONE1", ip)


if __name__ == "__main__":
    unittest.main()
