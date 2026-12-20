"""Subscription plans: config, attribution, admission, resume, editing."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from hermes_cost_centers import admission, cli, config, editing, resume, state
from hermes_cost_centers import subscriptions as subs
from hermes_cost_centers.kanban import PACE_MARKER, QUOTA_MARKER, held_by_us
from hermes_cost_centers.subscriptions import NO_CENTER, Reading, Run

UTC = timezone.utc
NOW = datetime(2031, 3, 14, 12, tzinfo=UTC)
WEEK_END = datetime(2031, 3, 17, 0, tzinfo=UTC)   # the weekly window resets here
WEEK_START = WEEK_END - timedelta(days=7)

PLANS = """
subscriptions:
  source:
    url: SQLITE_URL
    readings_query: "SELECT subscription, window, used_pct, resets_at, read_at, login_ok FROM plan_reading WHERE read_at >= :since"
    runs_query: "SELECT run_id, subscription, line, card, role, started, ended, weight FROM plan_run WHERE ended >= :since"
  plans:
    team-claude: {label: "Team Claude plan", workers: [reviewer, planner]}
    team-codex:  {label: "Team Codex plan",  workers: [implementer]}
"""

CENTERS = """
cost_centers:
  alpha: {sources: [alpha-seat], monthly_usd: 40, quota_share: {team-claude: 20, team-codex: 50}}
  beta: {sources: [beta-seat], monthly_usd: 10, quota_share: {team-claude: 30}}
  gamma: {sources: [gamma-seat], monthly_usd: 10}
"""


def cfg(url="sqlite:///none.db", extra="", path=None):
    c = config.parse(yaml.safe_load(PLANS.replace("SQLITE_URL", url) + CENTERS + extra))
    if path:
        object.__setattr__(c, "state", {**c.state, "path": str(path)})
    return c


def at(hours: float) -> datetime:
    """Hours after the week's start."""
    return WEEK_START + timedelta(hours=hours)


def weekly(hours, used, plan="team-claude", login_ok=True):
    return Reading(plan, "seven_day", used, WEEK_END, at(hours), login_ok)


def run(start_h, end_h, line, weight=1.0, plan="team-claude", run_id=None):
    return Run(run_id or f"r{start_h}-{line}", plan, line, "t_1", "review", at(start_h), at(end_h), weight)


# ---- config ------------------------------------------------------------------

class TestConfig:
    def test_parsed(self):
        c = cfg()
        assert c.subscriptions.plans["team-claude"].workers == ("reviewer", "planner")
        assert c.plan_for("implementer").name == "team-codex"
        assert c.plan_for("alpha-seat") is None
        assert c.cost_centers["alpha"].quota_share == {"team-claude": 20.0, "team-codex": 50.0}
        assert c.cost_centers["gamma"].quota_share == {}

    def test_absent_is_off(self):
        c = config.parse({"cost_centers": {"a": {}}})
        assert c.subscriptions is None and c.plan_for("reviewer") is None

    @pytest.mark.parametrize("text,message", [
        ("subscriptions: []\n", "subscriptions: expected a mapping"),
        ("subscriptions: {plans: {p: {}}}\n", "url or url_env"),
        ("subscriptions: {source: {url: x, runs_query: q}, plans: {p: {}}}\n", "readings_query"),
        ("subscriptions: {source: {url: x, readings_query: q, runs_query: q}}\n", "at least one plan"),
        ("subscriptions: {source: {url: x, readings_query: q, runs_query: q}, plans: {p: {workers: [1]}}}\n",
         "list of profile names"),
        ("subscriptions: {source: {url: x, readings_query: q, runs_query: q},"
         " plans: {p: {workers: [w]}, q: {workers: [w]}}}\n", "worker 'w' is in both"),
        ("cost_centers: {a: {quota_share: {nope: 10}}}\n", "no such plan"),
    ])
    def test_bad(self, text, message):
        raw = yaml.safe_load(text)
        raw.setdefault("cost_centers", {"a": {}})
        with pytest.raises(config.ConfigError, match=message):
            config.parse(raw)

    @pytest.mark.parametrize("value", [0, -5, 101, "20", True])
    def test_share_must_be_a_percent(self, value):
        with pytest.raises(config.ConfigError, match="percent"):
            config.parse(yaml.safe_load(PLANS + f"cost_centers: {{a: {{quota_share: {{team-claude: {json.dumps(value)}}}}}}}\n"))

    def test_a_plan_named_twice_is_refused(self, write_config):
        text = PLANS + "    team-claude: {workers: [other]}\n" + CENTERS
        with pytest.raises(config.ConfigError, match="team-claude given more than once"):
            config.load(write_config(text))


