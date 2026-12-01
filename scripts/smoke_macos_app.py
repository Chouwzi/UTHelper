"""Install a DMG into a temporary Applications folder and launch its real binary.

Run only on a disposable macOS CI runner. The test waits for the production
startup marker, checks the process stays alive, and preserves startup evidence.
It does not use a mocked Flet Page or test-mode application entry point.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import signal
import subprocess
import sys
import tempfile
import time


SCREENS = frozenset({'home', 'courses', 'calendar', 'grades', 'settings',
                     'dark-theme', 'pdf-viewer', 'pdf-dark', 'quiz-ready', 'background',
                     'dock-restored', 'restored', 'logged-out'})


def capture_requested_screen(directory, captured, after_capture=None):
    request = directory / 'screen-request.json'
    try:
        payload = json.loads(request.read_text(encoding='utf-8'))
    except (FileNotFoundError, json.JSONDecodeError):
        return
    if (not isinstance(payload, dict) or set(payload) != {'screen'}
            or not isinstance(payload['screen'], str) or payload['screen'] not in SCREENS):
        raise RuntimeError('Invalid desktop screenshot request')
    name = payload['screen']
    if name in captured:
        return
    subprocess.run(['/usr/sbin/screencapture', '-x', str(directory / f'{name}.png')], check=True, timeout=10)
    if after_capture is not None:
        after_capture(name)
    captured.add(name)
    ack = directory / 'screen-ack.json'
    temporary = ack.with_suffix('.tmp')
    temporary.write_text(json.dumps({'screen': name}), encoding='utf-8')
    temporary.replace(ack)


def main() -> None:
    if sys.platform != "darwin":
        raise SystemExit("This smoke test requires macOS")
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        raise SystemExit('This smoke test requires a disposable GitHub Actions runner')
    parser = argparse.ArgumentParser()
    parser.add_argument("dmg", type=Path)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument('--expected-version', required=True)
    parser.add_argument('--architecture', choices=['arm64', 'x64'], required=True)
    args = parser.parse_args()
    args.evidence.mkdir(parents=True, exist_ok=True)
    log = Path.home() / "Library/Application Support/UTHelper/logs/app.log"
    offset = log.stat().st_size if log.exists() else 0
    process = None
    captured = set()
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
        assert info['CFBundleIdentifier'] == 'io.github.chouwzi.uthelper'
        assert info['CFBundleShortVersionString'] == args.expected_version
        architectures = subprocess.check_output(['lipo', '-archs', str(executable)], text=True).split()
        assert ('x86_64' if args.architecture == 'x64' else 'arm64') in architectures

        def reopen_hidden_app(name):
            if name == 'background':
                # No -n: exercise the normal Finder/Dock reopen AppleEvent,
                # rather than the separate duplicate-process broker path.
                subprocess.run(['/usr/bin/open', str(installed)], check=True, timeout=10)

        env = dict(os.environ)
        # Exercise the production startup, without inheriting host Python paths.
        for key in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "UTH_TEST_MODE"):
            env.pop(key, None)
        env['UTHELPER_MACOS_NATIVE_CHECK'] = '1'
        env['UTHELPER_MACOS_EVIDENCE_DIR'] = str(args.evidence.resolve())
        try:
            with (args.evidence / "launcher.log").open("wb") as output:
                process = subprocess.Popen(["/usr/bin/open", "-n", "-W", str(installed)], cwd=root, env=env,
                                           stdout=output, stderr=subprocess.STDOUT,
                                           start_new_session=True)
                deadline = time.monotonic() + 240
                while time.monotonic() < deadline:
                    capture_requested_screen(args.evidence, captured, reopen_hidden_app)
                    if process.poll() is not None:
                        raise RuntimeError(f"Packaged app exited during startup: {process.returncode}")
                    contents = log.read_bytes()[offset:].decode("utf-8", errors="replace") if log.exists() else ""
                    if "App startup failed" in contents:
                        raise RuntimeError("Packaged app displayed its startup failure screen")
                    if "App started successfully" in contents:
                        break
                    time.sleep(0.5)
                else:
                    raise TimeoutError("Packaged app did not finish startup diagnostics within 240 seconds")
                time.sleep(5)
                if process.poll() is not None:
                    raise RuntimeError("Packaged app exited immediately after startup")
                contents = log.read_text(encoding='utf-8', errors='replace')
                if any(level in contents for level in ('[ERROR]', '[CRITICAL]')):
                    raise RuntimeError('Unexpected errors were logged during the packaged desktop checks')
                for marker in ('macOS menu bar ready', 'macOS native notification center initialized',
                               'macOS CI smoke: Sentry diagnostics and PostHog analytics disabled',
                               'macOS packaged PDF, HTML parser and Keychain checks passed',
                               'macOS UI check: Finder/Dock reopen passed',
                               'macOS demo desktop workflow checks passed'):
                    if marker not in contents:
                        raise RuntimeError(f'Missing native desktop capability: {marker}')
                agent = Path.home() / 'Library/LaunchAgents/io.github.chouwzi.uthelper.autostart.plist'
                registration = plistlib.loads(agent.read_bytes())
                if registration['ProgramArguments'][0] != str(executable.resolve()):
                    raise RuntimeError('Autostart does not target the installed app')
                for background in (True, False):
                    secondary_env = dict(env)
                    if background:
                        secondary_env['UTHELPER_AUTOSTART'] = '1'
                    else:
                        secondary_env.pop('UTHELPER_AUTOSTART', None)
                    duplicate = subprocess.run([str(executable)], env=secondary_env,
                                               cwd=root, capture_output=True, timeout=20)
                    if duplicate.returncode != 0 or process.poll() is not None:
                        raise RuntimeError('Single-instance handoff did not preserve the primary app')
                pending = Path.home() / 'Library/Application Support/UTHelper/instance.show'
                handoff_deadline = time.monotonic() + 10
                while pending.exists() and time.monotonic() < handoff_deadline:
                    time.sleep(0.1)
                if pending.exists():
                    raise RuntimeError('The primary app did not receive the show-window handoff')
                subprocess.run(["screencapture", "-x", str(args.evidence / "desktop.png")], check=True)
                verification = {
                    'schema_version': 1,
                    'asset_name': args.dmg.name,
                    'version': args.expected_version,
                    'architecture': args.architecture,
                    'bundle_id': info['CFBundleIdentifier'],
                    'sha256': hashlib.sha256(args.dmg.read_bytes()).hexdigest(),
                    'size': args.dmg.stat().st_size,
                    'commit_sha': os.environ['GITHUB_SHA'],
                    'workflow_run_id': os.environ['GITHUB_RUN_ID'],
                    'checks': ['dmg_verify', 'bundle_id', 'version', 'architecture',
                               'codesign_integrity', 'launch_services_startup',
                               'menu_bar', 'notifications_backend', 'autostart_registration',
                               'single_instance', 'native_pdf', 'keychain', 'native_html_parser',
                               'demo_login', 'navigation', 'pdf_viewer', 'native_quiz', 'themes',
                               'window_restore', 'dock_reopen', 'demo_logout', 'autostart_toggle',
                               'telemetry_isolation'],
                }
                args.dmg.with_suffix('.dmg.verification.json').write_text(
                    json.dumps(verification, sort_keys=True) + '\n', encoding='utf-8',
                )
                print("Installed DMG app launched successfully and remained running.")
        finally:
            if sys.exc_info()[0] is not None:
                try:
                    subprocess.run(['/usr/sbin/screencapture', '-x', str(args.evidence / 'failure.png')],
                                   check=False, timeout=10)
                except (OSError, subprocess.TimeoutExpired):
                    pass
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
