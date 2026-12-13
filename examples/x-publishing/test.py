#!/usr/bin/env python3
"""Synthetic-only receipt comparator regressions."""
import copy
import json
import unittest
from pathlib import Path

from verify import compare

HERE = Path(__file__).resolve().parent


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.intent = json.loads((HERE / "fixtures/intent.json").read_text())
        self.snapshot = json.loads((HERE / "fixtures/snapshot.json").read_text())

    def check(self, verdict):
        out = compare(self.intent, self.snapshot)
        self.assertEqual(out["verdict"], verdict, out)
        self.assertEqual(out["scope"], "offline_record_comparison")
        if verdict != "MATCH":
            self.assertNotIn("schedule_id", out)

    def test_exact(self):
        self.check("MATCH")

    def test_timezone_equivalence(self):
        self.snapshot["records"][0]["scheduled_at"] = "2030-01-02T02:00:00Z"
        self.check("MATCH")

    def test_quote_host_and_handle_equivalence(self):
        self.snapshot["records"][0]["quote_url"] = "https://twitter.com/Example_Author/status/12345?s=20"
        self.check("MATCH")

    def test_original(self):
        self.intent["quote_url"] = None
        self.snapshot["records"][0]["quote_url"] = None
        self.check("MATCH")

    def test_other_body_unknown(self):
        self.snapshot["records"][0]["text"] = self.intent["text"] + " extra"
        self.check("UNKNOWN")

    def test_trailing_space_unknown(self):
        self.snapshot["records"][0]["text"] += " "
        self.check("UNKNOWN")

    def test_wrong_source(self):
        self.snapshot["records"][0]["quote_url"] += "6"
        self.check("BLOCK")

    def test_bad_host(self):
        self.snapshot["records"][0]["quote_url"] = "https://x.com.example/example_author/status/12345"
        self.check("BLOCK")

    def test_wrong_account(self):
        self.snapshot["records"][0]["account"] = "other_writer"
        self.check("BLOCK")

    def test_wrong_time(self):
        self.snapshot["records"][0]["scheduled_at"] = "2030-01-02T10:01:00+08:00"
        self.check("BLOCK")

    def test_naive_time(self):
        self.snapshot["records"][0]["scheduled_at"] = "2030-01-02T10:00:00"
        self.check("BLOCK")

    def test_extra_media(self):
        self.snapshot["records"][0]["media_count"] = 1
        self.check("BLOCK")

    def test_boolean_media_rejected(self):
        self.snapshot["records"][0]["media_count"] = False
        self.check("BLOCK")

    def test_duplicate_same_body(self):
        second = copy.deepcopy(self.snapshot["records"][0])
        second["schedule_id"] = "67891"
        self.snapshot["records"].append(second)
        self.check("BLOCK")

    def test_duplicate_id(self):
        self.snapshot["records"].append(copy.deepcopy(self.snapshot["records"][0]))
        self.check("BLOCK")

    def test_stale_readback(self):
        self.snapshot["observed_at"] = "2030-01-01T08:59:59+08:00"
        self.check("BLOCK")

    def test_incomplete(self):
        self.snapshot["complete"] = False
        self.check("BLOCK")

    def test_empty(self):
        self.snapshot["records"] = []
        self.check("UNKNOWN")

    def test_published_is_not_scheduled(self):
        self.snapshot["records"][0]["state"] = "published"
        self.check("BLOCK")

    def test_missing_actual_field(self):
        del self.snapshot["records"][0]["quote_url"]
        self.check("BLOCK")

    def test_invalid_id(self):
        self.snapshot["records"][0]["schedule_id"] = ""
        self.check("BLOCK")


if __name__ == "__main__":
    unittest.main()