# ---- attribution -------------------------------------------------------------

class TestAttribution:
    def state(self, readings, runs, c=None, now=NOW):
        return subs.plan_state(c or cfg(), "team-claude", readings, runs, now)

    def test_a_newer_reading_without_reset_or_login_keeps_the_last_known_ones(self):
        # A reading taken around a run often carries only the percent.
        bare = Reading("team-claude", "seven_day", 12.0, None, at(5), None)
        st = self.state([weekly(1, 10.0, login_ok=False), bare], [run(4, 5, "alpha")])
        assert st["windows"]["seven_day"] == {"used_pct": 12.0, "resets_at": WEEK_END.isoformat()}
        assert st["login_ok"] is False
        assert st["read_at"] == at(5).isoformat()

    def test_rise_during_runs_is_attributed_by_weight(self):
        readings = [weekly(0, 0), weekly(10, 30)]
        p = self.state(readings, [run(1, 2, "alpha", weight=3), run(3, 4, "beta", weight=1)])
        assert p["attributed_pct"] == 30 and p["unattributed_pct"] == 0
        assert p["cost_centers"]["alpha"] == {"used_pct": 22.5, "share_pct": 20.0, "spent": True, "runs": 1}
        assert p["cost_centers"]["beta"] == {"used_pct": 7.5, "share_pct": 30.0, "spent": False, "runs": 1}
        assert p["week"] == {"start": WEEK_START.isoformat(), "end": WEEK_END.isoformat()}

    def test_rise_in_a_gap_with_no_run_is_unattributed(self):
        readings = [weekly(0, 0), weekly(10, 20), weekly(20, 35)]
        p = self.state(readings, [run(1, 2, "alpha")])          # nothing ran from 10h to 20h
        assert p["unattributed_pct"] == 15 and p["attributed_pct"] == 20
        assert p["cost_centers"]["alpha"]["used_pct"] == 20

    def test_a_run_spanning_the_interval_counts_as_overlap(self):
        readings = [weekly(0, 0), weekly(10, 20), weekly(20, 35)]
        p = self.state(readings, [run(9, 21, "alpha")])
        assert p["unattributed_pct"] == 0 and p["attributed_pct"] == 35

    def test_a_drop_is_a_reset_and_counts_as_zero(self):
        readings = [weekly(0, 50), weekly(10, 5), weekly(20, 25)]
        p = self.state(readings, [])
        # No runs: nothing attributed, the whole of U is unattributed.
        assert p["attributed_pct"] == 0 and p["unattributed_pct"] == 25
        p = self.state(readings, [run(11, 12, "alpha")])
        assert p["attributed_pct"] == 25 and p["unattributed_pct"] == 0

    def test_zero_weight_splits_by_run_count(self):
        readings = [weekly(0, 0), weekly(10, 30)]
        p = self.state(readings, [run(1, 2, "alpha", 0), run(3, 4, "alpha", 0, run_id="x"),
                                  run(5, 6, "beta", 0)])
        assert p["cost_centers"]["alpha"]["used_pct"] == 20 and p["cost_centers"]["alpha"]["runs"] == 2
        assert p["cost_centers"]["beta"]["used_pct"] == 10

    def test_unknown_line_counts_under_no_cost_center(self):
        readings = [weekly(0, 0), weekly(10, 10)]
        p = self.state(readings, [run(1, 2, "alpha"), run(3, 4, "somewhere-else")])
        assert p["cost_centers"][NO_CENTER] == {"used_pct": 5, "share_pct": None, "spent": False, "runs": 1}

    def test_runs_outside_the_week_are_not_shared_in(self):
        readings = [weekly(0, 0), weekly(10, 10)]
        last_week = Run("old", "team-claude", "beta", None, None, at(-30), at(-20), 100)
        p = self.state(readings, [run(1, 2, "alpha"), last_week])
        assert p["cost_centers"]["alpha"]["used_pct"] == 10
        assert p["cost_centers"]["beta"]["runs"] == 0      # listed for its share, no usage

    def test_other_plans_runs_and_readings_are_ignored(self):
        readings = [weekly(0, 0), weekly(10, 10), weekly(10, 90, plan="team-codex")]
        p = self.state(readings, [run(1, 2, "alpha"), run(1, 2, "beta", plan="team-codex")])
        assert p["windows"]["seven_day"]["used_pct"] == 10
        assert set(p["cost_centers"]) == {"alpha", "beta"} and p["cost_centers"]["beta"]["runs"] == 0

    def test_windows_age_and_login(self):
        five = Reading("team-claude", "five_hour", 40, at(12), at(11), False)
        p = self.state([weekly(0, 0), weekly(10, 10), five], [], now=at(14))
        assert p["windows"]["five_hour"] == {"used_pct": 40, "resets_at": at(12).isoformat()}
        assert p["read_at"] == at(11).isoformat() and p["age_seconds"] == 3 * 3600
        assert p["login_ok"] is False

    def test_no_readings(self):
        p = self.state([], [run(1, 2, "alpha")])
        assert p["read_at"] is None and p["week"] is None and p["windows"] == {}
        assert p["attributed_pct"] == 0 and p["cost_centers"]["alpha"]["spent"] is False


