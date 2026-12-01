"""Keep the menu-bar owner alive when the final Mac window is hidden/closed.

Use the exact upstream template matching Flet, changing its Mac termination and
reopen policies. Windows, iOS, Android and their build templates are untouched.
"""
import argparse
import hashlib
import io
from importlib.metadata import version
from pathlib import Path, PurePosixPath
import urllib.request
import zipfile

TEMPLATE_VERSION = '0.86.5'
TEMPLATE_SHA256 = '8f95dc20ef6d901d9b5ee59f00e33d19f1d2bc6be8d6d3b800c4aab3d7315b73'
TEMPLATE_URL = f'https://github.com/flet-dev/flet/releases/download/v{TEMPLATE_VERSION}/flet-build-template.zip'
DELEGATE = Path('build/{{cookiecutter.out_dir}}/macos/Runner/AppDelegate.swift')
POLICY = ('override func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {\n'
          '    return true\n  }')
REOPEN = '''

  override func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
    guard let window = mainFlutterWindow else { return true }
    if window.isMiniaturized {
      window.deminiaturize(nil)
    }
    sender.unhide(nil)
    window.makeKeyAndOrderFront(nil)
    sender.activate(ignoringOtherApps: true)
    return false
  }'''


def prepare_template(archive, output):
    if hashlib.sha256(archive).hexdigest() != TEMPLATE_SHA256:
        raise ValueError('Flet build template checksum mismatch')
    output = Path(output)
    if output.exists() and any(output.iterdir()):
        raise ValueError('Template output must be empty')
    with zipfile.ZipFile(io.BytesIO(archive)) as contents:
        for item in contents.infolist():
            path = PurePosixPath(item.filename)
            if (path.is_absolute() or '..' in path.parts or '\\' in item.filename
                    or (item.external_attr >> 16) & 0o170000 == 0o120000):
                raise ValueError('Invalid template archive path')
        if sum(item.file_size for item in contents.infolist()) > 16 * 1024 * 1024:
            raise ValueError('Build template is too large')
        delegate = contents.read(DELEGATE.as_posix()).decode('utf-8')
        if delegate.count(POLICY) != 1 or 'applicationShouldHandleReopen' in delegate:
            raise ValueError('Unknown Mac application termination policy')
        output.mkdir(parents=True, exist_ok=True)
        contents.extractall(output)
    (output / DELEGATE).write_text(
        delegate.replace(POLICY, POLICY.replace('return true', 'return false') + REOPEN),
        encoding='utf-8',
    )
    return output / 'build'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--archive', type=Path)
    args = parser.parse_args()
    if version('flet') != TEMPLATE_VERSION:
        raise SystemExit('Review the Mac template patch before upgrading Flet')
    if args.archive:
        archive = args.archive.read_bytes()
    else:
        with urllib.request.urlopen(TEMPLATE_URL, timeout=60) as response:
            archive = response.read(2 * 1024 * 1024 + 1)
    print(prepare_template(archive, args.output))


if __name__ == '__main__':
    main()
