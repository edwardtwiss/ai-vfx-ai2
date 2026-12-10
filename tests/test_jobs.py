import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import jobs  # noqa: E402

FORBIDDEN = ("--dangerously-skip-permissions", "bypassPermissions", "danger-full-access", "--yolo", "--auto")


class FolderAndCommandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "AI-VFX"
        (self.root / "gateway" / "x").mkdir(parents=True)
        (self.root / "proj").mkdir()
        self.cfg = {"job_roots": [str(self.root)], "job_deny": [str(self.root / "gateway")]}

    def tearDown(self):
        self.tmp.cleanup()

    def test_folder_rules(self):
        self.assertEqual(jobs.check_folder(str(self.root / "proj"), self.cfg), os.path.realpath(self.root / "proj"))
        for bad in (str(self.root / ".." ), str(self.root / "proj" / ".." / ".." ), str(self.root / "gateway"),
                    str(self.root / "gateway" / "x"), str(self.root / "missing"), "", "C:\\Windows"):
            with self.assertRaises(ValueError, msg=bad):
                jobs.check_folder(bad, self.cfg)
        # A junction inside the root that points outside it must be rejected by realpath.
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        link = self.root / "proj" / "escape"
        if subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True).returncode == 0:
            with self.assertRaises(ValueError):
                jobs.check_folder(str(link), self.cfg)

    def test_build_command_has_no_bypass_flags(self):
        folder = str(self.root / "proj")
        for agent in jobs.AGENTS:
            cmd = jobs.build_command(agent, folder, {})
            joined = " ".join(cmd)
            for bad in FORBIDDEN:
                self.assertNotIn(bad, joined, agent)
            if agent == "codex":
                self.assertIn("workspace-write", cmd)
                self.assertEqual(cmd[cmd.index("-C") + 1], folder)
            else:
                self.assertNotIn(folder, cmd, agent)
        self.assertIn("accept-edits", jobs.build_command("agy", folder, {}))
        self.assertIn("--sandbox", jobs.build_command("agy", folder, {}))
        self.assertIn("acceptEdits", jobs.build_command("claude", folder, {}))
        with self.assertRaises(ValueError):
            jobs.build_command("bash", folder, {})

    def test_env_strips_keys(self):
        os.environ["SOME_API_KEY"] = "x"
        os.environ["GH_TOKEN"] = "y"
        try:
            for agent in jobs.AGENTS:
                env = jobs.job_env(agent)
                self.assertNotIn("SOME_API_KEY", env)
                self.assertNotIn("GH_TOKEN", env)
                if agent != "opencode":
                    self.assertNotIn("DEEPSEEK_API_KEY", env)
                    self.assertNotIn("OPENROUTER_API_KEY", env)
        finally:
            del os.environ["SOME_API_KEY"], os.environ["GH_TOKEN"]

    def test_summary_extraction(self):
        lines = ['{"type":"item.completed","item":{"type":"agent_message","text":"codex done"}}',
                 'noise', '{"type":"result","result":"claude done"}']
        self.assertEqual(jobs.extract_summary(lines), "claude done")
        self.assertEqual(jobs.extract_summary(lines[:2]), "codex done")
        self.assertIn("plain tail", jobs.extract_summary(["plain tail"]))


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "proj").mkdir()
        self.store = jobs.JobStore(self.dir / "jobs.sqlite3", self.dir / "logs")
        self.cfg = {"job_roots": [str(self.dir)], "job_deny": [], "job_timeout_min": 1, "job_concurrency": 1}
        self.finished = []

    def tearDown(self):
        self.runner.stop()
        self.tmp.cleanup()

    def make_runner(self, script):
        def launcher(cmd, **kw):  # stand-in for the agent CLI: runs a small python script
            return subprocess.Popen([sys.executable, "-c", script], **kw)
        self.runner = jobs.JobRunner(self.store, lambda: self.cfg, self.finished.append, launcher=launcher, poll_s=0.1)
        self.runner.start()

    def wait_status(self, jid, statuses, timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            j = self.store.get(jid)
            if j["status"] in statuses:
                return j
            time.sleep(0.1)
        self.fail(f"job stayed {self.store.get(jid)['status']}")

    def test_proposed_job_does_not_run_until_approved(self):
        self.make_runner('import sys; sys.stdin.read(); print(\'{"type":"result","result":"ok"}\')')
        j = self.store.create(None, "codex", str(self.dir / "proj"), "do it", "model")
        time.sleep(0.5)
        self.assertEqual(self.store.get(j["id"])["status"], "proposed")
        self.assertTrue(self.store.transition(j["id"], "proposed", "approved", approved_by="me"))
        done = self.wait_status(j["id"], {"done"})
        self.assertEqual(done["summary"], "ok")
        self.assertEqual(self.finished[-1]["id"], j["id"])
        self.assertFalse(self.store.transition(j["id"], "proposed", "approved"))

    def test_prompt_goes_on_stdin_with_preamble(self):
        self.make_runner('import sys,json; t=sys.stdin.read(); print(json.dumps({"type":"result","result":t}))')
        j = self.store.create(None, "claude", str(self.dir / "proj"), "GOAL-XYZ", "me")
        self.store.transition(j["id"], "proposed", "approved")
        done = self.wait_status(j["id"], {"done"})
        self.assertIn("GOAL-XYZ", done["summary"])
        self.assertIn("Do not commit", done["summary"])

    def test_cancel_kills_child(self):
        self.make_runner('import time; time.sleep(60)')
        j = self.store.create(None, "opencode", str(self.dir / "proj"), "long", "me")
        self.store.transition(j["id"], "proposed", "approved")
        running = self.wait_status(j["id"], {"running"})
        time.sleep(0.5)
        pid = self.store.get(j["id"])["pid"]
        self.assertTrue(self.runner.cancel(j["id"]))
        self.wait_status(j["id"], {"cancelled"})
        time.sleep(0.5)
        alive = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout
        self.assertNotIn(str(pid), alive)

    def test_missing_cli_fails_cleanly(self):
        def launcher(cmd, **kw):
            raise FileNotFoundError("no such exe")
        self.runner = jobs.JobRunner(self.store, lambda: self.cfg, self.finished.append, launcher=launcher, poll_s=0.1)
        self.runner.start()
        j = self.store.create(None, "agy", str(self.dir / "proj"), "x", "me")
        self.store.transition(j["id"], "proposed", "approved")
        failed = self.wait_status(j["id"], {"failed"})
        self.assertIn("could not start", failed["summary"])

    def test_nonzero_exit_fails(self):
        self.make_runner('import sys; sys.stdin.read(); print("boom"); sys.exit(3)')
        j = self.store.create(None, "codex", str(self.dir / "proj"), "x", "me")
        self.store.transition(j["id"], "proposed", "approved")
        failed = self.wait_status(j["id"], {"failed"})
        self.assertEqual(failed["exit_code"], 3)

    def test_restart_marks_running_failed(self):
        self.runner = jobs.JobRunner(self.store, lambda: self.cfg, self.finished.append, poll_s=0.1)
        j = self.store.create(None, "codex", str(self.dir / "proj"), "x", "me")
        self.store.transition(j["id"], "proposed", "approved")
        self.store.transition(j["id"], "approved", "running")
        self.store.mark_interrupted()
        got = self.store.get(j["id"])
        self.assertEqual(got["status"], "failed")
        self.assertIn("interrupted", got["summary"])


if __name__ == "__main__":
    unittest.main()
