"""Probe native Windows adapter containment with disposable Python children only.

No ERP connection, phone command, browser or external request is made.
The probe exercises the shipped ProcessTree, not a second Job implementation.
https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects
"""
from __future__ import annotations

import ctypes
import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path


def main() -> int:
    if os.name != "nt":
        print(json.dumps({"status": "unavailable", "code": "WINDOWS_REQUIRED"}))
        return 2
    from ctypes import wintypes

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        from tts_erp_v2.publishing.daily.adapters.process_tree import ProcessTree
    except ImportError:
        print(json.dumps({"status": "unavailable", "code": "CLIENT_DEPENDENCIES_MISSING"}))
        return 2

    # The worker waits until ProcessTree attaches it before creating descendants.
    worker = (
        "import subprocess,sys,time\n"
        "sys.stdin.readline()\n"
        "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'],"
        "creationflags=subprocess.CREATE_NO_WINDOW)\n"
        "print(child.pid,flush=True)\n"
        "time.sleep(30)\n"
    )
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    child = subprocess.Popen(
        [sys.executable, "-u", "-c", worker], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        creationflags=subprocess.CREATE_NO_WINDOW, shell=False,
    )
    tree = None
    descendant = None
    result = {"status": "failed", "code": "PROCESS_CONTAINMENT_FAILED"}
    try:
        tree = ProcessTree(child)
        assert child.stdin is not None and child.stdout is not None
        messages: queue.Queue[str] = queue.Queue(maxsize=1)
        threading.Thread(target=lambda: messages.put(child.stdout.readline()), daemon=True).start()
        child.stdin.write("start\n")
        child.stdin.flush()
        pid = int(messages.get(timeout=5).strip())
        # Hold a process handle before closing the Job, avoiding PID reuse races.
        descendant = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not descendant or kernel.WaitForSingleObject(descendant, 0) != 258:
            raise RuntimeError("DESCENDANT_NOT_RUNNING")
        tree.close()
        if child.poll() is None or kernel.WaitForSingleObject(descendant, 5000) != 0:
            raise RuntimeError("DESCENDANT_NOT_TERMINATED")
        result = {"status": "passed", "workerStopped": True, "descendantStopped": True,
                  "externalActions": False}
    except Exception:
        # Only fixed codes leave the probe; subprocess errors can contain paths.
        pass
    finally:
        if tree is not None:
            tree.close()
        elif child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        if descendant:
            kernel.CloseHandle(descendant)
        if child.stdin:
            child.stdin.close()
        if child.stdout:
            child.stdout.close()
    print(json.dumps(result))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
