import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.update_manifest import parse_manifest, select_candidate, ManifestError
from core.update_models import RuntimeTarget
from core.update_checker import GitHubReleaseClient
from platform_utils.macos_update import MacPackageLauncher, MacPackageVerifier
from scripts.generate_macos_release_manifest import CHECKS, generate_manifest


def verified_dmgs(tmp_path):
    for architecture in ('arm64', 'x64'):
        name = f'UTHelper-2.7.2-macos-{architecture}.dmg'
        path = tmp_path / name
        path.write_bytes(b'UDIF' + bytes(508) + b'koly' + bytes(508))
        evidence = {
            'schema_version': 1, 'asset_name': name, 'version': '2.7.2',
            'architecture': architecture, 'bundle_id': 'io.github.chouwzi.uthelper',
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'size': path.stat().st_size,
            'commit_sha': '1' * 40, 'workflow_run_id': '123', 'checks': sorted(CHECKS),
        }
        path.with_suffix('.dmg.verification.json').write_text(json.dumps(evidence), encoding='utf-8')


def candidate(tmp_path, architecture='arm64'):
    verified_dmgs(tmp_path)
    document = generate_manifest(tmp_path, version='2.7.2', commit_sha='1' * 40, run_id='123')
    manifest = parse_manifest(document, expected_release_version='2.7.2')
    return select_candidate(manifest, current_version='2.7.1',
                            target=RuntimeTarget('macos', architecture, 'disk-image'))


def test_manifest_selects_only_matching_mac_architecture(tmp_path):
    value = candidate(tmp_path, 'x64')
    assert value.package.architecture == 'x64'
    assert value.automatic_install_allowed
    assert value.package.signature_kind == 'dmg-checksum'
    assert value.package.certificate_fingerprint == ''


def test_verifier_checks_hash_and_native_dmg_integrity(tmp_path):
    value = candidate(tmp_path)
    path = tmp_path / Path(value.package.url).name
    runner = Mock(return_value=SimpleNamespace(returncode=0))
    assert MacPackageVerifier(runner).verify(path, value).verified
    assert runner.call_args.args[0][:2] == ['/usr/bin/hdiutil', 'verify']
    path.write_bytes(b'bad bytes')
    runner.reset_mock()
    assert not MacPackageVerifier(runner).verify(path, value).verified
    runner.assert_not_called()


def test_native_integrity_failure_does_not_allow_update(tmp_path):
    value = candidate(tmp_path)
    path = tmp_path / Path(value.package.url).name
    assert not MacPackageVerifier(Mock(return_value=SimpleNamespace(returncode=1))).verify(path, value).verified


def test_launcher_opens_only_dmg_and_never_executes_the_app(tmp_path):
    value = candidate(tmp_path)
    path = tmp_path / Path(value.package.url).name
    runner = Mock(return_value=SimpleNamespace(returncode=0))
    assert MacPackageLauncher(runner).launch(path, value.package).acknowledged
    assert runner.call_args.args[0] == ['/usr/bin/open', str(path.resolve())]
    assert not MacPackageLauncher(runner).launch(path.with_suffix('.exe'), value.package).acknowledged


def test_manifest_rejects_missing_native_architecture(tmp_path):
    verified_dmgs(tmp_path)
    (tmp_path / 'UTHelper-2.7.2-macos-x64.dmg').unlink()
    with pytest.raises(ValueError, match='Both native Mac packages'):
        generate_manifest(tmp_path, version='2.7.2', commit_sha='1' * 40, run_id='123')


def test_manifest_rejects_wrong_commit_or_missing_native_checks(tmp_path):
    verified_dmgs(tmp_path)
    with pytest.raises(ValueError, match='identity or checks'):
        generate_manifest(tmp_path, version='2.7.2', commit_sha='2' * 40, run_id='123')
    evidence_path = tmp_path / 'UTHelper-2.7.2-macos-arm64.dmg.verification.json'
    evidence = json.loads(evidence_path.read_text(encoding='utf-8'))
    evidence['checks'].remove('launch_services_startup')
    evidence_path.write_text(json.dumps(evidence), encoding='utf-8')
    with pytest.raises(ValueError, match='identity or checks'):
        generate_manifest(tmp_path, version='2.7.2', commit_sha='1' * 40, run_id='123')


def test_checksum_dmg_cannot_claim_developer_identity(tmp_path):
    verified_dmgs(tmp_path)
    document = generate_manifest(tmp_path, version='2.7.2', commit_sha='1' * 40, run_id='123')
    document['packages'][0]['signer_identity'] = 'Developer ID'
    with pytest.raises(ManifestError):
        parse_manifest(document, expected_release_version='2.7.2')


def test_mac_discovery_uses_separate_manifest_without_touching_windows(tmp_path):
    verified_dmgs(tmp_path)
    document = generate_manifest(tmp_path, version='2.7.2', commit_sha='1' * 40, run_id='123')
    base = 'https://github.com/Chouwzi/UTHelper/releases/download/v2.7.2/'
    release = {'tag_name': 'v2.7.2', 'assets': [
        {'name': name, 'browser_download_url': base + name}
        for name in ('release-manifest.json', 'release-manifest-macos.json')
    ]}
    client = GitHubReleaseClient()

    def request(url, **kwargs):
        if url == client.releases_url:
            return release
        assert url == base + 'release-manifest-macos.json'
        return document

    client._request_json_with_retry = request
    value = client.fetch_candidate('2.7.1', RuntimeTarget('macos', 'arm64', 'disk-image'))
    assert value.package.platform == 'macos'


@pytest.mark.parametrize(('machine', 'architecture'), [('arm64', 'arm64'), ('x86_64', 'x64')])
def test_runtime_target_never_selects_a_windows_installer(monkeypatch, machine, architecture):
    import platform_utils
    from platform_utils.update_packages import detect_runtime_target
    for name in ('IS_WINDOWS', 'IS_ANDROID', 'IS_IOS'):
        monkeypatch.setattr(platform_utils, name, False)
    monkeypatch.setattr(platform_utils, 'IS_MACOS', True)
    monkeypatch.setattr('platform.machine', lambda: machine)
    assert detect_runtime_target() == RuntimeTarget('macos', architecture, 'disk-image')
