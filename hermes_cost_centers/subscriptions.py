"""Subscription plans: usage as a percentage of a window, shared out by quota.

A subscription plan (a flat-fee coding-agent seat, say) has no dollar ledger.
What it has is a reading, taken now and then, of how much of each window is
used (``five_hour``, ``seven_day``), and a record of the runs that used it.
This module turns those into the plan's state, and splits the week's usage
between cost centers so that each can be held to its ``quota_share``.

The attribution rule, for the current week (it ends at the latest weekly
reading's ``resets_at`` and starts seven days before):

- U is the latest weekly ``used_pct``.
- Between two consecutive weekly readings, a rise in ``used_pct`` while no run
  was active is **unattributed**: something outside this fleet used the plan.
  A fall is a reset and counts as 0.
- The rest, U minus the unattributed part, is **attributed**, and split between
  cost centers by the weight of their runs in the week (by run count if every
  weight is 0). A run's cost center is its ``line``; a line that names no cost
  center is counted under ``(no cost center)``.

Everything here except ``read_source`` is pure, so tests drive it directly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

from .config import Config

FIVE_HOUR, SEVEN_DAY = "five_hour", "seven_day"
WINDOWS = (FIVE_HOUR, SEVEN_DAY)
WEEK = timedelta(days=7)
NO_CENTER = "(no cost center)"
# Readings and runs are read back this far: a whole week, and a day to spare.
LOOKBACK = timedelta(days=8)


@dataclass(frozen=True)
class Reading:
    subscription: str
    window: str
    used_pct: float
    resets_at: Optional[datetime]
    read_at: datetime
    login_ok: Optional[bool]


@dataclass(frozen=True)
class Run:
    run_id: str
    subscription: str
    line: Optional[str]
    card: Optional[str]
    role: Optional[str]
    started: datetime
    ended: datetime
    weight: float


def _time(value: Any) -> Optional[datetime]:
    if value is None or value == "":
        return None
    from .adapters.sql import as_datetime

    return as_datetime(value)


def _iso(t: Optional[datetime]) -> Optional[str]:
    return t.astimezone(timezone.utc).isoformat(timespec="seconds") if t else None


def _round(x: float) -> float:
    return round(x, 3)


def _need(names: list[str], cols: set[str], query: str) -> None:
    missing = cols - set(names)
    if missing:
        raise ValueError(f"subscriptions.source.{query} must return columns {sorted(missing)}")


def parse_readings(names: list[str], records: Iterable[tuple]) -> list[Reading]:
    _need(names, {"subscription", "window", "used_pct", "resets_at", "read_at", "login_ok"},
          "readings_query")
    out = []
    for record in records:
        r = dict(zip(names, record))
        read_at = _time(r["read_at"])
        if r["window"] not in WINDOWS or r["used_pct"] is None or read_at is None:
            continue
        ok = r["login_ok"]
        out.append(Reading(
            subscription=str(r["subscription"]), window=r["window"],
            used_pct=min(100.0, max(0.0, float(r["used_pct"]))),
            resets_at=_time(r["resets_at"]), read_at=read_at,
            login_ok=None if ok is None else bool(ok)))
    return out


def parse_runs(names: list[str], records: Iterable[tuple]) -> list[Run]:
    _need(names, {"run_id", "subscription", "line", "card", "role", "started", "ended", "weight"},
          "runs_query")
    out = []
    for record in records:
        r = dict(zip(names, record))
        started, ended = _time(r["started"]), _time(r["ended"])
        if started is None or ended is None:
            continue
        out.append(Run(
            run_id=str(r["run_id"]), subscription=str(r["subscription"]),
            line=None if r["line"] is None else str(r["line"]),
            card=r["card"], role=r["role"], started=started, ended=ended,
            weight=max(0.0, float(r["weight"] or 0))))
    return out


def read_source(source: dict, since: datetime) -> tuple[list[Reading], list[Run]]:
    """Both queries against the configured database. Raises on any failure."""
    from .adapters.sql import execute

    url = source.get("url") or os.environ.get(source.get("url_env", ""), "")
    if not url:
        raise ValueError("subscriptions.source: no url (set url, or the env var named by url_env)")
    params = {"since": since}
    readings = parse_readings(*execute(url, source["readings_query"], params, "subscriptions.source.url"))
    runs = parse_runs(*execute(url, source["runs_query"], params, "subscriptions.source.url"))
    return readings, runs


def _overlaps(run: Run, start: datetime, end: datetime) -> bool:
    return run.started <= end and run.ended >= start


def unattributed_pct(weekly: list[Reading], runs: list[Run]) -> float:
    """Rises between consecutive readings while no run was active."""
    total = 0.0
    ordered = sorted(weekly, key=lambda r: r.read_at)
    for r1, r2 in zip(ordered, ordered[1:]):
        rise = r2.used_pct - r1.used_pct
        if rise > 0 and not any(_overlaps(run, r1.read_at, r2.read_at) for run in runs):
            total += rise
    return total


def attribute(attributed: float, runs: list[Run], centers: Iterable[str]) -> dict[str, dict]:
    """Split ``attributed`` percent between cost centers by run weight.

    Returns {center: {"used_pct", "runs"}} for every center with a run. A run
    whose line is not in ``centers`` counts under NO_CENTER.
    """
    known = set(centers)
    weight: dict[str, float] = {}
    count: dict[str, int] = {}
    for run in runs:
        name = run.line if run.line in known else NO_CENTER
        weight[name] = weight.get(name, 0.0) + run.weight
        count[name] = count.get(name, 0) + 1
    total_w, total_n = sum(weight.values()), sum(count.values())
    out = {}
    for name in count:
        share = weight[name] / total_w if total_w > 0 else count[name] / total_n
        out[name] = {"used_pct": attributed * share, "runs": count[name]}
    return out


def _week_split(weekly: list[Reading], plan_runs: list[Run], start: datetime,
                end: datetime) -> tuple[float, list[Run]]:
    """The attributed percent of the week [start, end), and the week's runs."""
    in_week = [r for r in weekly if start <= r.read_at < end]
    total = in_week[-1].used_pct if in_week else 0.0
    week_runs = [r for r in plan_runs if start <= r.ended < end]
    unattributed = min(total, unattributed_pct(in_week, plan_runs))
    attributed = max(0.0, total - unattributed) if week_runs else 0.0
    return attributed, week_runs


