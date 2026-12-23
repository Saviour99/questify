"""Cloudflare Turnstile bot check for public forms.

Switched on only when both TURNSTILE_SITE_KEY and TURNSTILE_SECRET_KEY are set.
"""
import logging
import os

import requests

import accounts

log = logging.getLogger(__name__)

VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
MESSAGE = "Please complete the security check and try again."
# Cloudflare's public test secrets all look like this. They do not stop bots.
TEST_SECRET_PREFIXES = ("1x000000", "2x000000", "3x000000")


def _env(name):
    return (os.getenv(name) or "").strip()


def site_key():
    secret = _env("TURNSTILE_SECRET_KEY")
    if not secret:
        return ""
    if accounts.is_hosted() and secret.startswith(TEST_SECRET_PREFIXES):
        log.warning("Turnstile test keys are set on a live server; the check is off.")
        return ""
    return _env("TURNSTILE_SITE_KEY")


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
