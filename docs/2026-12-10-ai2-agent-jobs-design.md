# AI2 agent jobs: design

**Date:** 2026-12-10. **Status:** proposed and awaiting user approval. **Decisions already made by the user:** the autonomy level is **A (approve once per job)**, and agents for now are Codex, Claude Code, OpenCode and Antigravity (`agy`). Writable folders: `C:\AI-VFX` (default, accepted by "continue").

## Why

The user wants work to *start* from the phone. When they talk to AI2, it should turn the request into a job for the right agent, run it to completion on GEM12, and report back with a notification, without the user copying prompts between apps or approving every command.

## Goals

1. A chat model in AI2 can **propose** a job: agent, folder, goal and acceptance check. The user can also create one by hand.
2. The proposal appears as a **job card** in 🔔. **One tap on Approve** starts it.
3. The job runs unattended in its folder, using each agent's own CLI login and sandbox. Progress streams to the card.
4. On finish, the result summary, changed files and a `git diff --stat` are posted into the conversation, with a push notification (this works with the phone locked, because AI2 owns these jobs).
5. Jobs can be cancelled from the phone. Several jobs can queue, and they run **one at a time** at first.

## Non-goals

- No farm, power, Deadline, SSH, router or credential actions from jobs.
- No changes to the gateway or its queue (Codex's cutover). The gateway's Codex dispatch stays as it is.
- No Antigravity *desktop* automation. Only the `agy` CLI.

## Anti-goals

- **A job that starts without a human tap.** Models may only propose.
- **A job that writes outside its approved folder**, or uses permission-bypass flags (`--dangerously-skip-permissions`, `bypassPermissions`, Codex `danger-full-access`).
- Secrets in job prompts, logs or the conversation.

## How each agent runs (the exact command lines are fixed in code, never built from model text)

| Agent | Command | Safety boundary |
|---|---|---|
| Codex | `codex exec -s workspace-write -C <folder> --json --skip-git-repo-check -` (prompt on stdin) | OS sandbox: writes only in `<folder>`, no network by default. Escalations are auto-declined in `exec` and come back in the result. |
| Claude Code | `claude -p --permission-mode acceptEdits --output-format stream-json --verbose` with cwd `<folder>` (prompt on stdin) | Edits are limited to the working directory. Shell commands not pre-allowed are denied and reported. |
| OpenCode | `opencode run --model <deepseek/deepseek-v4-pro by default> --format json` with cwd `<folder>` | OpenCode's permission profile. Access outside the folder asks, which means denied in `run`. |
| Antigravity | `agy -p --mode accept-edits --sandbox --output-format stream-json` with cwd `<folder>` | `--sandbox` terminal restrictions plus accept-edits only. |

- API keys are stripped from each job's environment except the ones that agent needs (OpenCode: `DEEPSEEK_API_KEY`, `OPENROUTER_API_KEY`).
- Every prompt is wrapped in a fixed preamble: the folder boundary, "no farm, network or credential actions", "commit nothing; leave changes for review", and "end with a summary of changes and how you verified them".
- **Folder rule:** the folder must resolve (realpath) inside an allowed root (`job_roots`, default `["C:\\AI-VFX"]`) and outside a deny list (`job_deny`, default `["C:\\AI-VFX\\gateway", "C:\\AI-VFX\\ai2\\data"]`).

## Approaches considered

| | Approach | Trade-off |
|---|---|---|
| **A (chosen)** | AI2 owns a small job runner (`jobs.py`) that launches the four CLIs headless | Works for all four agents today, with background push and no gateway changes. It's a second queue next to the gateway's Codex-only one. |
| B | Extend the gateway's task queue to more agents | Only one queue, but the gateway is under cutover, its queue is Codex-only, and it's restricted to `gateway\workspace`. Revisit later as a merge. |
| C | Drive each agent's own remote feature (Codex Remote, Claude RC, `agy remote-control`) | Uses each vendor's app, not AI2. Four separate UIs is the problem we're solving. |

## Design

- **Storage:** a `jobs` table (`id, conversation_id, agent, folder, goal, status, proposed_by, approved_by, created_at, started_at, ended_at, exit_code, summary, pid`). Statuses: `proposed → approved → running → done | failed | cancelled | rejected`. The log goes to `data\jobs\<id>.log` (bounded at 2 MB).
- **Runner:** one background thread with concurrency 1 (`job_concurrency`) and a timeout per job (`job_timeout_min`, default 60). Cancel kills the process tree. A restart marks `running` jobs `failed (interrupted)`.
- **Proposing:** AI2's chat models get one local tool, `propose_job(agent, folder, goal)`, when *Allow gateway tools* is on. It only inserts `proposed`. There's also a "New job" form in 🔔.
- **Approving:** `POST /api/jobs/<id>/approve|reject|cancel`, with AI2's existing human auth and `X-AI2-Request`. It's never reachable from model tools.
- **Progress:** `GET /api/jobs` and `GET /api/jobs/<id>` (the last 200 log lines, parsed from each CLI's JSON events into readable lines).
- **Reporting:** on finish, an assistant message in the originating conversation (the summary plus `git diff --stat` when the folder is a git repo) and a push notification with `important=True` for `failed`. Reporting level 2 also announces `awaiting approval` and `done/failed` while the app is open.
- **Agent identity:** each job records the agent version, and the card shows it.

## Testing

- **Unit tests:** folder rules (traversal, deny list, symlink realpath); a model can only propose (the tool path can't approve); state transitions; cancel kills the child; command lines contain no bypass flags; the environment strips keys.
- **Live:** one tiny job per agent in a scratch folder `C:\AI-VFX\sandbox\job-test` ("create hello.txt containing the agent name"). Verify the file, result message and notification. Then test cancel on a long job.
- **Phone:** propose by chat → approve in 🔔 → push on completion.

## API keys

None new. Codex uses your ChatGPT login, Claude Code your Claude login (subscription usage), OpenCode the DeepSeek and OpenRouter env keys, and `agy` your Google login. Run `agy usage` to check its quota.

## Left to the builder

Card layout, log event parsing per CLI, and the wording of the preamble within the rules above.
