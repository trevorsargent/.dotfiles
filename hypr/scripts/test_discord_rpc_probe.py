"""Dummy-only regression tests; never connects to Discord or prompts for secrets."""

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import socket
import ssl
import struct
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs


spec = importlib.util.spec_from_file_location("probe", Path(__file__).with_name("discord-rpc-probe.py"))
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class Response(io.BytesIO):
    pass


class Connection:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def settimeout(self, timeout):
        pass

    def connect(self, path):
        pass


class ProbeTests(unittest.TestCase):
    def test_personal_keyring_setup_dummy_only(self):
        self.check_personal_keyring_setup(False)

    def test_personal_renewal_setup_dummy_only(self):
        self.check_personal_keyring_setup(True)

    def check_personal_keyring_setup(self, automatic_refresh):
        record = {"access_token": "DUMMY_ACCESS", "refresh_token": "DUMMY_REFRESH",
                  "scopes": probe.SCOPES, "expires_at": 9999999999}
        saved = []
        output = io.StringIO()
        output.isatty = lambda: True
        replies = [{"data": {"code": "DUMMY_CODE"}},
                   {"data": {"scopes": probe.SCOPES}}, {"data": {"mute": False}}]
        with (patch.object(probe.sys.stdin, "isatty", return_value=True),
              patch.object(probe.resource, "setrlimit"),
              patch("builtins.input", return_value="SETUP"),
              patch.object(probe.getpass, "getpass", return_value="DUMMY_SECRET"),
              patch.object(probe.socket, "socket", return_value=Connection()),
              patch.object(probe, "handshake"),
              patch.object(probe, "rpc_command", side_effect=replies) as command,
              patch.object(probe, "exchange_code", return_value=record) as exchange,
              patch.object(probe.keyring, "require_unlocked"),
              patch.object(probe.keyring, "store", side_effect=lambda app, value: saved.append(dict(value))),
              contextlib.redirect_stdout(output)):
            self.assertEqual(probe.user_setup("123", Path("/dummy"), "http://localhost/callback", True, automatic_refresh), 0)
        exchange.assert_called_once_with("123", "DUMMY_SECRET", "DUMMY_CODE", "http://localhost/callback", retain_tokens=True)
        self.assertEqual([c.args[1] for c in command.call_args_list], ["AUTHORIZE", "AUTHENTICATE", "GET_VOICE_SETTINGS"])
        self.assertEqual(saved[0]["refresh_token"], "DUMMY_REFRESH")
        if automatic_refresh:
            self.assertEqual(saved[0]["client_secret"], "DUMMY_SECRET")
        else:
            self.assertNotIn("client_secret", saved[0])
        self.assertEqual(record, {})
        self.assertNotIn("DUMMY", output.getvalue())
        self.assertIn('"oauth_tokens_saved": "os_keyring"', output.getvalue())

    def test_refresh_form_and_rotated_tokens(self):
        captured = {}
        def open_request(req, timeout):
            captured.update(fields=parse_qs(req.data.decode()), url=req.full_url,
                            headers=dict(req.header_items()))
            return Response(json.dumps({"access_token": "DUMMY_NEW_ACCESS", "refresh_token": "DUMMY_NEW_REFRESH",
                                        "expires_in": 3600, "token_type": "Bearer", "scope": "rpc rpc.voice.read"}).encode())
        with patch.object(probe.request, "build_opener") as build:
            build.return_value.open.side_effect = open_request
            record = probe.refresh_tokens("123", "DUMMY_SECRET+&", "DUMMY_REFRESH+&")
        self.assertEqual(captured["fields"], {"client_id": ["123"], "client_secret": ["DUMMY_SECRET+&"],
                                              "grant_type": ["refresh_token"], "refresh_token": ["DUMMY_REFRESH+&"]})
        self.assertEqual(captured["url"], "https://discord.com/api/v10/oauth2/token")
        self.assertEqual(captured["headers"]["Content-type"], "application/x-www-form-urlencoded")
        self.assertTrue(captured["headers"]["User-agent"].startswith("DiscordBot ("))
        self.assertEqual(record["refresh_token"], "DUMMY_NEW_REFRESH")
        self.assertNotIn("client_secret", record)

    def test_failed_refresh_redacts_error_and_identifies_stage(self):
        failure = HTTPError("https://dummy.invalid/DUMMY_SECRET", 400, "DUMMY_SECRET", {},
                            io.BytesIO(json.dumps({"error": "invalid_grant", "error_description": "DUMMY_REFRESH DUMMY_SECRET"}).encode()))
        with patch.object(probe.request, "build_opener") as build:
            build.return_value.open.side_effect = failure
            with self.assertRaises(probe.ProbeError) as caught:
                probe.refresh_tokens("123", "DUMMY_SECRET", "DUMMY_REFRESH")
        safe = caught.exception.safe_result()
        self.assertEqual(safe["stage"], "token_refresh")
        self.assertEqual(safe["http_status"], 400)
        self.assertNotIn("DUMMY", json.dumps(safe))

    def test_refresh_rejects_extra_scopes(self):
        with patch.object(probe.request, "build_opener") as build:
            build.return_value.open.return_value = Response(json.dumps({"access_token": "DUMMY_ACCESS", "refresh_token": "DUMMY_REFRESH",
                                                                         "expires_in": 3600, "token_type": "Bearer", "scope": "rpc rpc.voice.read identify"}).encode())
            with self.assertRaises(probe.ProbeError):
                probe.refresh_tokens("123", "DUMMY_SECRET", "DUMMY_REFRESH")

    def test_http_redirect_cannot_forward_credentials(self):
        req = probe.request.Request("https://discord.com/api/v10/oauth2/token", data=b'DUMMY_SECRET')
        self.assertIsNone(probe.NoRedirects().redirect_request(
            req, None, 307, "DUMMY_MESSAGE", {}, "https://dummy.invalid/DUMMY_CODE"))

    def test_exchange_sends_documented_headers_and_form(self):
        captured = {}

        def open_request(req, timeout):
            captured.update(method=req.get_method(), headers=dict(req.header_items()),
                            fields=parse_qs(req.data.decode()), url=req.full_url)
            return Response(json.dumps({"access_token": "DUMMY_TOKEN", "token_type": "Bearer",
                                        "scope": "rpc rpc.voice.read"}).encode())

        with patch.object(probe.request, "build_opener") as build:
            build.return_value.open.side_effect = open_request
            probe.exchange_code("123", "DUMMY_SECRET+&", "DUMMY_CODE", "http://localhost/callback")
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(captured["url"], "https://discord.com/api/v10/oauth2/token")
        self.assertEqual(captured["headers"]["Content-type"], "application/x-www-form-urlencoded")
        self.assertTrue(captured["headers"].get("User-agent", "").startswith("DiscordBot ("))
        self.assertEqual(captured["headers"].get("Accept"), "application/json")
        self.assertEqual(captured["fields"], {
            "client_id": ["123"], "client_secret": ["DUMMY_SECRET+&"],
            "grant_type": ["authorization_code"], "code": ["DUMMY_CODE"],
            "redirect_uri": ["http://localhost/callback"],
        })

    def test_generic_html_403_is_not_scope_denial_or_challenge(self):
        failure = HTTPError("https://dummy.invalid/DUMMY_SECRET", 403, "DUMMY_SECRET",
                            {"Content-Type": "text/html; charset=utf-8"}, Response(b'<html>DUMMY_TOKEN</html>'))
        with patch.object(probe.request, "build_opener") as build:
            build.return_value.open.side_effect = failure
            with self.assertRaises(probe.ProbeError) as caught:
                probe.exchange_code("123", "DUMMY_SECRET", "DUMMY_CODE", "http://localhost/callback")
        result = caught.exception.safe_result()
        self.assertEqual(result["response_format"], "html")
        self.assertNotIn("cloudflare_challenge", result)
        self.assertNotIn("recognized_oauth_errors", result)
        self.assertNotIn("DUMMY", json.dumps(result))

    def test_challenge_is_classified_only_from_documented_header(self):
        failure = HTTPError("https://dummy.invalid/DUMMY_SECRET", 403, "DUMMY_SECRET",
                            {"Content-Type": "text/html", "cf-mitigated": "challenge", "Set-Cookie": "DUMMY_TOKEN"},
                            Response(b'<html>invalid_scope DUMMY_TOKEN</html>'))
        with patch.object(probe.request, "build_opener") as build:
            build.return_value.open.side_effect = failure
            with self.assertRaises(probe.ProbeError) as caught:
                probe.exchange_code("123", "DUMMY_SECRET", "DUMMY_CODE", "http://localhost/callback")
        result = caught.exception.safe_result()
        self.assertIs(result["cloudflare_challenge"], True)
        self.assertNotIn("recognized_oauth_errors", result)
        self.assertNotIn("DUMMY", json.dumps(result))

    def test_truncated_frame_is_not_misreported_as_oauth(self):
        left, right = socket.socketpair()
        with left, right:
            right.sendall(struct.pack("<II", 1, 100) + b'{"code":"DUMMY_CODE"}')
            right.shutdown(socket.SHUT_WR)
            with self.assertRaises(probe.ProbeError) as caught:
                probe.run_stage("ipc_handshake", probe.receive_json, left)
        self.assertEqual(caught.exception.safe_result(),
                         {"probe": "failed", "stage": "ipc_handshake", "reason": "unexpected_eof"})

    def test_secret_prompt_failure_stops_before_authorize(self):
        output = io.StringIO()
        output.isatty = lambda: True
        with (patch.object(probe.sys.stdin, "isatty", return_value=True),
              patch.object(probe.resource, "setrlimit"),
              patch("builtins.input", return_value="SETUP"),
              patch.object(probe.getpass, "getpass", side_effect=probe.getpass.GetPassWarning("DUMMY_SECRET")),
              patch.object(probe, "rpc_command") as rpc,
              contextlib.redirect_stdout(output)):
            with self.assertRaises(probe.ProbeError) as caught:
                probe.user_setup("123", Path("/dummy"), "http://localhost/callback")
        rpc.assert_not_called()
        self.assertEqual(caught.exception.safe_result(),
                         {"probe": "failed", "stage": "secret_input", "reason": "hidden_input_unavailable"})
        self.assertNotIn("DUMMY", output.getvalue())

    def test_handshake_only_never_sends_authorize_or_voice_request(self):
        sent = []
        with (patch.object(probe.socket, "socket", return_value=Connection()),
              patch.object(probe, "send_json", side_effect=lambda c, op, payload: sent.append((op, payload))),
              patch.object(probe, "receive_json", return_value=(1, {"evt": "READY", "data": "DUMMY_IDENTITY"})),
              contextlib.redirect_stdout(io.StringIO())):
            self.assertEqual(probe.probe("123", Path("/dummy"), handshake_only=True), 0)
        self.assertEqual(sent, [(0, {"v": 1, "client_id": "123"})])

    def test_http_oauth_failure_retains_only_allowlisted_details(self):
        body = json.dumps({"error": "invalid_grant", "error_description": "DUMMY_CODE",
                           "access_token": "DUMMY_TOKEN"}).encode()
        failure = HTTPError("https://dummy.invalid/DUMMY_SECRET", 400, "DUMMY_SECRET", {}, Response(body))
        with patch.object(probe.request, "build_opener") as build:
            build.return_value.open.side_effect = failure
            with self.assertRaises(probe.ProbeError) as caught:
                probe.exchange_code("123", "DUMMY_SECRET", "DUMMY_CODE", "http://localhost/callback")
        result = caught.exception.safe_result()
        self.assertEqual(result["stage"], "token_exchange")
        self.assertEqual(result["http_status"], 400)
        self.assertEqual(result["recognized_oauth_errors"], ["invalid_grant"])
        self.assertNotIn("DUMMY", json.dumps(result))

    def test_exchange_tls_failure_identifies_stage_without_secret(self):
        output = io.StringIO()
        with patch.object(probe.request, "build_opener") as build, contextlib.redirect_stdout(output):
            build.return_value.open.side_effect = URLError(ssl.SSLCertVerificationError(1, "DUMMY_SECRET"))
            with self.assertRaises(probe.ProbeError) as caught:
                probe.exchange_code("123", "DUMMY_SECRET", "DUMMY_CODE", "http://localhost/callback")
        result = caught.exception.safe_result()
        self.assertEqual(result["stage"], "token_exchange")
        self.assertEqual(result["reason"], "tls_verification_failed")
        self.assertNotIn("DUMMY", json.dumps(result) + output.getvalue())

    def test_authenticate_broken_pipe_identifies_stage_without_token(self):
        with patch.object(probe, "send_json", side_effect=BrokenPipeError(32, "DUMMY_TOKEN")):
            with self.assertRaises(probe.ProbeError) as caught:
                probe.rpc_command(Connection(), "AUTHENTICATE", {"access_token": "DUMMY_TOKEN"})
        result = caught.exception.safe_result()
        self.assertEqual(result["stage"], "authenticate")
        self.assertEqual(result["reason"], "broken_pipe")
        self.assertNotIn("DUMMY", json.dumps(result))

    def test_allowlisted_errors(self):
        result = probe.response_status({"data": {
            "code": 5000, "error": "invalid_scope",
            "message": "https://dummy.invalid/?code=DUMMY_CODE",
            "access_token": "DUMMY_TOKEN", "client_secret": "DUMMY_SECRET",
            "errors": {"redirect_uri": {"message": "invalid_request"}},
        }})
        self.assertEqual(result, {"error_code": 5000,
                                 "recognized_oauth_errors": ["invalid_request", "invalid_scope"],
                                 "reported_error_parameters": ["redirect_uri"]})
        self.assertNotIn("DUMMY", json.dumps(result))

    def exchange(self, scope="rpc rpc.voice.read"):
        payload = {"access_token": "DUMMY_TOKEN", "refresh_token": "DUMMY_REFRESH",
                   "token_type": "Bearer", "scope": scope}
        response = Response(json.dumps(payload).encode())
        with patch.object(probe.request, "build_opener") as build:
            build.return_value.open.return_value = response
            result = probe.exchange_code("123", "DUMMY_SECRET", "DUMMY_CODE", "http://127.0.0.1:8765/discord/callback")
            req = build.return_value.open.call_args.args[0]
            self.assertIsNone(req.data)
            self.assertEqual(req.full_url, "https://discord.com/api/v10/oauth2/token")
            return result

    def test_exchange_keeps_token_transient(self):
        self.assertEqual(self.exchange(), "DUMMY_TOKEN")

    def test_extra_scopes_rejected(self):
        with self.assertRaises(probe.ProbeError):
            self.exchange("rpc rpc.voice.read identify")

    def test_http_error_never_prints_response(self):
        failure = HTTPError("https://dummy.invalid/?code=DUMMY_CODE", 400,
                            "DUMMY_SECRET", {}, Response(b'DUMMY_TOKEN'))
        output = io.StringIO()
        with patch.object(probe.request, "build_opener") as build, contextlib.redirect_stdout(output):
            build.return_value.open.side_effect = failure
            with self.assertRaises(probe.ProbeError) as caught:
                probe.exchange_code("123", "DUMMY_SECRET", "DUMMY_CODE", "http://localhost/callback")
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(caught.exception.safe_result(),
                         {"probe": "failed", "stage": "token_exchange", "reason": "http_rejected",
                          "http_status": 400, "error_code": None})

    def test_refuses_noninteractive_secret_entry(self):
        with patch.object(probe.sys.stdin, "isatty", return_value=False), patch.object(probe.getpass, "getpass") as prompt:
            with self.assertRaises(probe.ProbeError):
                probe.user_setup("123", Path("/dummy"), "http://localhost/callback")
            prompt.assert_not_called()

    def test_user_flow_dummy_only(self):
        commands = []

        def rpc(connection, command, arguments, timeout=15):
            commands.append((command, dict(arguments)))
            if command == "AUTHORIZE":
                return {"data": {"code": "DUMMY_CODE"}}
            if command == "AUTHENTICATE":
                return {"data": {"scopes": ["rpc", "rpc.voice.read"], "user": "DUMMY_IDENTITY"}}
            return {"data": {"mute": True, "input": "DUMMY_DEVICE"}}

        output = io.StringIO()
        output.isatty = lambda: True
        with (patch.object(probe.sys.stdin, "isatty", return_value=True),
              patch.object(probe.resource, "setrlimit"),
              patch("builtins.input", return_value="SETUP"),
              patch.object(probe.getpass, "getpass", return_value="DUMMY_SECRET"),
              patch.object(probe.socket, "socket", return_value=Connection()),
              patch.object(probe, "send_json"),
              patch.object(probe, "receive_json", return_value=(1, {"evt": "READY"})),
              patch.object(probe, "rpc_command", side_effect=rpc),
              patch.object(probe, "exchange_code", return_value="DUMMY_TOKEN") as exchange,
              contextlib.redirect_stdout(output)):
            self.assertEqual(probe.user_setup("123", Path("/dummy"), "http://localhost/callback"), 0)
        self.assertEqual([c[0] for c in commands], ["AUTHORIZE", "AUTHENTICATE", "GET_VOICE_SETTINGS"])
        self.assertEqual(commands[0][1], {"client_id": "123", "scopes": ["rpc", "rpc.voice.read"]})
        exchange.assert_called_once_with("123", "DUMMY_SECRET", "DUMMY_CODE", "http://localhost/callback")
        self.assertNotIn("DUMMY", output.getvalue())
        self.assertIn('"discord_self_mute": true', output.getvalue())


if __name__ == "__main__":
    unittest.main()
