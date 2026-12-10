import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude_bridge  # noqa: E402
import delegate  # noqa: E402


class FakeProc:
    def __init__(self, stdout, returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, "", returncode


class ClaudeBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(claude_bridge, "RUN_LOG", Path(self.tmp.name) / "runs.jsonl")
        p.start(); self.addCleanup(p.stop)
        p2 = mock.patch.object(claude_bridge, "CLAUDE_DIR", Path(self.tmp.name) / "claude")
        p2.start(); self.addCleanup(p2.stop)

    def test_command_cannot_edit_and_only_runs_delegate(self):
        cmd = claude_bridge.build_command("claude", "sonnet", 40)
        allowed = cmd[cmd.index("--allowedTools") + 1:]
        self.assertNotIn("Edit", allowed)
        self.assertNotIn("Write", allowed)
        bash = [a for a in allowed if a.startswith("Bash(")]
        self.assertEqual(bash, [f"Bash({claude_bridge.PYTHON} {claude_bridge.DELEGATE}:*)"])
        self.assertIn("--strict-mcp-config", cmd)
        self.assertEqual(cmd[cmd.index("--model") + 1], "sonnet")

    def test_success_returns_result_and_logs_usage_not_prompt(self):
        out = json.dumps({"result": "Done.", "is_error": False, "num_turns": 3, "total_cost_usd": 0.12,
                          "usage": {"input_tokens": 10, "output_tokens": 20}})
        seen = {}

        def runner(cmd, **kw):
            seen.update(kw, cmd=cmd)
            return FakeProc(out)
        res = claude_bridge.ask_claude("secret-brief", "hello", {}, runner=runner)
        self.assertEqual(res, {"ok": True, "model": "sonnet", "text": "Done."})
        self.assertIn("secret-brief", seen["input"])
        log = claude_bridge.RUN_LOG.read_text()
        self.assertIn('"turns": 3', log)
        self.assertNotIn("secret-brief", log)

    def test_deep_effort_uses_deep_model(self):
        seen = {}

        def runner(cmd, **kw):
            seen["model"] = cmd[cmd.index("--model") + 1]
            return FakeProc(json.dumps({"result": "ok"}))
        claude_bridge.ask_claude("b", "u", {}, effort="deep", runner=runner)
        self.assertEqual(seen["model"], "opus")

    def test_daily_cap_blocks_without_running(self):
        for _ in range(2):
            claude_bridge._log({"ok": True})
        called = []
        res = claude_bridge.ask_claude("b", "u", {"claude_daily_runs_limit": 2}, runner=lambda *a, **k: called.append(1))
        self.assertFalse(res["ok"])
        self.assertEqual(called, [])

    def test_disabled_and_errors_never_raise(self):
        self.assertFalse(claude_bridge.ask_claude("b", "u", {"claude_escalation_enabled": False})["ok"])
        bad = claude_bridge.ask_claude("b", "u", {}, runner=lambda *a, **k: FakeProc("not json", 1))
        self.assertFalse(bad["ok"])

        def slow(*a, **k):
            raise subprocess.TimeoutExpired("claude", 1)
        self.assertFalse(claude_bridge.ask_claude("b", "u", {}, runner=slow)["ok"])


class DelegateTests(unittest.TestCase):
    def test_code_agents_confined_to_work_root(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.object(delegate, "WORK_ROOT", Path(t)):
            self.assertEqual(delegate.work_dir(str(Path(t) / "task1")), (Path(t) / "task1").resolve())
            with self.assertRaises(SystemExit):
                delegate.work_dir(str(Path(t).parent))
            with self.assertRaises(SystemExit):
                delegate.work_dir(str(Path(t) / ".." / "escape"))


if __name__ == "__main__":
    unittest.main()
