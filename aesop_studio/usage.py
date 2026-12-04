"""Usage tracking and reset estimation for the Evidence view.

The idea (tracked services, used vs remaining in the current window, a reset shown as a local clock time plus time
left, and "at this pace" forecasts) is adapted from the documented behaviour of the MIT-licensed PhoneBox AI-quota
cards. Nothing here calls a provider CLI or reads a credential: every number comes from Studio's own ledger, task
records and the per-model quota state Studio already stores.

Counts are local usage (runs Studio dispatched), never the account allowance held by the provider.
"""
from __future__ import annotations

import json
import time

from . import ledger, providers
from .store import Store

MIN_PACE_ELAPSED_S = 3600  # a forecast from less than an hour of history is noise


def month_window(now: float) -> tuple[float, float]:
    """Local calendar month containing `now`: the same window ledger.runtime_month_* totals use."""
    t = time.localtime(now)
    start = time.mktime((t.tm_year, t.tm_mon, 1, 0, 0, 0, 0, 0, -1))
    y, m = (t.tm_year + 1, 1) if t.tm_mon == 12 else (t.tm_year, t.tm_mon + 1)
    return start, time.mktime((y, m, 1, 0, 0, 0, 0, 0, -1))


def fmt_left(seconds: float) -> str:
    s = max(0, int(seconds))
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    return f"{m}m" if m else "under 1m"


def fmt_clock(epoch: float) -> str:
    return time.strftime("%a %b %d, %I:%M %p", time.localtime(epoch)).replace(" 0", " ")


def estimate(*, used: float, limit: float | None, window_start: float, window_end: float | None, now: float,
             reset_at: float | None = None) -> dict:
    """Used, remaining and reset for one tracked window.

    `reset_at` is a reset the provider (or Studio's model-quota record) reported; without it the reset is estimated
    from the window end and labelled as an estimate. No window end means the allowance never resets.
    """
    reported = reset_at is not None and reset_at > now
    end = reset_at if reported else window_end
    out: dict = {"used": round(used, 6), "limit": limit, "remaining": None, "percent_used": None,
                 "resets_at": None, "resets_at_text": None, "resets_in_s": None, "resets_in_text": None,
                 "reset_kind": None, "pace": None}
    if limit is not None and limit > 0:
        out["remaining"] = round(max(0.0, limit - used), 6)
        out["percent_used"] = round(min(100.0, used / limit * 100), 1)
    if end is not None:
        left = max(0.0, end - now)
        out.update(resets_at=end, resets_at_text=fmt_clock(end), resets_in_s=int(left),
                   resets_in_text=fmt_left(left), reset_kind="reported" if reported else "estimate")
    if limit and limit > 0 and used > 0 and window_end is not None:
        elapsed = now - window_start
        if elapsed >= MIN_PACE_ELAPSED_S:
            full_in = (limit - used) / (used / elapsed)
            if limit - used <= 0:
                out["pace"] = "Allowance used up"
            elif now + full_in < window_end:
                out["pace"] = f"At this pace: full in {fmt_left(full_in)}, before the reset"
            else:
                out["pace"] = "At this pace: lasts until the reset"
    return out


def _model_of(checkpoint: str | None) -> str | None:
    try:
        model = json.loads(checkpoint or "{}").get("model")
    except (ValueError, AttributeError):
        return None
    return model if isinstance(model, str) and model else None


def _spend(row) -> float:
    if row["status"] == "settled":
        return row["settled_usd"] or 0.0
    return row["reservation_usd"] or 0.0 if row["status"] in ("reserved", "ambiguous") else 0.0


def collect(store: Store, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    start, end = month_window(now)
    budget = ledger.totals(store)
    purpose = ledger.active_purpose(store)
    # A run counts only when a task really started (a process or API request launched). A reservation that was
    # refused or settled at $0 before dispatch is exposure bookkeeping, not usage; its spend still counts.
    rows = store.q("SELECT l.route, l.status, l.reservation_usd, l.settled_usd, t.checkpoint, "
                   "t.started IS NOT NULL AS dispatched FROM ledger l LEFT JOIN tasks t ON t.id = l.task_ref "
                   "WHERE l.created >= ?", (start,))
    first_mission = store.one("SELECT MIN(created) c FROM ledger WHERE purpose='mission'")["c"]
    routes = providers.cached(store)
    panels = []
    for rid, route in sorted(routes.items(), key=lambda kv: kv[1].get("display_name", kv[0])):
        if route.get("hidden") or rid == "simulated":
            continue
        metered = route.get("billing_basis") == "metered"
        usable = route.get("state") in providers.READY_STATES
        if not usable and not (metered and route.get("state") == "READY_METERED_DISABLED"):
            continue
        mine = [r for r in rows if r["route"] == rid]
        used = sum(_spend(r) for r in mine)
        runs = sum(1 for r in mine if r["dispatched"])
        models: dict[str, dict] = {}
        for r in mine:
            name = _model_of(r["checkpoint"])
            if name and (r["dispatched"] or _spend(r)):
                m = models.setdefault(name, {"model": name, "runs": 0, "used": 0.0})
                m["runs"] += 1 if r["dispatched"] else 0
                m["used"] += _spend(r)
        for ex in route.get("models_exhausted") or []:
            m = models.setdefault(ex["model"], {"model": ex["model"], "runs": 0, "used": 0.0})
            m["exhausted"] = True
            m["reset_text"] = ex.get("reset_text") or ""
            # expires_at is a retry hold when no reset was parsed; only show it as a reset when one was reported.
            m["reset_at"] = ex.get("expires_at") if m["reset_text"] else None
        if route.get("model_in_use"):
            models.setdefault(route["model_in_use"], {"model": route["model_in_use"], "runs": 0, "used": 0.0})["in_use"] = True
        for m in models.values():
            m["used"] = round(m["used"], 6)
            m["window"] = estimate(used=m["used"], limit=None, window_start=start,
                                   window_end=None if m.get("exhausted") and m.get("reset_at") is None else end,
                                   now=now, reset_at=m.get("reset_at"))
        panel = {"route": rid, "name": route.get("display_name", rid), "family": route.get("family"),
                 "state": route.get("state"), "billing_basis": route.get("billing_basis"), "metered": metered,
                 "runs": runs, "models": sorted(models.values(), key=lambda m: m["model"]), "off_reason": None,
                 "allowance": None, "limit_scope": None,
                 "window": estimate(used=used, limit=None, window_start=start, window_end=end, now=now)}
        if metered and purpose is None:
            panel["off_reason"] = "Off until you set a monthly operating limit or turn on the mission permit."
        elif metered and purpose == "runtime":
            panel["limit_scope"] = "monthly operating limit (shared by every metered route)"
            panel["allowance"] = estimate(used=budget["runtime_month_settled"] + budget["runtime_month_outstanding"],
                                          limit=budget["runtime_limit"], window_start=start, window_end=end, now=now)
        elif metered:
            panel["limit_scope"] = "mission ceiling (shared, one-time, never resets)"
            panel["allowance"] = estimate(used=budget["committed"], limit=budget["ceiling"],
                                          window_start=first_mission or start, window_end=None, now=now)
        panels.append(panel)
    return {"generated_at": now, "window": {"start": start, "end": end, "label": "calendar month (local time)"},
            "panels": panels,
            "note": "Counts are runs and spend Studio itself dispatched, not the allowance on your provider account. "
                    "Resets marked estimate follow Studio's monthly ledger window; a provider's own window may differ."}