# ---- the source and the evaluator ------------------------------------------------

def make_source(path: Path, readings, runs) -> str:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE plan_reading (subscription TEXT, window TEXT, used_pct REAL,"
                 " resets_at TEXT, read_at TEXT, login_ok INTEGER)")
    conn.execute("CREATE TABLE plan_run (run_id TEXT, subscription TEXT, line TEXT, card TEXT,"
                 " role TEXT, started TEXT, ended TEXT, weight REAL)")
    conn.executemany("INSERT INTO plan_reading VALUES (?,?,?,?,?,?)",
                     [(r.subscription, r.window, r.used_pct, r.resets_at.isoformat(), r.read_at.isoformat(),
                       None if r.login_ok is None else int(r.login_ok)) for r in readings])
    conn.executemany("INSERT INTO plan_run VALUES (?,?,?,?,?,?,?,?)",
                     [(r.run_id, r.subscription, r.line, r.card, r.role, r.started.isoformat(),
                       r.ended.isoformat(), r.weight) for r in runs])
    conn.commit()
    conn.close()
    return f"sqlite:///{path}"


class TestSource:
    def test_reads_sqlite_and_evaluates(self, tmp_path):
        url = make_source(tmp_path / "plans.db", [weekly(0, 0, login_ok=None), weekly(10, 30)],
                          [run(1, 2, "alpha", 3), run(3, 4, "beta", 1)])
        out = subs.state_for(cfg(url), NOW)
        assert "subscriptions_error" not in out
        p = out["subscriptions"]["team-claude"]
        assert p["cost_centers"]["alpha"]["spent"] and p["login_ok"] is True
        assert out["subscriptions"]["team-codex"]["read_at"] is None

    def test_url_from_env(self, tmp_path, monkeypatch):
        url = make_source(tmp_path / "plans.db", [weekly(0, 5)], [])
        monkeypatch.setenv("PLAN_DB", url)
        c = config.parse(yaml.safe_load(PLANS.replace("url: SQLITE_URL", "url_env: PLAN_DB") + CENTERS))
        assert subs.state_for(c, NOW)["subscriptions"]["team-claude"]["windows"]["seven_day"]["used_pct"] == 5

    def test_missing_source_is_recorded_not_raised(self, tmp_path):
        out = subs.state_for(cfg(f"sqlite:///{tmp_path}/missing.db"), NOW)
        assert "unable to open" in out["subscriptions_error"]
        assert set(out["subscriptions"]) == {"team-claude", "team-codex"}

    def test_wrong_columns_are_an_error(self, tmp_path):
        url = make_source(tmp_path / "plans.db", [], [])
        c = config.parse(yaml.safe_load(PLANS.replace("SQLITE_URL", url)
                                        .replace("used_pct, resets_at", "resets_at") + CENTERS))
        assert "used_pct" in subs.state_for(c, NOW)["subscriptions_error"]

    def test_off_adds_nothing(self):
        assert subs.state_for(config.parse({"cost_centers": {"a": {}}}), NOW) == {}

    def test_evaluate_once_keeps_going_on_a_source_error(self, hermes_home, write_config, tmp_path):
        path = write_config(PLANS.replace("SQLITE_URL", f"sqlite:///{tmp_path}/missing.db") + CENTERS
                            + f"ledger: {{source: hermes-sessions, hermes_home: {hermes_home}}}\n")
        st = cli.evaluate_once(config.load(path))
        assert st["subscriptions_error"] and "alpha" in st["cost_centers"] and st["account"]

    def test_status_prints_plans(self, write_config, tmp_path, monkeypatch, capsys):
        url = make_source(tmp_path / "plans.db", [weekly(0, 0), weekly(10, 30)], [run(1, 2, "alpha")])
        st_path = tmp_path / "s" / "state.json"
        c = cfg(url)
        st = {"generated_at": NOW.isoformat(), "interval_seconds": 60, "ledger": "x",
              "month": {"label": "2031-03"}, "unattributed": {}, "cost_centers": {},
              "account": {"spend_usd": 0, "target_usd": None, "incomplete": False},
              **subs.state_for(c, NOW)}
        state.write(st_path, st)
        monkeypatch.setenv("HERMES_COST_CENTERS_CONFIG", str(write_config(
            PLANS.replace("SQLITE_URL", url) + CENTERS + f"state: {{path: {st_path}}}\n")))
        assert cli.main(["status"]) == 0
        out = capsys.readouterr().out
        assert "plan team-claude (Team Claude plan): week 30% used" in out and "SPENT" in out


