"""Install a DMG into a temporary Applications folder and launch its real binary.

Run only on a disposable macOS CI runner. The test waits for the production
startup marker, checks the process stays alive, and preserves startup evidence.
It does not use a mocked Flet Page or test-mode application entry point.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import plistlib
import signal
import subprocess
import sys
import tempfile
import time


def main() -> None:
    if sys.platform != "darwin":
        raise SystemExit("This smoke test requires macOS")
    parser = argparse.ArgumentParser()
    parser.add_argument("dmg", type=Path)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    args.evidence.mkdir(parents=True, exist_ok=True)
    log = Path.home() / "Library/Application Support/UTHelper/logs/app.log"
    offset = log.stat().st_size if log.exists() else 0
    process = None
    with tempfile.TemporaryDirectory(prefix="uthelper mac smoke ") as directory:
        root = Path(directory)
        mount = root / "volume"
        mount.mkdir()
        subprocess.run(["hdiutil", "attach", str(args.dmg.resolve()), "-readonly",
                        "-nobrowse", "-mountpoint", str(mount)], check=True)
        try:
            installed = root / "Applications" / "UTHelper.app"
            subprocess.run(["ditto", str(mount / "UTHelper.app"), str(installed)], check=True)
            assert (mount / "Applications").is_symlink(), "Missing Applications shortcut"
        finally:
            subprocess.run(["hdiutil", "detach", str(mount)], check=True)
        subprocess.run(["codesign", "--verify", "--deep", "--strict", str(installed)], check=True)
        info = plistlib.loads((installed / "Contents/Info.plist").read_bytes())
        executable = installed / "Contents/MacOS" / info["CFBundleExecutable"]
        assert executable.is_file(), "Missing application executable"
        env = dict(os.environ)
        # Exercise the production startup, without inheriting host Python paths.
        for key in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "UTH_TEST_MODE"):
            env.pop(key, None)
        try:
            with (args.evidence / "launcher.log").open("wb") as output:
                process = subprocess.Popen(["/usr/bin/open", "-n", "-W", str(installed)], cwd=root, env=env,
                                           stdout=output, stderr=subprocess.STDOUT,
                                           start_new_session=True)
                deadline = time.monotonic() + 90
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError(f"Packaged app exited during startup: {process.returncode}")
                    contents = log.read_bytes()[offset:].decode("utf-8", errors="replace") if log.exists() else ""
                    if "App startup failed" in contents:
                        raise RuntimeError("Packaged app displayed its startup failure screen")
                    if "App started successfully" in contents:
                        break
                    time.sleep(0.5)
                else:
                    raise TimeoutError("Packaged app did not finish startup within 90 seconds")
                time.sleep(5)
                if process.poll() is not None:
                    raise RuntimeError("Packaged app exited immediately after startup")
                contents = log.read_text(encoding='utf-8', errors='replace')
                for marker in ('macOS menu bar ready', 'macOS native notification center initialized'):
                    if marker not in contents:
                        raise RuntimeError(f'Missing native desktop capability: {marker}')
                agent = Path.home() / 'Library/LaunchAgents/io.github.chouwzi.uthelper.autostart.plist'
                registration = plistlib.loads(agent.read_bytes())
                if registration['ProgramArguments'][0] != str(executable.resolve()):
                    raise RuntimeError('Autostart does not target the installed app')
                subprocess.run(["screencapture", "-x", str(args.evidence / "desktop.png")], check=True)
                print("Installed DMG app launched successfully and remained running.")
        finally:
            if log.exists():
                (args.evidence / "app.log").write_bytes(log.read_bytes()[offset:])
            # LaunchServices owns the app process; it is not a child of open.
            # Stop only the binary copied by this smoke test, never another app.
            listing = subprocess.run(["ps", "-axo", "pid=,comm="], check=True,
                                     capture_output=True, text=True).stdout
            for line in listing.splitlines():
                fields = line.strip().split(maxsplit=1)
                if len(fields) == 2 and fields[1] == str(executable):
                    try:
                        os.kill(int(fields[0]), signal.SIGTERM)
                    except ProcessLookupError:
                        pass
            if process is not None and process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)


if __name__ == "__main__":
    main()
