"""Secure connections that trust what this computer trusts.

The app brings its own Python, whose certificates sit where they were on the computer that built it. Without this, a Mac
without Homebrew, Fedora, or a company network with its own certificate could not reach GitHub at all.
"""
import ssl
from http.client import HTTPException
from urllib import error, request


def use_system_certificates():
    try:
        import truststore
    except ImportError:  # running from source without it: Python's own certificates are right there
        return False
    truststore.inject_into_ssl()
    return True


def check(url="https://api.github.com/zen"):
    """For support: can AIKB reach GitHub from here? Sends nothing about the person."""
    try:
        with request.urlopen(request.Request(url, headers={"User-Agent": "aikb"}), timeout=15) as answer:
            return dict(status="ok", code=answer.status)
    except error.HTTPError as answered:  # it was reached
        return dict(status="ok", code=answered.code)
    except (OSError, ValueError, HTTPException) as exc:
        cause = getattr(exc, "reason", exc)
        return dict(status="certificate" if isinstance(cause, ssl.SSLCertVerificationError) else "offline", why=str(cause)[:200])
