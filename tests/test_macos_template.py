import hashlib
import io
import zipfile

import pytest

from scripts import prepare_macos_template as template


def archive(delegate, extra=None):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as output:
        output.writestr(template.DELEGATE.as_posix(), delegate)
        if extra:
            output.writestr(extra, 'untouched')
    return stream.getvalue()


def test_only_mac_window_lifecycle_changes(tmp_path, monkeypatch):
    original = template.POLICY + '\nfunc secureRestoration() -> Bool { return true }\n'
    data = archive(original, 'build/other-platform.txt')
    monkeypatch.setattr(template, 'TEMPLATE_SHA256', hashlib.sha256(data).hexdigest())
    assert template.prepare_template(data, tmp_path) == tmp_path / 'build'
    assert (tmp_path / template.DELEGATE).read_text() == original.replace(
        template.POLICY, template.POLICY.replace('return true', 'return false') + template.REOPEN,
    )
    assert (tmp_path / 'build/other-platform.txt').read_text() == 'untouched'


def test_template_rejects_changed_upstream_bytes(tmp_path):
    with pytest.raises(ValueError, match='checksum'):
        template.prepare_template(archive(template.POLICY), tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('delegate,extra', [
    ('unknown template', None), (template.POLICY, '../escape'),
    (template.POLICY + template.REOPEN, None),
])
def test_template_refuses_unknown_policy_and_escaping_paths(tmp_path, monkeypatch, delegate, extra):
    data = archive(delegate, extra)
    monkeypatch.setattr(template, 'TEMPLATE_SHA256', hashlib.sha256(data).hexdigest())
    with pytest.raises(ValueError):
        template.prepare_template(data, tmp_path)
    assert not list(tmp_path.iterdir())
