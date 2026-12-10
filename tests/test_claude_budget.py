import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude_bridge  # noqa: E402


class FakeProc:
    def __init__(self, stdout, returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, "", returncode


class ClaudeBudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        for name, val in (("RUN_LOG", d / "runs.jsonl"), ("CLAUDE_DIR", d / "claude"),
                          ("PAUSE_FILE", d / "paused.txt")):
            p = mock.patch.object(claude_bridge, name, val)
            p.start(); self.addCleanup(p.stop)
        self.c = claude_bridge.config({})

    def _write(self, at, usd=0.0):
        with claude_bridge.RUN_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": at, "ok": True, "api_equiv_usd": usd}) + "\n")

    def test_reset_is_friday_0600_utc(self):
        thu = datetime(2026, 12, 10, 17, 0, tzinfo=timezone.utc)   # Fri 06:00 NZDT
        self.assertEqual(claude_bridge.last_reset(self.c, thu), datetime(2026, 12, 4, 6, tzinfo=timezone.utc))
        self.assertEqual(claude_bridge.next_reset(self.c, thu), datetime(2026, 12, 11, 6, tzinfo=timezone.utc))
        fri_after = datetime(2026, 12, 11, 6, 0, 1, tzinfo=timezone.utc)
        self.assertEqual(claude_bridge.last_reset(self.c, fri_after), datetime(2026, 12, 11, 6, tzinfo=timezone.utc))

    def test_only_runs_since_reset_count(self):
        now = datetime(2026, 12, 10, 17, 0, tzinfo=timezone.utc)
        self._write("2026-12-03T10:00:00+00:00", 5.0)   # previous week
        self._write("2026-12-05T10:00:00+00:00", 1.25)
        self._write("2026-12-09T10:00:00+00:00", 0.75)
        self.assertEqual(claude_bridge._week_usage(self.c, now), (2, 2.0))

    def test_weekly_run_cap_blocks_without_running(self):
        c = claude_bridge.config({"claude_weekly_runs_limit": 2, "claude_daily_runs_limit": 99})
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._write(now); self._write(now)
        called = []
        res = claude_bridge.ask_claude("b", "u", c, runner=lambda *a, **k: called.append(1))
        self.assertFalse(res["ok"])
        self.assertIn("weekly Claude budget", res["text"])
        self.assertEqual(called, [])

    def test_weekly_usd_cap_blocks(self):
        c = claude_bridge.config({"claude_weekly_api_equiv_usd_limit": 1.0, "claude_daily_runs_limit": 99})
        self._write(datetime.now(timezone.utc).isoformat(timespec="seconds"), 1.5)
        self.assertIn("weekly Claude budget", claude_bridge.budget_block(c))

    def test_pause_until_reset_then_resume(self):
        until = claude_bridge.pause(self.c)
        self.assertEqual(until, claude_bridge.next_reset(self.c))
        called = []
        res = claude_bridge.ask_claude("b", "u", {}, runner=lambda *a, **k: called.append(1))
        self.assertFalse(res["ok"])
        self.assertIn("paused", res["text"])
        self.assertEqual(called, [])
        claude_bridge.resume()
        res = claude_bridge.ask_claude("b", "u", {}, runner=lambda *a, **k: FakeProc(json.dumps({"result": "ok"})))
        self.assertTrue(res["ok"])

    def test_expired_pause_is_ignored(self):
        claude_bridge.PAUSE_FILE.write_text("2020-01-01T00:00:00+00:00")
        self.assertIsNone(claude_bridge.paused_until())
        self.assertIsNone(claude_bridge.budget_block(self.c))


if __name__ == "__main__":
    unittest.main()
