"""Editing budgets.yaml from the Budgets page."""

from __future__ import annotations

import importlib.util
import json
import stat
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from hermes_cost_centers import config, editing

NOW = datetime(2031, 3, 14, 12, 0, tzinfo=timezone.utc)

BASE = """\
# A comment the first save drops.
timezone: UTC
account: {target_usd: 100}
pace_default: {on: true, headroom_days: 5}
cost_centers:
  alpha: {sources: [alpha-seat], monthly_usd: 40, kind: line, note: "Set at hire."}
  beta: {sources: [beta-seat], monthly_usd: null}
  dormant: {sources: [], kind: line, note: "No seat: blank is a decision."}
enforce: {admission: true, backstop: true}
urgent: {created_by: [operator]}
state: {path: STATE}
"""


@pytest.fixture
def cfg_path(write_config, tmp_path):
    return write_config(BASE.replace("STATE", str(tmp_path / "state" / "state.json")))


def _version(path: Path) -> str:
    return editing.version_of(path.read_bytes())


def _save(path, changes, reason="testing", confirm=False, version=None):
    return editing.save(path, version=version or _version(path), changes=changes,
                        reason=reason, who="Op", confirm=confirm, now=NOW)


def test_new_fields_load(cfg_path):
    cfg = config.load(cfg_path)
    assert cfg.cost_centers["alpha"].kind == "line"
    assert cfg.cost_centers["alpha"].note == "Set at hire."
    assert cfg.cost_centers["alpha"].coding_agents is False
    assert cfg.cost_centers["dormant"].sources == ()  # explicit empty: nothing bills here


def test_coding_agents_must_be_a_bool(write_config):
    with pytest.raises(config.ConfigError, match="coding_agents"):
        config.load(write_config("cost_centers: {a: {coding_agents: 'yes'}}\n"))


def test_lowering_a_budget_saves_logs_and_notes(cfg_path):
    out = _save(cfg_path, {"cost_centers": {"alpha": {"monthly_usd": 30}}}, reason="quiet month")
    cfg = config.load(cfg_path)
    assert cfg.cost_centers["alpha"].monthly_usd == 30
    assert cfg.cost_centers["alpha"].note == "2031-03-14, Op: quiet month; Set at hire."
    assert out["version"] == _version(cfg_path)
    [entry] = editing.read_changes(cfg)
    assert entry == {"ts": NOW.isoformat(), "who": "Op", "field": "cost_centers.alpha.monthly_usd",
                     "old": 40.0, "new": 30, "reason": "quiet month", "version": out["version"]}
    # Untouched centers keep their notes and stay as they were.
    assert cfg.cost_centers["dormant"].note == "No seat: blank is a decision."
    assert cfg.cost_centers["beta"].note is None


@pytest.mark.parametrize("changes,why", [
    ({"cost_centers": {"alpha": {"monthly_usd": 50}}}, "raises it"),
    ({"cost_centers": {"alpha": {"monthly_usd": None}}}, "removes the budget"),
    ({"account": {"target_usd": 200}}, "raises it"),
    ({"enforce": {"backstop": False}}, "switches enforcement off"),
    ({"cost_centers": {"beta": {"coding_agents": True}}}, "coding agents"),
])
def test_loosening_needs_confirmation(cfg_path, changes, why):
    before = cfg_path.read_bytes()
    with pytest.raises(editing.NeedsConfirm) as exc:
        _save(cfg_path, changes)
    assert why in exc.value.reasons[0]
    assert cfg_path.read_bytes() == before  # nothing written
    _save(cfg_path, changes, confirm=True)
    assert cfg_path.read_bytes() != before


def test_tightening_needs_no_confirmation(cfg_path):
    _save(cfg_path, {"cost_centers": {"beta": {"monthly_usd": 10}}, "enforce": {"admission": True}})
    assert config.load(cfg_path).cost_centers["beta"].monthly_usd == 10