# ---- per-day usage, for the detail chart ---------------------------------------------

PREV_END = WEEK_START   # the week before resets where this one starts


def reading_in(week_end, hours_into_week, used, plan="team-claude", resets=True):
    t = week_end - timedelta(days=7) + timedelta(hours=hours_into_week)
    return Reading(plan, "seven_day", used, week_end if resets else None, t, None)


class TestDaily:
    def two_weeks(self):
        readings = [reading_in(PREV_END, 0, 0), reading_in(PREV_END, 100, 10),
                    weekly(0, 0), weekly(10, 30, login_ok=None)]
        runs = [run(-150, -149, "alpha", 1), run(-120, -119, "beta", 1),
                run(1, 2, "alpha", 3), run(3, 4, "beta", 1)]
        return readings, runs

    def test_each_week_is_split_by_weight_and_counted_on_the_day_a_run_ended(self):
        readings, runs = self.two_weeks()
        got = subs.daily(cfg(), readings, runs, PREV_END - timedelta(days=7), WEEK_END)
        assert got == {"alpha": {"team-claude": {"2031-03-03": 5.0, "2031-03-10": 22.5}},
                       "beta": {"team-claude": {"2031-03-05": 5.0, "2031-03-10": 7.5}}}

    def test_days_are_in_the_configured_timezone(self):
        readings, runs = self.two_weeks()
        c = cfg(extra="timezone: America/New_York\n")
        got = subs.daily(c, readings, runs, WEEK_START - timedelta(days=1), WEEK_END)
        # alpha's run ended 02:00 UTC on the 10th: still the 9th in New York.
        assert got["alpha"]["team-claude"] == {"2031-03-09": 22.5}

    def test_only_runs_inside_the_range_count(self):
        readings, runs = self.two_weeks()
        got = subs.daily(cfg(), readings, runs, WEEK_START, WEEK_END)
        assert got == {"alpha": {"team-claude": {"2031-03-10": 22.5}},
                       "beta": {"team-claude": {"2031-03-10": 7.5}}}

    def test_a_line_with_no_cost_center_takes_its_part_but_is_not_listed(self):
        got = subs.daily(cfg(), [weekly(0, 0), weekly(10, 20)],
                         [run(1, 2, "alpha", 1), run(3, 4, "elsewhere", 1)], WEEK_START, WEEK_END)
        assert got == {"alpha": {"team-claude": {"2031-03-10": 10.0}}}

    def test_unattributed_rises_are_left_out(self):
        got = subs.daily(cfg(), [weekly(0, 0), weekly(5, 10), weekly(20, 10), weekly(30, 25)],
                         [run(1, 4, "alpha", 1)], WEEK_START, WEEK_END)
        assert got == {"alpha": {"team-claude": {"2031-03-10": 10.0}}}

    def test_a_week_with_no_reset_seen_is_not_counted(self):
        got = subs.daily(cfg(), [reading_in(PREV_END, 0, 0, resets=False), reading_in(PREV_END, 50, 9, resets=False)],
                         [run(-150, -149, "alpha", 1)], PREV_END - timedelta(days=7), WEEK_END)
        assert got == {}

    def test_resets_read_twice_are_one_week(self):
        readings = [weekly(0, 0), Reading("team-claude", "seven_day", 30, WEEK_END + timedelta(minutes=2), at(10), None)]
        got = subs.daily(cfg(), readings, [run(1, 2, "alpha", 1)], WEEK_START, WEEK_END)
        assert got == {"alpha": {"team-claude": {"2031-03-10": 30.0}}}

    def test_the_evaluator_writes_the_month_into_the_detail_files(self, hermes_home, write_config, tmp_path):
        url = make_source(tmp_path / "plans.db", *self.two_weeks())
        path = write_config(PLANS.replace("SQLITE_URL", url) + CENTERS
                            + f"ledger: {{source: hermes-sessions, hermes_home: {hermes_home}}}\n"
                            + f"state: {{path: {tmp_path}/s/state.json}}\n")
        c = config.load(path)
        st = cli.evaluate_once(c, now=NOW, write_detail=True)
        assert st["subscriptions"]["team-claude"]["cost_centers"]["alpha"]["used_pct"] == 22.5
        from hermes_cost_centers import detail
        a = detail.read(c.runs_dir, "2031-03", "alpha")
        assert a["plans"]["team-claude"]["daily_pct"] == {"2031-03-03": 5.0, "2031-03-10": 22.5}

    def test_the_detail_file_carries_the_plans_never_in_dollars(self):
        from hermes_cost_centers import detail
        from hermes_cost_centers.evaluator import Month
        c = cfg()
        month = Month.containing(NOW, c.timezone)
        days = subs.daily(c, *self.two_weeks(), month.start, month.end)
        out = detail.build(c, [], month, NOW, days)
        assert out["alpha"]["plans"]["team-claude"] == {
            "label": "Team Claude plan", "share_pct": 20.0,
            "daily_pct": {"2031-03-03": 5.0, "2031-03-10": 22.5}}
        assert out["alpha"]["plans"]["team-codex"]["daily_pct"] == {}
        assert out["gamma"]["plans"]["team-claude"] == {"label": "Team Claude plan", "share_pct": None, "daily_pct": {}}
        assert out["alpha"]["daily_usd"] == {}
        assert "plans" not in detail.build(c, [], month, NOW)["alpha"]


