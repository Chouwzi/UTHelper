"""Generate Mac update metadata only from both native-verified DMG builds.

Keep this asset separate: older Windows/Android clients reject manifest package
types they do not recognize, so adding DMGs to their manifest breaks updates.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import urllib.parse

CHECKS = frozenset({'dmg_verify', 'bundle_id', 'version', 'architecture',
                    'codesign_integrity', 'launch_services_startup', 'menu_bar',
                    'notifications_backend', 'autostart_registration', 'single_instance',
                    'native_pdf', 'keychain', 'native_html_parser',
                    'demo_login', 'navigation', 'pdf_viewer', 'native_quiz', 'themes',
                    'window_restore', 'dock_reopen', 'demo_logout', 'autostart_toggle',
                    'telemetry_isolation'})
FIELDS = frozenset({'schema_version', 'asset_name', 'version', 'architecture',
                    'bundle_id', 'sha256', 'size', 'commit_sha', 'workflow_run_id', 'checks'})


def generate_manifest(directory, *, version, commit_sha, run_id, repository='Chouwzi/UTHelper'):
    if not re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)', version):
        raise ValueError('Invalid release version')
    if not re.fullmatch(r'[0-9a-f]{40}', commit_sha) or not str(run_id).isdigit():
        raise ValueError('Invalid native build provenance')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository):
        raise ValueError('Invalid repository')
    directory = Path(directory)
    packages = []
    expected = {f'UTHelper-{version}-macos-{architecture}.dmg' for architecture in ('arm64', 'x64')}
    if {path.name for path in directory.glob('*.dmg')} != expected:
        raise ValueError('Both native Mac packages are required')
    for architecture in ('arm64', 'x64'):
        name = f'UTHelper-{version}-macos-{architecture}.dmg'
        path = directory / name
        evidence_path = directory / f'{name}.verification.json'
        if path.is_symlink() or evidence_path.is_symlink() or not path.is_file():
            raise ValueError('Mac release files must not be symlinks')
        if evidence_path.stat().st_size > 65536:
            raise ValueError('Native verification evidence too large')
        evidence = json.loads(evidence_path.read_text(encoding='utf-8'))
        if not isinstance(evidence, dict) or set(evidence) != FIELDS:
            raise ValueError('Invalid native verification fields')
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            if path.stat().st_size < 512:
                raise ValueError('Invalid DMG container')
            stream.seek(-512, 2)
            if stream.read(4) != b'koly':
                raise ValueError('Invalid DMG trailer')
        checks = evidence['checks']
        if (evidence['schema_version'] != 1 or evidence['asset_name'] != name
                or evidence['version'] != version or evidence['architecture'] != architecture
                or evidence['bundle_id'] != 'io.github.chouwzi.uthelper'
                or evidence['sha256'] != digest or evidence['size'] != path.stat().st_size
                or evidence['commit_sha'] != commit_sha or evidence['workflow_run_id'] != str(run_id)
                or not isinstance(checks, list) or len(checks) != len(CHECKS) or set(checks) != CHECKS):
            raise ValueError('Mac native verification identity or checks mismatch')
        packages.append({
            'platform': 'macos', 'architecture': architecture, 'package_type': 'dmg',
            'install_channel': 'disk-image', 'size': path.stat().st_size, 'sha256': digest,
            'url': f'https://github.com/{repository}/releases/download/v{version}/{urllib.parse.quote(name)}',
            'signature_kind': 'dmg-checksum', 'signer_identity': '', 'certificate_fingerprint': '',
            'install_strategy': {'kind': 'mount_dmg'},
        })
    return {
        'schema_version': 3, 'release_version': version, 'minimum_supported_version': '2.1.0',
        'published_at': '1970-01-01T00:00:00Z',
        'release_notes_url': f'https://github.com/{repository}/releases/tag/v{version}',
        'packages': packages,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--version', required=True)
    parser.add_argument('--commit', required=True)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--repository', default='Chouwzi/UTHelper')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    document = generate_manifest(args.directory, version=args.version,
                                 commit_sha=args.commit, run_id=args.run_id, repository=args.repository)
    args.output.write_text(json.dumps(document, sort_keys=True, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
