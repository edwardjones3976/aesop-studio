# <img src="static/aesop.svg" width="36" height="36" alt="" align="absmiddle"> Aesop Studio

[![CI](https://github.com/edwardjones3976/aesop-studio/actions/workflows/ci.yml/badge.svg)](https://github.com/edwardjones3976/aesop-studio/actions/workflows/ci.yml)

A personal, local-first browser workspace for AI projects on Windows. Open a project, choose its provider, attach files, chat or run a supervised agent task, inspect and save the results, then close and resume later.

## Quick start

```powershell
git clone https://github.com/edwardjones3976/aesop-studio.git
cd aesop-studio
.\start.ps1    # binds 127.0.0.1:8765 or the next free port; opens the one-time sign-in link
```

`.\open.ps1` opens a fresh sign-in link when Studio is already running. `.\stop.ps1` stops the server started by `start.ps1`. Data stays in `%LOCALAPPDATA%\AesopStudio`.

## Architecture

Python **stdlib-only** server (`aesop_studio/`), vanilla JS UI (`static/`), loopback auth, supervised agent tasks, research, and evidence. Full map, process, and open work: **`docs/PROJECT-BRIEFING-20261026.md`**.

**Browser:** `main` ships browser **v1** (Playwright over a separate Chrome profile). **Browser v2** (MV3 extension in your normal Chrome profile, DOM-first agent) lives on branch `codex/browser-v2-antigravity` until repair 4 lands.

- **Chat & Model Lab:** project conversations through every **usable** in-app route (Codex, Claude Code, Cursor and Antigravity after **Verify**, Firecrawl research chat, and the offline test adapter). Each message can pick a provider in the composer; switching away from the project default does not ask for an extra confirmation. You can preview the exact context before it is sent. Codex API and Perplexity Orchestrator stay hidden data routes for ledger history and a stored project default; they are not offered for new projects.
- **Developer workspace / Agent control:** supervised agent tasks scoped to the project folder. Each task shows live redacted output, the files it changed, and a cancel button that stops the owned process tree. Interrupted tasks are reconciled on restart and never replayed automatically.
- **Research & Knowledge:** a cited notebook mixing public pages (fetched SSRF-safely) and approved local documents. Exports can include or exclude private sources.
- **Project memory:** authoritative records, source-linked derived summaries, and explicitly promoted shared knowledge. Corrections supersede old records and keep them for provenance.
- **Evidence:** leads with per-route usage tracking (used, remaining when a limit exists, and a local-time reset estimate, with per-model rows and "at this pace" forecasts). Counts are local usage, not your account allowance. The budget ledger, acceptance matrix, task outcomes, latency samples, backup and restore test sit in a collapsed "More evidence" section.

No dependencies beyond Python 3.11+ (stdlib only). There is no build step and nothing is installed globally.

## Start / stop (Windows)

Double-click **Aesop Studio** on the Desktop (this PC's home). That login app starts Studio if needed and opens a one-time sign-in link in your browser.

```powershell
python tools\login_app.py --install-shortcut   # pin or restore the Desktop shortcut
python tools\login_app.py                      # login window (also recreates the shortcut)
.\open.ps1           # same sign-in without the window
.\start.ps1          # starts on http://127.0.0.1:8765 (or the next free port) and opens the one-time launch link
.\stop.ps1           # stops the server started by start.ps1
```

The server claims its port exclusively. If 8765 is busy (another program listening there), it moves to the next free port, up to `--port-tries` (default 10). Once bound it writes `server.port` and its own `server.pid` to the data folder; the launchers read those and confirm by the `Server: AesopStudio` header instead of netstat.

Data lives in `%LOCALAPPDATA%\AesopStudio` (override with `-Data` or `AESOP_DATA`). The server binds to **127.0.0.1 only**. A browser session needs the one-time launch link written to `launch-link.txt` at startup. Restart to get a new link.

## Providers

Antigravity **Verify** and **chat send** share the same model catalog and preferences: Studio discovers models through `agy models` (cached for one hour), skips recorded model quota exhaustion, and tries the next listed model. The card shows the successful model and reset times; unknown reset times expire after 24 hours. The store's `model-preferences:antigravity` JSON list overrides the default order (Argon High, Argon Medium, Flash High, Flash Medium, Flash Low, then remaining CLI models); `providers.model_catalog(store, "antigravity", refresh=True)` forces catalog refresh. Chat/dispatch records `model_in_use` / `models_exhausted` on the task checkpoint and marks the route `UNAVAILABLE` only when every eligible model fails.

| Route | How it is verified | Billing |
|---|---|---|
| `codex` (Codex) | `codex login status` → "Logged in using ChatGPT" | ChatGPT plan quota, $0 incremental |
| `claude` (Claude Code) | `claude auth status` → `authMethod: claude.ai` | Claude plan quota, $0 incremental |
| `openai-api` (Codex API) | `OPENAI_API_KEY` present (value never read into logs/UI) | Hidden data route. Metered per token, streamed. Off until you set a monthly limit or turn on the mission permit. Dispatch still works for a stored project default |
| `cursor` (Cursor) / `antigravity` (Antigravity) | Providers → **Verify** (one tiny live call) | Their own plan quota; read-only ask/plan mode, chat only |
| `local-brain` (Local Brain) | Local Brain and its model file found on this PC | $0; this PC's graphics cards. Chat with the front door only |
| `firecrawl` | `FIRECRAWL_API_KEY` present (value never read into logs/UI) | In-app research chat: web search or URL reads, cited answers |
| Perplexity Search | `PERPLEXITY_API_KEY` present | Researcher Search backend, not a chat picker route. Perplexity Orchestrator stays a hidden compatibility path |

Studio never reads credential files. `OPENAI_API_KEY` and `ANTHROPIC_API_KEY` are removed from child-process environments so the CLIs use subscription sign-in. To sign in: `codex login`, `claude auth login`. After that, choose **Providers → Re-verify** in the app.

### Local Brain

The **Local Brain** page shows the seven local agents, their certificates, waiting approvals and T7's conduct record. Studio asks for these through a separate process that runs Local Brain's own client, so its tokens never enter Studio. Local Brain is looked for in `F:\Apps\LocalBrain`; set `AESOP_LOCAL_BRAIN_ROOT` for another folder. Set `AESOP_LOCAL_BRAIN_APPROVALS_PAGE` to an `https://` address to get a link to your Approvals page.

## Paid OpenAI API route (hidden compatibility)

Codex API (`openai-api`) is retired from new Settings, composer, and Arena offers. The route remains as hidden data so ledger rows, snapshots, and a project whose saved default is still `openai-api` can keep working. It calls the OpenAI Responses API directly, streams the answer into the chat, and records the exact cost of each request.

1. Create a key at platform.openai.com. **Do not paste it into chat.** Store it yourself:
   `setx OPENAI_API_KEY "sk-..."` in a new terminal, then `.\stop.ps1; .\start.ps1`.
2. In **Evidence → Spend controls**, set a **monthly operating limit**. Or turn on the **mission development permit** to bill the one-time $165 development envelope; it switches off at every restart.
3. New projects cannot pick `openai-api` in Settings. A project that already has that saved default can still send on it and, optionally, keep a model: `gpt-6-luna` (default, $0.10/$0.50 per 1M tokens), `gpt-6.1-sol` ($2/$10) or `gpt-6-astra` ($10/$50). Prices were verified 2026-10-23 from developers.openai.com/api/docs/pricing.

Each request is capped at 2,000 output tokens. Its worst-case cost (input estimate + full output allowance + 10%) is reserved **before** sending, and the request is refused if that would exceed the limit. The actual cost from the API's usage report then replaces the reservation. A request that is cancelled or cut off keeps its reservation as unresolved exposure, because generated tokens may still be billed. Requests use `store: false`. The key is removed from every CLI child process.

## Permissions model

- Each project has one selected root folder. Agent tasks run there and nowhere else. Drive roots, your home folder, and credential folders are refused.
- Sending attached files to a provider needs a per-project, per-provider transfer permission (Settings). The chat text itself goes to the project's provider.
- Chat composer picks and the header default-provider selector apply without an extra confirmation. Derive jobs (draft findings and conversation summaries) still require `confirm_switch` when the requested route is not the project default. There is no automatic fallback.
- Only one agent writer runs per project at a time. Archiving a project hides it and never deletes files.

## Tests

```powershell
.\scripts\run_tests.ps1          # full suite (~90s), offline — recommended
# or:
$env:AESOP_PROBE_OFFLINE = "1"; $env:AESOP_SIMULATED_ROUTE = "1"
python -W ignore -m unittest discover -s tests -p "test_*.py"
```

`AESOP_PROBE_OFFLINE=1` skips live CLI probes during route discovery (set automatically by `tests/__init__.py` and `run_tests.ps1`). The `SIMULATED` adapter is enabled only with `AESOP_SIMULATED_ROUTE=1` and is never counted as a live provider. Live provider results are recorded in `docs/report.html`.

## Backup / restore

Use **Evidence → Create backup**, or call `aesop_studio.backup.create_backup`. This takes a consistent SQLite snapshot plus the stored files, with a SHA-256 manifest. **Test restore** unpacks the latest backup into `restore-tests/<timestamp>` and verifies hashes, `PRAGMA integrity_check`, and row counts. It never restores over live data. It accepts only an unchanged backup that this profile made with this version or later, so create a new backup after updating. Credentials are not included: run `codex login` / `claude auth login` again on a new machine.

A Studio data folder belongs to one Windows account. To move to a new PC or account, call `restore_backup(archive, new_folder)` there; a folder copied by hand is refused. A backup file is not encrypted, so keep it somewhere private.

## Model-assisted proposals

Research → **Draft findings** and Chat → **Summarize to memory** ask the project's own provider (one request) to propose cited findings or a derived summary. Proposals stay out of exports and context packets until you **Accept** them.

## Roundtables (live, off by default)

Chat → **Roundtable** / **War Room** configures a multi-provider session from live lane discovery. **Evidence → Spend controls → Live roundtables** must be **On** before compare, preflight **Start**, or a live broker session (the switch is forced **off** at every server restart and auto-off shortly after a session ends).

- **Planning:** save drafts, run preflight, export a planning packet (no providers contacted).
- **Side-by-side compare:** one read-only chat turn per selected speaker (2–4), owner-confirmed, separate from the live broker.
- **Live broker:** concurrent openings and a moderated open floor; read-only chat turns only — nothing said is executed.

Use **Providers → Verify** for Cursor and Antigravity before they count as roundtable speakers. A verification lasts 7 days. The War Room shows why an administrator lane is not ready (expired, never verified, signed out, last verify failed, CLI not found) and offers **Verify** / **Re-check** in place, then re-runs preflight. Once you have verified Cursor yourself, Studio re-verifies it in the background about every 6 days (one tiny plan-quota call); a failed Cursor check is not retried automatically. (Owner 2026-11-19: Z.ai and Grok CLI lanes removed from Studio.)

## Paid review tool

`python tools/paid_review.py --lens stability|security|frontend|visual` runs a bounded, ledgered Codex API review (results in `docs/reviews/`).

## Known limits

- Codex chat runs `-s read-only` in an empty temp folder, but Codex's sandbox can still *read* outside it. Use Claude for chat on sensitive machines.
- Agent tasks join a kill-on-close Windows Job Object just after launch. Anything spawned in that first instant falls back to `taskkill /T`, and the task is marked `EFFECT_UNKNOWN` if output never closes.
- Other servers on 127.0.0.1 receive the session cookie. Processes running as you are inside the trust boundary.
- Usability benefit is unmeasured until you record an owner trial (Evidence → Workflow measurements).

## Repair procedure

Tasks that were running when Studio stopped become `INTERRUPTED` or `EFFECT_UNKNOWN`, and a `repairs` row (`OPEN_FOREMAN`) is opened with a reproducer hash. Review the task's changed files, then resubmit manually if needed. Nothing is replayed automatically. **Evidence → Export packet** writes a formal repair packet (signature, reproducer, contract, allowed paths, tests, scope, budget, rollback, owner) to `foreman-outbox/` for the Director-Orchestrator Foreman.

## Contributing

See `CONTRIBUTING.md` for the light-path workflow, branch naming (`<provider>/<topic>`), and how CI runs tests.

## Docs

- `docs/PROJECT-BRIEFING-20261026.md`: architecture, commits, open items (start here)
- `docs/vision.md`: vision charter and foundation decision record
- `docs/plan.html`: mission planning document
- `docs/report.html`: completion report, generated by `python -m aesop_studio.report`
- `docs/acceptance.json`, `docs/research.json`: the shared evidence model, used by both the dashboard and the report
