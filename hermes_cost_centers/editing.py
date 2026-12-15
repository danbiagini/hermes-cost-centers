"""Editing ``budgets.yaml`` from the Budgets page.

The page never sends a whole file. It sends a patch of the fields an operator
may change, the version of the file it was loaded from, and a reason. A save:

- is refused if the file changed since the page loaded it (two tabs, or a hand
  edit), so nothing is overwritten unseen;
- is validated with the same parser the evaluator uses, so a save can't leave a
  config the evaluator refuses;
- asks for confirmation (``confirm``) when it loosens a limit: raising or
  unsetting a budget or a quota share, switching enforcement off, or letting a
  cost center start coding agents;
- is written atomically, keeping the file's owner and mode;
- appends one line per changed field to a change log that is never rewritten,
  and prepends the dated reason to each touched cost center's note.

A save rewrites the file with PyYAML, so comments in it are not kept.

What may be edited is deliberately small. Sources (which spend bills where),
the ledger, state and pricing are plumbing: shown on the page, changed in the
file.
"""

from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import yaml

from . import config as config_mod

CHANGES_FILE = "changes.jsonl"

# The patch shape. Each leaf names the kind of value it takes.
CENTER_FIELDS = {"monthly_usd": "money", "coding_agents": "bool", "pace": "pace",
                 "quota_share": "shares"}
TOP_FIELDS = {
    "account": {"target_usd": "money"},
    "thresholds": {"wrap_up": "fraction"},
    "enforce": {"admission": "bool", "backstop": "bool"},
    "urgent": {"created_by": "strings", "answered_by": "strings", "title_markers": "strings"},
}


class EditError(ValueError):
    """The patch is malformed or would leave an invalid config."""


class Conflict(Exception):
    """The file changed since the page loaded it."""


@dataclass
class NeedsConfirm(Exception):
    """The save loosens a limit and wasn't confirmed."""

    reasons: list[str]


def version_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def changes_path(cfg: config_mod.Config) -> Path:
    return cfg.state_path.parent / CHANGES_FILE


def view(cfg: config_mod.Config, version: str) -> dict:
    """What the page shows and may edit, as effective values (defaults filled in)."""
    return {
        "version": version,
        "account": {"target_usd": cfg.target_usd, "note": cfg.account_note},
        "thresholds": {"wrap_up": cfg.wrap_up},
        "enforce": {"admission": cfg.enforce.admission, "backstop": cfg.enforce.backstop},
        "urgent": {"created_by": list(cfg.urgent.created_by),
                   "answered_by": list(cfg.urgent.answered_by),
                   "title_markers": list(cfg.urgent.title_markers)},
        "cost_centers": {
            name: {
                "monthly_usd": c.monthly_usd,
                "pace": {"on": c.pace.on, "headroom_days": c.pace.headroom_days},
                "coding_agents": c.coding_agents,
                "quota_share": dict(c.quota_share),
                # Read-only on the page:
                "sources": list(c.sources),
                "kind": c.kind,
                "note": c.note,
            }
            for name, c in cfg.cost_centers.items()
        },
        # Subscription plans, for the quota share inputs. Read-only on the page.
        "plans": None if cfg.subscriptions is None else {
            name: {"label": p.label, "workers": list(p.workers)}
            for name, p in cfg.subscriptions.plans.items()
        },
        "plumbing": {
            "ledger": cfg.ledger.get("source"),
            "state": str(cfg.state_path),
            "interval_seconds": cfg.interval_seconds,
            "timezone": str(cfg.timezone),
        },
    }