# ---- admission and resume -----------------------------------------------------------

def budget_state(alpha_used=25.0, generated=NOW, week_end=WEEK_END, error=None):
    st = {
        "generated_at": generated.isoformat(), "interval_seconds": 60,
        "month": {"label": "2031-03", "end": "2031-04-01T00:00:00+00:00"},
        # The dollar side says alpha is spent: a worker must not be blocked by it.
        "cost_centers": {"alpha": {"state": "exhausted", "budget_usd": 40, "pace": None}},
        "subscriptions": {"team-claude": {
            "label": "Team Claude plan",
            "week": {"start": (week_end - timedelta(days=7)).isoformat(), "end": week_end.isoformat()},
            "cost_centers": {
                "alpha": {"used_pct": alpha_used, "share_pct": 20.0, "spent": alpha_used >= 20, "runs": 2},
                "beta": {"used_pct": 1.0, "share_pct": 30.0, "spent": False, "runs": 1},
            }}},
    }
    if error:
        st["subscriptions"] = {}
        st["subscriptions_error"] = error
    return st


class FakeBoard:
    def __init__(self, held=()):
        self.held, self.calls = list(held), []

    def held_cards(self):
        return self.held

    def show(self, board, task_id):
        return {"task": {"created_by": "user", "title": "t"}, "events": []}

    def schedule(self, board, task_id, reason):
        self.calls.append(("schedule", board, task_id, reason))

    def block(self, board, task_id, reason):
        self.calls.append(("block", board, task_id, reason))

    def unblock(self, board, task_id):
        self.calls.append(("unblock", board, task_id))


