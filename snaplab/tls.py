"""Root certificates for Python's own HTTPS on a Mac whose Python brings none.

python.org's Python for macOS has no root certificates until its "Install Certificates.command" runs (Richard's
MacBook Pro, 2026-12-02: urllib answered CERTIFICATE_VERIFY_FAILED, which in SnapLab looks like a provider refusing the
key). Pages SnapLab reads already use the system's verifier (websearch.tls_context), but the calls to model
providers, updates, Telegram and the rest use Python's default check. When that check has nothing to check against,
SnapLab points SSL_CERT_FILE at certifi's bundle (pip's own copy): the same file the command would install, for this
process and the programs it starts. Verification stays on. Every other Python (Homebrew's, Linux, Windows) is left
as it is.
"""
from __future__ import annotations

import os
import ssl
import sys


def _has_roots(paths) -> bool:
    if paths.cafile and os.path.isfile(paths.cafile):
        return True
    try:
        return bool(paths.capath) and any(os.scandir(paths.capath))
    except OSError:
        return False


def _bundle() -> str | None:
    for name in ("certifi", "pip._vendor.certifi"):
        try:
            where = __import__(name, fromlist=["where"]).where()
        except Exception:  # noqa: BLE001 - not installed: try the next one
            continue
        if where and os.path.isfile(where):
            return where
    return None


def use_bundle_without_roots(platform: str = sys.platform, environ=os.environ) -> str | None:
    """Sets SSL_CERT_FILE when this is a Mac whose Python has no root certificates and nothing is set; returns the
    file it set, or None."""
    if platform != "darwin" or environ.get("SSL_CERT_FILE") or environ.get("SSL_CERT_DIR"):
        return None
    if _has_roots(ssl.get_default_verify_paths()):
        return None
    bundle = _bundle()
    if bundle:
        environ["SSL_CERT_FILE"] = bundle
    return bundle
