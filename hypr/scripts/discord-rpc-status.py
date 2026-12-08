#!/usr/bin/env python3
"""Read-only Discord status listener; renewal requires personal keyring opt-in."""

import argparse
import importlib.util
import json
from pathlib import Path
import resource
import socket
import sys
import time

import discord_rpc_keyring as keyring


spec = importlib.util.spec_from_file_location("discord_rpc_probe", Path(__file__).with_name("discord-rpc-probe.py"))
rpc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rpc)

REASONS = {
    "connecting": "Connecting to Discord",
    "setup_required": "Run the personal setup with --store-keyring",
    "keyring_locked": "Unlock the OS keyring to read Discord status",
    "keyring_unavailable": "OS keyring unavailable; no plaintext fallback",
    "credentials_invalid": "Saved application credentials are invalid",
    "credentials_expired": "OAuth token expired; personal setup required, automatic refresh disabled",
    "renewing": "Renewing the approved Discord OAuth grant",
    "refresh_failed": "OAuth renewal failed; retrying after 60 seconds or rerun personal setup",
    "keyring_store_failed": "OS keyring could not save renewed credentials; personal setup may be required",
    "credentials_rejected": "Discord rejected saved credentials; personal setup required",
    "disconnected": "Discord IPC disconnected",
    "status_unavailable": "Actual Discord self-mute state is unavailable",
}


def status(state, reason=None):
    if state in ("muted", "unmuted"):
        return {"state": state, "mute": state == "muted", "reason": None,
                "text": f"Discord: {state}", "color": "#f38ba8" if state == "muted" else "#a6e3a1",
                "tooltip": "Observed Discord self-mute. Square (code:193) toggles mute."}
    reason = reason if reason in REASONS else "status_unavailable"
    return {"state": "disconnected" if state == "disconnected" else "unknown", "mute": None,
            "reason": reason, "text": "Discord: disconnected" if state == "disconnected" else "Discord: unknown",
            "color": "#a6adc8", "tooltip": REASONS[reason]}


def observed(data):
    mute = data.get("mute") if isinstance(data, dict) else None
    return status("muted" if mute else "unmuted") if type(mute) is bool else status("unknown")


def renew_if_due(application_id, record, emit):
    if not record.get("client_secret") or record["expires_at"] > time.time() + 60:
        return record
    emit(status("unknown", "renewing"))
    # Recheck the backend immediately before transmitting any stored credential.
    keyring.require_unlocked()
    renewed = None
    try:
        renewed = rpc.refresh_tokens(application_id, record["client_secret"], record["refresh_token"])
        if not renewed.get("refresh_token"):
            raise keyring.KeyringError("refresh_failed")
        renewed["client_secret"] = record["client_secret"]
        keyring.store(application_id, renewed)
        record.clear()
        return renewed
    except rpc.ProbeError:
        if isinstance(renewed, dict):
            renewed.clear()
        raise keyring.KeyringError("refresh_failed") from None
    except keyring.KeyringError:
        if isinstance(renewed, dict):
            renewed.clear()
        raise


def connected(application_id, record, emit):
    token = record["access_token"]
    expires_at = record["expires_at"]
    automatic_refresh = bool(record.get("client_secret"))
    record.clear()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(5)
        connection.connect(str(rpc.find_socket()))
        rpc.handshake(connection, application_id)
        try:
            result = rpc.rpc_command(connection, "AUTHENTICATE", {"access_token": token}, 5)
        finally:
            token = None
        data = result.get("data")
        scopes = data.get("scopes") if isinstance(data, dict) else None
        valid = isinstance(scopes, list) and all(isinstance(s, str) for s in scopes) and set(scopes) == set(keyring.SCOPES)
        if isinstance(data, dict):
            data.clear()
        result.clear()
        if not valid:
            raise keyring.KeyringError("credentials_rejected")
        while True:
            if automatic_refresh and time.time() >= expires_at - 60:
                emit(status("unknown", "renewing"))
                return  # Close IPC, reload keyring, renew and authenticate afresh.
            if time.time() >= expires_at:
                raise keyring.KeyringError("credentials_expired")
            result = rpc.rpc_command(connection, "GET_VOICE_SETTINGS", {}, 5)
            emit(observed(result.get("data")))
            result.clear()
            time.sleep(2)


def listen(application_id):
    last = None

    def emit(value):
        nonlocal last
        if value != last:
            print(json.dumps(value), flush=True)
            last = value

    emit(status("unknown", "connecting"))
    while True:
        record = None
        retry_delay = 5
        try:
            # Check IPC before reading only this application's keyring item.
            rpc.find_socket()
            record = keyring.load(application_id)
            record = renew_if_due(application_id, record, emit)
            connected(application_id, record, emit)
        except keyring.KeyringError as exc:
            emit(status("unknown", str(exc)))
            if str(exc) in ("refresh_failed", "keyring_store_failed"):
                retry_delay = 60
        except rpc.ProbeError as exc:
            if exc.metadata.get("error_code") in (4006, 4009):
                emit(status("unknown", "credentials_rejected"))
            elif exc.reason in ("no_local_discord_ipc_socket", "unexpected_eof", "ipc_closed"):
                emit(status("disconnected", "disconnected"))
            else:
                emit(status("unknown"))
        except (OSError, ValueError):
            emit(status("disconnected", "disconnected"))
        finally:
            if isinstance(record, dict):
                record.clear()
        time.sleep(retry_delay)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--application-id", required=True)
    parser.add_argument("--check-keyring", action="store_true", help="Non-secret backend check only; no token lookup or Discord commands")
    args = parser.parse_args()
    if not args.application_id.isascii() or not args.application_id.isdecimal():
        parser.error("application ID must contain ASCII digits only")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if args.check_keyring:
        try:
            keyring.require_unlocked()
            print(json.dumps({"keyring": "available_unlocked", "token_lookup_performed": False}))
            return 0
        except keyring.KeyringError as exc:
            print(json.dumps({"keyring": "unavailable", "reason": str(exc)}))
            return 1
    try:
        listen(args.application_id)
    except (KeyboardInterrupt, BrokenPipeError):
        return 0


if __name__ == "__main__":
    sys.exit(main())
