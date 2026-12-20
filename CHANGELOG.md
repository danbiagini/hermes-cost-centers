# Changelog

Releases are tagged `vX.Y.Z`. Pin a tag, not a branch: an install should change
only when you choose to take a release.

## 0.4.2 — 2026-12-20

### Fixed
- **An allowed plan worker's admission line no longer says "quota".** It was
  "within its quota share", and the line reaches a worker's output. When the
  worker crashed, Hermes's respawn guard read "quota" in its last output as a
  quota wall and never ran the task again, without blocking it either. It now
  says "within its share of the plan's week".

## 0.4.1 — 2026-12-15

### Added
- **Plan use per day** in a cost center's detail, beside its daily spend: a bar
  per plan per day, as a percent of that plan's week, with the month's total
  and the share in the legend. Each week's attributed usage is split between
  its runs by weight, as for the current week, and a run counts on the day it
  ended (in the configured timezone). A run in a week whose reset was never
  read is not counted. The run detail files carry it as `plans`; plan usage is
  never added to the dollar figures.

### Changed
- The subscription source is read back to a week before the month began (at
  least eight days, as before), once per cycle for both the state and the
  detail.

## 0.4.0 — 2026-12-15

### Added
- **Subscription plans and quota shares.** An optional `subscriptions:` section
  names a database of plan readings (percent used of the five-hour and weekly
  windows) and plan runs, and the plans with their worker profiles. The
  evaluator adds `subscriptions.<plan>` to the state: both windows, the
  reading's age and login health, the week, and the week's usage split between
  cost centers by run weight, with the part used while no run was active shown
  as unattributed. A source that can't be read is recorded as
  `subscriptions_error`; the dollar state is evaluated as usual.
- **`quota_share`** per cost center: a percent of a plan's week. Admission holds
  a plan worker's card (`scheduled`, `[cost-centers:quota] …`, no alert) when the
  cost center its board is named for has used its share, and the resume pass
  releases it when it hasn't any more (the week rolled over, the share was
  raised or removed). Plan workers are not dollar sources: no dollar check
  applies to them. Dry-run and fail-open as before.
- **A Plans panel** on the Budgets page, quota share inputs in Settings (raising
  or removing a share asks to confirm), and plan lines in `status`.

### Changed
- A plan named twice under `subscriptions.plans` is refused when the file loads
  (YAML would otherwise keep only the last one).
- The dashboard manifest's version and the package's `__version__`, both left
  at 0.2.2 in the last release, now match the package.

## 0.3.0 — 2026-12-08

### Added
- **`budget_status` suggests a cap for one coding-agent run.** Pass `role`
  (`plan`, `review` or `implement`) and the answer carries `coding_agent_run`:
  the cap, why it is that number, and a `--max-budget-usd` flag ready for
  Claude Code. The cap is the smallest of the role's ceiling, 10% of what's
  left this month, and what's available under the pace line; under $1, or when
  the cost center is spent or ahead of pace, it is 0. Guidance, like the rest
  of the plugin: the backstop still enforces.

## 0.2.2 — 2026-11-30

### Fixed
- **A save's reason ran into the existing note** with only a space between them
  ("…reduce it Set at hire."). It is now separated by "; ", unless the reason
  already ends in its own punctuation.

## 0.2.1 — 2026-11-30

### Fixed
- **A save that loosens a limit failed with "unexpected error (428)"** instead
  of asking to confirm. The dashboard's `fetchJSON` throws an `ApiError` with
  `status` and the raw `body`, and replaces the message with a generic sentence
  when the body's `detail` is not a string. The page parsed only the message, so
  it never saw the 428's list of reasons. It now reads `status` and `body`
  (and still accepts the older `"<status>: <body>"` message). Saves that only
  tighten a limit were not affected.

## 0.2.0 — 2026-11-28

### Editing budgets on the Budgets page
- A **Settings** card edits `budgets.yaml`: per cost center the budget, pace,
  headroom and `coding_agents`; for the install the account target, wrap-up
  threshold, enforcement switches and urgent-card rules.
- Each save needs a reason, is refused on a stale version, asks before loosening
  a limit, is validated by the evaluator's parser and written atomically.
- `changes.jsonl` beside the state logs every changed field; the tab shows the
  recent changes.
- Editing answers only when the dashboard requires a login.
  `edit: {enabled: false}` turns it off for a generated file.

### Config
- Per cost center: `note`, `kind` and `coding_agents` (default false).
  `account.note`.
- `sources: []` is a cost center nothing bills to.

## 0.1.0 — 2026-11-26

The first release. Everything below is new.

### Accounting
- An evaluator, run every interval by a timer, is the only code that sums spend.
  It writes `state.json`, per-run detail files and, optionally, a `budget_state`
  table. Every other part reads what it writes.
- Ledger sources: `hermes-sessions` (default, no setup), `sql` (your own spend
  table) and `litellm` (experimental).
- Cost centers group sources under a monthly budget; an unset budget is tracked
  and never enforced.
- A pace line (`allowance = budget × (elapsed + headroom_days / days)`) and the
  states `ok`, `wrap_up`, `exhausted` and `unset`.
- The account's target and the date spend crosses it, at the month-to-date
  average or, with `account.projection_days`, a trailing window; a 7-day daily
  series.

### The Budgets tab
- A dashboard tab with each cost center's spend against budget and pace, a daily
  chart, and run detail. It reads only the files the evaluator writes.

### Enforcement (off until switched on)
- `admission`: before a kanban worker starts, block the card when its cost
  center has spent its budget, or hold it when the center is ahead of its pace
  line and the card isn't urgent.
- A resume pass that releases held cards once their center is back on pace, and
  blocked ones when the month turns.
- `backstop`: a check for the model endpoint that refuses calls from an
  exhausted cost center with HTTP 402. Never raises; fails open.
- Each point records what it would have done while its switch is off
  (`admission.jsonl`; `DRY RUN, would refuse` in the log), and the backstop logs
  `REFUSED` when it acts.

### Awareness (the `agent/` plugin)
- `budget_status`, a tool: the cost center's figures and this run's cost,
  subagents included.
- A one-line note at the start of each run, and one mid-run if the state worsens.
  Guidance only. Each note given is logged.
