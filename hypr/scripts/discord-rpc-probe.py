#!/usr/bin/env python3
"""Discord IPC probe with an explicit, separately approved consent-only mode."""

import argparse
from contextlib import contextmanager
import getpass
import json
import os
from pathlib import Path
import re
import resource
import socket
import ssl
import struct
import sys
import time
import uuid
import warnings
from urllib import error, parse, request

import discord_rpc_keyring as keyring


SCOPES = ["rpc", "rpc.voice.read"]
MAX_FRAME = 1024 * 1024
HTTP_USER_AGENT = "DiscordBot (https://docs.discord.com/developers/topics/rpc, 1.0) DotfilesRPCProbe/1.0"
OAUTH_ERRORS = {
    "invalid_request", "unauthorized_client", "access_denied", "unsupported_response_type",
    "invalid_scope", "server_error", "temporarily_unavailable", "invalid_client",
    "invalid_grant", "unsupported_grant_type",
}
OAUTH_PARAMETERS = {"client_id", "redirect_uri", "scope", "scopes", "response_type", "grant_type"}


class ProbeError(Exception):
    def __init__(self, reason, *, stage=None, metadata=None):
        super().__init__(reason)
        self.reason = reason
        self.stage = stage
        self.metadata = metadata or {}

    def safe_result(self):
        return {"probe": "failed", "stage": self.stage or "probe",
                "reason": self.reason, **self.metadata}


@contextmanager
def diagnostic_stage(stage):
    try:
        yield
    except ProbeError as exc:
        if exc.stage is None:
            exc.stage = stage
        raise
    except (OSError, ValueError, EOFError, getpass.GetPassWarning) as exc:
        cause = exc.reason if isinstance(exc, error.URLError) else exc
        if isinstance(cause, ssl.SSLCertVerificationError):
            reason = "tls_verification_failed"
        elif isinstance(cause, ssl.SSLError):
            reason = "tls_error"
        elif isinstance(cause, TimeoutError):
            reason = "timeout"
        elif isinstance(cause, ConnectionRefusedError):
            reason = "connection_refused"
        elif isinstance(cause, ConnectionResetError):
            reason = "connection_reset"
        elif isinstance(cause, BrokenPipeError):
            reason = "broken_pipe"
        elif isinstance(cause, PermissionError):
            reason = "permission_denied"
        elif isinstance(cause, FileNotFoundError):
            reason = "socket_not_found"
        elif isinstance(cause, EOFError):
            reason = "input_closed"
        elif isinstance(cause, getpass.GetPassWarning):
            reason = "hidden_input_unavailable"
        elif isinstance(exc, error.URLError):
            reason = "http_transport_error"
        elif isinstance(cause, ValueError):
            reason = "invalid_response_or_input"
        else:
            reason = "io_error"
        metadata = {}
        errno = getattr(cause, "errno", None)
        if type(errno) is int:
            metadata["io_errno"] = errno
        raise ProbeError(reason, stage=stage, metadata=metadata) from None


def run_stage(stage, function, *args):
    with diagnostic_stage(stage):
        return function(*args)


def authorize_request(application_id):
    return {
        "cmd": "AUTHORIZE",
        "args": {"client_id": application_id, "scopes": SCOPES},
        "nonce": str(uuid.uuid4()),
    }


def receive_exact(connection, size):
    chunks = bytearray()
    while len(chunks) < size:
        chunk = connection.recv(size - len(chunks))
        if not chunk:
            raise ProbeError("unexpected_eof")
        chunks.extend(chunk)
    return bytes(chunks)


def send_frame(connection, opcode, payload):
    connection.sendall(struct.pack("<II", opcode, len(payload)) + payload)


def send_json(connection, opcode, payload):
    send_frame(connection, opcode, json.dumps(payload).encode())


