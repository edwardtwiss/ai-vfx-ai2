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

    def test_deepseek_cost_offpeak_and_peak(self):
        from datetime import datetime, timezone
        usage = {"prompt_tokens": 1_000_000, "prompt_cache_hit_tokens": 500_000, "completion_tokens": 500_000}
        offpeak = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)  # Thursday 12:00 UTC
        peak = datetime(2026, 12, 10, 2, 0, tzinfo=timezone.utc)      # Thursday 02:00 UTC
        c_off = delegate._deepseek_cost("deepseek-flash", usage, offpeak)
        c_peak = delegate._deepseek_cost("deepseek-flash", usage, peak)
        self.assertAlmostEqual(c_off, 0.3765, places=6)
        self.assertAlmostEqual(c_peak, 0.753, places=6)

    def test_find_opencode_prefers_desktop_cli(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.dict("os.environ", {"APPDATA": t}):
            exe = Path(t) / "ai.opencode.desktop" / "cli" / "2.4.6-x64" / "opencode-cli.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"")
            self.assertEqual(delegate._find_opencode(), str(exe))

    def test_routing_precedence_and_agy_sandbox_command(self):
        import routing
        with tempfile.TemporaryDirectory() as t:
            rp = Path(t) / "routing.json"
            rp.write_text(json.dumps({"front_desk": "openrouter:x/y", "escalation": "opus"}), encoding="utf-8")
            table = routing.load_routing(rp)
            merged = routing.apply_routing({"default_model": "explicit", "claude_model": "sonnet"}, {"default_model": "explicit"}, table)
            self.assertEqual(merged["default_model"], "explicit")
            self.assertEqual(merged["claude_model"], "opus")
            from_routing = routing.apply_routing({"default_model": "d", "claude_model": "sonnet"}, {}, table)
            self.assertEqual(from_routing["default_model"], "openrouter:x/y")
        cmd, stdin_data, _ = delegate.build_code_command("agy", "agy.exe", Path("C:/AI-VFX/work/t"), "check logs", "", 120)
        self.assertIn("--sandbox", cmd)
        self.assertIn("--mode", cmd)
        self.assertEqual(cmd[cmd.index("--mode") + 1], "plan")
        self.assertNotIn("--dangerously-skip-permissions", cmd)
        self.assertIsNone(stdin_data)

    def test_farm_tools_sanitizes_output(self):
        import farm_tools
        sample = '[{"Node":"ROME2D16-2T","Method":"Redfish 192.168.0.123","Power":"Off","SSH":false,"Worker":"Offline","ExtraSecret":"nope"}]'
        fake = FakeProc(sample)
        with mock.patch("pathlib.Path.is_file", return_value=True), \
             mock.patch("farm_tools.subprocess.run", return_value=fake):
            out = farm_tools._read_power_status()
        self.assertTrue(out["ok"])
        self.assertEqual(out["nodes"][0]["node"], "ROME2D16-2T")
        self.assertNotIn("ExtraSecret", out["nodes"][0])

    def test_opencode_uses_standalone_and_flash_fallback(self):
        cmd, stdin_data, used = delegate.build_code_command("opencode", "opencode-cli.exe", Path("C:/AI-VFX/work/t"), "fix bug", "", 120)
        self.assertIn("--standalone", cmd)
        self.assertEqual(used, "deepseek/deepseek-flash")
        self.assertEqual(stdin_data, "")

    def test_ask_agy_runs_sandboxed_and_logs(self):
        with tempfile.TemporaryDirectory() as t, \
             mock.patch.object(claude_bridge, "AGY_RUN_LOG", Path(t) / "agy.jsonl"), \
             mock.patch.object(claude_bridge, "AGY_DIR", Path(t) / "agy_dir"), \
             mock.patch("claude_bridge.shutil.which", return_value="agy.exe"):
            seen = {}

            def runner(cmd, **kw):
                seen.update(kw, cmd=cmd)
                return FakeProc("All clear.")

            res = claude_bridge.ask_agy("check logs", "how are logs?", {}, runner=runner)
        self.assertEqual(res, {"ok": True, "model": "gemini-4-hydrogen-high", "text": "All clear."})
        self.assertIn("--sandbox", seen["cmd"])
        self.assertEqual(seen["cmd"][seen["cmd"].index("--mode") + 1], "plan")
        self.assertEqual(seen["input"], "")

    def test_ask_agy_usage_mode_runs_usage_subcommand_only(self):
        with tempfile.TemporaryDirectory() as t, \
             mock.patch.object(claude_bridge, "AGY_RUN_LOG", Path(t) / "agy.jsonl"), \
             mock.patch.object(claude_bridge, "AGY_DIR", Path(t) / "agy_dir"), \
             mock.patch("claude_bridge.shutil.which", return_value="agy.exe"):
            seen = {}

            def runner(cmd, **kw):
                seen.update(kw, cmd=cmd)
                return FakeProc("Quota: 40% used")

            res = claude_bridge.ask_agy("quota please", "how much quota left?", {}, mode="usage", runner=runner)
        self.assertEqual(seen["cmd"], ["agy.exe", "usage"])
        self.assertTrue(res["ok"])
        self.assertIn("Quota: 40% used", res["text"])

    def test_agy_tool_offers_usage_mode(self):
        self.assertIn("usage", claude_bridge.AGY_TOOL["function"]["parameters"]["properties"]["mode"]["enum"])


if __name__ == "__main__":
    unittest.main()
