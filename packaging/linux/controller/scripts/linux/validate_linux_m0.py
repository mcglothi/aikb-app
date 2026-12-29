#!/usr/bin/env python3
"""Repeatable Milestone 0 Linux packaging validation harness.

Executes all portable unit/lifecycle tests locally and records native Linux
build/GUI/VM gates honestly as PENDING when run on a non-Linux host.
"""

from __future__ import annotations

import json
import platform
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.linux_runtime import SUPPORTED_BASELINES, check_linux_runtime


def run_portable_suite() -> dict:
    loader = unittest.TestLoader()
    suite = loader.discover(str(ROOT_DIR / "tests"), pattern="test_linux_packaging.py")
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return {
        "tests_run": result.testsRun,
        "failures": len(result.failures),
        "errors": len(result.errors),
        "skipped": len(result.skipped),
        "passed": result.wasSuccessful(),
    }


def main() -> int:
    t0 = time.perf_counter()
    host_os = platform.system()
    preflight = check_linux_runtime("gtk")
    portable = run_portable_suite()

    # Check CLI --check-linux-deps invocation via the active Python interpreter
    cli_check = subprocess.run(
        [sys.executable, "-m", "src.app", "--check-linux-deps"],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        check=False,
    )

    is_linux = host_os == "Linux"
    native_gates = {
        "linux_pyinstaller_build": "PENDING (run scripts/linux/build_linux.sh on Linux x86_64/aarch64)"
        if not is_linux
        else "READY_TO_RUN",
        "ubuntu_24_04_clean_vm_gui_run": "PENDING (no native Linux VM runner on macOS host)"
        if not is_linux
        else "PENDING_VM_EXECUTION",
        "fedora_44_clean_vm_gui_run": "PENDING (no native Linux VM runner on macOS host)"
        if not is_linux
        else "PENDING_VM_EXECUTION",
        "missing_webkit2gtk_clean_vm_negative_test": "PENDING (requires clean Linux VM)"
        if not is_linux
        else "PENDING_VM_EXECUTION",
        "installed_memory_and_size_measurement": "PENDING (requires Linux PyInstaller artifact)"
        if not is_linux
        else "PENDING_VM_EXECUTION",
        "signing_and_checksum_verification": "PENDING (unsigned M0 pilot; SHA-256 generated on Linux build)",
    }

    report = {
        "milestone": "0",
        "track": "linux-packaging-pywebview",
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "host_os": host_os,
        "host_arch": platform.machine(),
        "python_version": platform.python_version(),
        "baselines": list(SUPPORTED_BASELINES.keys()),
        "gui_backend_decision": "gtk (WebKit2GTK 4.1 primary; QtWebEngine fallback)",
        "preflight": preflight,
        "cli_check_exit_code": cli_check.returncode,
        "portable_tests": portable,
        "native_linux_gates": native_gates,
        "duration_sec": round(time.perf_counter() - t0, 2),
    }

    out_path = ROOT_DIR / "validation-results.json"
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote validation report: {out_path}")
    return 0 if portable["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
