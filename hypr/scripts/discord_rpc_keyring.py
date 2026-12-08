"""Application OAuth credentials in Secret Service only; no file fallback."""

import json
import math
import shlex
import shutil
import subprocess
import time


SCOPES = ["rpc", "rpc.voice.read"]
SERVICE = "org.freedesktop.secrets"
ATTR_SERVICE = "dotfiles-discord-rpc"


class KeyringError(Exception):
    pass


def run(arguments, *, input=None):
    try:
        return subprocess.run(arguments, input=input, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise KeyringError("keyring_unavailable") from None


def require_unlocked():
    if not shutil.which("secret-tool") or not shutil.which("busctl"):
        raise KeyringError("keyring_unavailable")
    alias = run(["busctl", "--user", "call", SERVICE, "/org/freedesktop/secrets",
                 "org.freedesktop.Secret.Service", "ReadAlias", "s", "default"])
    try:
        fields = shlex.split(alias.stdout)
    except ValueError:
        fields = []
    if alias.returncode or len(fields) != 2 or fields[0] != "o" or not fields[1].startswith("/org/freedesktop/secrets/collection/"):
        raise KeyringError("keyring_unavailable")
    locked = run(["busctl", "--user", "get-property", SERVICE, fields[1],
                  "org.freedesktop.Secret.Collection", "Locked"])
    if locked.returncode or locked.stdout.strip() != "b false":
        raise KeyringError("keyring_locked")


def attributes(application_id):
    return ["service", ATTR_SERVICE, "application-id", application_id]


def validate(record):
    if not isinstance(record, dict):
        raise KeyringError("credentials_invalid")
    scope = record.get("scopes")
    access = record.get("access_token")
    refresh = record.get("refresh_token")
    expires = record.get("expires_at")
    secret = record.get("client_secret")
    if (not isinstance(scope, list) or not all(isinstance(s, str) for s in scope)
            or set(scope) != set(SCOPES) or not isinstance(access, str) or not access
            or (refresh is not None and (not isinstance(refresh, str) or not refresh))
            or (secret is not None and (not isinstance(secret, str) or not secret or not refresh))
            or type(expires) not in (int, float) or not math.isfinite(expires) or expires <= 0):
        raise KeyringError("credentials_invalid")
    validated = {"access_token": access, "refresh_token": refresh,
                 "scopes": SCOPES, "expires_at": expires}
    if secret is not None:
        validated["client_secret"] = secret
    return validated


def store(application_id, record):
    require_unlocked()
    record = validate(record)
    result = run(["secret-tool", "store", "--label=Dotfiles Discord read-only voice status",
                  *attributes(application_id)], input=json.dumps(record))
    record.clear()
    if result.returncode:
        raise KeyringError("keyring_store_failed")


def load(application_id):
    require_unlocked()
    result = run(["secret-tool", "lookup", *attributes(application_id)])
    if result.returncode or not result.stdout.strip():
        raise KeyringError("setup_required")
    try:
        record = validate(json.loads(result.stdout))
    except (ValueError, UnicodeError):
        raise KeyringError("credentials_invalid") from None
    finally:
        result.stdout = ""
    if record["expires_at"] <= time.time() and not record.get("client_secret"):
        record.clear()
        raise KeyringError("credentials_expired")
    return record