def _week_ends(weekly: list[Reading]) -> list[datetime]:
    """Each distinct week a plan has reported, by its reset time. Two resets
    within an hour of each other are the same week, read twice."""
    ends: list[datetime] = []
    for t in sorted(r.resets_at for r in weekly if r.resets_at):
        if not ends or t - ends[-1] > timedelta(hours=1):
            ends.append(t)
        else:
            ends[-1] = t
    return ends


def daily(cfg: Config, readings: list[Reading], runs: list[Run], start: datetime,
          end: datetime) -> dict[str, dict[str, dict[str, float]]]:
    """Each cost center's plan usage per day, as a percent of that plan's week.

    Returns {center: {plan: {"YYYY-MM-DD": pct}}}, days in the config's
    timezone, for runs that ended in [start, end). Each week's attributed
    percent is split between its runs by weight, as for the current week, and
    a run's part counts on the day it ended. A run in a week the plan never
    reported a reset for is not counted. Runs whose line names no cost center
    are left out.
    """
    out: dict[str, dict[str, dict[str, float]]] = {}
    for plan_name in cfg.subscriptions.plans if cfg.subscriptions else {}:
        weekly = sorted((r for r in readings if r.subscription == plan_name and r.window == SEVEN_DAY),
                        key=lambda r: r.read_at)
        plan_runs = [r for r in runs if r.subscription == plan_name]
        for week_end in _week_ends(weekly):
            week_start = week_end - WEEK
            if week_end <= start or week_start >= end:
                continue
            attributed, week_runs = _week_split(weekly, plan_runs, week_start, week_end)
            if not week_runs:
                continue
            total_w = sum(r.weight for r in week_runs)
            for run in week_runs:
                if run.line not in cfg.cost_centers or not start <= run.ended < end:
                    continue
                part = attributed * (run.weight / total_w if total_w > 0 else 1 / len(week_runs))
                day = run.ended.astimezone(cfg.timezone).strftime("%Y-%m-%d")
                days = out.setdefault(run.line, {}).setdefault(plan_name, {})
                days[day] = days.get(day, 0.0) + part
    return {c: {p: {d: _round(v) for d, v in sorted(days.items())} for p, days in plans.items()}
            for c, plans in out.items()}


