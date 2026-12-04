"""Dynamic plan & goal cost planner (stdlib-only, non-binding).

Models multi-turn agent loop economics instead of static budget caps:
- Quadratic O(N^2) context accumulation across tool-calling turns (and linear savings
  from step isolation, sliding-window compaction, and prefix prompt caching).
- Uncertainty bands (P10 optimistic / P50 expected / P90 worst-case ceiling).
- Retry inflation and expected cost-per-success (catching cheap-model retry traps).
- Empirical self-calibration from Aesop Studio's own SQLite tasks + ledger history.
- Honest separation between subscription-included / local routes ($0 incremental,
  showing API-equivalent value and turn footprint) and metered API routes.
"""
from __future__ import annotations

import json
import math
import re
import statistics
import time

from . import ledger, openai_api, plan, providers
from .security import redact
from .store import Store, new_id
from .tasks import TERMINAL

SCHEMA = """
CREATE TABLE IF NOT EXISTS cost_plans(
  id TEXT PRIMARY KEY,
  project_id TEXT,
  title TEXT NOT NULL,
  goal TEXT NOT NULL DEFAULT '',
  steps_json TEXT NOT NULL,
  config_json TEXT NOT NULL,
  estimate_json TEXT NOT NULL,
  budget_cap_usd REAL,
  archived INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL,
  updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS cost_plans_proj ON cost_plans(project_id, archived, updated);
"""

# Verified base rates come from openai_api.PRICES; cached-prefix discount is explicitly
# marked as a modeling assumption (0.25x input rate) unless overridden by the caller.
DEFAULT_CACHE_DISCOUNT = 0.25
TIER_MODELS = {
    "fast": "gpt-6-luna",
    "balanced": "gpt-6.1-sol",
    "frontier": "gpt-6-astra",
}

# Step archetypes capture realistic multi-turn agent behavior:
#   turns: (p10, p50, p90) tool/reasoning loop turns inside one step
#   tool_tokens: fresh observation/file/diff/search tokens appended per turn
#   output_tokens: assistant + tool-call tokens emitted per turn
#   retry_risk: prior probability of needing a follow-up recovery attempt on balanced tier
#   preferred_tier: default tier when tiered model routing / cascade is enabled
#   sec_per_turn: prior wall-clock seconds per turn (calibrated against tasks history when present)
ARCHETYPES: dict[str, dict] = {
    "plan_design": {
        "label": "Plan & architecture",
        "turns": (2, 3, 5),
        "tool_tokens": 2200,
        "output_tokens": 1100,
        "retry_risk": 0.12,
        "preferred_tier": "frontier",
        "sec_per_turn": 14.0,
        "keywords": ("plan", "architect", "design", "spec", "schema", "rfc", "roadmap", "proposal", "scope"),
    },
    "research_synthesis": {
        "label": "Research & audit",
        "turns": (3, 5, 8),
        "tool_tokens": 3600,
        "output_tokens": 900,
        "retry_risk": 0.14,
        "preferred_tier": "balanced",
        "sec_per_turn": 12.0,
        "keywords": ("research", "investigat", "audit", "compar", "benchmark", "survey", "github", "competitor", "explore", "analy"),
    },
    "code_edit": {
        "label": "Code & build",
        "turns": (4, 7, 12),
        "tool_tokens": 2600,
        "output_tokens": 950,
        "retry_risk": 0.20,
        "preferred_tier": "balanced",
        "sec_per_turn": 11.0,
        "keywords": ("implement", "build", "add ", "create", "refactor", "revamp", "endpoint", "api", "module", "backend", "frontend", "migrate", "wire"),
    },
    "debug_fix": {
        "label": "Debug & repair",
        "turns": (4, 8, 15),
        "tool_tokens": 3100,
        "output_tokens": 850,
        "retry_risk": 0.30,
        "preferred_tier": "frontier",
        "sec_per_turn": 12.0,
        "keywords": ("fix", "bug", "debug", "broken", "crash", "error", "incident", "repair", "flaky", "regression", "ci fail"),
    },
    "verify_test": {
        "label": "Test & verify",
        "turns": (2, 4, 7),
        "tool_tokens": 2000,
        "output_tokens": 600,
        "retry_risk": 0.16,
        "preferred_tier": "fast",
        "sec_per_turn": 9.0,
        "keywords": ("test", "verify", "lint", "unit", "pytest", "unittest", "check", "validate", "smoke", "coverage"),
    },
    "review_audit": {
        "label": "Review & security",
        "turns": (2, 3, 5),
        "tool_tokens": 3400,
        "output_tokens": 1000,
        "retry_risk": 0.08,
        "preferred_tier": "frontier",
        "sec_per_turn": 13.0,
        "keywords": ("review", "security", "hardening", "red team", "secret", "permission", "compliance", "gate", "sign-off"),
    },
    "browser_ui": {
        "label": "UI & browser flow",
        "turns": (4, 7, 13),
        "tool_tokens": 3300,
        "output_tokens": 750,
        "retry_risk": 0.24,
        "preferred_tier": "balanced",
        "sec_per_turn": 13.0,
        "keywords": ("ui", "ux", "browser", "playwright", "css", "layout", "screen", "visual", "responsive", "page", "component"),
    },
    "chat_triage": {
        "label": "Triage & summary",
        "turns": (1, 2, 3),
        "tool_tokens": 1100,
        "output_tokens": 550,
        "retry_risk": 0.06,
        "preferred_tier": "fast",
        "sec_per_turn": 6.0,
        "keywords": ("summar", "doc", "readme", "note", "explain", "triage", "draft", "report", "changelog"),
    },
}

CONTEXT_STRATEGIES = {
    "step_isolation": {
        "label": "Step isolation (Studio default)",
        "description": "Fresh context per plan step with compact handoff summary + intra-step prefix caching.",
        "shared_session": False,
        "window_turns": None,
        "uses_cache": True,
    },
    "sliding_window": {
        "label": "Sliding window (W=3)",
        "description": "Retains base context + rolling summary + last 3 turns; bounds growth to O(N).",
        "shared_session": False,
        "window_turns": 3,
        "uses_cache": True,
    },
    "prompt_cache": {
        "label": "Shared session + prefix cache",
        "description": "Full conversation history carried across steps, discounted by prompt cache hit rate.",
        "shared_session": True,
        "window_turns": None,
        "uses_cache": True,
    },
    "naive_full": {
        "label": "Naive full history O(N²)",
        "description": "Unbounded history re-sent every turn with zero caching or compaction (worst-case baseline).",
        "shared_session": True,
        "window_turns": None,
        "uses_cache": False,
    },
}

EXECUTION_STRATEGIES = {
    "subscription_local": {
        "label": "Subscription / Local ($0)",
        "description": "Run on subscription-included CLIs (Claude, Codex, Cursor, Antigravity) or local Ollama.",
        "mode": "included",
    },
    "hybrid_cascade": {
        "label": "Hybrid: Sub + Frontier API",
        "description": "Routine steps run on $0 included/local routes; frontier-preferred steps use metered frontier API.",
        "mode": "hybrid",
    },
    "api_cascade": {
        "label": "Tiered API cascade",
        "description": "Routes each step to fast, balanced, or frontier metered model based on step complexity.",
        "mode": "cascade",
    },
    "api_balanced": {
        "label": "All-balanced API",
        "description": "Runs every step on the balanced metered model (gpt-6.1-sol).",
        "mode": "single",
        "tier": "balanced",
    },
    "api_frontier": {
        "label": "All-frontier API",
        "description": "Runs every step on the frontier metered model (gpt-6-astra).",
        "mode": "single",
        "tier": "frontier",
    },
    "api_fast": {
        "label": "All-fast API",
        "description": "Runs every step on the fast metered model (gpt-6-luna); watch retry risk on hard steps.",
        "mode": "single",
        "tier": "fast",
    },
}

