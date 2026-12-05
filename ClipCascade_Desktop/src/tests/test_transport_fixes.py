"""
Transport behaviour around protocol v2: the legacy opt-in and the user
notices on the relay path, clock skew on fragmented P2P transfers, the P2P
wire cap, signed signaling as the server actually relays it, announcing to
late joiners, a missing device identity, and the trust file on disk.

Reuses the import stand-ins and fakes of test_transport_seams.
"""

import asyncio
import json
import logging
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import types
import unittest
import uuid
from collections import OrderedDict
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

TESTS_ROOT = Path(__file__).resolve().parent
for path in (TESTS_ROOT.parent, TESTS_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import test_transport_seams as seams  # noqa: E402
from utils import protocol_v2  # noqa: E402
from utils.cipher_manager import CipherManager  # noqa: E402
from utils.protocol_v2 import build_transport_frame, wrap_outbound  # noqa: E402
from utils.transfer_limits import FRAME_EXPANSION  # noqa: E402
from utils.transport_manager import TransportManager  # noqa: E402

p2p_module = seams.p2p_module
stomp_module = seams.stomp_module
FakeConfig = seams.FakeConfig

SPEC_SKEW_NOTICE = (
    "A clipboard update from another device was rejected because the devices' "
    "clocks differ by more than 10 minutes. Check the date and time settings."
)


class _RecordingNotifier:
    """Stands in for NotificationManager; notices are sent from a thread."""

    def __init__(self):
        self.notices = []
        self._arrived = threading.Condition()

    def notify(self, title, message, **_):
        with self._arrived:
            self.notices.append((title, message))
            self._arrived.notify_all()

    def wait_for(self, count, timeout=5):
        with self._arrived:
            self._arrived.wait_for(lambda: len(self.notices) >= count, timeout)
        return list(self.notices)

    def settled(self, pause=0.2):
        time.sleep(pause)
        with self._arrived:
            return list(self.notices)


def _fresh_skew_notice(test):
    patcher = patch.object(protocol_v2, "_skew_notice_claimed", False)
    patcher.start()
    test.addCleanup(patcher.stop)


def _stomp_manager(config):
    with patch.object(stomp_module, "ClipboardManager", MagicMock()), patch.object(
        stomp_module, "NotificationManager", MagicMock()
    ):
        manager = stomp_module.STOMPManager(config, is_login_phase=False)
    manager.is_connected = True
    manager.clipboard_manager = seams._passthrough_clipboard()
    manager.notification_manager = _RecordingNotifier()
    manager.cipher_manager = CipherManager(config)
    return manager


def _delivered(manager):
    return [
        (call.kwargs.get("content"), call.kwargs.get("type_"))
        for call in manager.clipboard_manager.content_to_clipboard.call_args_list
    ]


def _frame(body):
    return types.SimpleNamespace(body=json.dumps(body))


class StompLegacyOptInTests(unittest.TestCase):
    def setUp(self):
        self.key = os.urandom(32)

    def _manager(self, **overrides):
        return _stomp_manager(FakeConfig(self.key, "device-B", **overrides))

    def test_v1_frame_is_refused_by_default_and_the_user_is_told_once(self):
        manager = self._manager()
        legacy = {"payload": seams._legacy_blob(self.key, "from an old device"), "type": "text"}
        for _ in range(3):
            manager._receive(_frame(legacy))
        self.assertEqual(_delivered(manager), [])
        notices = manager.notification_manager.settled()
        self.assertEqual(len(notices), 1)
        self.assertIn("Incoming Clipboard Rejected", notices[0][0])
        self.assertIn("3.2.0", notices[0][1])

    def test_plain_v1_frame_is_refused_by_default_and_the_user_is_told(self):
        manager = self._manager(cipher_enabled=False)
        manager._receive(_frame({"payload": "plain text from an old device", "type": "text"}))
        self.assertEqual(_delivered(manager), [])
        self.assertEqual(len(manager.notification_manager.settled()), 1)

    def test_unbound_v2_ciphertext_refusal_also_tells_the_user(self):
        manager = self._manager()
        envelope = {
            "v": 2, "type": "text", "senderDeviceId": "device-A", "counter": 1,
            "ts": int(time.time() * 1000), "payload": seams._legacy_blob(self.key),
        }
        manager._receive(_frame(build_transport_frame(envelope, payload_type="text")))
        self.assertEqual(_delivered(manager), [])
        self.assertEqual(len(manager.notification_manager.settled()), 1)

    def test_other_refusals_do_not_raise_the_old_device_notice(self):
        manager = self._manager()
        frame = seams._v2_frame(self.key)
        manager._receive(_frame(frame))
        manager._receive(_frame(frame))  # replay
        wrong_key = seams._v2_frame(os.urandom(32), device_id="device-C")
        manager._receive(_frame(wrong_key))
        self.assertEqual(_delivered(manager), [("hello", "text")])
        self.assertEqual(manager.notification_manager.settled(), [])

    def test_opt_in_delivers_an_encrypted_v1_frame(self):
        manager = self._manager(allow_legacy_v1=True)
        legacy = {"payload": seams._legacy_blob(self.key, "from an old device"), "type": "text"}
        manager._receive(_frame(legacy))
        self.assertEqual(_delivered(manager), [("from an old device", "text")])
        self.assertEqual(manager.notification_manager.settled(), [])

    def test_opt_in_delivers_a_plain_v1_frame(self):
        manager = self._manager(allow_legacy_v1=True, cipher_enabled=False)
        for text in ("plain text from an old device", '{"payload": "copied JSON"}'):
            manager._receive(_frame({"payload": text, "type": "text"}))
        self.assertEqual(
            _delivered(manager),
            [("plain text from an old device", "text"), ('{"payload": "copied JSON"}', "text")],
        )

    def test_opt_in_still_requires_the_account_key(self):
        manager = self._manager(allow_legacy_v1=True)
        legacy = {"payload": seams._legacy_blob(os.urandom(32), "other account"), "type": "text"}
        manager._receive(_frame(legacy))
        manager._receive(_frame({"payload": "plaintext while the cipher is on", "type": "text"}))
        self.assertEqual(_delivered(manager), [])

    def test_opt_in_keeps_v2_replay_protection(self):
        manager = self._manager(allow_legacy_v1=True)
        frame = seams._v2_frame(self.key)
        manager._receive(_frame(frame))
        manager._receive(_frame(frame))
        self.assertEqual(_delivered(manager), [("hello", "text")])


def _aged_frame(key, age_ms, device_id="device-A"):
    """A correctly bound v2 frame stamped age_ms in the past."""
    config = FakeConfig(key, device_id)
    real_time = time.time
    with patch("time.time", side_effect=lambda: real_time() - age_ms / 1000):
        envelope = wrap_outbound(
            payload="late", payload_type="text", config_data=config.data,
            cipher_manager=CipherManager(config), cipher_enabled=True,
        )
    return envelope


class ClockSkewNoticeTests(unittest.TestCase):
    def setUp(self):
        _fresh_skew_notice(self)
        self.key = os.urandom(32)

    def test_notice_text_is_the_agreed_wording(self):
        self.assertEqual(protocol_v2.CLOCK_SKEW_NOTICE, SPEC_SKEW_NOTICE)

    def test_stomp_tells_the_user_once_per_run(self):
        manager = _stomp_manager(FakeConfig(self.key, "device-B"))
        with self.assertLogs(level=logging.WARNING) as logs:
            for age in (11, 12, 13):
                envelope = _aged_frame(self.key, age * 60 * 1000)
                manager._receive(_frame(build_transport_frame(envelope, payload_type="text")))
        self.assertEqual(_delivered(manager), [])
        notices = manager.notification_manager.wait_for(1)
        self.assertEqual(len(manager.notification_manager.settled()), 1)
        self.assertEqual(notices[0][1], SPEC_SKEW_NOTICE)
        # Every rejection is still logged.
        self.assertEqual(sum("outside allowed skew" in line for line in logs.output), 3)

    def test_inside_the_window_is_delivered_without_a_notice(self):
        manager = _stomp_manager(FakeConfig(self.key, "device-B"))
        envelope = _aged_frame(self.key, 9 * 60 * 1000)
        manager._receive(_frame(build_transport_frame(envelope, payload_type="text")))
        self.assertEqual(_delivered(manager), [("late", "text")])
        self.assertEqual(manager.notification_manager.settled(), [])

    def test_both_transports_share_one_notice(self):
        stomp = _stomp_manager(FakeConfig(self.key, "device-B"))
        p2p = seams._bare_p2p(FakeConfig(self.key, "device-B"))
        p2p.notification_manager = _RecordingNotifier()
        envelope = _aged_frame(self.key, 11 * 60 * 1000)
        p2p._receive(json.dumps({"payload": json.dumps(envelope), "type": "text"}), "peer-A")
        stomp._receive(_frame(build_transport_frame(
            _aged_frame(self.key, 11 * 60 * 1000), payload_type="text"
        )))
        self.assertEqual(p2p.notification_manager.wait_for(1)[0][1], SPEC_SKEW_NOTICE)
        self.assertEqual(stomp.notification_manager.settled(), [])
        self.assertEqual(len(p2p.notification_manager.settled()), 1)


class P2PFragmentedSkewTests(unittest.TestCase):
    def setUp(self):
        _fresh_skew_notice(self)
        self.key = os.urandom(32)
        self.sender = seams._bare_p2p(FakeConfig(self.key, "device-A"))
        self.receiver = seams._bare_p2p(FakeConfig(self.key, "device-B"))
        self.receiver.notification_manager = _RecordingNotifier()
        self.channel = seams.FakeChannel()
        self.sender.data_channels = {"peer-B": self.channel}

    def _fragments(self, text):
        asyncio.run(self.sender._send(text, "text"))
        self.assertGreater(len(self.channel.sent), 1)
        return list(self.channel.sent)

    def _receive_at(self, body, offset_seconds):
        real_time = time.time
        with patch("time.time", side_effect=lambda: real_time() + offset_seconds):
            self.receiver._receive(body, "peer-A")

    def test_slow_transfer_is_judged_by_its_first_fragment(self):
        text = "x" * 40000
        bodies = self._fragments(text)
        self._receive_at(bodies[0], 0)
        # The rest lands eleven minutes later: slow, not stale.
        for body in bodies[1:]:
            self._receive_at(body, 11 * 60)
        delivered = [
            call.kwargs.get("content")
            for call in self.receiver.clipboard_manager.content_to_clipboard.call_args_list
        ]
        self.assertEqual(delivered, [text])
        self.assertEqual(self.receiver.notification_manager.settled(), [])

    def test_transfer_that_starts_late_is_refused_and_the_user_is_told(self):
        bodies = self._fragments("x" * 40000)
        for body in bodies:
            self._receive_at(body, 11 * 60)
        self.receiver.clipboard_manager.content_to_clipboard.assert_not_called()
        notices = self.receiver.notification_manager.wait_for(1)
        self.assertEqual(notices[0][1], SPEC_SKEW_NOTICE)

    def test_unfragmented_message_from_a_skewed_clock_is_refused(self):
        self.channel.sent.clear()
        asyncio.run(self.sender._send("short", "text"))
        self.assertEqual(len(self.channel.sent), 1)
        self._receive_at(self.channel.sent[0], -11 * 60)
        self.receiver.clipboard_manager.content_to_clipboard.assert_not_called()
        self.assertEqual(len(self.receiver.notification_manager.wait_for(1)), 1)


class P2PWireCapTests(unittest.TestCase):
    def setUp(self):
        self.key = os.urandom(32)

    def _pair(self, limit):
        sender = seams._bare_p2p(FakeConfig(
            self.key, "device-A", max_clipboard_size_local_limit_bytes=limit
        ))
        receiver = seams._bare_p2p(FakeConfig(
            self.key, "device-B", max_clipboard_size_local_limit_bytes=limit
        ))
        channel = seams.FakeChannel()
        sender.data_channels = {"peer-B": channel}
        return sender, receiver, channel

    def test_text_that_expands_more_than_four_times_still_arrives(self):
        limit = 40000
        sender, receiver, channel = self._pair(limit)
        # Control characters take six bytes each once JSON-escaped, and
        # encryption adds a third on top: within the limit as content, about
        # eight times larger on the wire.
        text = "\x01" * 30000
        asyncio.run(sender._send(text, "text"))
        wire = sum(len(json.loads(body)["payload"].encode("utf-8")) for body in channel.sent)
        self.assertGreater(wire, limit * 4)
        self.assertLessEqual(wire, limit * FRAME_EXPANSION)
        for body in channel.sent:
            receiver._receive(body, "peer-A")
        delivered = [
            call.kwargs.get("content")
            for call in receiver.clipboard_manager.content_to_clipboard.call_args_list
        ]
        self.assertEqual(delivered, [text])

    def test_cap_is_the_shared_expansion_factor(self):
        limit = 1000
        _, receiver, _ = self._pair(limit)
        fragment_id = str(uuid.uuid4())

        def fragment(index):
            return json.dumps({
                "payload": "y" * 1000, "type": "text",
                "metadata": {
                    "id": fragment_id, "isFragmented": True, "index": index,
                    "totalFragments": 20, "combinedRawPayloadSizeInBytes": 500,
                },
            })

        for index in range(FRAME_EXPANSION):
            receiver._receive(fragment(index), "peer-A")
        self.assertIn(fragment_id, receiver.receiving_fragments)
        receiver._receive(fragment(FRAME_EXPANSION), "peer-A")
        self.assertNotIn(fragment_id, receiver.receiving_fragments)


class _Signaling:
    """Captures what a manager sends to the signaling server."""

    def __init__(self):
        self.sent = []

    def send(self, message):
        self.sent.append(message)

    def close(self):
        pass


def _deliver(manager, raw):
    asyncio.run(manager._on_ws_message_async(raw))


class _BrokenKeyring:
    def __init__(self):
        self.reads = 0

    def get_password(self, service, account):
        self.reads += 1
        raise RuntimeError("No recommended backend was available")

    def set_password(self, service, account, value):
        raise RuntimeError("No recommended backend was available")


class P2PMissingIdentityTests(unittest.TestCase):
    def _manager(self, is_login_phase):
        config = FakeConfig(os.urandom(32), "device-A")
        self.keyring = _BrokenKeyring()
        config._keyring = lambda: self.keyring
        config._secret_account = lambda key: f"account:{key}"
        manager = seams._bare_p2p(config)
        manager._identity = None
        manager.permanent_failure = None
        manager._identity_failure_reported = False
        manager.is_login_phase = is_login_phase
        manager.notification_manager = _RecordingNotifier()
        manager._disconnect_future = None
        manager.ws_client = None
        manager.is_connected = False
        manager.my_peer_id = None
        manager._pending_peer_list = None
        manager._announced_peers = set()
        manager._last_announce_at = None
        manager._announce_timer = None
        manager.peers = set()
        manager.schedule_task = MagicMock(side_effect=AssertionError("must not start connecting"))
        return manager

    def test_connect_fails_once_with_a_clear_message_and_opens_no_socket(self):
        manager = self._manager(is_login_phase=False)
        with patch.object(p2p_module.websocket, "WebSocketApp") as socket_app, \
                self.assertLogs(level=logging.ERROR) as logs:
            first = manager._connect_once()
            second = manager._connect_once()
            third = manager._connect_once()
        socket_app.assert_not_called()
        for ok, message in (first, second, third):
            self.assertFalse(ok)
            self.assertIn("keyring", message)
            self.assertIn("P2P", message)
        self.assertEqual(manager.permanent_failure, first[1])
        # One log line and one notice, however often it is retried.
        self.assertEqual(len(logs.output), 1)
        self.assertEqual(len(manager.notification_manager.wait_for(1)), 1)
        self.assertEqual(len(manager.notification_manager.settled()), 1)
        self.assertIn("keyring", manager.notification_manager.notices[0][1])

    def test_during_login_the_message_is_returned_not_also_notified(self):
        manager = self._manager(is_login_phase=True)
        with self.assertLogs(level=logging.ERROR):
            ok, message = manager._connect_once()
        self.assertFalse(ok)
        self.assertIn("keyring", message)
        self.assertEqual(manager.notification_manager.settled(), [])

    def test_assigned_id_without_an_identity_does_not_log_per_message(self):
        manager = self._manager(is_login_phase=False)
        manager.ws_client = _Signaling()
        manager.is_connected = True
        manager._cleanup_peer_connections = AsyncMock()
        with self.assertLogs(level=logging.ERROR) as logs:
            for _ in range(5):
                _deliver(manager, json.dumps({"type": "ASSIGNED_ID", "peerId": str(uuid.uuid4())}))
                manager.ws_send({"type": "ICE_CANDIDATE", "toPeerId": "x", "candidate": {}})
        self.assertEqual(len(logs.output), 1)
        self.assertNotIn("Failed to handle websocket message", logs.output[0])
        self.assertEqual(manager.ws_client.sent, [])

    def test_identity_recovers_when_the_keyring_comes_back(self):
        manager = self._manager(is_login_phase=False)
        with self.assertLogs(level=logging.ERROR):
            self.assertIsNone(manager._identity_or_none())
        store = {}
        self.keyring.get_password = lambda service, account: store.get(account)
        self.keyring.set_password = lambda service, account, value: store.__setitem__(account, value)
        identity = manager._identity_or_none()
        self.assertIsNotNone(identity)
        self.assertIsNone(manager.permanent_failure)
        self.assertEqual(manager.config.data["device_id"], identity.device_id)

    def test_transport_stops_retrying_a_permanent_failure(self):
        config = FakeConfig(os.urandom(32), "device-A", server_mode="P2P")
        stomp, p2p = MagicMock(), MagicMock()
        p2p.connect.return_value = (False, "no keyring")
        p2p.permanent_failure = "no keyring"
        transport = TransportManager(config, MagicMock(), stomp, p2p)
        transport.is_login_phase = False
        with patch("utils.transport_manager.discover_server"), \
                self.assertLogs(level=logging.ERROR):
            result = transport.connect()
        self.assertEqual(result, (False, "no keyring"))
        self.assertTrue(transport.disconnected)
        p2p.disconnect.assert_called_once()
        # A stopped transport does not start another retry worker.
        transport._start_reconnect()
        self.assertIsNone(transport._retry_thread)

    def test_transport_keeps_retrying_ordinary_failures(self):
        config = FakeConfig(os.urandom(32), "device-A", server_mode="P2P")
        stomp, p2p = MagicMock(), MagicMock()
        p2p.connect.return_value = (False, "timed out")
        p2p.permanent_failure = None
        transport = TransportManager(config, MagicMock(), stomp, p2p)
        transport.is_login_phase = False
        with patch("utils.transport_manager.discover_server"):
            transport.connect()
        self.assertFalse(transport.disconnected)
        p2p.disconnect.assert_not_called()

    def test_transport_leaves_the_login_flow_usable(self):
        config = FakeConfig(os.urandom(32), "device-A", server_mode="P2P")
        stomp, p2p = MagicMock(), MagicMock()
        p2p.connect.return_value = (False, "no keyring")
        p2p.permanent_failure = "no keyring"
        transport = TransportManager(config, MagicMock(), stomp, p2p)
        with patch("utils.transport_manager.discover_server"):
            self.assertEqual(transport.connect(), (False, "no keyring"))
            # The login form can try again; the manager did not shut itself.
            self.assertEqual(transport.connect(), (False, "no keyring"))
        self.assertFalse(transport.disconnected)


class TrustStoreFileTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)
        self.path = os.path.join(self.directory, "trusted_peers.json")

    def test_save_replaces_the_file_and_leaves_no_temporary_files(self):
        store = p2p_module.PeerTrustStore(self.path)
        store.trust("device-1", "pem-1")
        store.trust("device-2", "pem-2")
        self.assertEqual(os.listdir(self.directory), ["trusted_peers.json"])
        self.assertEqual(
            list(p2p_module.PeerTrustStore(self.path).list_peers()), ["device-1", "device-2"]
        )

    @unittest.skipIf(os.name == "nt", "POSIX permission bits")
    def test_file_is_owner_only_from_creation(self):
        modes = []
        real_open = os.open

        def recording_open(path, flags, mode=0o777, **kwargs):
            modes.append((flags, mode))
            return real_open(path, flags, mode, **kwargs)

        store = p2p_module.PeerTrustStore(self.path)
        old_umask = os.umask(0)
        try:
            with patch("os.open", side_effect=recording_open):
                store.trust("device-1", "pem-1")
        finally:
            os.umask(old_umask)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertEqual(len(modes), 1)
        flags, mode = modes[0]
        self.assertEqual(mode, 0o600)
        self.assertTrue(flags & os.O_EXCL)

    @unittest.skipIf(os.name == "nt", "POSIX permission bits")
    def test_a_loosely_permissioned_file_is_tightened_by_the_next_save(self):
        with open(self.path, "w", encoding="utf-8") as stream:
            json.dump({"peers": {}}, stream)
        os.chmod(self.path, 0o644)
        p2p_module.PeerTrustStore(self.path).trust("device-1", "pem-1")
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_failed_write_keeps_the_previous_file_intact(self):
        store = p2p_module.PeerTrustStore(self.path)
        store.trust("device-1", "pem-1")
        with open(self.path, encoding="utf-8") as stream:
            before = stream.read()
        for failing in ("json.dump", "os.fsync", "os.replace"):
            with self.subTest(failing=failing):
                with patch(failing, side_effect=OSError("disk full")), \
                        self.assertLogs(level=logging.WARNING):
                    store.trust("device-2", "pem-2")
                with open(self.path, encoding="utf-8") as stream:
                    self.assertEqual(stream.read(), before)
                self.assertEqual(os.listdir(self.directory), ["trusted_peers.json"])
        self.assertEqual(list(p2p_module.PeerTrustStore(self.path).list_peers()), ["device-1"])

    def test_corrupt_file_resets_trust_and_says_so(self):
        with open(self.path, "w", encoding="utf-8") as stream:
            stream.write('{"peers": {"device-1": {"public_pem": "pe')
        with self.assertLogs(level=logging.WARNING) as logs:
            store = p2p_module.PeerTrustStore(self.path)
        self.assertEqual(store.list_peers(), {})
        self.assertEqual(len(logs.output), 1)
        self.assertIn("reset", logs.output[0])
        self.assertIn(self.path, logs.output[0])

    def test_missing_file_is_not_reported_as_corrupt(self):
        with self.assertNoLogs(level=logging.WARNING):
            self.assertEqual(p2p_module.PeerTrustStore(self.path).list_peers(), {})


if __name__ == "__main__":
    unittest.main()
