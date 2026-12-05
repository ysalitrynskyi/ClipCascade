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


if __name__ == "__main__":
    unittest.main()
