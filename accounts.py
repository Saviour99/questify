"""Sign-in plumbing: the session secret, safe redirects and form validation."""
import os
import re
import secrets
import time
from urllib.parse import urlsplit

from werkzeug.security import check_password_hash, generate_password_hash

HOSTED_VARIABLES = ("RAILWAY_ENVIRONMENT", "RENDER", "VERCEL", "FLY_APP_NAME", "DYNO", "K_SERVICE")
PASSWORD_MIN, PASSWORD_MAX = 8, 128
_EMAIL = re.compile(r"[^@\s<>,;:\"()\[\]\\]+@[^@\s<>,;:\"()\[\]\\]+\.[^@\s<>,;:\"()\[\]\\.]+")
_DUMMY_HASH = generate_password_hash(secrets.token_hex(16))


def is_hosted():
    return any(os.getenv(name) for name in HOSTED_VARIABLES)


def secret_key(instance_path):
    """SECRET_KEY from the environment; otherwise, for local use only, one kept
    under instance/ so that logins survive a restart."""
    key = (os.getenv("SECRET_KEY") or "").strip()
    if key:
        return key
    if is_hosted():
        raise RuntimeError(
            "SECRET_KEY is not set. Add a long random SECRET_KEY to the host's environment "
            "variables, then redeploy. Generate one with: "
            'python -c "import secrets; print(secrets.token_hex(32))"'
        )
    path = os.path.join(instance_path, "secret_key")
    try:
        os.makedirs(instance_path, exist_ok=True)
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(descriptor, "w") as handle:
                handle.write(secrets.token_hex(32))
        for _ in range(20):  # another process may still be writing it
            with open(path) as handle:
                key = handle.read().strip()
            if key:
                return key
            time.sleep(0.05)
    except OSError:
        pass
    raise RuntimeError("SECRET_KEY is not set and none could be saved under instance/. Set SECRET_KEY.")


def safe_next(target):
    """Return `target` only if it is a path on this site, else None."""
    if not target or not target.startswith("/") or target.startswith("//"):
        return None
    # Browsers read "\" as "/" and drop tabs and newlines, which could form "//host".
    if "\\" in target or any(ord(c) < 32 for c in target):
        return None
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return None
    return target


def clean_line(value):
    """A single line of user input with control characters removed."""
    return " ".join("".join(c if c.isprintable() else " " for c in (value or "")).split())


def valid_email(email):
    # PostgreSQL rejects NUL, and no real address holds control characters.
    return len(email) <= 254 and email.isprintable() and bool(_EMAIL.fullmatch(email))


STUDY_LEVELS = {
    "undergraduate": "Undergraduate",
    "masters": "Master's",
    "phd": "PhD",
    "lecturer": "Lecturer or researcher",
    "other": "Other",
}
PROFILE_LIMITS = {"institution": 150, "field_of_study": 150, "country": 80}


def read_profile(form):
    """The optional and level fields shared by sign-up and the account page."""
    profile = {key: clean_line(form.get(key))[:limit] for key, limit in PROFILE_LIMITS.items()}
    profile["study_level"] = form.get("study_level") or ""
    return profile


def check_new_password(password, confirm):
    if len(password) < PASSWORD_MIN:
        return f"Use a password of at least {PASSWORD_MIN} characters."
    if len(password) > PASSWORD_MAX:
        return f"Use a password of at most {PASSWORD_MAX} characters."
    if password != confirm:
        return "The two passwords do not match."
    return None


def check_signup(name, email, password):
    if not name or len(name) > 100:
        return "Enter your name (up to 100 characters)."
    if not valid_email(email):
        return "Enter a valid email address."
    if len(password) < PASSWORD_MIN:
        return f"Use a password of at least {PASSWORD_MIN} characters."
    if len(password) > PASSWORD_MAX:
        return f"Use a password of at most {PASSWORD_MAX} characters."
    return None


def hash_password(password):
    return generate_password_hash(password)


def password_matches(user, password):
    """Costs the same whether or not the account exists."""
    matches = check_password_hash(user.password_hash if user else _DUMMY_HASH, password[:PASSWORD_MAX])
    return bool(user) and matches and len(password) <= PASSWORD_MAX