def receive_json(connection):
    for _ in range(20):
        opcode, length = struct.unpack("<II", receive_exact(connection, 8))
        if length > MAX_FRAME:
            raise ProbeError("frame_too_large")
        payload = receive_exact(connection, length)
        if opcode == 3:
            send_frame(connection, 4, payload)
            continue
        if opcode not in (1, 2):
            raise ProbeError("unexpected_opcode")
        try:
            result = json.loads(payload)
        except (ValueError, UnicodeError):
            raise ProbeError("invalid_ipc_json") from None
        if not isinstance(result, dict):
            raise ProbeError("invalid_ipc_payload")
        return opcode, result
    raise ProbeError("too_many_ping_frames")


def response_status(payload):
    # Allowlist output: never print raw server payloads, identity, or credentials.
    data = payload.get("data")
    code = data.get("code") if isinstance(data, dict) else None
    status = {"error_code": code if type(code) is int else None}
    if not isinstance(data, dict):
        return status
    categories = set()
    parameters = set()

    def inspect_error(value):
        if isinstance(value, str):
            categories.update(set(re.findall(r"\b[a-z_]+\b", value)) & OAUTH_ERRORS)
        elif isinstance(value, dict):
            for key in ("error", "code", "message", "error_description"):
                if key in value:
                    inspect_error(value[key])
            parameter = value.get("parameter")
            if isinstance(parameter, str) and parameter in OAUTH_PARAMETERS:
                parameters.add(parameter)
            errors = value.get("errors")
            if isinstance(errors, dict):
                parameters.update(set(errors) & OAUTH_PARAMETERS)
                for key in OAUTH_PARAMETERS & set(errors):
                    inspect_error(errors[key])
        elif isinstance(value, list):
            for entry in value:
                inspect_error(entry)

    inspect_error(data)
    if categories:
        status["recognized_oauth_errors"] = sorted(categories)
    if parameters:
        status["reported_error_parameters"] = sorted(parameters)
    return status


def socket_paths():
    roots = []
    for key in ("XDG_RUNTIME_DIR", "TMPDIR", "TMP", "TEMP"):
        value = os.environ.get(key)
        if value and value not in roots:
            roots.append(value)
    if "/tmp" not in roots:
        roots.append("/tmp")
    return [Path(root) / f"discord-ipc-{i}" for root in roots for i in range(10)]


@diagnostic_stage("ipc_discovery")
def find_socket():
    path = next((path for path in socket_paths() if path.is_socket()), None)
    if path is None:
        raise ProbeError("no_local_discord_ipc_socket")
    return path


@diagnostic_stage("authorize")
def request_consent(connection, application_id):
    request = authorize_request(application_id)
    nonce = request["nonce"]
    send_json(connection, 1, request)
    print(json.dumps({
        "authorize": "sent",
        "scopes": SCOPES,
        "approval_marker": "TREVOR_RPC_SAFE_RETRY_ONCE_20261007",
        "personal_consent_required": True,
    }), flush=True)
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        connection.settimeout(max(0.1, deadline - time.monotonic()))
        opcode, result = receive_json(connection)
        if opcode == 2 or result.get("nonce") == nonce:
            if opcode == 2 or result.get("evt") == "ERROR":
                print(json.dumps({"authorize": "rejected", **response_status(result)}))
                return 2
            data = result.get("data")
            received_code = isinstance(data, dict) and isinstance(data.get("code"), str) and bool(data["code"])
            if isinstance(data, dict):
                data.clear()
            result.clear()
            print(json.dumps({
                "authorize": "success" if received_code else "unexpected_response",
                "requested_scopes": SCOPES,
                "authorization_code_discarded": received_code,
                "authenticated_voice_read": False,
                "credentials_exchanged_or_saved": False,
            }))
            return 0 if received_code else 1
    raise ProbeError("consent_timeout")


def rpc_command(connection, command, arguments, timeout=15):
    return run_stage(command.lower(), _rpc_command, connection, command, arguments, timeout)


