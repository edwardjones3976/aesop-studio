# Arena compare (Studio tab)

Dual-lane model comparison shell **inside Aesop Studio** — left rail tab **Arena**, same nav as Chat / Build / Memory / Saved.

## Open it

1. Start Studio (`start.ps1` / launch link) on loopback.
2. Click **Arena** in the top bar (always visible, even with no project open), or press **Ctrl+4**, or use the command palette → “Go to Arena”. With a project open this switches to the **Arena** rail tab.
3. With no project open, Arena shows an explanation, the demo picker, both demo stages and lane cost estimates, plus **Create project** / **Open <project>** buttons. **Run both** stays disabled until a project is open and both lanes are free routes.

## What ships

- **Split panes** — Lane A / Lane B.
- **Lane pickers** — each lane independently selects an offered Studio route: visible `/api/routes` entries (codex, claude, cursor, antigravity, director-lmstudio/ollama, simulated, etc.), plus a hidden route only when it is the open project's saved default. Hidden Codex API and Perplexity Orchestrator stay out of new pickers. `READY_METERED_DISABLED` remains pickable so metered estimates can be compared while spend stays off. Named `/api/arena/estimate` queries can still price a hidden route. Preferences persist per browser.
- **Cost readout** — per-lane estimate from `/api/arena/estimate` (and bundled `/api/arena/compare`). Uses ledger-aligned billing basis / state: included/local/simulated → `$0`; any `METERED` state (even when `billing_basis` still says subscription) is never reported as free; a named Codex API estimate → verified price-table ceiling for a reference brief; other metered routes → honest “unknown” note. Stale estimate responses are ignored via a cost-request generation.
- **Run both (free routes)** — enabled only when **both** lanes are included / local / simulated (`READY_INCLUDED`, `READY_LOCAL`, `SIMULATED`, or non-metered `billing_basis` in `subscription_included` / `local`). Dispatches two chat turns through the existing `Services.send` path (same reserve/settle as Chat). Metered / `READY_METERED_DISABLED` lanes keep the button disabled or return 400 with a clear note — **nothing is reserved** for a refused lane. Results poll side-by-side; Stop cancels both local process trees (remote stop is not provable). Stale run replies are ignored via `runGen` / `viewGen`.
- **A lane that can't run says why** — a signed-out Cursor shows how to sign in, is marked “sign-in needed” in the picker, and is checked again (no model call) on the next Run both. Local Brain waits up to 90 seconds for another job on the graphics cards; when that job has been running for longer than an answer takes, it says so at once, with the times. When one lane is refused, the other shows “Not started”.
- **Loadable demos** (interactive fixtures, not screenshots-only): Alpine Atlas, Lost Valley, Deep Time Atlas, Optical Gallery. Plain canvas/CSS under `static/arena/`; no new Python deps, no CDN (CSP `script-src 'self'`).

## Out of scope (follow-up)

- Metered dual-run even with owner limit/permit.

## APIs

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/api/arena/demos` | Demo catalog + live-dual feature flag |
| GET | `/api/arena/estimate?route=&demo=` | One-lane cost readout (`live_dispatch` when free) |
| GET | `/api/arena/compare?a=&b=&demo=` | Catalog + both lane estimates (`live_dual_generation` when both free) |
| POST | `/api/projects/{pid}/arena/run` | Dual free-route dispatch (`a`, `b`, `demo`, optional `prompt`) → 202 with both task/message ids; 400 if either lane ineligible |

## Hard rules

Loopback only; redact; archive don’t delete; Run both stays on free lanes; a monthly limit or mission permit does not unlock a metered route. Arena estimates never invent credentials. Run both never reserves ledger for a refused lane.
