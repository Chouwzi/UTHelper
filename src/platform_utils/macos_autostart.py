"""Per-user LaunchAgent registration for the installed macOS application."""
import asyncio
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile

from platform_utils.autostart import AutostartState, AutostartStatus

LABEL = 'io.github.chouwzi.uthelper.autostart'


def installed_app_bundle():
    from Foundation import NSBundle
    bundle = NSBundle.mainBundle()
    if bundle.bundleIdentifier() != 'io.github.chouwzi.uthelper':
        return None
    path = Path(str(bundle.bundlePath())).resolve()
    return path if path.suffix == '.app' else None


class MacAutostartBackend:
    backend = 'macos_launch_agent'

    def __init__(self, *, bundle_path=None, agents_dir=None, runner=subprocess.run, uid=None):
        self.bundle_path = Path(bundle_path) if bundle_path is not None else installed_app_bundle()
        self.agents_dir = Path(agents_dir) if agents_dir is not None else Path.home() / 'Library/LaunchAgents'
        self.path = self.agents_dir / f'{LABEL}.plist'
        self._run = runner
        self._uid = os.getuid() if uid is None else uid

    def _configuration(self):
        if self.bundle_path is None or self.bundle_path.suffix != '.app':
            raise ValueError('Autostart requires the installed .app')
        metadata = plistlib.loads((self.bundle_path / 'Contents/Info.plist').read_bytes())
        name = metadata.get('CFBundleExecutable', '')
        if not isinstance(name, str) or not name or Path(name).name != name or name in ('.', '..'):
            raise ValueError('Invalid app executable')
        executable = self.bundle_path / 'Contents/MacOS' / name
        if not executable.is_file():
            raise ValueError('Missing app executable')
        return {
            'Label': LABEL,
            'ProgramArguments': [str(executable.resolve()), '--autostart'],
            'EnvironmentVariables': {'UTHELPER_AUTOSTART': '1'},
            'RunAtLoad': True,
            'ProcessType': 'Interactive',
        }

    def _status(self):
        try:
            expected = self._configuration()
            if self.path.is_symlink():
                raise ValueError('Refusing a symlink LaunchAgent')
            if not self.path.exists():
                return AutostartStatus(self.backend, AutostartState.DISABLED)
            if self.path.stat().st_size > 65536:
                raise ValueError('Oversized LaunchAgent')
            configured = plistlib.loads(self.path.read_bytes())
            if configured != expected:
                return AutostartStatus(self.backend, AutostartState.DISABLED,
                                       'Đường dẫn ứng dụng đã đổi. Hãy bật lại khởi động cùng macOS.')
            disabled = self._run(['/bin/launchctl', 'print-disabled', f'gui/{self._uid}'],
                                 capture_output=True, text=True, check=False, timeout=5)
            if disabled.returncode != 0:
                raise subprocess.CalledProcessError(disabled.returncode, 'launchctl print-disabled')
            if f'"{LABEL}" => true' in disabled.stdout:
                return AutostartStatus(self.backend, AutostartState.DISABLED_BY_USER,
                                       'Hãy cho phép UTHelper chạy nền trong System Settings → Login Items.')
            return AutostartStatus(self.backend, AutostartState.ENABLED)
        except (OSError, ValueError, plistlib.InvalidFileException, subprocess.SubprocessError) as exc:
            return AutostartStatus(self.backend, AutostartState.ERROR,
                                   'Không thể đọc cấu hình khởi động cùng macOS.', type(exc).__name__)

    async def get_status(self):
        return await asyncio.to_thread(self._status)

    def _set(self, enabled):
        current = self._status()
        if enabled and current.state is AutostartState.DISABLED_BY_USER:
            return current
        try:
            if self.path.is_symlink():
                raise ValueError('Refusing a symlink LaunchAgent')
            if enabled:
                data = plistlib.dumps(self._configuration())
                self.agents_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                fd, temporary = tempfile.mkstemp(prefix=f'.{LABEL}-', dir=self.agents_dir)
                try:
                    with os.fdopen(fd, 'wb') as output:
                        output.write(data)
                        output.flush()
                        os.fsync(output.fileno())
                    os.replace(temporary, self.path)
                finally:
                    Path(temporary).unlink(missing_ok=True)
                # launchd reads this agent at the next login. Do not start a
                # second instance merely because a settings switch changed.
            else:
                self.path.unlink(missing_ok=True)
                # Do not bootout the live agent: it may be this very app and
                # launchd would terminate it while Settings is saving. Removing
                # the plist disables the next login without killing this run.
            return self._status()
        except (OSError, ValueError, plistlib.InvalidFileException, subprocess.SubprocessError) as exc:
            return AutostartStatus(self.backend, AutostartState.ERROR,
                                   'Không thể lưu khởi động cùng macOS.', type(exc).__name__)

    async def set_enabled(self, enabled):
        return await asyncio.to_thread(self._set, bool(enabled))
