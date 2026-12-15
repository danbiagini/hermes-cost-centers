"""Loading and validating ``budgets.yaml``."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional
from zoneinfo import ZoneInfo

import yaml

ENV_CONFIG = "HERMES_COST_CENTERS_CONFIG"
DEFAULT_STATE_PATH = "/var/lib/hermes-cost-centers/state.json"


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Pace:
    on: bool = True
    headroom_days: float = 5.0


@dataclass(frozen=True)
class Enforce:
    """Which enforcement points act. Off by default: each one logs what it would
    have done until the operator switches it on, so the accounting can be watched
    against the decisions first."""

    admission: bool = False
    backstop: bool = False


@dataclass(frozen=True)
class Urgent:
    """Cards that may run ahead of pace. Nothing runs past the monthly budget.

    - ``created_by``: card creators that are the operator (fnmatch patterns).
    - ``answered_by``: comment authors whose comment just before the card's latest
      unblock means the operator answered it, so a conversation isn't held midway.
    - ``title_markers``: substrings of the title that mark a card time-critical
      (Hermes boards have no tags).
    """

    created_by: tuple[str, ...] = ()
    answered_by: tuple[str, ...] = ()
    title_markers: tuple[str, ...] = ()


@dataclass(frozen=True)
class CostCenter:
    name: str
    sources: tuple[str, ...]
    monthly_usd: Optional[float]  # None = unset: tracked, never enforced
    pace: Pace = field(default_factory=Pace)
    # Free text for the operator: why the number is what it is. A save from the
    # Budgets page prepends its dated reason here.
    note: Optional[str] = None
    # A free label for grouping (e.g. line, function, infra). Nothing reads it.
    kind: Optional[str] = None
    # Whether this cost center may start coding agents. Off unless switched on.
    coding_agents: bool = False
    # Plan name -> percent of that plan's weekly window this cost center may use
    # in a week. A plan not named here is unlimited.
    quota_share: Mapping[str, float] = field(default_factory=dict)

    @property
    def budgeted(self) -> bool:
        return self.monthly_usd is not None


@dataclass(frozen=True)
class Plan:
    """A subscription plan whose usage is a percentage of a window, not dollars.

    ``workers`` are the profiles that run on it. They are not dollar sources:
    admission holds them by the plan's quota shares instead of by budgets.
    """

    name: str
    label: str
    workers: tuple[str, ...] = ()


@dataclass(frozen=True)
class Subscriptions:
    # Where readings and runs come from: url or url_env, readings_query, runs_query.
    source: Mapping[str, Any]
    plans: Mapping[str, Plan]

    def plan_for(self, profile: str) -> Optional[Plan]:
        for plan in self.plans.values():
            if profile in plan.workers:
                return plan
        return None


@dataclass(frozen=True)
class Config:
    cost_centers: dict[str, CostCenter]
    timezone: ZoneInfo
    target_usd: Optional[float] = None
    hard_usd: Optional[float] = None
    account_note: Optional[str] = None
    # Days of trailing spend the account projection runs at; None is the
    # month-to-date average.
    projection_days: Optional[float] = None
    wrap_up: float = 0.80
    ledger: dict[str, Any] = field(default_factory=dict)
    state: dict[str, Any] = field(default_factory=dict)
    pricing: dict[str, Any] = field(default_factory=dict)
    interval_seconds: int = 60
    path: Optional[Path] = None
    enforce: "Enforce" = field(default_factory=lambda: Enforce())
    urgent: "Urgent" = field(default_factory=lambda: Urgent())
    kanban: dict[str, Any] = field(default_factory=dict)
    # The Budgets page may edit this file. False for a file generated from
    # somewhere else, which would overwrite the edit; `edit_note` says where.
    edit_enabled: bool = True
    edit_note: Optional[str] = None
    # None: no subscription plans are tracked.
    subscriptions: Optional[Subscriptions] = None

    def plan_for(self, profile: str) -> Optional[Plan]:
        return self.subscriptions.plan_for(profile) if self.subscriptions else None

    def center_for(self, source: str) -> Optional[str]:
        for center in self.cost_centers.values():
            if source in center.sources:
                return center.name
        return None

    @property
    def state_path(self) -> Path:
        return Path(self.state.get("path", DEFAULT_STATE_PATH))

    @property
    def runs_dir(self) -> Path:
        return Path(self.state.get("runs_dir") or self.state_path.parent / "runs")


def default_config_path() -> Path:
    env = os.environ.get(ENV_CONFIG)
    if env:
        return Path(env)
    home = Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes"))
    return home / "hermes-cost-centers" / "budgets.yaml"


def _number(value: Any, where: str) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{where}: expected a number or null, got {value!r}")
    if value < 0:
        raise ConfigError(f"{where}: must not be negative")
    return float(value)


def _text(value: Any, where: str) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"{where}: expected text or null, got {value!r}")
    return value


def _bool(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{where}: expected true or false")
    return value


def _pace(raw: Any, default: Pace, where: str) -> Pace:
    if raw is None:
        return default
    if raw is False or raw == "off":
        return Pace(on=False, headroom_days=default.headroom_days)
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: expected a mapping, 'off' or false")
    # YAML 1.1 reads a bare `on` key as the boolean True, so accept both.
    on = raw.get("on", raw.get(True, True))
    if not isinstance(on, bool):
        raise ConfigError(f"{where}.on: expected true or false")
    headroom = _number(raw.get("headroom_days", default.headroom_days), f"{where}.headroom_days")
    return Pace(on=on, headroom_days=headroom)


def _subscriptions(raw: Any) -> Optional[Subscriptions]:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ConfigError("subscriptions: expected a mapping")
    source = raw.get("source")
    if not isinstance(source, dict) or not (source.get("url") or source.get("url_env")):
        raise ConfigError("subscriptions.source: expected a mapping with url or url_env")
    for key in ("readings_query", "runs_query"):
        if not isinstance(source.get(key), str) or not source[key].strip():
            raise ConfigError(f"subscriptions.source.{key}: expected a query")
    plans_raw = raw.get("plans")
    if not isinstance(plans_raw, dict) or not plans_raw:
        raise ConfigError("subscriptions.plans: at least one plan is required")
    plans: dict[str, Plan] = {}
    owner: dict[str, str] = {}
    for name, body in plans_raw.items():
        where = f"subscriptions.plans.{name}"
        if not isinstance(name, str) or not name:
            raise ConfigError(f"{where}: a plan's name must be text")
        body = body or {}
        if not isinstance(body, dict):
            raise ConfigError(f"{where}: expected a mapping")
        workers = body.get("workers", [])
        if isinstance(workers, str):
            workers = [workers]
        if not isinstance(workers, list) or not all(isinstance(w, str) and w for w in workers):
            raise ConfigError(f"{where}.workers: expected a list of profile names")
        for w in workers:
            if w in owner:
                # A worker on two plans: which quota would its card be held by?
                raise ConfigError(f"worker {w!r} is in both plan {owner[w]!r} and {name!r}")
            owner[w] = name
        label = _text(body.get("label"), f"{where}.label") or name
        plans[name] = Plan(name=name, label=label, workers=tuple(workers))
    return Subscriptions(source=dict(source), plans=plans)


def _quota_share(raw: Any, subs: Optional[Subscriptions], where: str) -> dict[str, float]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: expected a mapping of plan to percent")
    plans = subs.plans if subs else {}
    out: dict[str, float] = {}
    for plan, value in raw.items():
        if plan not in plans:
            raise ConfigError(f"{where}.{plan}: no such plan in subscriptions.plans")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 100:
            raise ConfigError(f"{where}.{plan}: expected a percent more than 0 and at most 100")
        out[plan] = float(value)
    return out


def duplicate_plans(text: str) -> list[str]:
    """Plan names given twice under ``subscriptions.plans``. YAML keeps only the
    last of two equal keys, so the parsed mapping can't show this."""
    try:
        node = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        return []  # safe_load reports the syntax error
    for key in ("subscriptions", "plans"):
        if not isinstance(node, yaml.MappingNode):
            return []
        node = next((v for k, v in node.value if getattr(k, "value", None) == key), None)
    if not isinstance(node, yaml.MappingNode):
        return []
    seen, dups = set(), []
    for k, _ in node.value:
        name = getattr(k, "value", None)
        if name in seen and name not in dups:
            dups.append(name)
        seen.add(name)
    return dups


