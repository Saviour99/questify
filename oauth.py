"""Sign in with Google and Apple (OpenID Connect authorisation-code flow).

A provider is switched on only when all of its environment variables are set.

The ID token is read straight from the provider's token endpoint over TLS, in
exchange for our client secret, so its claims are checked but its signature is
not verified again (OpenID Connect Core 3.1.3.7 permits this). Never pass
`claims_from` a token that arrived through the browser.
"""
import base64
import json
import os
import time
from urllib.parse import urlencode

import requests

PROVIDERS = {
    "google": {
        "label": "Google",
        "authorize": "https://accounts.google.com/o/oauth2/v2/auth",
        "token": "https://oauth2.googleapis.com/token",
        "issuers": ("https://accounts.google.com", "accounts.google.com"),
        "scope": "openid email profile",
        "extra": {"prompt": "select_account"},
        "requires": ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"),
        "client_id": "GOOGLE_CLIENT_ID",
    },
    "apple": {
        "label": "Apple",
        "authorize": "https://appleid.apple.com/auth/authorize",
        "token": "https://appleid.apple.com/auth/token",
        "issuers": ("https://appleid.apple.com",),
        "scope": "name email",
        # Apple insists on form_post whenever a name or email is requested.
        "extra": {"response_mode": "form_post"},
        "requires": ("APPLE_CLIENT_ID", "APPLE_TEAM_ID", "APPLE_KEY_ID", "APPLE_PRIVATE_KEY"),
        "client_id": "APPLE_CLIENT_ID",
    },
}


class OAuthError(Exception):
    """Sign-in with the provider could not be completed."""


def _env(name):
    return (os.getenv(name) or "").strip()


def configured():
    return [key for key, p in PROVIDERS.items() if all(_env(name) for name in p["requires"])]


def authorization_url(provider, redirect_uri, state, nonce):
    p = PROVIDERS[provider]
    query = {
        "client_id": _env(p["client_id"]),
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": p["scope"],
        "state": state,
        "nonce": nonce,
        **p["extra"],
    }
    return f"{p['authorize']}?{urlencode(query)}"


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def apple_client_secret(now=None):
    """Apple's client secret is a short-lived JWT signed with your .p8 key."""
    # Imported here: only Apple needs it, and it is only installed on servers.
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

    now = int(now or time.time())
    header = {"alg": "ES256", "kid": _env("APPLE_KEY_ID")}
    payload = {
        "iss": _env("APPLE_TEAM_ID"),
        "iat": now,
        "exp": now + 300,
        "aud": "https://appleid.apple.com",
        "sub": _env("APPLE_CLIENT_ID"),
    }
    signing_input = ".".join(_b64(json.dumps(part).encode()) for part in (header, payload))
    # Some hosts store multi-line values with literal "\n".
    pem = _env("APPLE_PRIVATE_KEY").replace("\\n", "\n").encode()
    key = serialization.load_pem_private_key(pem, password=None)
    r, s = decode_dss_signature(key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256())))
    return f"{signing_input}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


def claims_from(id_token, provider, nonce):
    p = PROVIDERS[provider]
    try:
        body = id_token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        audience = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
        valid = (
            claims["iss"] in p["issuers"]
            and _env(p["client_id"]) in audience
            and float(claims["exp"]) > time.time()
            and claims["nonce"] == nonce
            and bool(claims["sub"])
        )
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        raise OAuthError("unreadable ID token") from None
    if not valid:
        raise OAuthError("ID token failed its checks")
    # Apple sends this as the string "true".
    if str(claims.get("email_verified")).lower() != "true" or not claims.get("email"):
        raise OAuthError("no verified email address")
    return claims


def fetch_claims(provider, code, redirect_uri, nonce):
    p = PROVIDERS[provider]
    try:
        secret = apple_client_secret() if provider == "apple" else _env("GOOGLE_CLIENT_SECRET")
        response = requests.post(
            p["token"],
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": _env(p["client_id"]),
                "client_secret": secret,
            },
            timeout=20,
        )
        response.raise_for_status()
        id_token = response.json()["id_token"]
    except (ImportError, KeyError, TypeError, ValueError, requests.RequestException) as exc:
        raise OAuthError(f"token exchange failed: {type(exc).__name__}") from None
    return claims_from(id_token, provider, nonce)