def _check(kind: str, value: Any, where: str) -> Any:
    if kind == "money":
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0):
            raise EditError(f"{where}: expected a number of at least 0, or null for no budget")
        return value
    if kind == "fraction":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 1:
            raise EditError(f"{where}: expected a number between 0 and 1")
        return value
    if kind == "bool":
        if not isinstance(value, bool):
            raise EditError(f"{where}: expected true or false")
        return value
    if kind == "strings":
        if not isinstance(value, list) or not all(isinstance(x, str) and x.strip() for x in value):
            raise EditError(f"{where}: expected a list of non-empty strings")
        return [x.strip() for x in value]
    if kind == "shares":
        # The whole mapping: a plan left out (or given null) has no share, so
        # it is unlimited. config.parse checks the plans and the percents.
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise EditError(f"{where}: expected a mapping of plan to percent")
        for plan, pct in value.items():
            if pct is not None and (isinstance(pct, bool) or not isinstance(pct, (int, float))
                                    or not 0 < pct <= 100):
                raise EditError(f"{where}.{plan}: expected a percent more than 0 and at most 100, "
                                "or null for no share")
        return {plan: pct for plan, pct in value.items() if pct is not None}
    if kind == "pace":
        if not isinstance(value, dict) or set(value) - {"on", "headroom_days"}:
            raise EditError(f"{where}: expected {{on, headroom_days}}")
        return value
    raise AssertionError(kind)


def _apply(raw: dict, patch: dict, effective: dict) -> dict:
    """Return a copy of ``raw`` with ``patch`` applied. Refuses unknown keys."""
    if not isinstance(patch, dict):
        raise EditError("changes: expected a mapping")
    new = copy.deepcopy(raw)
    for top, body in patch.items():
        if top == "cost_centers":
            if not isinstance(body, dict):
                raise EditError("cost_centers: expected a mapping")
            centers = new.setdefault("cost_centers", {})
            for name, fields in body.items():
                if name not in centers:
                    raise EditError(f"cost_centers.{name}: no such cost center (add one in the file)")
                if not isinstance(fields, dict):
                    raise EditError(f"cost_centers.{name}: expected a mapping")
                target = centers[name] = dict(centers[name] or {})
                for key, value in fields.items():
                    where = f"cost_centers.{name}.{key}"
                    if key not in CENTER_FIELDS:
                        raise EditError(f"{where}: not editable here")
                    value = _check(CENTER_FIELDS[key], value, where)
                    if key == "pace":
                        # Written explicitly, merged over what it was, so the
                        # page can change one half and keep the other.
                        current = effective["cost_centers"][name]["pace"]
                        value = {"on": value.get("on", current["on"]),
                                 "headroom_days": value.get("headroom_days", current["headroom_days"])}
                        target.pop(True, None)  # a bare YAML `on:` key
                    if key == "quota_share" and not value:
                        target.pop(key, None)
                        continue
                    target[key] = value
        elif top in TOP_FIELDS:
            if not isinstance(body, dict):
                raise EditError(f"{top}: expected a mapping")
            section = new[top] = dict(new.get(top) or {})
            for key, value in body.items():
                where = f"{top}.{key}"
                if key not in TOP_FIELDS[top]:
                    raise EditError(f"{where}: not editable here")
                section[key] = _check(TOP_FIELDS[top][key], value, where)
        else:
            raise EditError(f"{top}: not editable here")
    return new