class TestAdmission:
    def d(self, st, profile="reviewer", board="alpha", now=NOW, c=None):
        return admission.decide(c or cfg(), st, profile, lambda: {}, now, board_name=board)

    def test_spent_share_holds_with_the_marker(self):
        d = self.d(budget_state())
        assert d.action == "hold" and d.cost_center == "alpha"
        assert d.reason == (f"{QUOTA_MARKER} alpha has used 25% of Team Claude plan's week (share 20%); "
                            f"eligible again {WEEK_END.isoformat()}")
        assert held_by_us(d.reason) == QUOTA_MARKER

    def test_within_share_allows_and_skips_the_dollar_checks(self):
        d = self.d(budget_state(alpha_used=10))
        assert d.action == "allow"   # alpha's dollars are exhausted, but a worker is no dollar source

    def test_an_allow_never_says_quota(self):
        # The allow line reaches a crashed worker's last output, and Hermes's
        # respawn guard reads "quota" there as a quota wall: the card is never
        # run again, and isn't blocked either.
        d = self.d(budget_state(alpha_used=10))
        assert d.reason == "reviewer runs on Team Claude plan: within its share of the plan's week"
        assert "quota" not in d.reason.lower()

    @pytest.mark.parametrize("profile,board", [
        ("implementer", "alpha"),    # alpha's team-codex share has no usage in the state
        ("reviewer", "gamma"),       # gamma has no team-claude share: unlimited
        ("reviewer", "no-such-board"),
    ])
    def test_allowed(self, profile, board):
        assert self.d(budget_state(), profile=profile, board=board).action == "allow"

    def test_week_over_allows(self):
        # A fresh state whose newest weekly reading is from the week that just ended.
        later = WEEK_END + timedelta(minutes=1)
        assert self.d(budget_state(generated=later), now=later).action == "allow"

    def test_fails_open(self):
        assert self.d(None).action == "allow"
        assert self.d(budget_state(generated=NOW - timedelta(minutes=10))).action == "allow"
        assert self.d(budget_state(error="db down")).action == "allow"

    def test_non_workers_keep_the_dollar_checks(self):
        assert self.d(budget_state(), profile="alpha-seat").action == "block"

    def test_dry_run_records_only(self, tmp_path):
        p = tmp_path / "state.json"
        state.write(p, budget_state())
        b = FakeBoard()
        may_start, d, acted = admission.admit(cfg(path=p), "reviewer", "alpha", "t_1", board=b, now=NOW)
        assert may_start and d.action == "hold" and not acted and b.calls == []
        entry = json.loads((tmp_path / "admission.jsonl").read_text().splitlines()[-1])
        assert entry["reason"].startswith(QUOTA_MARKER) and entry["enforced"] is False

    def test_enforced_hold_schedules(self, tmp_path):
        p = tmp_path / "state.json"
        state.write(p, budget_state())
        b = FakeBoard()
        may_start, d, acted = admission.admit(cfg(extra="enforce: {admission: true}\n", path=p),
                                              "reviewer", "alpha", "t_1", board=b, now=NOW)
        assert not may_start and acted and b.calls[0][:3] == ("schedule", "alpha", "t_1")


def quota_card(board="alpha", assignee="reviewer", status="scheduled", marker=QUOTA_MARKER):
    return {"board": board, "id": f"t_{board}_{assignee}", "status": status, "assignee": assignee,
            "marker": marker}


class TestResume:
    def released(self, st, cards, c=None, now=NOW):
        b = FakeBoard(cards)
        out = resume.resume(c or cfg(), st, board=b, now=now)
        return [r["task"] for r in out], out

    def test_kept_while_spent(self):
        assert self.released(budget_state(), [quota_card()])[0] == []

    def test_released_when_no_longer_spent(self):
        got, out = self.released(budget_state(alpha_used=5), [quota_card()])
        assert got == ["t_alpha_reviewer"] and out[0]["cost_center"] == "alpha"

    def test_released_when_the_week_rolls_over(self):
        assert self.released(budget_state(), [quota_card()], now=WEEK_END)[0] == ["t_alpha_reviewer"]

    def test_released_when_the_share_is_raised_or_gone(self):
        raised = cfg().cost_centers["alpha"]
        c = cfg()
        object.__setattr__(raised, "quota_share", {"team-claude": 50.0})
        c.cost_centers["alpha"] = raised
        assert self.released(budget_state(), [quota_card()], c=c)[0] == ["t_alpha_reviewer"]
        object.__setattr__(raised, "quota_share", {})
        assert self.released(budget_state(), [quota_card()], c=c)[0] == ["t_alpha_reviewer"]

    def test_released_when_the_worker_left_the_plan(self):
        assert self.released(budget_state(), [quota_card(assignee="someone")])[0] == ["t_alpha_someone"]

    def test_only_scheduled_quota_holds(self):
        assert self.released(budget_state(alpha_used=5), [quota_card(status="blocked")])[0] == []

    def test_pace_holds_are_unaffected(self):
        st = budget_state()
        st["cost_centers"]["alpha"] = {"state": "ok", "pace": {"ahead_of_pace": True}}
        card = quota_card(assignee="alpha-seat", marker=PACE_MARKER)
        assert self.released(st, [card])[0] == []


