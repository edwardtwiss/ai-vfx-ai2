# AI2 agent jobs: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Chat-proposed, one-tap-approved jobs run headless by Codex, Claude Code, OpenCode or Antigravity in an allowed folder, with results posted back to the conversation and push.

**Architecture:** A new `jobs.py` holds the folder rules, fixed per-agent command lines, the SQLite job table and a single runner thread. `ai2_server.py` adds `/api/jobs*` routes (human auth only) and a model-only `propose_job` tool. The UI adds job cards to 🔔.

**Tech Stack:** Python 3.13 stdlib (`subprocess`, `sqlite3`, `threading`), unittest, vanilla JS.

**Spec:** `C:\AI-VFX\ai2\docs\2026-12-10-ai2-agent-jobs-design.md`

## Global Constraints

- Statuses: `proposed → approved → running → done | failed | cancelled | rejected`. Only `/api/jobs/<id>/approve` (human auth plus `X-AI2-Request: 1`) moves `proposed → approved`.
- Command lines exactly as in the spec table. Forbidden anywhere: `--dangerously-skip-permissions`, `bypassPermissions`, `danger-full-access`, `--yolo`, `--auto`.
- The prompt goes on **stdin**, never argv. The folder is the process cwd (Codex also gets `-C`).
- Folder: `realpath` inside a `job_roots` entry (default `["C:\\AI-VFX"]`) and not inside any `job_deny` entry (default `["C:\\AI-VFX\\gateway", "C:\\AI-VFX\\ai2\\data"]`), and it must exist as a directory.
- Environment: copy `os.environ` minus every name matching `*_API_KEY|*_TOKEN|*SECRET*`, then add back `DEEPSEEK_API_KEY` and `OPENROUTER_API_KEY` for OpenCode only (read from the user environment).
- `job_concurrency` 1, `job_timeout_min` 60, a 2 MB log cap, and a goal of at most 8000 chars.
- The preamble (prepended to the goal): "You are working unattended for the GEM12 AI-VFX hub. Work only inside {folder}. Do not touch the render farm, Deadline, power, network settings, SSH or credentials. Do not commit or push. When done, end with a short summary of what you changed and how you verified it."

## Review Focus

1. **A model tries to approve its own job** (tool output says "approve"). Expectation: impossible, because the tool path has no approve. Test: `test_tool_can_only_propose`.
2. **A folder escape:** `C:\AI-VFX\..\Windows`, `C:\AI-VFX\gateway\x`, a junction out of the root. Expectation: rejected. Test: `test_folder_rules`.
3. **AI2 restarts mid-job.** Expectation: the job becomes `failed` with "interrupted", and it isn't relaunched. Test: `test_restart_marks_running_failed`.
4. **Cancel during a run.** Expectation: the child tree is killed and the status is `cancelled`. Test: `test_cancel_kills_child` (the child is a `python -c "sleep"` stand-in).
5. **An agent CLI is missing or exits non-zero.** Expectation: `failed` with the error tail in the summary. Test: `test_missing_cli_fails_cleanly`.

---

### Task 1: `jobs.py` core (Claude)

**Files:** Create `ai2/jobs.py` and `ai2/tests/test_jobs.py`.

**Interfaces (Produces):**
- `AGENTS: dict[str, dict]` with keys `codex, claude, opencode, agy`, each holding `{"label", "exe"}`.
- `check_folder(folder: str, cfg: dict) -> str` (the normalised realpath; raises `ValueError`).
- `build_command(agent: str, folder: str, cfg: dict) -> list[str]`.
- `job_env(agent: str) -> dict[str, str]`.
- `class JobStore(path)` with `.create(conversation_id, agent, folder, goal, proposed_by) -> dict`, `.get(id)`, `.list(limit=30)`, `.set(id, **fields)`, `.transition(id, from_status, to_status, **fields) -> bool` (atomic compare-and-set), and `.mark_interrupted()`.
- `class JobRunner(store, cfg_loader, on_finish: Callable[[dict], None], launcher=subprocess.Popen)` with `.start()`, `.cancel(id) -> bool` and `.log_tail(id, lines=200) -> list[str]`.

- [ ] Write the Review Focus tests 2–5, plus `test_build_command_has_no_bypass_flags` (for each agent: no forbidden token, and the folder is not in argv except Codex `-C`) and `test_env_strips_keys`.
- [ ] Run them and expect failures.
- [ ] Implement. The runner polls the store every 2 s for `approved`, transitions it to `running`, launches with `creationflags=CREATE_NEW_PROCESS_GROUP`, writes the prompt to stdin, appends stdout/stderr to the log (with the cap), enforces the timeout, and on exit sets `done`/`failed` with `summary` = the last assistant text parsed from JSON events (falling back to the last 40 log lines). Cancel uses `taskkill /T /F /PID`.
- [ ] Run the tests and expect them to pass. Commit with `feat: agent job core`.

### Task 2: Server routes and the propose tool (Claude)

**Files:** Modify `ai2/ai2_server.py` and add tests to `ai2/tests/test_jobs.py`.

**Interfaces (Consumes):** Task 1. **(Produces):**
- `GET /api/jobs` returns `{"jobs":[...], "agents":{name: {"label","available": bool}}, "roots":[...]}`.
- `GET /api/jobs/<id>` returns the job plus `"log": [...]`.
- `POST /api/jobs` `{agent, folder, goal, conversation_id?}` creates a `proposed` job.
- `POST /api/jobs/<id>/(approve|reject|cancel)`.
- Local tool `propose_job` (added to the tool list only when orchestration is on), handled inside `answer()` before the MCP call.

- [ ] Tests: `test_tool_can_only_propose` (FakeModels calls `propose_job` and the job is `proposed`, not `approved`); `test_approve_requires_human_headers`; and `test_on_finish_posts_message_and_push`.
- [ ] Implement. `on_finish` adds an assistant message in the job's conversation (`**Job <agent> <status>**` plus the summary plus `git diff --stat` if `<folder>\.git` exists) and calls `notifier.notify(..., important=status!="done")`. `make_server` starts the runner (tests inject a fake launcher). Report the job id in the propose tool's result.
- [ ] Run all tests. Commit with `feat: job routes and propose_job tool`.

### Task 3: Job cards UI (DeepSeek via OpenCode, Claude reviews)

**Files:** Modify `ai2/static/index.html`.

- [ ] Job cards in 🔔 above the gateway items. A `proposed` card has Approve and Reject. `running` shows the last 6 log lines, elapsed time and Cancel. `done`/`failed` shows the summary and is collapsible. The bell count includes `proposed` jobs.
- [ ] A "New job" form in the panel: agent select (unavailable agents disabled), folder (prefilled with `C:\AI-VFX\sandbox`), goal textarea, and Propose.
- [ ] Poll `/api/jobs` alongside `gwPoll`, and feed job events into `reportChanges()` (`proposed` → `awaiting_approval`, `done` → `completed`, `failed` → `failed`).
- [ ] Syntax check (`node --check` on the extracted script). Commit with `feat: job cards`.

### Task 4: Live verification (Claude)

- [ ] Create `C:\AI-VFX\sandbox\job-test`. For each agent, propose and approve "Create hello-<agent>.txt containing the word <agent>". Expect the file, a `done` card and a result message.
- [ ] Start a long job, cancel it, and expect `cancelled` with the process gone.
- [ ] Restart AI2 (scripts), then update README and the takeover report. Commit with `docs: agent jobs`.