def parse_text(text: str, path: Optional[Path] = None) -> Config:
    dups = duplicate_plans(text)
    if dups:
        raise ConfigError(f"subscriptions.plans: {', '.join(map(str, dups))} given more than once")
    return parse(yaml.safe_load(text), path)


def parse(raw: Any, path: Optional[Path] = None) -> Config:
    if not isinstance(raw, dict):
        raise ConfigError("budgets.yaml must be a mapping")
    period = raw.get("period", "calendar-month")
    if period != "calendar-month":
        raise ConfigError(f"period: only 'calendar-month' is supported, got {period!r}")
    try:
        tz = ZoneInfo(raw.get("timezone", "UTC"))
    except Exception as exc:  # zoneinfo raises several types
        raise ConfigError(f"timezone: {exc}") from exc

    default_pace = _pace(raw.get("pace_default"), Pace(), "pace_default")

    subscriptions = _subscriptions(raw.get("subscriptions"))

    centers_raw = raw.get("cost_centers")
    if not isinstance(centers_raw, dict) or not centers_raw:
        raise ConfigError("cost_centers: at least one cost center is required")
    centers: dict[str, CostCenter] = {}
    owner: dict[str, str] = {}
    for name, body in centers_raw.items():
        where = f"cost_centers.{name}"
        body = body or {}
        if not isinstance(body, dict):
            raise ConfigError(f"{where}: expected a mapping")
        # Omitted: one profile of the cost center's name. An explicit empty
        # list is a cost center nothing bills to, kept for its note.
        sources = body.get("sources", [name])
        if isinstance(sources, str):
            sources = [sources]
        if not isinstance(sources, list) or not all(isinstance(s, str) and s for s in sources):
            raise ConfigError(f"{where}.sources: expected a list of names")
        for s in sources:
            if s in owner:
                # One source billing two budgets would count its spend twice.
                raise ConfigError(f"source {s!r} is in both {owner[s]!r} and {name!r}")
            owner[s] = str(name)
        centers[str(name)] = CostCenter(
            name=str(name),
            sources=tuple(sources),
            monthly_usd=_number(body.get("monthly_usd"), f"{where}.monthly_usd"),
            pace=_pace(body.get("pace"), default_pace, f"{where}.pace"),
            note=_text(body.get("note"), f"{where}.note"),
            kind=_text(body.get("kind"), f"{where}.kind"),
            coding_agents=_bool(body.get("coding_agents", False), f"{where}.coding_agents"),
            quota_share=_quota_share(body.get("quota_share"), subscriptions, f"{where}.quota_share"),
        )

    account = raw.get("account") or {}
    projection_days = _number(account.get("projection_days"), "account.projection_days")
    if projection_days == 0:
        raise ConfigError("account.projection_days: must be more than 0, or null for the month average")
    thresholds = raw.get("thresholds") or {}
    wrap_up = _number(thresholds.get("wrap_up", 0.80), "thresholds.wrap_up")
    if not 0 < wrap_up <= 1:
        raise ConfigError("thresholds.wrap_up: must be between 0 and 1")
    interval = raw.get("interval_seconds", 60)
    if not isinstance(interval, int) or interval < 5:
        raise ConfigError("interval_seconds: must be an integer of at least 5")

    ledger = raw.get("ledger") or {"source": "hermes-sessions"}
    if not isinstance(ledger, dict) or "source" not in ledger:
        raise ConfigError("ledger.source is required")

    enforce_raw = raw.get("enforce") or {}
    if not isinstance(enforce_raw, dict):
        raise ConfigError("enforce: expected a mapping")
    for k in ("admission", "backstop"):
        if not isinstance(enforce_raw.get(k, False), bool):
            raise ConfigError(f"enforce.{k}: expected true or false")
    urgent_raw = raw.get("urgent") or {}
    if not isinstance(urgent_raw, dict):
        raise ConfigError("urgent: expected a mapping")

    def _strings(key: str) -> tuple[str, ...]:
        v = urgent_raw.get(key) or []
        if isinstance(v, str):
            v = [v]
        if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
            raise ConfigError(f"urgent.{key}: expected a list of strings")
        return tuple(v)

    kanban = raw.get("kanban") or {}
    if not isinstance(kanban, dict):
        raise ConfigError("kanban: expected a mapping")
    state = dict(raw.get("state") or {})
    if state.get("sql") is not None:
        sql = state["sql"]
        if not isinstance(sql, dict) or not (sql.get("url") or sql.get("url_env")):
            raise ConfigError("state.sql: expected a mapping with url or url_env")

    edit = raw.get("edit") or {}
    if not isinstance(edit, dict):
        raise ConfigError("edit: expected a mapping")

    return Config(
        edit_enabled=_bool(edit.get("enabled", True), "edit.enabled"),
        edit_note=_text(edit.get("note"), "edit.note"),
        enforce=Enforce(admission=enforce_raw.get("admission", False),
                        backstop=enforce_raw.get("backstop", False)),
        urgent=Urgent(created_by=_strings("created_by"), answered_by=_strings("answered_by"),
                      title_markers=_strings("title_markers")),
        kanban=dict(kanban),
        cost_centers=centers,
        timezone=tz,
        target_usd=_number(account.get("target_usd"), "account.target_usd"),
        hard_usd=_number(account.get("hard_usd"), "account.hard_usd"),
        account_note=_text(account.get("note"), "account.note"),
        projection_days=projection_days,
        wrap_up=wrap_up,
        ledger=dict(ledger),
        state=state,
        pricing=dict(raw.get("pricing") or {}),
        interval_seconds=interval,
        path=path,
        subscriptions=subscriptions,
    )


def check_permissions(path: Path) -> None:
    """Refuse a config that anyone but its owner can write.

    Budgets are the operator's decision. A config an agent's user can edit
    would let the agent raise its own budget.
    """
    st = path.stat()
    if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise ConfigError(
            f"{path} is writable by group or others; budgets must be writable by their owner only "
            f"(chmod go-w {path})"
        )


def load(path: Optional[Path] = None, *, check_perms: bool = True) -> Config:
    path = Path(path) if path else default_config_path()
    if not path.exists():
        raise ConfigError(f"no config at {path} (set {ENV_CONFIG} or create it)")
    if check_perms:
        check_permissions(path)
    return parse_text(path.read_text(encoding="utf-8"), path)
