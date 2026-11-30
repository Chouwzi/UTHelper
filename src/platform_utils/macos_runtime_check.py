"""Opt-in CI diagnostics executed inside the packaged Python runtime.

No real account is used. Keychain test entries are deleted on completion and
the PDF is synthetic and never saved to the user's filesystem.
"""
import logging
from uuid import uuid4

logger = logging.getLogger(__name__)


def verify_native_dependencies():
    import keyring
    import pypdfium2 as pdf
    from lxml import etree

    document = pdf.PdfDocument.new()
    page = bitmap = image = None
    try:
        page = document.new_page(32, 32)
        bitmap = page.render(scale=1)
        image = bitmap.to_pil()
        if image.size != (32, 32):
            raise RuntimeError('Native PDF rendering returned the wrong bitmap')
    finally:
        for value in (image, bitmap, page, document):
            if value is not None:
                value.close()
    if etree.fromstring(b'<document/>').tag != 'document':
        raise RuntimeError('Native HTML/XML parser failed')
    account = uuid4().hex
    service = 'UTHelper.CI.NativeCheck'
    stored = False
    try:
        keyring.set_password(service, account, 'synthetic-check-value')
        stored = True
        if keyring.get_password(service, account) != 'synthetic-check-value':
            raise RuntimeError('Native Keychain read-back failed')
    finally:
        if stored:
            keyring.delete_password(service, account)
    logger.info('macOS packaged PDF, HTML parser and Keychain checks passed')