def plan_state(cfg: Config, plan_name: str, readings: list[Reading], runs: list[Run],
               now: datetime) -> dict:
    plan = cfg.subscriptions.plans[plan_name]
    mine = sorted((r for r in readings if r.subscription == plan_name), key=lambda r: r.read_at)
    plan_runs = [r for r in runs if r.subscription == plan_name]
    latest = mine[-1] if mine else None
    windows = {}
    for w in WINDOWS:
        last = next((r for r in reversed(mine) if r.window == w), None)
        if last:
            # A reading taken around a run may not carry the reset time; use the
            # newest one that does, if that reset is still ahead of the reading.
            resets = next((r.resets_at for r in reversed(mine)
                           if r.window == w and r.resets_at and r.resets_at > last.read_at), None)
            windows[w] = {"used_pct": _round(last.used_pct), "resets_at": _iso(resets)}
    # Likewise the login's health: the newest reading that reports it.
    login = next((r.login_ok for r in reversed(mine) if r.login_ok is not None), None)

    out: dict[str, Any] = {
        "label": plan.label,
        "read_at": _iso(latest.read_at) if latest else None,
        "age_seconds": (now - latest.read_at).total_seconds() if latest else None,
        "login_ok": login,
        "windows": windows,
        "week": None,
        "attributed_pct": 0.0,
        "unattributed_pct": 0.0,
        "cost_centers": {},
    }

    weekly = [r for r in mine if r.window == SEVEN_DAY]
    ends = [r.resets_at for r in weekly if r.resets_at]
    used: dict[str, dict] = {}
    if ends:
        end = max(ends)
        start = end - WEEK
        out["week"] = {"start": _iso(start), "end": _iso(end)}
        in_week = [r for r in weekly if start <= r.read_at < end]
        total = in_week[-1].used_pct if in_week else 0.0
        attributed, week_runs = _week_split(weekly, plan_runs, start, end)
        out["attributed_pct"] = _round(attributed)
        out["unattributed_pct"] = _round(total - attributed)
        used = attribute(attributed, week_runs, cfg.cost_centers)

    rows = {}
    for name, center in cfg.cost_centers.items():
        share = center.quota_share.get(plan_name)
        if share is None and name not in used:
            continue
        u = used.get(name, {"used_pct": 0.0, "runs": 0})
        rows[name] = {"used_pct": _round(u["used_pct"]), "share_pct": share,
                      "spent": share is not None and u["used_pct"] >= share, "runs": u["runs"]}
    if NO_CENTER in used:
        rows[NO_CENTER] = {"used_pct": _round(used[NO_CENTER]["used_pct"]), "share_pct": None,
                           "spent": False, "runs": used[NO_CENTER]["runs"]}
    out["cost_centers"] = rows
    return out


def evaluate(cfg: Config, readings: list[Reading], runs: list[Run], now: datetime) -> dict:
    return {name: plan_state(cfg, name, readings, runs, now) for name in cfg.subscriptions.plans}


def fetch(cfg: Config, since: datetime, reader=read_source) -> tuple[list[Reading], list[Run]]:
    """Readings and runs since ``since``. Raises on a source error."""
    return reader(dict(cfg.subscriptions.source), since)


def state_for(cfg: Config, now: datetime, reader=read_source,
              fetched: Optional[tuple[list[Reading], list[Run]]] = None) -> dict:
    """The keys this adds to the budget state. Never raises: a source that
    can't be read is reported as ``subscriptions_error``, and the plans are
    still listed, with no readings. ``fetched`` is data already read (it must
    reach back at least LOOKBACK); otherwise this reads it."""
    if cfg.subscriptions is None:
        return {}
    try:
        readings, runs = fetched if fetched is not None else fetch(cfg, now - LOOKBACK, reader)
        return {"subscriptions": evaluate(cfg, readings, runs, now)}
    except Exception as exc:
        try:
            plans = evaluate(cfg, [], [], now)
        except Exception:
            plans = {}
        return {"subscriptions": plans, "subscriptions_error": f"{type(exc).__name__}: {exc}"[:500]}


def quota(cfg: Config, state: Optional[dict], profile: str, center: Optional[str],
          now: datetime) -> Optional[dict]:
    """Where a worker's card on ``center``'s board stands against its share.

    None if the profile is on no plan. Otherwise a dict with ``plan`` (a Plan)
    and ``spent`` (bool), plus ``used_pct``, ``share_pct`` and ``week_end``
    when they're known. Not spent whenever anything is unknown: no share, no
    reading, or a week that ended without a newer reading.
    """
    plan = cfg.plan_for(profile)
    if plan is None:
        return None
    out: dict[str, Any] = {"plan": plan, "spent": False}
    c = cfg.cost_centers.get(center or "")
    share = c.quota_share.get(plan.name) if c else None
    if share is None:
        return out
    p = ((state or {}).get("subscriptions") or {}).get(plan.name) or {}
    week = p.get("week") or {}
    row = (p.get("cost_centers") or {}).get(center) or {}
    if not week.get("end") or not row:
        return out
    end = datetime.fromisoformat(week["end"])
    if now >= end:
        return out  # the week rolled over: last week's usage holds nothing
    used = row.get("used_pct") or 0.0
    out.update(used_pct=used, share_pct=share, week_end=week["end"], spent=used >= share)
    return out