# ---- editing --------------------------------------------------------------------------

@pytest.fixture
def cfg_path(write_config, tmp_path):
    return write_config(PLANS + CENTERS + f"state: {{path: {tmp_path}/state/state.json}}\n")


def _save(path, changes, confirm=False):
    return editing.save(path, version=editing.version_of(path.read_bytes()), changes=changes,
                        reason="testing", who="Op", confirm=confirm, now=NOW)


class TestEditing:
    def test_view_has_plans_and_shares(self, cfg_path):
        v = editing.view(config.load(cfg_path), "v")
        assert v["plans"]["team-codex"] == {"label": "Team Codex plan", "workers": ["implementer"]}
        assert v["cost_centers"]["beta"]["quota_share"] == {"team-claude": 30.0}
        assert editing.view(config.parse({"cost_centers": {"a": {}}}), "v")["plans"] is None

    def test_lowering_and_adding_a_share_saves_without_confirm(self, cfg_path):
        out = _save(cfg_path, {"cost_centers": {"beta": {"quota_share": {"team-claude": 10, "team-codex": 5}},
                                                "gamma": {"quota_share": {"team-claude": 15}}}})
        c = config.load(cfg_path)
        assert c.cost_centers["beta"].quota_share == {"team-claude": 10, "team-codex": 5}
        assert c.cost_centers["gamma"].quota_share == {"team-claude": 15}
        fields = sorted(e["field"] for e in out["changes"])
        assert fields == ["cost_centers.beta.quota_share.team-claude", "cost_centers.beta.quota_share.team-codex",
                          "cost_centers.gamma.quota_share.team-claude"]
        assert c.cost_centers["gamma"].note.startswith("2031-03-14, Op: testing")

    @pytest.mark.parametrize("changes,why", [
        ({"cost_centers": {"alpha": {"quota_share": {"team-claude": 40, "team-codex": 50}}}}, "raises it from 20% to 40%"),
        ({"cost_centers": {"alpha": {"quota_share": {"team-codex": 50}}}}, "removes the share"),
        ({"cost_centers": {"beta": {"quota_share": None}}}, "removes the share"),
    ])
    def test_loosening_a_share_needs_confirm(self, cfg_path, changes, why):
        with pytest.raises(editing.NeedsConfirm) as exc:
            _save(cfg_path, changes)
        assert why in exc.value.reasons[0]
        out = _save(cfg_path, changes, confirm=True)
        assert any(e["new"] is None or e["new"] == 40 for e in out["changes"])

    def test_removing_the_last_share_drops_the_key(self, cfg_path):
        _save(cfg_path, {"cost_centers": {"beta": {"quota_share": {}}}}, confirm=True)
        assert "quota_share" not in yaml.safe_load(cfg_path.read_text())["cost_centers"]["beta"]
        assert config.load(cfg_path).cost_centers["beta"].quota_share == {}

    @pytest.mark.parametrize("changes,message", [
        ({"cost_centers": {"alpha": {"quota_share": {"team-claude": 0}}}}, "more than 0"),
        ({"cost_centers": {"alpha": {"quota_share": {"team-claude": 120}}}}, "at most 100"),
        ({"cost_centers": {"alpha": {"quota_share": {"team-claude": "5"}}}}, "percent"),
        ({"cost_centers": {"alpha": {"quota_share": {"nope": 5}}}}, "no such plan"),
        ({"cost_centers": {"alpha": {"quota_share": [5]}}}, "mapping"),
    ])
    def test_bad_shares_are_refused(self, cfg_path, changes, message):
        before = cfg_path.read_bytes()
        with pytest.raises((editing.EditError, config.ConfigError), match=message):
            _save(cfg_path, changes)
        assert cfg_path.read_bytes() == before