def test_stale_version_is_refused(cfg_path):
    old = _version(cfg_path)
    _save(cfg_path, {"cost_centers": {"alpha": {"monthly_usd": 30}}})
    with pytest.raises(editing.Conflict):
        _save(cfg_path, {"cost_centers": {"alpha": {"monthly_usd": 20}}}, version=old)
    assert config.load(cfg_path).cost_centers["alpha"].monthly_usd == 30


@pytest.mark.parametrize("changes,message", [
    ({"cost_centers": {"alpha": {"sources": ["x"]}}}, "not editable"),
    ({"cost_centers": {"alpha": {"note": "hi"}}}, "not editable"),
    ({"cost_centers": {"gamma": {"monthly_usd": 1}}}, "no such cost center"),
    ({"ledger": {"source": "sql"}}, "not editable"),
    ({"cost_centers": {"alpha": {"monthly_usd": -1}}}, "at least 0"),
    ({"cost_centers": {"alpha": {"monthly_usd": "5"}}}, "at least 0"),
    ({"thresholds": {"wrap_up": 2}}, "between 0 and 1"),
    ({"urgent": {"created_by": [""]}}, "non-empty"),
    ({"cost_centers": {"alpha": {"pace": {"speed": 1}}}}, "on, headroom_days"),
    ({"cost_centers": {"alpha": {"pace": {"on": "yes"}}}}, "true or false"),
    ({"cost_centers": {"alpha": {"monthly_usd": 40}}}, "nothing changed"),
])
def test_bad_edits_are_refused_and_write_nothing(cfg_path, changes, message):
    before = cfg_path.read_bytes()
    with pytest.raises((editing.EditError, config.ConfigError), match=message):
        _save(cfg_path, changes)
    assert cfg_path.read_bytes() == before


def test_reason_is_required(cfg_path):
    with pytest.raises(editing.EditError, match="reason"):
        _save(cfg_path, {"cost_centers": {"alpha": {"monthly_usd": 1}}}, reason="  ")


def test_pace_edit_keeps_the_other_half_and_survives_yaml_on(cfg_path):
    _save(cfg_path, {"cost_centers": {"alpha": {"pace": {"on": False}}}})
    # `on` must be written so it reads back as the key "on", not the boolean True.
    raw = yaml.safe_load(cfg_path.read_text())
    assert raw["cost_centers"]["alpha"]["pace"] == {"on": False, "headroom_days": 5.0}
    pace = config.load(cfg_path).cost_centers["alpha"].pace
    assert pace.on is False and pace.headroom_days == 5


def test_a_reason_with_its_own_stop_is_not_given_a_second(cfg_path):
    _save(cfg_path, {"cost_centers": {"alpha": {"monthly_usd": 30}}}, reason="Quiet month.")
    assert config.load(cfg_path).cost_centers["alpha"].note == "2031-03-14, Op: Quiet month. Set at hire."


def test_account_change_notes_the_account(cfg_path):
    _save(cfg_path, {"account": {"target_usd": 80}}, reason="lower target")
    cfg = config.load(cfg_path)
    assert cfg.target_usd == 80 and cfg.account_note == "2031-03-14, Op: lower target"


def test_mode_is_kept_and_no_temp_file_is_left(cfg_path):
    _save(cfg_path, {"cost_centers": {"alpha": {"monthly_usd": 5}}})
    assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o644
    assert not list(cfg_path.parent.glob(".budgets.*.tmp"))


def test_comments_are_replaced_by_a_header(cfg_path):
    _save(cfg_path, {"cost_centers": {"alpha": {"monthly_usd": 5}}})
    text = cfg_path.read_text()
    assert "A comment the first save drops" not in text
    assert text.startswith("# Edited on the Budgets page.")


def test_read_changes_newest_first_and_tolerates_junk(cfg_path):
    _save(cfg_path, {"cost_centers": {"alpha": {"monthly_usd": 30}}}, reason="one")
    _save(cfg_path, {"cost_centers": {"alpha": {"monthly_usd": 20}}}, reason="two")
    cfg = config.load(cfg_path)
    with open(editing.changes_path(cfg), "a") as fh:
        fh.write("{not json\n")
    assert [e["reason"] for e in editing.read_changes(cfg)] == ["two", "one"]
    assert len(editing.read_changes(cfg, limit=1)) == 1


