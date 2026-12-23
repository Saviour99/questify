"""Cloudflare Turnstile bot check for public forms.

Switched on only when both TURNSTILE_SITE_KEY and TURNSTILE_SECRET_KEY are set.
"""
import logging
import os

import requests

log = logging.getLogger(__name__)

VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
MESSAGE = "Please complete the security check and try again."


def _env(name):
    return (os.getenv(name) or "").strip()


def site_key():
    return _env("TURNSTILE_SITE_KEY") if _env("TURNSTILE_SECRET_KEY") else ""


def passed(token, address):
    """True if the check is off, or Cloudflare accepts the token. Fails closed."""
    if not site_key():
        return True
    if not token or len(token) > 2048:
        return False
    try:
        reply = requests.post(
            VERIFY_URL,
            data={"secret": _env("TURNSTILE_SECRET_KEY"), "response": token, "remoteip": address},
            timeout=10,
        )
        return reply.json().get("success") is True
    except (requests.RequestException, ValueError, AttributeError) as exc:
        log.warning("Turnstile check failed: %s", type(exc).__name__)
        return False
