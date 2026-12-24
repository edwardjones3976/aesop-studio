# Changelog

All notable changes to this repository are documented here. The server uses calendar versioning tied to `main`; entries below seed from work landed on **2026-10-26**.

## 2026-10-26

- **Reference studies (R-1):** Serialize study finishes per project; no duplicate plan steps (`9a29f04`).
- **Launch:** Exclusive port claim, fall-forward when busy, real server PID in data dir; `start.ps1` / `open.ps1` / `stop.ps1` and `scripts/studio-common.ps1`; login app probes `Server: AesopStudio` (`34c5095`).
- **Repo tidy:** Scratch moved to git-ignored `.scratch/`; Foreman work orders (`1cf4040`).
- **Perplexity:** Metered Orchestrator chat route and Researcher Search upgrade (`6c99527`); key smoke test and access work order (`68184ec`, `1d4070f`).
- **Tests:** Launch-port fall-forward test hardened for adjacent free ports (`2d21fb5`).
- **Docs:** Full project briefing for contributors (`6b841b6` on branch `cursor/repo-e2e-20261026`).

## Unreleased

- **Local Brain:** A new page shows the seven local agents, their certificates, waiting approvals and T7's conduct record (`GET /api/local-brain`), and `local-brain` is a chat provider: the front door only, no tools or files, model loaded for each answer and unloaded after it. Local Brain's own client runs in a separate process, so its tokens never enter Studio.
- **Sign out:** A top-bar button and a command-palette entry end the Studio sign-in (`POST /api/signout`) in every tab. Running tasks go on. The next sign-in needs a fresh one-time link from Studio's shortcut.
- **Saving an answer after a lost reply:** Saving the same answer again keeps one copy. If the reply is lost, the button changes to "Check save" and asks the server first.
- **Chat Stop button:** The composer's Send button turns into a red Stop while a provider is working on an answer; it calls the new `POST /api/projects/{pid}/conversations/{cid}/stop`, which cancels every in-flight answer's task (following an automatic retry to the live one), and the message resolves as cancelled. Stop during the automatic transient-error retry back-off (or while the retry is being created) suppresses or cancels the successor instead of restarting the provider. While a send is being dispatched the button stays disabled even if an answer is pending. POSIX CLI provider processes now start in their own session so Stop's process-group kill actually reaches them (it silently did nothing on Linux/macOS before).
- **Evidence leads with usage tracking and reset estimates:** New `aesop_studio/usage.py` and `usage` block in `/api/evidence`: per usable route (and per model when the task or model-quota record names one) shows used, remaining when a limit exists, reset as local clock time plus time left (reported by Studio's per-model quota record, otherwise an estimate from the monthly ledger window, labelled as such) and an "at this pace" forecast. Counts are local runs/spend, not account allowance. Metered routes stay off until a limit or permit exists; no provider CLI or credential is touched. Acceptance matrix, task outcomes, latency, workflow and backup/restore move into a collapsed "More evidence" section; data and APIs unchanged. Behaviour adapted from the documented AI-quota cards of the MIT-licensed PhoneBox (no code copied). New `tests/test_usage.py`.
- **Prompt shaper surfaced:** Top-bar **Prompt** button (works with no project), command-palette "Shape a prompt" and "Enhance the composer prompt", and an **Enhance** button in the Chat composer wired to `POST /api/projects/{pid}/prompt-generator/enhance` (included/local/simulated routes only, never metered). New project-less `POST /api/prompt-generator` builds the offline scaffold; the result dialog offers Copy, Enhance and Use in Chat.
- **Provider routes grid cleanup (owner, 2026-12-02):** The Sonar chat card "Perplexity" is removed from the program (probe, DISPLAY routing, chat/dispatch, lane route claim, tests; the Researcher's Perplexity Search backend and the key lookup stay). Codex API and Perplexity Orchestrator are retired indefinitely: still probed and returned by `/api/routes` with `hidden: true`, never drawn in the Provider routes grid, and their ledger/history are untouched. Route snapshots stored by older builds are filtered on read (removed or unregistered ids dropped from the view; the stored row is never deleted). Z.ai and Grok remain gone (AS-24). New `tests/test_retired_route_cards.py`.
- **Z.ai / Grok lanes removed (AS-24):** Owner retired both subscription CLI lanes indefinitely. Dropped from probe, Verify, Roundtable discovery, UI fallbacks, budgets, and docs; leftover `*.dpapi` / `verify:*` names stay archived (never opened or deleted). AS-23 multi-lane send-fallback extension canceled.
- **Send-time per-model quota fallback:** Chat/dispatch for multi-model CLI routes (Antigravity) uses the same `MODEL_PREFERENCES` / catalog / `record_model_quota` path as Verify (WO-20261027-002). On 429/RESOURCE_EXHAUSTED, Supervisor tries the next eligible model in-task, records `model_in_use` / `models_exhausted` on the task checkpoint, and parks `UNAVAILABLE` only when every eligible model fails; auth/timeouts do not advance. See `AGENTS.md` quota rule.
- **Launch port CI:** Windows port-claim test probes with `SO_EXCLUSIVEADDRUSE` and falls forward past Hyper-V/HTTP.sys excluded neighbours (fixes `test_busy_port_moves_to_the_next_free_one` flake on windows-latest). Probe/`make_server` attempts stay within TCP 65535; deterministic held-port test covers fall-forward regressions.
- **Arena Run both (free routes):** Dual-lane dispatch for included/local/simulated lanes via existing chat APIs (`POST /api/projects/{pid}/arena/run`). Metered lanes refused with no ledger reserve; UI enables the button only when both lanes are eligible; Stop cancels both tasks (pending dispatch via `cancelPending`, honors `cancel_signalled`, keeps Run both off until cancels finish); tab remount preserves/resumes an in-flight run per project; poll follows `retried_as`, serializes ticks (`pollBusy`), and does not treat HTTP poll errors as task failure; partial second-lane send failure cancels the first task. See `docs/arena-compare.md`.
- **Arena Copilot fixes:** Metered/`READY_METERED_DISABLED` routes are not reported as free; they are selectable for estimate comparison; cost and demo fetches ignore stale responses (`costGen` / `viewGen`).
- **Arena compare tab:** Left-rail **Arena** workspace with dual lanes, per-lane provider pickers, cost estimates (`/api/arena/*`), and four interactive demo fixtures (Alpine, Lost Valley, Deep Time, Optical). See `docs/arena-compare.md`.

## Unreleased (prior branches)

- **testrun:** Prefer `python3` on PATH when `python` is absent (Linux offline suite).
- **Prompt generator:** Offline idea → structured prompt scaffolds (modes, ready/reusable, variables, Studio route hints) via Chat “Shape prompt”; optional enhance on included/local/simulated chat routes only (`aesop_studio/prompt_generator.py`).
- GitHub Actions CI (Windows + Ubuntu, Python 3.11/3.12/3.14).
- Contributing, security, issue/PR templates, `CODEOWNERS`, editor and line-ending hygiene.
- `LICENSE` (all rights reserved) and `docs/REPO-SETTINGS.md` per Foreman ruling.
- Test fixes: Windows-only port-claim tests, CI retries for flaky roundtable live tests, browser guard test without a local `.venv`.