# --- the router -----------------------------------------------------------------

def _router():
    path = Path(__file__).resolve().parent.parent / "dashboard" / "plugin_api.py"
    spec = importlib.util.spec_from_file_location("hcc_plugin_api_edit", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.router


class _Session:
    display_name = "Op"
    user_id = "u-1"


def _client(gated: bool, signed_in: bool = True):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    app = fastapi.FastAPI()
    app.state.auth_required = gated

    @app.middleware("http")
    async def session(request, call_next):
        request.state.session = _Session() if signed_in else None
        return await call_next(request)

    app.include_router(_router(), prefix="/api/plugins/hermes-cost-centers")
    return TestClient(app)


URL = "/api/plugins/hermes-cost-centers/config"


@pytest.fixture
def env(cfg_path, monkeypatch):
    monkeypatch.setenv("HERMES_COST_CENTERS_CONFIG", str(cfg_path))
    return cfg_path


def test_api_get_config(env):
    r = _client(gated=True).get(URL).json()
    assert r["can_edit"] is True and r["version"] == _version(env)
    assert r["cost_centers"]["alpha"]["monthly_usd"] == 40
    assert r["cost_centers"]["dormant"]["sources"] == []
    assert r["plumbing"]["timezone"] == "UTC"


def test_api_refuses_edits_without_a_login(env):
    c = _client(gated=False)
    r = c.get(URL).json()
    assert r["can_edit"] is False and "login" in r["why_not"]
    body = {"version": r["version"], "changes": {"cost_centers": {"alpha": {"monthly_usd": 1}}}, "reason": "x"}
    assert c.put(URL, json=body).status_code == 403
    assert config.load(env).cost_centers["alpha"].monthly_usd == 40


def test_api_refuses_edits_when_not_signed_in(env):
    c = _client(gated=True, signed_in=False)
    body = {"version": _version(env), "changes": {"cost_centers": {"alpha": {"monthly_usd": 1}}}, "reason": "x"}
    assert c.put(URL, json=body).status_code == 403


def test_api_save_confirm_conflict_and_changes(env):
    c = _client(gated=True)
    v = c.get(URL).json()["version"]
    raise_it = {"version": v, "changes": {"cost_centers": {"alpha": {"monthly_usd": 60}}}, "reason": "busy"}
    r = c.put(URL, json=raise_it)
    assert r.status_code == 428 and "raises it" in r.json()["detail"]["confirm"][0]
    r = c.put(URL, json={**raise_it, "confirm": True})
    assert r.status_code == 200 and r.json()["changes"][0]["who"] == "Op"
    assert c.put(URL, json={**raise_it, "confirm": True}).status_code == 409  # old version
    bad = {"version": r.json()["version"], "changes": {"ledger": {}}, "reason": "x"}
    assert c.put(URL, json=bad).status_code == 400
    log = c.get("/api/plugins/hermes-cost-centers/changes").json()["changes"]
    assert [e["new"] for e in log] == [60]
    assert json.loads(json.dumps(log))  # plain JSON


def test_a_generated_file_can_switch_editing_off(write_config, tmp_path, monkeypatch):
    path = write_config("edit: {enabled: false, note: 'Generated from elsewhere: edit the source.'}\n"
                        f"state: {{path: {tmp_path / 's.json'}}}\n"
                        "cost_centers: {a: {monthly_usd: 5}}\n")
    with pytest.raises(editing.EditError, match="Generated from elsewhere"):
        _save(path, {"cost_centers": {"a": {"monthly_usd": 4}}})
    monkeypatch.setenv("HERMES_COST_CENTERS_CONFIG", str(path))
    r = _client(gated=True).get(URL).json()
    assert r["can_edit"] is False and "Generated from elsewhere" in r["why_not"]