# Reliability adjustment by tier relative to the step's preferred tier:
# downgrading a frontier-preferred step to a fast model increases retry likelihood.
_TIER_RANK = {"fast": 0, "balanced": 1, "frontier": 2}
_OUTPUT_BUDGET_MULT = {"concise": 0.72, "standard": 1.0, "detailed": 1.35}
_HANDOFF_TOKENS = 700
_SUMMARY_TOKENS = 900
_MAX_STEPS = 40


def ensure_schema(store: Store) -> None:
    with store.write_lock, store.conn() as c:
        c.executescript(SCHEMA)


def _finite(val, default: float, lo: float = 0.0, hi: float | None = None) -> float:
    try:
        v = float(val)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(v):
        return default
    if v < lo:
        v = lo
    if hi is not None and v > hi:
        v = hi
    return v


def _int_clamped(val, default: int, lo: int, hi: int) -> int:
    try:
        v = int(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


def pricing_catalog(store: Store) -> dict:
    """Live model rates from verified modules + active Studio routes (no invented credentials)."""
    models: dict[str, dict] = {}
    for tier, mid in TIER_MODELS.items():
        if mid in openai_api.PRICES:
            inp, out = openai_api.PRICES[mid]
            models[mid] = {
                "id": mid,
                "tier": tier,
                "input_per_m": inp,
                "output_per_m": out,
                "cached_input_per_m": round(inp * DEFAULT_CACHE_DISCOUNT, 4),
                "cache_discount": DEFAULT_CACHE_DISCOUNT,
                "price_source": openai_api.PRICE_SOURCE,
                "verified": True,
            }
    routes = []
    for rid, r in providers.cached(store).items():
        if r.get("hidden"):
            continue
        routes.append({
            "id": rid,
            "name": r.get("display_name") or rid,
            "state": r.get("state", "UNVERIFIED"),
            "billing_basis": r.get("billing_basis", "unknown"),
            "incremental_cost_status": r.get("incremental_cost_status", "unknown"),
        })
    return {
        "tiers": dict(TIER_MODELS),
        "models": models,
        "routes": routes,
        "price_source": openai_api.PRICE_SOURCE,
        "cache_discount_note": "Cached-input rate uses 0.25x base input rate unless overridden.",
    }


def calibrate(store: Store) -> dict:
    """Derive empirical failure rate, turn timing, and reservation ratio from live SQLite tables."""
    task_rows = store.q("SELECT provider, state, started, ended FROM tasks")
    completed = 0
    failed = 0
    durations: list[float] = []
    by_provider: dict[str, list[float]] = {}
    non_completed_terminal = TERMINAL - {"COMPLETED"}
    for r in task_rows:
        st = r["state"]
        if st == "COMPLETED":
            completed += 1
        elif st in non_completed_terminal:
            failed += 1
        if r["started"] and r["ended"] and r["ended"] >= r["started"]:
            d = float(r["ended"] - r["started"])
            if 0.05 <= d <= 7200.0:
                durations.append(d)
                by_provider.setdefault(r["provider"] or "unknown", []).append(d)

    terminal_n = completed + failed
    prior_retry = 0.16
    if terminal_n >= 5:
        obs_retry = failed / terminal_n
        retry_rate = round(max(0.03, min(0.55, obs_retry)), 3)
        source = "empirical"
    elif terminal_n > 0:
        obs_retry = failed / terminal_n
        weight = terminal_n / 5.0
        retry_rate = round(max(0.03, min(0.55, weight * obs_retry + (1.0 - weight) * prior_retry)), 3)
        source = "blended"
    else:
        obs_retry = None
        retry_rate = prior_retry
        source = "prior"

    median_task_s = round(statistics.median(durations), 1) if durations else None
    p90_task_s = None
    if durations:
        s_dur = sorted(durations)
        p90_task_s = round(s_dur[min(len(s_dur) - 1, int(math.ceil(0.9 * len(s_dur))) - 1)], 1)

    # Settled-to-reserved ratio from real metered ledger entries
    ledger_rows = store.q(
        "SELECT reservation_usd, settled_usd FROM ledger "
        "WHERE billing_basis='metered' AND status='settled' AND reservation_usd > 0 AND settled_usd IS NOT NULL"
    )
    ratios = [
        float(r["settled_usd"]) / float(r["reservation_usd"])
        for r in ledger_rows
        if float(r["reservation_usd"]) > 0 and float(r["settled_usd"]) >= 0
    ]
    settled_vals = [float(r["settled_usd"]) for r in ledger_rows if r["settled_usd"] is not None]
    settled_to_reserved = round(statistics.median(ratios), 3) if ratios else None
    median_metered_call_usd = round(statistics.median(settled_vals), 4) if settled_vals else None

    return {
        "source": source,
        "terminal_tasks": terminal_n,
        "completed_tasks": completed,
        "failed_tasks": failed,
        "observed_failure_rate": round(obs_retry, 3) if obs_retry is not None else None,
        "calibrated_retry_rate": retry_rate,
        "duration_samples": len(durations),
        "median_task_s": median_task_s,
        "p90_task_s": p90_task_s,
        "metered_settled_samples": len(ratios),
        "settled_to_reserved_ratio": settled_to_reserved,
        "median_metered_call_usd": median_metered_call_usd,
        "provider_medians_s": {k: round(statistics.median(v), 1) for k, v in sorted(by_provider.items())},
    }


def project_context_tokens(store: Store, project_id: str | None) -> tuple[int, str]:
    """Estimate live base context tokens for a project from stored memory, chat, and attachments."""
    if not project_id:
        return 3200, "default workspace prior (~3.2k tokens)"
    mem_chars = store.one(
        "SELECT COALESCE(SUM(LENGTH(content)), 0) n FROM memory WHERE project_id=? AND status != 'archived'",
        (project_id,),
    )["n"]
    msg_chars = store.one(
        "SELECT COALESCE(SUM(LENGTH(content)), 0) n FROM ("
        "  SELECT m.content FROM messages m JOIN conversations c ON c.id=m.conversation_id "
        "  WHERE c.project_id=? ORDER BY m.created DESC LIMIT 12"
        ")",
        (project_id,),
    )["n"]
    att_count = store.one(
        "SELECT COUNT(*) n FROM attachments WHERE project_id=?",
        (project_id,),
    )["n"]
    finding_chars = store.one(
        "SELECT COALESCE(SUM(LENGTH(claim) + LENGTH(COALESCE(limitation, ''))), 0) n FROM findings WHERE project_id=?",
        (project_id,),
    )["n"]
    est = 1600 + int((mem_chars + msg_chars + finding_chars) / 4) + int(att_count) * 450
    clamped = max(1600, min(32000, est))
    detail = f"project memory/chat/files (~{clamped:,} tokens; {att_count} attachment(s))"
    return clamped, detail


def classify_step(text: str) -> str:
    """Classify a plan step into an agent work archetype using transparent keyword matching."""
    low = " " + re.sub(r"\s+", " ", (text or "").lower()).strip() + " "
    scores: dict[str, int] = {}
    for kind, spec in ARCHETYPES.items():
        hits = sum(1 for kw in spec["keywords"] if kw in low)
        if hits:
            scores[kind] = hits
    if scores:
        # Tie-break toward higher-complexity engineering archetypes rather than chat_triage
        priority = ("debug_fix", "review_audit", "plan_design", "browser_ui",
                    "code_edit", "research_synthesis", "verify_test", "chat_triage")
        return max(scores, key=lambda k: (scores[k], -priority.index(k)))
    return "code_edit" if len(low) > 26 else "chat_triage"


def _parse_step_lines(raw: str) -> list[str]:
    lines = []
    for ln in (raw or "").splitlines():
        cleaned = redact(re.sub(r"^\s*(?:[-*•]|\d+[.)]|\[[ xX]\])\s*", "", ln).strip())
        if len(cleaned) >= 3:
            lines.append(cleaned[:240])
    return lines[:_MAX_STEPS]


def decompose_goal(goal: str) -> tuple[list[dict], str]:
    """Turn free-form goal text or a bulleted checklist into structured plan steps."""
    safe_goal = redact(goal or "")
    lines = _parse_step_lines(safe_goal)
    if len(lines) >= 2:
        steps = []
        for idx, text in enumerate(lines, 1):
            kind = classify_step(text)
            steps.append({"id": f"step_{idx}", "title": redact(text), "kind": kind, "status": "todo"})
        return steps, "parsed_lines"

    text = redact((lines[0] if lines else safe_goal.strip())[:240])
    if not text:
        return [], "empty"

    low = text.lower()
    if any(k in low for k in ("bug", "fix", "debug", "broken", "crash", "error", "regression", "ci ")):
        templates = [
            ("Reproduce issue and trace root cause", "debug_fix"),
            (f"Implement minimal fix for: {text[:90]}", "code_edit"),
            ("Add regression tests and run test suite", "verify_test"),
            ("Independent diff and edge-case review", "review_audit"),
        ]
    elif any(k in low for k in ("research", "compare", "survey", "audit", "benchmark", "investigate")):
        templates = [
            (f"Gather primary sources and prior art for: {text[:85]}", "research_synthesis"),
            ("Synthesize trade-offs and architecture options", "plan_design"),
            ("Verify claims against local workspace and data", "verify_test"),
            ("Draft concise decision summary", "chat_triage"),
        ]
    elif any(k in low for k in ("ui", "page", "dashboard", "frontend", "layout", "css", "visual", "browser")):
        templates = [
            (f"Design data contract and layout for: {text[:85]}", "plan_design"),
            ("Implement backend API and state wiring", "code_edit"),
            ("Build responsive UI and interactive controls", "browser_ui"),
            ("Run automated tests and browser verification", "verify_test"),
            ("Independent review of diff and accessibility", "review_audit"),
        ]
    else:
        templates = [
            (f"Explore codebase and design approach for: {text[:85]}", "plan_design"),
            ("Implement core changes and data persistence", "code_edit"),
            ("Write automated tests and run verification suite", "verify_test"),
            ("Independent review before shipping", "review_audit"),
        ]
    steps = [
        {"id": f"step_{i}", "title": redact(title), "kind": kind, "status": "todo"}
        for i, (title, kind) in enumerate(templates, 1)
    ]
    return steps, "decomposed_goal"


def _normalize_steps(raw_steps: list | None) -> list[dict]:
    out = []
    for idx, item in enumerate((raw_steps or [])[:_MAX_STEPS], 1):
        if isinstance(item, str):
            title = redact(" ".join(item.split()))[:240]
            if len(title) < 2:
                continue
            kind = classify_step(title)
            out.append({"id": f"step_{idx}", "title": title, "kind": kind, "status": "todo"})
        elif isinstance(item, dict):
            title = redact(" ".join(str(item.get("title") or item.get("content") or "").split()))[:240]
            if len(title) < 2:
                continue
            kind = str(item.get("kind") or "")
            if kind not in ARCHETYPES:
                kind = classify_step(title)
            entry = {
                "id": str(item.get("id") or f"step_{idx}"),
                "title": title,
                "kind": kind,
                "status": str(item.get("status") or "todo"),
            }
            if item.get("turns") is not None:
                entry["turns_override"] = _int_clamped(item["turns"], 4, 1, 60)
            if item.get("tool_tokens") is not None:
                entry["tool_tokens_override"] = _int_clamped(item["tool_tokens"], 2200, 100, 50000)
            if item.get("output_tokens") is not None:
                entry["output_tokens_override"] = _int_clamped(item["output_tokens"], 800, 50, 16000)
            if item.get("tier") in _TIER_RANK:
                entry["tier_override"] = item["tier"]
            out.append(entry)
    return out


def _model_rates(tier: str, custom_rates: dict | None = None) -> dict:
    """Resolve input, output, and cached-input $/1M token rates for a tier or custom override."""
    if custom_rates and custom_rates.get("input_per_m") is not None and custom_rates.get("output_per_m") is not None:
        inp = _finite(custom_rates["input_per_m"], 2.0, 0.0, 500.0)
        out = _finite(custom_rates["output_per_m"], 10.0, 0.0, 1000.0)
        disc = _finite(custom_rates.get("cache_discount"), DEFAULT_CACHE_DISCOUNT, 0.0, 1.0)
        return {
            "model_id": redact(str(custom_rates.get("label") or "custom-model"))[:48],
            "tier": tier,
            "input_per_m": inp,
            "output_per_m": out,
            "cached_input_per_m": inp * disc,
            "billed": True,
        }
    mid = TIER_MODELS.get(tier, TIER_MODELS["balanced"])
    inp, out = openai_api.PRICES[mid]
    return {
        "model_id": mid,
        "tier": tier,
        "input_per_m": inp,
        "output_per_m": out,
        "cached_input_per_m": inp * DEFAULT_CACHE_DISCOUNT,
        "billed": True,
    }


def _resolve_step_billing(strategy: str, preferred_tier: str, tier_override: str | None,
                          custom_rates: dict | None) -> tuple[dict, dict]:
    """Return (billed_rate_spec, benchmark_rate_spec) for one step under an execution strategy.

    Subscription/local steps always carry $0 incremental billed rates while keeping a
    metered API benchmark so users can see the equivalent API value they avoid paying.
    Custom rates override metered pricing only, preserving strategy billing & tier semantics.
    """
    spec = EXECUTION_STRATEGIES.get(strategy, EXECUTION_STRATEGIES["hybrid_cascade"])
    mode = spec["mode"]
    target_tier = tier_override or preferred_tier

    if mode == "included":
        bench = _model_rates(target_tier, custom_rates)
        return {
            "model_id": "subscription/local",
            "tier": target_tier,
            "input_per_m": 0.0,
            "output_per_m": 0.0,
            "cached_input_per_m": 0.0,
            "billed": False,
        }, bench

    if mode == "hybrid":
        if target_tier == "frontier":
            billed = _model_rates("frontier", custom_rates)
            return billed, billed
        bench = _model_rates(target_tier, custom_rates)
        return {
            "model_id": "subscription/local",
            "tier": target_tier,
            "input_per_m": 0.0,
            "output_per_m": 0.0,
            "cached_input_per_m": 0.0,
            "billed": False,
        }, bench

    if mode == "cascade":
        billed = _model_rates(target_tier, custom_rates)
        return billed, billed

    fixed_tier = tier_override or spec.get("tier", "balanced")
    billed = _model_rates(fixed_tier, custom_rates)
    return billed, billed


def _turn_tokens(
    turns: int,
    base_context: int,
    carry_in: int,
    tool_tokens: int,
    output_tokens: int,
    ctx_strategy: str,
    cache_hit_rate: float,
) -> tuple[int, int, int, int]:
    """Compute (uncached_in, cached_in, output_total, carry_out) for a multi-turn step.

    Explicitly models quadratic O(N^2) accumulation under full history vs linear growth
    under sliding-window compaction and inter-step resets under step isolation.
    """
    cspec = CONTEXT_STRATEGIES.get(ctx_strategy, CONTEXT_STRATEGIES["step_isolation"])
    uses_cache = bool(cspec["uses_cache"]) and cache_hit_rate > 0.0
    window = cspec["window_turns"]
    shared = bool(cspec["shared_session"])

    start_prefix = base_context + (carry_in if shared else (_HANDOFF_TOKENS if carry_in > 0 else 0))
    uncached_in = 0
    cached_in = 0
    out_total = 0
    step_growth = 0

    for k in range(turns):
        if window is None:
            prior_history = step_growth
            prefix_this_turn = start_prefix + prior_history
        else:
            kept_turns = min(k, window)
            prior_history = kept_turns * (tool_tokens + output_tokens)
            summary_pad = _SUMMARY_TOKENS if k > window else 0
            prefix_this_turn = start_prefix + summary_pad + prior_history

        fresh_input = tool_tokens
        if uses_cache and k > 0:
            # Repeated prefix from previous turns qualifies for prompt cache hits;
            # on turn 0 in a shared session, the prior session prefix can also be warm.
            c_toks = int(round(prefix_this_turn * cache_hit_rate))
            u_toks = (prefix_this_turn - c_toks) + fresh_input
        elif uses_cache and k == 0 and shared and carry_in > 0:
            c_toks = int(round(start_prefix * cache_hit_rate * 0.85))
            u_toks = (start_prefix - c_toks) + fresh_input
        else:
            c_toks = 0
            u_toks = prefix_this_turn + fresh_input

        uncached_in += u_toks
        cached_in += c_toks
        out_total += output_tokens
        step_growth += tool_tokens + output_tokens

    carry_out = (carry_in + step_growth) if shared else _HANDOFF_TOKENS
    return uncached_in, cached_in, out_total, carry_out


def _dollar_cost(uncached_in: int, cached_in: int, out_toks: int, rate: dict) -> float:
    return (
        (uncached_in / 1_000_000.0) * rate["input_per_m"]
        + (cached_in / 1_000_000.0) * rate["cached_input_per_m"]
        + (out_toks / 1_000_000.0) * rate["output_per_m"]
    )


def _step_retry_prob(archetype_retry: float, base_retry: float, preferred_tier: str, actual_tier: str) -> float:
    """Blend step prior + empirical retry rate + tier mismatch penalty (cheap-model trap)."""
    p = 0.55 * archetype_retry + 0.45 * base_retry
    rank_diff = _TIER_RANK[preferred_tier] - _TIER_RANK[actual_tier]
    if rank_diff > 0:
        # Downgrading a harder step increases failure/retry probability noticeably.
        p += 0.14 * rank_diff
    elif rank_diff < 0:
        # Upgrading a routine step to a stronger tier slightly reduces retry risk.
        p *= 0.82
    return max(0.02, min(0.75, p))


def _simulate_plan_core(
    steps: list[dict],
    base_context: int,
    strategy: str,
    context_strategy: str,
    cache_hit_rate: float,
    base_retry_rate: float,
    output_budget: str,
    custom_rates: dict | None,
    duration_scale: float,
) -> dict:
    """Run full P10/P50/P90 + cost-per-success simulation across an ordered step list."""
    out_mult = _OUTPUT_BUDGET_MULT.get(output_budget, 1.0)
    carry_p10 = 0
    carry_p50 = 0
    carry_p90 = 0

    step_results = []
    tot = {
        "p10_usd": 0.0,
        "p50_usd": 0.0,
        "p90_usd": 0.0,
        "expected_cps_usd": 0.0,
        "p90_cps_usd": 0.0,
        "api_equiv_p50_usd": 0.0,
        "api_equiv_p90_usd": 0.0,
        "uncached_in_p50": 0,
        "cached_in_p50": 0,
        "output_p50": 0,
        "turns_p50": 0,
        "turns_p90": 0,
        "duration_p50_s": 0.0,
        "duration_p90_s": 0.0,
    }
    cheap_trap_steps = []

    for st in steps:
        kind = st["kind"] if st["kind"] in ARCHETYPES else "code_edit"
        arch = ARCHETYPES[kind]
        t_p10, t_p50, t_p90 = arch["turns"]
        if st.get("turns_override"):
            t_p50 = st["turns_override"]
            t_p10 = max(1, int(round(t_p50 * 0.65)))
            t_p90 = max(t_p50 + 1, int(round(t_p50 * 1.65)))

        u_mid = st.get("tool_tokens_override") or arch["tool_tokens"]
        r_mid = int(round((st.get("output_tokens_override") or arch["output_tokens"]) * out_mult))

        billed_rate, bench_rate = _resolve_step_billing(
            strategy, arch["preferred_tier"], st.get("tier_override"), custom_rates
        )

        # P10 (tighter payload), P50 (expected), P90 (heavier tool logs/diffs + deeper loop)
        u10, c10, o10, carry_p10 = _turn_tokens(
            t_p10, int(base_context * 0.85), carry_p10, int(u_mid * 0.80), int(r_mid * 0.85),
            context_strategy, cache_hit_rate,
        )
        u50, c50, o50, carry_p50 = _turn_tokens(
            t_p50, base_context, carry_p50, u_mid, r_mid,
            context_strategy, cache_hit_rate,
        )
        u90, c90, o90, carry_p90 = _turn_tokens(
            t_p90, int(base_context * 1.15), carry_p90, int(u_mid * 1.30), int(r_mid * 1.25),
            context_strategy, max(0.0, cache_hit_rate - 0.12),
        )

        p10_usd = _dollar_cost(u10, c10, o10, billed_rate)
        p50_usd = _dollar_cost(u50, c50, o50, billed_rate)
        p90_usd = _dollar_cost(u90, c90, o90, billed_rate)

        eq50_usd = _dollar_cost(u50, c50, o50, bench_rate)
        eq90_usd = _dollar_cost(u90, c90, o90, bench_rate)

        retry_p = _step_retry_prob(arch["retry_risk"], base_retry_rate, arch["preferred_tier"], billed_rate["tier"])
        first_pass_success = 1.0 - retry_p
        # 3-attempt bounded retry batch where retries incur ~0.75x extra step cost because
        # partial context is already gathered, normalized by P(batch succeeds) = 1 - retry_p^3
        # so true expected spend per successful completion is never understated.
        batch_success_prob = max(1e-6, 1.0 - (retry_p ** 3))
        expected_attempts = (1.0 + retry_p * 0.75 + (retry_p ** 2) * 0.75) / batch_success_prob
        cps_p50 = p50_usd * expected_attempts
        cps_p90 = p90_usd * max(expected_attempts, (1.0 + min(1.0, retry_p * 1.4)) / batch_success_prob)

        safe_title = redact(st["title"])
        if (billed_rate["billed"]
                and _TIER_RANK[billed_rate["tier"]] < _TIER_RANK[arch["preferred_tier"]]
                and retry_p >= 0.32):
            cheap_trap_steps.append(safe_title)

        # Identify dominant cost driver for transparent step attribution
        in_cost = (u50 / 1_000_000.0) * bench_rate["input_per_m"]
        cache_cost = (c50 / 1_000_000.0) * bench_rate["cached_input_per_m"]
        out_cost = (o50 / 1_000_000.0) * bench_rate["output_per_m"]
        if not billed_rate["billed"]:
            driver = "subscription/local ($0 incremental)"
        elif retry_p >= 0.30 and (cps_p50 - p50_usd) > 0.25 * max(p50_usd, 1e-6):
            driver = "retry risk & deeper recovery loops"
        elif out_cost >= (in_cost + cache_cost) * 0.55:
            driver = "output token generation"
        elif (u50 + c50) > t_p50 * (base_context + u_mid) * 1.45:
            driver = "quadratic O(N²) context carry-over"
        else:
            driver = "base & tool input context"

        dur_p50 = round(t_p50 * arch["sec_per_turn"] * duration_scale * (1.0 + retry_p * 0.5), 1)
        dur_p90 = round(t_p90 * arch["sec_per_turn"] * duration_scale * 1.25, 1)

        step_results.append({
            "id": st["id"],
            "title": safe_title,
            "kind": kind,
            "kind_label": arch["label"],
            "status": st.get("status", "todo"),
            "model": billed_rate["model_id"],
            "tier": billed_rate["tier"],
            "preferred_tier": arch["preferred_tier"],
            "billed": billed_rate["billed"],
            "turns": {"p10": t_p10, "p50": t_p50, "p90": t_p90},
            "tokens_p50": {"uncached_in": u50, "cached_in": c50, "output": o50, "total": u50 + c50 + o50},
            "p10_usd": round(p10_usd, 4),
            "p50_usd": round(p50_usd, 4),
            "p90_usd": round(p90_usd, 4),
            "cost_per_success_usd": round(cps_p50, 4),
            "api_equiv_p50_usd": round(eq50_usd, 4),
            "first_pass_success": round(first_pass_success, 3),
            "retry_risk": round(retry_p, 3),
            "expected_attempts": round(expected_attempts, 2),
            "duration_p50_s": dur_p50,
            "duration_p90_s": dur_p90,
            "dominant_driver": driver,
        })

        tot["p10_usd"] += p10_usd
        tot["p50_usd"] += p50_usd
        tot["p90_usd"] += p90_usd
        tot["expected_cps_usd"] += cps_p50
        tot["p90_cps_usd"] += cps_p90
        tot["api_equiv_p50_usd"] += eq50_usd
        tot["api_equiv_p90_usd"] += eq90_usd
        tot["uncached_in_p50"] += u50
        tot["cached_in_p50"] += c50
        tot["output_p50"] += o50
        tot["turns_p50"] += t_p50
        tot["turns_p90"] += t_p90
        tot["duration_p50_s"] += dur_p50
        tot["duration_p90_s"] += dur_p90

    denom = tot["expected_cps_usd"] if tot["expected_cps_usd"] > 0 else tot["api_equiv_p50_usd"]
    for sr in step_results:
        num = sr["cost_per_success_usd"] if tot["expected_cps_usd"] > 0 else sr["api_equiv_p50_usd"]
        sr["share_pct"] = round((num / denom) * 100.0, 1) if denom > 0 else 0.0

    # Linear single-turn baseline (if there were zero O(N^2) context accumulation) to expose loop multiplier
    flat_in = sum(
        (st.get("turns_override") or ARCHETYPES[st["kind"]]["turns"][1])
        * (base_context + (st.get("tool_tokens_override") or ARCHETYPES[st["kind"]]["tool_tokens"]))
        for st in steps
    )
    actual_in = tot["uncached_in_p50"] + tot["cached_in_p50"]
    loop_multiplier = round(actual_in / max(1, flat_in), 2) if steps else 1.0

    return {
        "steps": step_results,
        "totals": {
            "p10_usd": round(tot["p10_usd"], 4),
            "p50_usd": round(tot["p50_usd"], 4),
            "p90_usd": round(tot["p90_usd"], 4),
            "cost_per_success_usd": round(tot["expected_cps_usd"], 4),
            "p90_with_retries_usd": round(tot["p90_cps_usd"], 4),
            "api_equiv_p50_usd": round(tot["api_equiv_p50_usd"], 4),
            "api_equiv_p90_usd": round(tot["api_equiv_p90_usd"], 4),
            "tokens_p50": {
                "uncached_in": tot["uncached_in_p50"],
                "cached_in": tot["cached_in_p50"],
                "output": tot["output_p50"],
                "total": tot["uncached_in_p50"] + tot["cached_in_p50"] + tot["output_p50"],
            },
            "turns_p50": tot["turns_p50"],
            "turns_p90": tot["turns_p90"],
            "duration_p50_s": round(tot["duration_p50_s"], 1),
            "duration_p90_s": round(tot["duration_p90_s"], 1),
            "loop_context_multiplier": loop_multiplier,
        },
        "cheap_trap_steps": cheap_trap_steps,
    }


def _budget_fit(expected_usd: float, p90_usd: float, budget_cap: float | None,
                runtime_remaining: float, runtime_limit: float) -> dict:
    """Evaluate pre-flight fit against either an explicit target budget or live monthly runtime room."""
    if expected_usd <= 0.0 and p90_usd <= 0.0:
        return {
            "status": "zero_incremental",
            "label": "$0 incremental (included/local)",
            "cap_usd": budget_cap if budget_cap is not None else runtime_remaining,
            "cap_source": "target_budget" if budget_cap is not None else "runtime_remaining",
            "utilization_p50_pct": 0.0,
            "utilization_p90_pct": 0.0,
            "headroom_p50_usd": round((budget_cap if budget_cap is not None else runtime_remaining), 4),
        }

    if budget_cap is not None:
        cap = budget_cap
        cap_source = "target_budget"
    elif runtime_limit > 0:
        cap = max(0.0, runtime_remaining)
        cap_source = "runtime_remaining"
    else:
        return {
            "status": "no_limit_set",
            "label": "Metered limit off — set a monthly limit before dispatch",
            "cap_usd": 0.0,
            "cap_source": "none",
            "utilization_p50_pct": None,
            "utilization_p90_pct": None,
            "headroom_p50_usd": round(-expected_usd, 4),
        }

    if cap <= 0:
        return {
            "status": "exceeds_expected",
            "label": "Over target budget ($0.00 cap)" if cap_source == "target_budget" else "Over remaining budget",
            "cap_usd": 0.0,
            "cap_source": cap_source,
            "utilization_p50_pct": 100.0,
            "utilization_p90_pct": 100.0,
            "headroom_p50_usd": round(-expected_usd, 4),
        }

    u50 = round((expected_usd / cap) * 100.0, 1)
    u90 = round((p90_usd / cap) * 100.0, 1)
    if expected_usd > cap:
        status, label = "exceeds_expected", f"Over cap (P50 uses {u50:.0f}%)"
    elif p90_usd > cap:
        status, label = "exceeds_p90", f"Tight — P90 tail exceeds cap ({u90:.0f}%)"
    elif u50 >= 70.0:
        status, label = "fits_tight", f"Fits tightly ({u50:.0f}% of cap)"
    else:
        status, label = "fits_comfortably", f"Fits comfortably ({u50:.0f}% of cap)"

    return {
        "status": status,
        "label": label,
        "cap_usd": round(cap, 4),
        "cap_source": cap_source,
        "utilization_p50_pct": u50,
        "utilization_p90_pct": u90,
        "headroom_p50_usd": round(cap - expected_usd, 4),
    }


def _project_actual_spend(store: Store, project_id: str | None) -> float:
    """Sum settled metered ledger charges linked to tasks belonging to a project."""
    if not project_id:
        return 0.0
    row = store.one(
        "SELECT COALESCE(SUM(l.settled_usd), 0) s FROM ledger l "
        "JOIN tasks t ON t.id = l.task_ref "
        "WHERE t.project_id=? AND l.status='settled' AND l.billing_basis='metered'",
        (project_id,),
    )
    return round(float(row["s"] or 0.0), 4)


def estimate(store: Store, payload: dict | None = None) -> dict:
    """Compute a complete, nuanced, non-binding cost plan for a project or custom goal."""
    p = payload or {}
    cal = calibrate(store)
    bud = ledger.totals(store)

    project_id = str(p.get("project_id") or "").strip() or None
    project_name = None
    done_steps_count = 0
    steps_source = "custom_steps"

    raw_steps = p.get("steps")
    goal = str(p.get("goal") or "").strip()

    if project_id:
        proj = store.one("SELECT id, name FROM projects WHERE id=?", (project_id,))
        if not proj:
            raise KeyError("project not found")
        project_name = proj["name"]

    if raw_steps:
        steps = _normalize_steps(raw_steps)
        steps_source = "custom_steps"
    elif project_id and not goal:
        rows = plan.effective_items(store, project_id)
        include_done = bool(p.get("include_done"))
        done_steps_count = sum(1 for r in rows if r["status"] == "done")
        picked = [r for r in rows if include_done or r["status"] != "done"]
        steps = [
            {"id": r["id"], "title": redact(r["content"]), "kind": classify_step(r["content"]), "status": r["status"]}
            for r in picked
        ]
        steps_source = "project_plan"
        if not steps:
            steps, steps_source = decompose_goal(f"Build and verify next milestone for {project_name}")
            steps_source = "project_placeholder"
    elif goal:
        steps, steps_source = decompose_goal(goal)
    else:
        steps, steps_source = decompose_goal("Design, implement, test, and review a new feature")
        steps_source = "sample_template"

    if not steps:
        raise ValueError("provide a project, a goal, or at least one step to estimate")

    strategy = str(p.get("strategy") or "hybrid_cascade")
    if strategy not in EXECUTION_STRATEGIES:
        raise ValueError(f"unknown execution strategy: {strategy}")

    context_strategy = str(p.get("context_strategy") or "step_isolation")
    if context_strategy not in CONTEXT_STRATEGIES:
        raise ValueError(f"unknown context strategy: {context_strategy}")

    cache_hit_rate = _finite(p.get("cache_hit_rate"), 0.75, 0.0, 0.95)
    output_budget = str(p.get("output_budget") or "standard")
    if output_budget not in _OUTPUT_BUDGET_MULT:
        output_budget = "standard"

    retry_override = p.get("retry_rate")
    if retry_override is not None and retry_override != "":
        base_retry_rate = _finite(retry_override, cal["calibrated_retry_rate"], 0.0, 0.70)
        retry_source = "user_override"
    else:
        base_retry_rate = cal["calibrated_retry_rate"]
        retry_source = cal["source"]

    base_ctx_auto, ctx_detail = project_context_tokens(store, project_id)
    if p.get("base_context_tokens") is not None and p.get("base_context_tokens") != "":
        base_context = _int_clamped(p.get("base_context_tokens"), base_ctx_auto, 500, 128000)
        ctx_detail = f"custom base context ({base_context:,} tokens)"
    else:
        base_context = base_ctx_auto

    custom_rates = p.get("custom_rates") if isinstance(p.get("custom_rates"), dict) else None

    budget_cap = None
    if p.get("budget_usd") is not None and p.get("budget_usd") != "":
        budget_cap = _finite(p.get("budget_usd"), 0.0, 0.0, 100000.0)

    # Calibrate wall-clock pacing from real task history when enough samples exist
    duration_scale = 1.0
    if cal["median_task_s"] and cal["duration_samples"] >= 3:
        # Typical multi-turn Studio build task ~60s baseline; clamp scaling to avoid skew
        duration_scale = max(0.35, min(2.5, cal["median_task_s"] / 55.0))

    primary = _simulate_plan_core(
        steps, base_context, strategy, context_strategy, cache_hit_rate,
        base_retry_rate, output_budget, custom_rates, duration_scale,
    )

    # Optimization savings waterfall starting from worst-case Naive Full History + All-Frontier
    naive_frontier = _simulate_plan_core(
        steps, base_context, "api_frontier", "naive_full", 0.0,
        base_retry_rate, output_budget, custom_rates, duration_scale,
    )
    iso_frontier_nocache = _simulate_plan_core(
        steps, base_context, "api_frontier", "step_isolation", 0.0,
        base_retry_rate, output_budget, custom_rates, duration_scale,
    )
    iso_frontier_cached = _simulate_plan_core(
        steps, base_context, "api_frontier", "step_isolation", cache_hit_rate,
        base_retry_rate, output_budget, custom_rates, duration_scale,
    )
    iso_cascade_cached = _simulate_plan_core(
        steps, base_context, "api_cascade", "step_isolation", cache_hit_rate,
        base_retry_rate, output_budget, custom_rates, duration_scale,
    )
    naive_base = naive_frontier["totals"]["cost_per_success_usd"]
    waterfall = [
        {
            "id": "naive_frontier",
            "label": "Naive baseline (All-frontier, O(N²) full history, no cache)",
            "cost_usd": round(naive_base, 4),
            "saved_usd": 0.0,
            "saved_pct": 0.0,
        },
        {
            "id": "step_isolation",
            "label": "Step isolation (reset context between steps)",
            "cost_usd": round(iso_frontier_nocache["totals"]["cost_per_success_usd"], 4),
            "saved_usd": round(max(0.0, naive_base - iso_frontier_nocache["totals"]["cost_per_success_usd"]), 4),
            "saved_pct": round(
                (max(0.0, naive_base - iso_frontier_nocache["totals"]["cost_per_success_usd"]) / naive_base) * 100.0, 1
            ) if naive_base > 0 else 0.0,
        },
        {
            "id": "prefix_cache",
            "label": f"Prefix prompt caching ({int(round(cache_hit_rate * 100))}% hit rate)",
            "cost_usd": round(iso_frontier_cached["totals"]["cost_per_success_usd"], 4),
            "saved_usd": round(
                max(0.0, iso_frontier_nocache["totals"]["cost_per_success_usd"]
                    - iso_frontier_cached["totals"]["cost_per_success_usd"]), 4
            ),
            "saved_pct": round(
                (max(0.0, iso_frontier_nocache["totals"]["cost_per_success_usd"]
                     - iso_frontier_cached["totals"]["cost_per_success_usd"]) / naive_base) * 100.0, 1
            ) if naive_base > 0 else 0.0,
        },
        {
            "id": "model_cascade",
            "label": "Tiered model routing (Luna / Sol / Astra by step)",
            "cost_usd": round(iso_cascade_cached["totals"]["cost_per_success_usd"], 4),
            "saved_usd": round(
                max(0.0, iso_frontier_cached["totals"]["cost_per_success_usd"]
                    - iso_cascade_cached["totals"]["cost_per_success_usd"]), 4
            ),
            "saved_pct": round(
                (max(0.0, iso_frontier_cached["totals"]["cost_per_success_usd"]
                     - iso_cascade_cached["totals"]["cost_per_success_usd"]) / naive_base) * 100.0, 1
            ) if naive_base > 0 else 0.0,
        },
        {
            "id": "selected",
            "label": f"Selected strategy ({EXECUTION_STRATEGIES[strategy]['label']})",
            "cost_usd": round(primary["totals"]["cost_per_success_usd"], 4),
            "saved_usd": round(max(0.0, naive_base - primary["totals"]["cost_per_success_usd"]), 4),
            "saved_pct": round(
                (max(0.0, naive_base - primary["totals"]["cost_per_success_usd"]) / naive_base) * 100.0, 1
            ) if naive_base > 0 else 0.0,
        },
    ]

    # Side-by-side strategy comparison for the exact same plan
    compare_order = [
        ("subscription_local", context_strategy),
        ("hybrid_cascade", context_strategy),
        ("api_cascade", context_strategy),
        ("api_balanced", context_strategy),
        ("api_frontier", context_strategy),
        ("api_frontier", "naive_full"),
    ]
    comparisons = []
    for sid, cstrat in compare_order:
        sim = _simulate_plan_core(
            steps, base_context, sid, cstrat,
            0.0 if cstrat == "naive_full" else cache_hit_rate,
            base_retry_rate, output_budget, custom_rates, duration_scale,
        )
        t = sim["totals"]
        fit = _budget_fit(
            t["cost_per_success_usd"], t["p90_with_retries_usd"],
            budget_cap, bud["runtime_month_remaining"], bud["runtime_limit"],
        )
        label = (
            "All-frontier (naive O(N²))" if (sid == "api_frontier" and cstrat == "naive_full")
            else EXECUTION_STRATEGIES[sid]["label"]
        )
        comparisons.append({
            "strategy": sid,
            "context_strategy": cstrat,
            "label": label,
            "p50_usd": t["p50_usd"],
            "p90_usd": t["p90_usd"],
            "cost_per_success_usd": t["cost_per_success_usd"],
            "api_equiv_p50_usd": t["api_equiv_p50_usd"],
            "tokens_p50": t["tokens_p50"]["total"],
            "duration_p50_s": t["duration_p50_s"],
            "loop_context_multiplier": t["loop_context_multiplier"],
            "budget_fit": fit,
            "selected": (sid == strategy and cstrat == context_strategy),
        })

    budget_fit = _budget_fit(
        primary["totals"]["cost_per_success_usd"],
        primary["totals"]["p90_with_retries_usd"],
        budget_cap,
        bud["runtime_month_remaining"],
        bud["runtime_limit"],
    )

    # Actionable, data-driven recommendations (never boilerplate)
    recs: list[str] = []
    if primary["steps"]:
        top_step = max(primary["steps"], key=lambda s: s["cost_per_success_usd"] or s["api_equiv_p50_usd"])
        if top_step["share_pct"] >= 35.0 and len(primary["steps"]) > 1:
            recs.append(
                f"Hotspot: \"{top_step['title'][:60]}\" drives {top_step['share_pct']:.0f}% of plan cost "
                f"({top_step['dominant_driver']}). Splitting it into smaller isolated steps caps quadratic turn growth."
            )
    if context_strategy in ("naive_full", "prompt_cache") and naive_base > 0:
        iso_save = round(
            max(0.0, primary["totals"]["cost_per_success_usd"] - iso_cascade_cached["totals"]["cost_per_success_usd"]), 3
        )
        if iso_save > 0.005:
            recs.append(
                f"Switching from shared session ({context_strategy}) to step isolation + tiered routing "
                f"cuts expected cost by ~${iso_save:.2f}."
            )
    if primary["cheap_trap_steps"]:
        recs.append(
            f"Retry trap: {len(primary['cheap_trap_steps'])} high-complexity step(s) are assigned below their "
            f"preferred tier; elevated retry probability erodes per-token savings."
        )
    if budget_fit["status"] in ("exceeds_expected", "exceeds_p90"):
        hyb = next((c for c in comparisons if c["strategy"] == "hybrid_cascade"), None)
        if hyb and hyb["cost_per_success_usd"] < primary["totals"]["cost_per_success_usd"]:
            recs.append(
                f"To stay inside budget, Hybrid (Sub + Frontier) lowers expected metered spend to "
                f"${hyb['cost_per_success_usd']:.2f} (P90 ${hyb['p90_usd']:.2f})."
            )
    if strategy == "subscription_local" and primary["totals"]["api_equiv_p50_usd"] > 0:
        recs.append(
            f"$0.00 incremental on subscription/local routes — avoiding ~${primary['totals']['api_equiv_p50_usd']:.2f} "
            f"(P90 ~${primary['totals']['api_equiv_p90_usd']:.2f}) in equivalent metered API spend."
        )

    return {
        "non_binding": True,
        "project_id": project_id,
        "project_name": project_name,
        "goal": redact(goal)[:240],
        "steps_source": steps_source,
        "done_steps_count": done_steps_count,
        "actual_project_spend_usd": _project_actual_spend(store, project_id),
        "config": {
            "strategy": strategy,
            "strategy_label": EXECUTION_STRATEGIES[strategy]["label"],
            "context_strategy": context_strategy,
            "context_strategy_label": CONTEXT_STRATEGIES[context_strategy]["label"],
            "cache_hit_rate": round(cache_hit_rate, 2),
            "retry_rate": round(base_retry_rate, 3),
            "retry_source": retry_source,
            "output_budget": output_budget,
            "base_context_tokens": base_context,
            "base_context_detail": ctx_detail,
            "budget_usd": budget_cap,
        },
        "totals": primary["totals"],
        "budget_fit": budget_fit,
        "steps": primary["steps"],
        "waterfall": waterfall,
        "comparisons": comparisons,
        "recommendations": recs,
        "calibration": cal,
    }


def save_scenario(store: Store, payload: dict) -> dict:
    """Persist a planned goal/budget scenario in SQLite (archive-only; never deleted)."""
    ensure_schema(store)
    est = estimate(store, payload)
    title = " ".join(str(payload.get("title") or "").split())[:120]
    if not title:
        title = (est["goal"] or est["project_name"] or "Untitled goal plan")[:120]
    if len(title) < 2:
        raise ValueError("give the cost plan a title or goal")

    sid = new_id("cpl")
    now = time.time()
    cap = est["config"]["budget_usd"]
    if cap is None:
        cap = est["totals"]["p90_with_retries_usd"]
    with store.write_lock:
        store.x(
            "INSERT INTO cost_plans(id,project_id,title,goal,steps_json,config_json,estimate_json,"
            "budget_cap_usd,archived,created,updated) VALUES(?,?,?,?,?,?,?,?,0,?,?)",
            (
                sid,
                est["project_id"],
                redact(title),
                redact(est["goal"]),
                json.dumps(est["steps"]),
                json.dumps(est["config"]),
                json.dumps({"totals": est["totals"], "budget_fit": est["budget_fit"]}),
                cap,
                now,
                now,
            ),
        )
    return get_scenario(store, sid)


def get_scenario(store: Store, sid: str) -> dict:
    ensure_schema(store)
    row = store.one("SELECT * FROM cost_plans WHERE id=?", (sid,))
    if not row:
        raise KeyError("cost plan not found")
    return _hydrate_scenario(store, row)


def _hydrate_scenario(store: Store, row: dict) -> dict:
    steps = json.loads(row["steps_json"])
    cfg = json.loads(row["config_json"])
    est = json.loads(row["estimate_json"])
    actual_usd = _project_actual_spend(store, row["project_id"])
    return {
        "id": row["id"],
        "project_id": row["project_id"],
        "title": row["title"],
        "goal": row["goal"],
        "step_count": len(steps),
        "steps": steps,
        "config": cfg,
        "totals": est.get("totals", {}),
        "budget_fit": est.get("budget_fit", {}),
        "budget_cap_usd": row["budget_cap_usd"],
        "actual_usd": actual_usd,
        "archived": bool(row["archived"]),
        "created": row["created"],
        "updated": row["updated"],
    }


def list_scenarios(store: Store, *, include_archived: bool = False) -> list[dict]:
    ensure_schema(store)
    q = "SELECT * FROM cost_plans" + ("" if include_archived else " WHERE archived=0") + " ORDER BY updated DESC LIMIT 50"
    return [_hydrate_scenario(store, r) for r in store.q(q)]


def archive_scenario(store: Store, sid: str) -> dict:
    """Archive a saved cost plan (owner data is archived, never deleted)."""
    ensure_schema(store)
    row = store.one("SELECT id FROM cost_plans WHERE id=?", (sid,))
    if not row:
        raise KeyError("cost plan not found")
    store.x("UPDATE cost_plans SET archived=1, updated=? WHERE id=?", (time.time(), sid))
    return get_scenario(store, sid)


def project_forecasts(store: Store) -> list[dict]:
    """Build dynamic live cost & workload forecasts for every active project with open plan items."""
    plan.ensure_schema(store)
    projs = store.q("SELECT id, name, provider_default FROM projects WHERE archived=0 ORDER BY created DESC")
    out = []
    for pr in projs:
        items = plan.effective_items(store, pr["id"])
        open_items = [r for r in items if r["status"] != "done"]
        done_count = len(items) - len(open_items)
        actual_usd = _project_actual_spend(store, pr["id"])
        if not open_items:
            continue
        est = estimate(store, {
            "project_id": pr["id"],
            "strategy": "hybrid_cascade",
            "context_strategy": "step_isolation",
        })
        api_est = _simulate_plan_core(
            [{"id": r["id"], "title": redact(r["content"]), "kind": classify_step(r["content"]), "status": r["status"]}
             for r in open_items],
            est["config"]["base_context_tokens"],
            "api_cascade",
            "step_isolation",
            0.75,
            est["config"]["retry_rate"],
            "standard",
            None,
            1.0,
        )["totals"]
        out.append({
            "project_id": pr["id"],
            "name": pr["name"],
            "provider_default": pr["provider_default"],
            "open_steps": len(open_items),
            "done_steps": done_count,
            "hybrid_p50_usd": est["totals"]["cost_per_success_usd"],
            "hybrid_p90_usd": est["totals"]["p90_with_retries_usd"],
            "api_cascade_p50_usd": api_est["cost_per_success_usd"],
            "api_cascade_p90_usd": api_est["p90_with_retries_usd"],
            "api_equiv_p50_usd": est["totals"]["api_equiv_p50_usd"],
            "turns_p50": est["totals"]["turns_p50"],
            "duration_p50_s": est["totals"]["duration_p50_s"],
            "actual_spend_usd": actual_usd,
        })
    return out


def dynamic_envelopes(store: Store, *, forecasts: list[dict] | None = None,
                      scenarios: list[dict] | None = None) -> list[dict]:
    """Dynamic replacement for the legacy static allocation list (used by Evidence & report export)."""
    pf = forecasts if forecasts is not None else project_forecasts(store)
    sc = scenarios if scenarios is not None else list_scenarios(store)
    envelopes = []
    for f in pf:
        envelopes.append({
            "kind": "project_plan",
            "id": f["project_id"],
            "envelope": f"{f['name']} ({f['open_steps']} open step{'s' if f['open_steps'] != 1 else ''})",
            "expected": round(f["api_cascade_p50_usd"], 4),
            "cap": round(f["api_cascade_p90_usd"], 4),
            "hybrid_expected": round(f["hybrid_p50_usd"], 4),
            "spent": round(f["actual_spend_usd"], 4),
            "steps": f["open_steps"],
        })
    for s in sc:
        t = s.get("totals") or {}
        envelopes.append({
            "kind": "saved_scenario",
            "id": s["id"],
            "envelope": f"Scenario: {s['title']} ({s['step_count']} steps)",
            "expected": round(float(t.get("cost_per_success_usd", t.get("p50_usd", 0.0))), 4),
            "cap": round(float(s["budget_cap_usd"] if s["budget_cap_usd"] is not None else t.get("p90_usd", 0.0)), 4),
            "spent": round(float(s.get("actual_usd", 0.0)), 4),
            "steps": s["step_count"],
        })
    return envelopes


def overview(store: Store) -> dict:
    """Return full live planner metadata: pricing, SQLite calibration, project forecasts, saved plans."""
    ensure_schema(store)
    cal = calibrate(store)
    pf = project_forecasts(store)
    sc = list_scenarios(store)
    projs = store.q("SELECT id, name, provider_default FROM projects WHERE archived=0 ORDER BY created DESC")
    bud = ledger.totals(store)
    return {
        "pricing": pricing_catalog(store),
        "calibration": cal,
        "projects": [{"id": r["id"], "name": r["name"], "provider_default": r["provider_default"]} for r in projs],
        "project_forecasts": pf,
        "saved_plans": sc,
        "strategies": {k: {"label": v["label"], "description": v["description"]} for k, v in EXECUTION_STRATEGIES.items()},
        "context_strategies": {k: {"label": v["label"], "description": v["description"]} for k, v in CONTEXT_STRATEGIES.items()},
        "archetypes": {
            k: {
                "label": v["label"],
                "turns": list(v["turns"]),
                "tool_tokens": v["tool_tokens"],
                "output_tokens": v["output_tokens"],
                "retry_risk": v["retry_risk"],
                "preferred_tier": v["preferred_tier"],
            }
            for k, v in ARCHETYPES.items()
        },
        "runtime_budget": {
            "limit_usd": bud["runtime_limit"],
            "settled_usd": bud["runtime_month_settled"],
            "outstanding_usd": bud["runtime_month_outstanding"],
            "remaining_usd": bud["runtime_month_remaining"],
        },
    }