def _rpc_command(connection, command, arguments, timeout):
    nonce = str(uuid.uuid4())
    send_json(connection, 1, {"cmd": command, "args": arguments, "nonce": nonce})
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        connection.settimeout(max(0.1, deadline - time.monotonic()))
        opcode, result = receive_json(connection)
        if opcode == 2 or result.get("nonce") == nonce:
            if opcode == 2 or result.get("evt") == "ERROR":
                raise ProbeError("ipc_closed" if opcode == 2 else "rpc_rejected",
                                 metadata=response_status(result))
            return result
    raise ProbeError("rpc_response_timeout")


class NoRedirects(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_response_metadata(headers):
    metadata = {}
    if headers is None:
        return metadata
    content_type = headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    formats = {"application/json": "json", "text/html": "html", "text/plain": "text"}
    if content_type in formats:
        metadata["response_format"] = formats[content_type]
    if headers.get("cf-mitigated", "").strip().lower() == "challenge":
        metadata["cloudflare_challenge"] = True
    return metadata


@diagnostic_stage("token_exchange")
def exchange_code(application_id, secret, code, redirect_uri, retain_tokens=False):
    return token_request({
        "client_id": application_id, "client_secret": secret,
        "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
    }, retain_tokens)


@diagnostic_stage("token_refresh")
def refresh_tokens(application_id, secret, refresh_token):
    return token_request({"client_id": application_id, "client_secret": secret,
                          "grant_type": "refresh_token", "refresh_token": refresh_token}, True)


def token_request(fields, retain_tokens):
    body = parse.urlencode(fields).encode()
    fields.clear()
    req = request.Request("https://discord.com/api/v10/oauth2/token", data=body,
                          headers={"Content-Type": "application/x-www-form-urlencoded",
                                   "User-Agent": HTTP_USER_AGENT, "Accept": "application/json"})
    opener = request.build_opener(request.ProxyHandler({}), NoRedirects())
    try:
        with opener.open(req, timeout=20) as response:
            raw = response.read(MAX_FRAME + 1)
    except error.HTTPError as exc:
        metadata = {"http_status": exc.code, **http_response_metadata(exc.headers)}
        try:
            raw_error = exc.read(MAX_FRAME + 1)
            if len(raw_error) <= MAX_FRAME:
                try:
                    parsed_error = json.loads(raw_error)
                except (ValueError, UnicodeError):
                    parsed_error = None
                metadata.update(response_status({"data": parsed_error}))
            raw_error = parsed_error = None
        finally:
            exc.close()
        raise ProbeError("http_rejected", metadata=metadata) from None
    finally:
        body = None
        req.data = None
    if len(raw) > MAX_FRAME:
        raise ProbeError("token_response_too_large")
    try:
        tokens = json.loads(raw)
    except (ValueError, UnicodeError):
        raise ProbeError("invalid_token_json") from None
    finally:
        raw = None
    if not isinstance(tokens, dict):
        raise ProbeError("invalid_token_payload")
    token = tokens.get("access_token")
    scope = tokens.get("scope")
    token_type = tokens.get("token_type")
    valid = (isinstance(token, str) and bool(token) and isinstance(scope, str)
             and set(scope.split()) == set(SCOPES) and isinstance(token_type, str)
             and token_type.lower() == "bearer")
    record = None
    if valid and retain_tokens:
        lifetime = tokens.get("expires_in")
        if type(lifetime) is not int or lifetime <= 0:
            tokens.clear()
            raise ProbeError("missing_token_expiration")
        try:
            record = keyring.validate({"access_token": token, "refresh_token": tokens.get("refresh_token"),
                                       "scopes": SCOPES, "expires_at": time.time() + lifetime})
        except keyring.KeyringError:
            tokens.clear()
            raise ProbeError("invalid_token_payload") from None
    tokens.clear()  # Only the explicit keyring setup retains the validated record.
    if not valid:
        token = None
        raise ProbeError("token_response_or_scope_mismatch")
    return record if retain_tokens else token


@diagnostic_stage("terminal_setup")
def user_setup(application_id, path, redirect_uri, persist_keyring=False, automatic_refresh=False):
    if automatic_refresh and not persist_keyring:
        raise ProbeError("automatic_refresh_requires_keyring")
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ProbeError("interactive_terminal_required")
    run_stage("terminal_setup", resource.setrlimit, resource.RLIMIT_CORE, (0, 0))
    if persist_keyring:
        try:
            keyring.require_unlocked()
        except keyring.KeyringError as exc:
            raise ProbeError(str(exc), stage="keyring") from None
    print("USER-RUN SETUP: rpc permits broader local-client access; rpc.voice.read reads voice settings/events.")
    print("Register the exact redirect URI in this application's OAuth2 Redirects first.")
    print("IPC AUTHORIZE does not document redirect selection. This flow uses your registered URI for exchange.")
    print("No identify, voice-write, bot, or microphone changes. Accept consent personally in Discord.")
    if automatic_refresh:
        print("OAuth tokens AND this app's client secret will be saved in the OS keyring for automatic renewal.")
    else:
        print("OAuth tokens will be saved only in the OS keyring; client secret remains memory-only; automatic renewal disabled."
              if persist_keyring else "Credentials remain memory-only; no storage or automatic renewal.")
    if run_stage("user_confirmation", input, "Type SETUP to personally authorize this one consent request and token exchange: ") != "SETUP":
        raise ProbeError("user_declined")
    secret = code = token = record = None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            secret = run_stage("secret_input", getpass.getpass, "Discord application client secret (hidden, memory only): ")
        if not secret:
            raise ProbeError("empty_secret")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(5)
            run_stage("ipc_connect", connection.connect, str(path))
            handshake(connection, application_id)
            print(json.dumps({"authorize": "sending_once", "requested_scopes": SCOPES}), flush=True)
            result = rpc_command(connection, "AUTHORIZE", {"client_id": application_id, "scopes": SCOPES}, 300)
            data = result.get("data")
            code = data.get("code") if isinstance(data, dict) else None
            if isinstance(data, dict):
                data.clear()
            result.clear()
            if not isinstance(code, str) or not code:
                raise ProbeError("missing_authorization_code", stage="authorize")
            if persist_keyring:
                record = exchange_code(application_id, secret, code, redirect_uri, retain_tokens=True)
                if automatic_refresh:
                    if not record.get("refresh_token"):
                        raise ProbeError("missing_refresh_token", stage="token_exchange")
                    record["client_secret"] = secret
                token = record["access_token"]
            else:
                token = exchange_code(application_id, secret, code, redirect_uri)
            secret = code = None
            result = rpc_command(connection, "AUTHENTICATE", {"access_token": token})
            data = result.get("data")
            scopes = data.get("scopes") if isinstance(data, dict) else None
            valid_scopes = isinstance(scopes, list) and all(isinstance(s, str) for s in scopes) and set(scopes) == set(SCOPES)
            if isinstance(data, dict):
                data.clear()
            result.clear()
            token = None
            if not valid_scopes:
                raise ProbeError("scope_mismatch", stage="authenticate")
            print(json.dumps({"authenticated": True, "scopes": SCOPES}))
            result = rpc_command(connection, "GET_VOICE_SETTINGS", {})
            data = result.get("data")
            mute = data.get("mute") if isinstance(data, dict) else None
            if isinstance(data, dict):
                data.clear()
            result.clear()
            print(json.dumps({"discord_self_mute": mute if type(mute) is bool else None,
                              "state": "observed" if type(mute) is bool else "unknown"}))
            if persist_keyring:
                try:
                    keyring.store(application_id, record)
                except keyring.KeyringError as exc:
                    raise ProbeError(str(exc), stage="keyring") from None
                print(json.dumps({"oauth_tokens_saved": "os_keyring", "client_secret_saved": automatic_refresh,
                                  "automatic_refresh": automatic_refresh}))
            return 0 if type(mute) is bool else 2
    finally:
        if isinstance(record, dict):
            record.clear()
        secret = code = token = record = None


@diagnostic_stage("ipc_handshake")
def handshake(connection, application_id):
    send_json(connection, 0, {"v": 1, "client_id": application_id})
    opcode, ready = receive_json(connection)
    if opcode != 1 or ready.get("evt") != "READY":
        raise ProbeError("handshake_rejected", metadata=response_status(ready))
    ready.clear()


def probe(application_id, path, authorize_once=False, handshake_only=False):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(5)
        run_stage("ipc_connect", connection.connect, str(path))
        handshake(connection, application_id)
        print(json.dumps({"handshake": "ready", "authenticated": False}), flush=True)
        if handshake_only:
            return 0
        if authorize_once:
            return request_consent(connection, application_id)
        nonce = str(uuid.uuid4())
        send_json(connection, 1, {"cmd": "GET_VOICE_SETTINGS", "args": {}, "nonce": nonce})
        for _ in range(20):
            opcode, result = receive_json(connection)
            if opcode == 2 or result.get("nonce") == nonce:
                if opcode == 2 or result.get("evt") == "ERROR":
                    print(json.dumps({"voice_read": "unavailable", **response_status(result)}))
                    return 2
                data = result.get("data")
                mute = data.get("mute") if isinstance(data, dict) else None
                print(json.dumps({
                    "voice_read": "response_received",
                    "mute": mute if type(mute) is bool else None,
                    "authorization_sent": False,
                }))
                return 0
        raise ProbeError("rpc_response_timeout")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--application-id", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan-only", action="store_true", help="Print unsent AUTHORIZE request; no IPC")
    mode.add_argument("--handshake-only", action="store_true", help="Check IPC connection and READY only; no authorization or voice-settings request")
    mode.add_argument("--authorize-once", action="store_true", help="Requires prior human approval: send consent once, wait up to 5 minutes, discard returned code")
    mode.add_argument("--user-setup", action="store_true", help="Trevor runs personally: hidden secret prompt, consent, transient exchange, authenticate, read mute once")
    parser.add_argument("--redirect-uri", help="Public URI exactly registered in application's OAuth2 Redirects; required for user setup")
    parser.add_argument("--store-keyring", action="store_true", help="With personal --user-setup only: store OAuth tokens in the OS keyring")
    parser.add_argument("--automatic-refresh", action="store_true", help="Opt in with --user-setup --store-keyring: also save this app's client secret in the same keyring for renewal")
    args = parser.parse_args()
    if not args.application_id.isascii() or not args.application_id.isdecimal():
        parser.error("application ID must contain ASCII digits only")
    if args.store_keyring and not args.user_setup:
        parser.error("--store-keyring requires personally run --user-setup")
    if args.automatic_refresh and not (args.user_setup and args.store_keyring):
        parser.error("--automatic-refresh requires --user-setup --store-keyring")
    if args.plan_only:
        print(json.dumps({"sent": False, "request": authorize_request(args.application_id)}, indent=2))
        return 0
    if args.user_setup:
        uri = parse.urlsplit(args.redirect_uri or "")
        if (uri.scheme not in ("http", "https") or not uri.hostname or uri.username or uri.password
                or uri.query or uri.fragment
                or (uri.scheme == "http" and uri.hostname not in ("127.0.0.1", "localhost", "::1"))):
            parser.error("user setup requires a registered HTTPS or loopback HTTP redirect URI without credentials/query/fragment")
    elif args.redirect_uri:
        parser.error("redirect URI is only used by user setup")
    try:
        path = find_socket()
        if args.user_setup:
            return user_setup(args.application_id, path, args.redirect_uri, args.store_keyring, args.automatic_refresh)
        return run_stage("ipc_probe", probe, args.application_id, path, args.authorize_once, args.handshake_only)
    except ProbeError as exc:
        print(json.dumps(exc.safe_result()))
        return 1
    except KeyboardInterrupt:
        print(json.dumps({"probe": "cancelled"}))
        return 130


if __name__ == "__main__":
    sys.exit(main())
