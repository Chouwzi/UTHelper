"""Verified, user-confirmed DMG update installation through Finder."""
import hashlib
from pathlib import Path
import subprocess

from core.update_models import LaunchResult, VerificationResult


def _is_mac_package(package):
    return (package.platform, package.package_type, package.install_channel,
            package.signature_kind, dict(package.install_strategy)) == (
                'macos', 'dmg', 'disk-image', 'dmg-checksum', {'kind': 'mount_dmg'},
            )


class MacPackageVerifier:
    def __init__(self, runner=subprocess.run):
        self._run = runner

    def verify(self, path, candidate):
        path = Path(path)
        package = candidate.package
        try:
            if (not _is_mac_package(package) or path.suffix.lower() != '.dmg'
                    or path.is_symlink() or not path.is_file()
                    or path.stat().st_size != package.size or package.size < 512):
                return VerificationResult(False, 'macOS package identity mismatch')
            digest = hashlib.sha256()
            with path.open('rb') as stream:
                for chunk in iter(lambda: stream.read(65536), b''):
                    digest.update(chunk)
                stream.seek(-512, 2)
                magic = stream.read(4)
            if magic != b'koly' or digest.hexdigest().lower() != package.sha256.lower():
                return VerificationResult(False, 'DMG bytes do not match release metadata')
            verified = self._run(['/usr/bin/hdiutil', 'verify', str(path.resolve())],
                                 capture_output=True, check=False, timeout=60)
            return VerificationResult(verified.returncode == 0, '' if verified.returncode == 0 else 'DMG integrity check failed')
        except (OSError, subprocess.SubprocessError):
            return VerificationResult(False, 'Cannot verify the macOS disk image')


class MacPackageLauncher:
    def __init__(self, runner=subprocess.run):
        self._run = runner

    def launch(self, path, package):
        path = Path(path)
        if not _is_mac_package(package) or path.is_symlink() or not path.is_file() or path.suffix.lower() != '.dmg':
            return LaunchResult(False, 'Unsupported macOS update package')
        try:
            result = self._run(['/usr/bin/open', str(path.resolve())], capture_output=True,
                               check=False, timeout=15)
            return LaunchResult(result.returncode == 0, '' if result.returncode == 0 else 'Finder could not open the DMG')
        except (OSError, subprocess.SubprocessError):
            return LaunchResult(False, 'Could not open the macOS update')

    def cancel(self):
        pass
