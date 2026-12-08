import importlib.util
import io
import json
from pathlib import Path
import subprocess
import time
import unittest
from unittest.mock import patch, Mock

import discord_rpc_keyring as keyring

spec = importlib.util.spec_from_file_location("status_listener", Path(__file__).with_name("discord-rpc-status.py"))
listener = importlib.util.module_from_spec(spec)
spec.loader.exec_module(listener)


def dummy_record():
    return {"access_token": "DUMMY_ACCESS", "refresh_token": "DUMMY_REFRESH",
            "scopes": keyring.SCOPES, "expires_at": time.time() + 3600}


class PersistenceTests(unittest.TestCase):
    def test_store_uses_stdin_only_and_strips_extra_fields(self):
        record = dummy_record() | {"unapproved_field": "DUMMY_EXTRA"}
        with patch.object(keyring, "require_unlocked"), patch.object(keyring, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
            keyring.store("123", record)
        args, kwargs = run.call_args
        self.assertNotIn("DUMMY", " ".join(args[0]))
        saved = json.loads(kwargs["input"])
        self.assertEqual(set(saved), {"access_token", "refresh_token", "scopes", "expires_at"})
        self.assertEqual(saved["access_token"], "DUMMY_ACCESS")

    def test_opted_in_secret_uses_same_keyring_item_stdin(self):
        with patch.object(keyring, "require_unlocked"), patch.object(keyring, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
            keyring.store("123", dummy_record() | {"client_secret": "DUMMY_SECRET"})
        args, kwargs = run.call_args
        self.assertNotIn("DUMMY", " ".join(args[0]))
        self.assertEqual(args[0][-4:], keyring.attributes("123"))
        self.assertEqual(json.loads(kwargs["input"])["client_secret"], "DUMMY_SECRET")

    def test_expired_opted_in_record_can_be_loaded_for_renewal(self):
        result = subprocess.CompletedProcess([], 0, json.dumps(dummy_record() | {"expires_at": 1, "client_secret": "DUMMY_SECRET"}), "")
        with patch.object(keyring, "require_unlocked"), patch.object(keyring, "run", return_value=result):
            record = keyring.load("123")
        self.assertEqual(record["client_secret"], "DUMMY_SECRET")
        self.assertEqual(result.stdout, "")

    def test_renewal_saves_rotation_before_use(self):
        record = dummy_record() | {"expires_at": 1, "client_secret": "DUMMY_SECRET"}
        renewed = dummy_record() | {"access_token": "DUMMY_NEW_ACCESS", "refresh_token": "DUMMY_NEW_REFRESH"}
        emitted, saved = [], []
        with patch.object(keyring, "require_unlocked"), patch.object(listener.rpc, "refresh_tokens", return_value=renewed) as refresh, patch.object(keyring, "store", side_effect=lambda app, value: saved.append(dict(value))):
            value = listener.renew_if_due("123", record, emitted.append)
        refresh.assert_called_once_with("123", "DUMMY_SECRET", "DUMMY_REFRESH")
        self.assertEqual(record, {})
        self.assertIs(value, renewed)
        self.assertEqual(saved[0]["refresh_token"], "DUMMY_NEW_REFRESH")
        self.assertEqual(saved[0]["client_secret"], "DUMMY_SECRET")
        self.assertEqual(emitted[0]["state"], "unknown")
        self.assertNotIn("DUMMY", json.dumps(emitted))

    def test_token_only_or_not_due_never_refreshes(self):
        with patch.object(listener.rpc, "refresh_tokens") as refresh:
            for record in (dummy_record(), dummy_record() | {"expires_at": 1}, dummy_record() | {"client_secret": "DUMMY_SECRET"}):
                self.assertIs(listener.renew_if_due("123", record, Mock()), record)
        refresh.assert_not_called()

    def test_locked_or_unavailable_keyring_prevents_transmission(self):
        for reason in ("keyring_locked", "keyring_unavailable"):
            with patch.object(keyring, "require_unlocked", side_effect=keyring.KeyringError(reason)), patch.object(listener.rpc, "refresh_tokens") as refresh:
                with self.assertRaisesRegex(keyring.KeyringError, reason):
                    listener.renew_if_due("123", dummy_record() | {"expires_at": 1, "client_secret": "DUMMY_SECRET"}, Mock())
            refresh.assert_not_called()

    def test_failed_refresh_clears_state_and_backs_off(self):
        output = io.StringIO()
        with patch.object(listener.rpc, "find_socket"), patch.object(keyring, "load", return_value=dummy_record() | {"expires_at": 1, "client_secret": "DUMMY_SECRET"}), patch.object(keyring, "require_unlocked"), patch.object(listener.rpc, "refresh_tokens", side_effect=listener.rpc.ProbeError("http_rejected")), patch.object(listener, "connected") as connected, patch.object(listener.time, "sleep", side_effect=KeyboardInterrupt) as sleep, patch("sys.stdout", output):
            with self.assertRaises(KeyboardInterrupt):
                listener.listen("123")
        connected.assert_not_called()
        sleep.assert_called_once_with(60)
        last = json.loads(output.getvalue().splitlines()[-1])
        self.assertEqual(last["reason"], "refresh_failed")
        self.assertIsNone(last["mute"])
        self.assertNotIn("DUMMY", output.getvalue())

    def test_missing_rotated_refresh_or_failed_store_never_used(self):
        for missing in (True, False):
            renewed = dummy_record()
            if missing:
                renewed["refresh_token"] = None
            with patch.object(keyring, "require_unlocked"), patch.object(listener.rpc, "refresh_tokens", return_value=renewed), patch.object(keyring, "store", side_effect=keyring.KeyringError("keyring_store_failed")) as store:
                with self.assertRaises(keyring.KeyringError):
                    listener.renew_if_due("123", dummy_record() | {"expires_at": 1, "client_secret": "DUMMY_SECRET"}, Mock())
            self.assertEqual(renewed, {})
            if missing:
                store.assert_not_called()

    def test_no_discord_socket_never_reads_or_refreshes_credentials(self):
        output = io.StringIO()
        with patch.object(listener.rpc, "find_socket", side_effect=listener.rpc.ProbeError("no_local_discord_ipc_socket")), patch.object(keyring, "load") as load, patch.object(listener.rpc, "refresh_tokens") as refresh, patch.object(listener.time, "sleep", side_effect=KeyboardInterrupt), patch("sys.stdout", output):
            with self.assertRaises(KeyboardInterrupt):
                listener.listen("123")
        load.assert_not_called()
        refresh.assert_not_called()
        self.assertEqual(json.loads(output.getvalue().splitlines()[-1])["state"], "disconnected")

    def test_locked_keyring_never_stores(self):
        with patch.object(keyring, "require_unlocked", side_effect=keyring.KeyringError("keyring_locked")), patch.object(keyring, "run") as run:
            with self.assertRaises(keyring.KeyringError):
                keyring.store("123", dummy_record())
        run.assert_not_called()

    def test_expired_lookup_clears_captured_output(self):
        result = subprocess.CompletedProcess([], 0, json.dumps(dummy_record() | {"expires_at": 1}), "")
        with patch.object(keyring, "require_unlocked"), patch.object(keyring, "run", return_value=result):
            with self.assertRaisesRegex(keyring.KeyringError, "credentials_expired"):
                keyring.load("123")
        self.assertEqual(result.stdout, "")

    def test_invalid_scope_and_nonfinite_expiry_rejected(self):
        for changes in ({"scopes": ["rpc", "rpc.voice.write"]}, {"expires_at": float("nan")}):
            with self.assertRaises(keyring.KeyringError):
                keyring.validate(dummy_record() | changes)

    def test_actual_boolean_state_only(self):
        self.assertEqual(listener.observed({"mute": True})["state"], "muted")
        self.assertEqual(listener.observed({"mute": False})["state"], "unmuted")
        for value in ({}, {"mute": "false"}, None):
            self.assertIsNone(listener.observed(value)["mute"])

    def test_connected_expiry_stops_reads_or_requests_renewal(self):
        for automatic_refresh in (False, True):
            record = dummy_record() | {"expires_at": 1}
            if automatic_refresh:
                record["client_secret"] = "DUMMY_SECRET"
            connection = Mock()
            context = Mock()
            context.__enter__ = Mock(return_value=connection)
            context.__exit__ = Mock(return_value=False)
            emitted = []
            with patch.object(listener.socket, "socket", return_value=context), patch.object(listener.rpc, "find_socket", return_value=Path("/dummy")), patch.object(listener.rpc, "handshake"), patch.object(listener.rpc, "rpc_command", return_value={"data": {"scopes": keyring.SCOPES}}) as command:
                if automatic_refresh:
                    listener.connected("123", record, emitted.append)
                    self.assertIsNone(emitted[-1]["mute"])
                    self.assertEqual(emitted[-1]["reason"], "renewing")
                else:
                    with self.assertRaisesRegex(keyring.KeyringError, "credentials_expired"):
                        listener.connected("123", record, emitted.append)
            self.assertEqual([c.args[1] for c in command.call_args_list], ["AUTHENTICATE"])
            context.__exit__.assert_called_once()

    def test_connected_only_authenticates_and_reads_actual_changes(self):
        record = dummy_record()
        connection = Mock()
        socket_context = Mock()
        socket_context.__enter__ = Mock(return_value=connection)
        socket_context.__exit__ = Mock(return_value=False)
        replies = [{"data": {"scopes": keyring.SCOPES}}, {"data": {"mute": True}}, {"data": {"mute": False}}]
        emitted = []
        with patch.object(listener.socket, "socket", return_value=socket_context), patch.object(listener.rpc, "find_socket", return_value=Path("/dummy")), patch.object(listener.rpc, "handshake"), patch.object(listener.rpc, "rpc_command", side_effect=replies) as command, patch.object(listener.time, "sleep", side_effect=[None, KeyboardInterrupt]):
            with self.assertRaises(KeyboardInterrupt):
                listener.connected("123", record, emitted.append)
        self.assertEqual([call.args[1] for call in command.call_args_list], ["AUTHENTICATE", "GET_VOICE_SETTINGS", "GET_VOICE_SETTINGS"])
        self.assertEqual([v["mute"] for v in emitted], [True, False])
        self.assertEqual(record, {})

    def test_disconnect_replaces_previous_observed_state(self):
        def connected(app, record, emit):
            emit(listener.observed({"mute": False}))
            raise listener.rpc.ProbeError("unexpected_eof")
        output = io.StringIO()
        with patch.object(listener.rpc, "find_socket"), patch.object(keyring, "load", return_value=dummy_record()), patch.object(listener, "connected", side_effect=connected), patch.object(listener.time, "sleep", side_effect=KeyboardInterrupt), patch("sys.stdout", output):
            with self.assertRaises(KeyboardInterrupt):
                listener.listen("123")
        last = json.loads(output.getvalue().splitlines()[-1])
        self.assertEqual(last["state"], "disconnected")
        self.assertIsNone(last["mute"])
        self.assertNotIn("DUMMY", output.getvalue())


if __name__ == "__main__":
    unittest.main()
