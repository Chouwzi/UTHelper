"""Explicit opt-in boundary for disposable macOS GitHub Actions checks."""
import os
import sys
from collections.abc import Mapping


def is_macos_ci_smoke(environ: Mapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return (
        sys.platform == 'darwin'
        and not bool(getattr(sys, '_IOS_', False))
        and env.get('GITHUB_ACTIONS') == 'true'
        and env.get('UTHELPER_MACOS_NATIVE_CHECK') == '1'
    )
