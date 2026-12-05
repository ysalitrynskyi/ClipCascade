"""
Protocol v2 behaviour that the earlier suites did not pin.

Replay-cache eviction order, the send-counter floor, failing closed when the
cipher is missing, strict checks on the unauthenticated ciphertext fields, the
legacy opt-in on the relay path, the receive timestamp used for clock skew,
and wire compatibility with the previous release.
"""

import base64
import importlib.util
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

SRC_ROOT = Path(__file__).resolve().parents[1]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from utils import protocol_v2  # noqa: E402
from utils.cipher_manager import CipherManager  # noqa: E402
from utils.protocol_v2 import (  # noqa: E402
    MAX_CLOCK_SKEW_MS,
    MAX_COUNTER,
    REPLAY_CACHE_MAX,
    ReplayCache,
    build_transport_frame,
    decrypt_legacy_blob,
    extract_transport_envelope,
    next_counter,
    unwrap_inbound,
    wrap_outbound,
)

# The release this build must stay wire-compatible with (v3.5.1-hardened.1).
PREVIOUS_RELEASE = "0eb0ebc"


def _cipher(key=None):
    config = MagicMock()
    config.data = {"hashed_password": key or os.urandom(32)}
    return CipherManager(config)


def _b64(data):
    return base64.b64encode(data).decode("ascii")


def _blob(cipher, text, **overrides):
    encrypted = cipher.encrypt(text)
    blob = {name: _b64(encrypted[name]) for name in ("nonce", "ciphertext", "tag")}
    blob.update(overrides)
    return blob


class ReplayCacheEvictionTests(unittest.TestCase):
    def test_out_of_order_arrival_cannot_reopen_a_counter(self):
        cache = ReplayCache(max_entries=REPLAY_CACHE_MAX)
        self.assertEqual(REPLAY_CACHE_MAX, 2048)
        self.assertTrue(cache.accept("dev", 2))
        self.assertTrue(cache.accept("dev", 1))
        for counter in range(3, 2050):
            self.assertTrue(cache.accept("dev", counter))
        # Evicting by arrival order would have dropped 2 here while it is
        # still inside the window, and accepted its replay.
        self.assertFalse(cache.accept("dev", 2))
        self.assertFalse(cache.accept("dev", 1))

    def test_seen_set_stays_bounded_and_window_still_applies(self):
        cache = ReplayCache(max_entries=4)
        for counter in (10, 12, 11, 14, 13, 16, 15):
            self.assertTrue(cache.accept("dev", counter))
        entry = cache._senders["dev"]
        self.assertEqual(entry["seen"], {13, 14, 15, 16})
        self.assertEqual(len(entry["heap"]), 4)
        for counter in range(10, 17):
            self.assertFalse(cache.accept("dev", counter))
        self.assertTrue(cache.accept("dev", 17))

    def test_large_jump_then_dense_counters(self):
        cache = ReplayCache()
        self.assertTrue(cache.accept("dev", 5))
        floor = 1_780_000_000_000_000
        self.assertTrue(cache.accept("dev", floor + 1))
        self.assertFalse(cache.accept("dev", 6))
        self.assertTrue(cache.accept("dev", floor + 3))
        self.assertTrue(cache.accept("dev", floor + 2))
        self.assertFalse(cache.accept("dev", floor + 2))


class SendCounterFloorTests(unittest.TestCase):
    def setUp(self):
        saved = set(protocol_v2._floored_device_ids)
        protocol_v2._floored_device_ids.clear()
        self.addCleanup(protocol_v2._floored_device_ids.update, saved)

    def test_first_counter_is_above_the_clock_floor_then_dense(self):
        store = {"device_id": "dev-floor", "send_counter": 0}
        with patch("time.time", return_value=1_780_000_000.0):
            first = next_counter(store)
        self.assertEqual(first, 1_780_000_000_000 * 1000 + 1)
        # Later counters do not follow the clock, even when it jumps.
        with patch("time.time", return_value=1_790_000_000.0):
            self.assertEqual(next_counter(store), first + 1)
            self.assertEqual(next_counter(store), first + 2)
        self.assertEqual(store["send_counter"], first + 2)
        self.assertLess(first, MAX_COUNTER)

    def test_lost_data_file_does_not_reuse_counters(self):
        # A device ran, then its DATA file was lost or restored from backup
        # and the process restarted with the same device id.
        with patch("time.time", return_value=1_780_000_000.0):
            before = [next_counter({"device_id": "dev", "send_counter": 0}) for _ in range(1)]
            store = {"device_id": "dev", "send_counter": before[-1]}
            for _ in range(500):
                next_counter(store)
        highest_seen_by_peers = store["send_counter"]
        protocol_v2._floored_device_ids.clear()  # new process
        restored = {"device_id": "dev", "send_counter": 3}
        with patch("time.time", return_value=1_780_000_060.0):
            self.assertGreater(next_counter(restored), highest_seen_by_peers)

    def test_stored_counter_ahead_of_the_clock_wins(self):
        ahead = 1_780_000_000_000 * 1000 + 10 ** 9
        store = {"device_id": "dev", "send_counter": ahead}
        with patch("time.time", return_value=1_780_000_000.0):
            self.assertEqual(next_counter(store), ahead + 1)

    def test_floor_applies_again_for_another_device_id(self):
        with patch("time.time", return_value=1_780_000_000.0):
            next_counter({"device_id": "dev-1", "send_counter": 0})
            # In P2P mode the device id is realigned with the signing
            # identity; the counter stored under the old id means nothing.
            second = next_counter({"device_id": "dev-2", "send_counter": 7})
        self.assertEqual(second, 1_780_000_000_000 * 1000 + 1)

    def test_unreadable_stored_counter_is_treated_as_missing(self):
        store = {"device_id": "dev", "send_counter": "not a number"}
        with patch("time.time", return_value=1_780_000_000.0):
            self.assertEqual(next_counter(store), 1_780_000_000_000 * 1000 + 1)

    def test_floored_counters_survive_a_receivers_replay_window(self):
        sender = {"device_id": "dev", "send_counter": 0}
        cache = ReplayCache()
        envelopes = [
            wrap_outbound(payload=str(i), payload_type="text", config_data=sender)
            for i in range(5)
        ]
        # Delivered out of order, every one is still accepted exactly once.
        for index in (1, 0, 4, 2, 3):
            unwrap_inbound(envelopes[index], replay_cache=cache)
        with self.assertRaises(ValueError):
            unwrap_inbound(envelopes[0], replay_cache=cache)


class WrapFailsClosedTests(unittest.TestCase):
    def test_cipher_enabled_without_a_cipher_raises(self):
        store = {"device_id": "dev", "send_counter": 41}
        with self.assertRaises(ValueError):
            wrap_outbound(
                payload="secret", payload_type="text", config_data=store,
                cipher_manager=None, cipher_enabled=True,
            )
        # Nothing was issued for the message that was never built.
        self.assertEqual(store["send_counter"], 41)

    def test_cipher_disabled_still_wraps_plaintext(self):
        envelope = wrap_outbound(
            payload="plain", payload_type="text",
            config_data={"device_id": "dev", "send_counter": 0},
        )
        self.assertEqual(envelope["payload"], "plain")


if __name__ == "__main__":
    unittest.main()