def _leaves(v: dict, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, x in v.items():
        path = f"{prefix}{k}"
        if isinstance(x, dict):
            out.update(_leaves(x, path + "."))
        else:
            out[path] = x
    return out


def _editable_leaves(v: dict) -> dict[str, Any]:
    keep = {k: v[k] for k in TOP_FIELDS}
    keep["account"] = {"target_usd": v["account"]["target_usd"]}
    keep["cost_centers"] = {n: {k: c[k] for k in CENTER_FIELDS} for n, c in v["cost_centers"].items()}
    return _leaves(keep)


def _loosens(field: str, old: Any, new: Any) -> Optional[str]:
    if field.endswith(".monthly_usd") or field == "account.target_usd":
        if new is None and old is not None:
            return f"{field}: removes the budget (tracked, never enforced)"
        if old is not None and new is not None and new > old:
            return f"{field}: raises it from {old:g} to {new:g}"
    if ".quota_share." in field:
        if new is None and old is not None:
            return f"{field}: removes the share (unlimited)"
        if old is not None and new is not None and new > old:
            return f"{field}: raises it from {old:g}% to {new:g}%"
    if field.startswith("enforce.") and old is True and new is False:
        return f"{field}: switches enforcement off"
    if field.endswith(".coding_agents") and new is True and old is not True:
        return f"{field}: lets it start coding agents"
    return None


def _prepend_note(existing: Optional[str], stamp: str, reason: str) -> str:
    line = f"{stamp}: {reason}"
    if not existing:
        return line
    # A reason usually has no full stop, and a bare space runs it into the old
    # note ("...reduce it Set at hire."). Keep a reason's own punctuation.
    sep = " " if line[-1] in ".;!?" else "; "
    return f"{line}{sep}{existing}"


def _write_atomic(path: Path, data: bytes, like: os.stat_result) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".budgets.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
            os.fchmod(fh.fileno(), like.st_mode & 0o7777)
            if (like.st_uid, like.st_gid) != (os.geteuid(), os.getegid()):
                os.fchown(fh.fileno(), like.st_uid, like.st_gid)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def save(path: Path, *, version: str, changes: dict, reason: str, who: str,
         confirm: bool = False, now: Optional[datetime] = None) -> dict:
    """Apply ``changes`` to the config at ``path``. Returns the new version and
    the change log entries written."""
    reason = (reason or "").strip()
    if not reason:
        raise EditError("a reason is required")
    now = now or datetime.now(timezone.utc)
    path = Path(path)
    lock = path.parent / (".%s.lock" % path.name)
    with open(lock, "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        data = path.read_bytes()
        if version_of(data) != version:
            raise Conflict("the config changed since this page loaded it")
        config_mod.check_permissions(path)
        raw = yaml.safe_load(data)
        old_cfg = config_mod.parse_text(data.decode("utf-8"), path)
        if not old_cfg.edit_enabled:
            raise EditError(old_cfg.edit_note or "editing is switched off in this file (edit.enabled: false)")
        old_view = view(old_cfg, version)

        new_raw = _apply(raw, changes, old_view)
        try:
            new_cfg = config_mod.parse(new_raw, path)
        except config_mod.ConfigError as exc:
            raise EditError(str(exc)) from exc
        before, after = _editable_leaves(old_view), _editable_leaves(view(new_cfg, ""))
        # A quota share that was removed is a leaf only in `before`.
        fields = list(after) + [f for f in before if f not in after]
        changed = [(f, before.get(f), after.get(f)) for f in fields if after.get(f) != before.get(f)]
        if not changed:
            raise EditError("nothing changed")
        loosening = [m for f, o, n in changed if (m := _loosens(f, o, n))]
        if loosening and not confirm:
            raise NeedsConfirm(loosening)

        stamp = f"{now.date().isoformat()}, {who}"
        touched = {f.split(".")[1] for f, _, _ in changed if f.startswith("cost_centers.")}
        for name in touched:
            body = new_raw["cost_centers"][name]
            body["note"] = _prepend_note(body.get("note"), stamp, reason)
        if any(f.startswith("account.") for f, _, _ in changed):
            acct = new_raw["account"] = dict(new_raw.get("account") or {})
            acct["note"] = _prepend_note(acct.get("note"), stamp, reason)

        text = ("# Edited on the Budgets page. A save rewrites this file, so comments are not kept;\n"
                f"# every change is in {changes_path(new_cfg)}.\n"
                + yaml.safe_dump(new_raw, sort_keys=False, allow_unicode=True, width=100))
        out = text.encode("utf-8")
        config_mod.parse(yaml.safe_load(out), path)  # what's on disk must load
        new_version = version_of(out)
        _write_atomic(path, out, path.stat())

        entries = [{"ts": now.isoformat(), "who": who, "field": f, "old": o, "new": n,
                    "reason": reason, "version": new_version} for f, o, n in changed]
        log = changes_path(new_cfg)
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as fh:
            for e in entries:
                fh.write(json.dumps(e, sort_keys=True) + "\n")
        return {"version": new_version, "changes": entries}


def read_changes(cfg: config_mod.Config, limit: int = 50) -> list[dict]:
    """The newest ``limit`` change log entries, newest first. Never raises on a
    missing or partly written log."""
    try:
        lines = changes_path(cfg).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    out = []
    for line in reversed(lines):
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
        if len(out) >= limit:
            break
    return out
