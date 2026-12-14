#!/usr/bin/env python3
# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""Unit tests for example/scripts/system_config_loader.py and system_config.yaml."""

import tempfile
import unittest
from pathlib import Path

from example.scripts.system_config_loader import (
    DEFAULT_SYSTEM_CONFIG_PATH,
    compute_flow_bucket,
    load_system_config_env,
)


class SystemConfigLoaderTests(unittest.TestCase):
    def test_default_system_config_loads_and_renders_env(self):
        env = load_system_config_env(DEFAULT_SYSTEM_CONFIG_PATH)
        allow = env["ACT_LAN_ALLOW_TOPICS"].split(",")
        self.assertIn("Mission", allow)
        self.assertIn("PlatformStatus", allow)
        self.assertIn("PlatformData", allow)
        self.assertIn("Mission=High_Event", env["ACT_TOPIC_CHANNELS"])
        self.assertIn("PlatformStatus=High_Periodic:1000", env["ACT_TOPIC_CHANNELS"])
        self.assertIn("PlatformDetailStatus=Low_Auto:1000", env["ACT_TOPIC_CHANNELS"])
        self.assertEqual(env["RS_FLOW_BYTES_PER_PERIOD"], "5000")
        self.assertEqual(env["RS_FLOW_PERIOD_NANOSEC"], "10000000")
        self.assertEqual(env["ACT_LOG_CATEGORIES"], "user=STATUS_LOCAL")
        self.assertEqual(env["ACT_LOG_PRINT_FORMAT"], "TIMESTAMPED")

    def test_low_bandwidth_scales_period_above_1024_bytes(self):
        bpp, sec, ns = compute_flow_bucket(256_000)
        self.assertEqual(bpp, 1024)
        self.assertEqual(sec, 0)
        self.assertEqual(ns, 32_000_000)

    def test_rejects_invalid_channel_and_event_rate_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_ch = Path(tmp) / "bad_ch.yaml"
            bad_ch.write_text("topics:\n  Foo: { channel: Invalid_Chan }\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_system_config_env(bad_ch)

            bad_sep = Path(tmp) / "bad_sep.yaml"
            bad_sep.write_text(
                "topics:\n  Mission: { channel: High_Event, min_separation_ms: 500 }\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_system_config_env(bad_sep)

            bad_log = Path(tmp) / "bad_log.yaml"
            bad_log.write_text(
                "topics:\n  Foo: { channel: Auto }\nlogging:\n  categories:\n    bogus: WARNING\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_system_config_env(bad_log)


if __name__ == "__main__":
    unittest.main()
