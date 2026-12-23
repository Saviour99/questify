"""Cloudflare Turnstile bot check for public forms.

Switched on when both keys are set, in the environment or in the admin dashboard.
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


# Returns the (site key, secret) saved in the admin dashboard. admin.py sets it.
stored = lambda: ("", "")  # noqa: E731


def from_environment():
    return bool(_env("TURNSTILE_SITE_KEY") and _env("TURNSTILE_SECRET_KEY"))


def is_test_secret(secret):
    return secret.startswith(TEST_SECRET_PREFIXES)


def _keys():
    """Environment variables win, so a developer's test keys override the saved ones."""
    if from_environment():
        site, secret = _env("TURNSTILE_SITE_KEY"), _env("TURNSTILE_SECRET_KEY")
    else:
        site, secret = stored()
    if not site or not secret:
        return "", ""
    if accounts.is_hosted() and is_test_secret(secret):
        log.warning("Turnstile test keys are set on a live server; the check is off.")
        return "", ""
    return site, secret


def site_key():
    return _keys()[0]


def verify(secret, token, address):
    """True if Cloudflare accepts the token for this secret. Fails closed."""
    if not token or len(token) > 2048:
        return False
    try:
        reply = requests.post(
            VERIFY_URL,
            data={"secret": secret, "response": token, "remoteip": address},
            timeout=10,
        )
        return reply.json().get("success") is True
    except (requests.RequestException, ValueError, AttributeError) as exc:
        log.warning("Turnstile check failed: %s", type(exc).__name__)
        return False


def passed(token, address):
    """True if the check is off, or Cloudflare accepts the token."""
    secret = _keys()[1]
    return verify(secret, token, address) if secret else True
