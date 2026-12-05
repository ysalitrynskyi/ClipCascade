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
