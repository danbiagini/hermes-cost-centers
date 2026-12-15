(function () {
  "use strict";
  // hermes-cost-centers: the Budgets tab. Thin by design: every figure comes
  // from the plugin's backend router, and this file only lays it out.
  const SDK = window.__HERMES_PLUGIN_SDK__;
  if (!SDK || !window.__HERMES_PLUGINS__) return;

  const React = SDK.React;
  const h = React.createElement;
  const { useState, useEffect, useCallback } = SDK.hooks;
  const C = SDK.components;
  const BASE = "/api/plugins/hermes-cost-centers";

  function api(path, init) {
    return SDK.fetchJSON(BASE + path, init);
  }

  // fetchJSON throws Error("<status>: <body>"). Split it back up.
  // The dashboard's fetchJSON throws an ApiError carrying `status` and the raw
  // `body`; its message is a generic sentence when the body's `detail` is not a
  // string (our 428 sends {"confirm": [...]}). Older SDKs threw "<status>: <body>".
  function failure(e) {
    let status = 0, body = null;
    if (e && typeof e.status === "number" && e.status > 0) {
      status = e.status; body = typeof e.body === "string" ? e.body : null;
    } else {
      const m = /^(\d{3}): ?([\s\S]*)$/.exec(String(e && e.message || e));
      if (m) { status = Number(m[1]); body = m[2]; }
    }
    if (!status) return { status: 0, detail: String(e && e.message || e) };
    let detail = body || String(e && e.message || "");
    try { const j = JSON.parse(body); if (j && j.detail !== undefined) detail = j.detail; } catch (_) { /* plain text */ }
    return { status: status, detail: detail };
  }

  function money(x) {
    if (x === null || x === undefined) return "—";
    return "$" + Number(x).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function pct(x) {
    return x === null || x === undefined ? "" : Math.round(x * 100) + "%";
  }

  function when(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    return d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  }

  function ago(seconds) {
    const s = Math.max(0, Math.round(seconds || 0));
    if (s < 90) return s + "s ago";
    const m = Math.round(s / 60);
    if (m < 90) return m + " min ago";
    const hrs = Math.round(m / 60);
    if (hrs < 48) return hrs + " h ago";
    return Math.round(hrs / 24) + " days ago";
  }

  function staleFor(seconds) {
    return ago(seconds).replace(" ago", "");
  }

  const STATE_LABEL = { ok: "OK", wrap_up: "Wrap up", exhausted: "Exhausted", unset: "No budget" };

  function Bar({ used, allowance, budget, of }) {
    if (!budget) return null;
    const w = Math.min(100, (used || 0) * 100);
    const a = allowance ? Math.min(100, (allowance / budget) * 100) : null;
    return h("div", { className: "hcc-bar", title: pct(used) + " of " + (of || "budget") },
      h("div", { className: "hcc-bar-fill" + (used >= 1 ? " hcc-over" : used >= 0.8 ? " hcc-warn" : ""), style: { width: w + "%" } }),
      a !== null && h("div", { className: "hcc-bar-pace", style: { left: a + "%" }, title: "pace allowance " + money(allowance) })
    );
  }

  function Account({ data }) {
    const s = data.state;
    const a = s.account;
    return h(C.Card, null,
      h(C.CardHeader, null, h(C.CardTitle, null, "Account, " + s.month.label)),
      h(C.CardContent, { className: "hcc-account" },
        h("div", null, h("div", { className: "hcc-big" }, money(a.spend_usd) + (a.incomplete ? "+" : "")),
          h("div", { className: "hcc-muted" }, a.target_usd !== null ? "of " + money(a.target_usd) + " target" : "no target set")),
        a.crosses_target_at && h("div", null,
          h("div", null, a.crosses_target_at === "crossed" ? "Target crossed" : "Crosses target " + when(a.crosses_target_at)),
          h("div", { className: "hcc-muted" }, "at this month's rate")),
        h("div", { className: "hcc-muted" }, "ledger: " + s.ledger + " · updated " + ago(data.age_seconds))
      )
    );
  }

  // One bar per day of the month, so a bar's position is its date. Empty days
  // show as a faint stub. The dashed line is the budget's even daily share.
  function Daily({ month, daily, budget }) {
    const parts = month.split("-");
    const n = new Date(Number(parts[0]), Number(parts[1]), 0).getDate();
    const values = [];
    for (let d = 1; d <= n; d++) {
      const key = month + "-" + (d < 10 ? "0" + d : d);
      values.push([d, key, daily[key] || 0]);
    }
    const share = budget ? budget / n : null;
    const top = Math.max.apply(null, values.map(function (v) { return v[2]; }).concat([share || 0, 0.0001]));
    const H = 56;
    const total = values.reduce(function (t, v) { return t + v[2]; }, 0);
    const label = function (d) { return new Date(Number(parts[0]), Number(parts[1]) - 1, d).toLocaleDateString(undefined, { month: "short", day: "numeric" }); };
    return h("div", { className: "hcc-chart" },
      h("div", { className: "hcc-chart-head" },
        h("span", null, "Daily spend, " + month),
        h("span", { className: "hcc-muted" }, "top of scale " + money(top) + " · month " + money(total))),
      h("div", { className: "hcc-days", style: { height: H + "px" } },
        values.map(function (v) {
          return h("div", { key: v[1], className: "hcc-day" + (v[2] > 0 ? "" : " hcc-day-empty"), title: label(v[0]) + ": " + money(v[2]),
            style: { height: (v[2] > 0 ? Math.max(2, (v[2] / top) * H) : 1) + "px" } });
        }),
        share !== null && h("div", { className: "hcc-share", style: { bottom: (share / top) * H + "px" }, title: "even daily share of the budget: " + money(share) })),
      h("div", { className: "hcc-axis" },
        h("span", null, label(1)), h("span", null, label(Math.ceil(n / 2))), h("span", null, label(n))),
      share !== null && h("div", { className: "hcc-muted" }, "dashed line: even daily share of the budget (" + money(share) + ")")
    );
  }

  // Plan usage per day, beside the dollar chart and never added to it. Each
  // plan keeps its colour by its place in the (name-sorted) list, so a colour
  // always means the same plan.
  const PLAN_SLOTS = 4;

  function PlanDaily({ month, plans }) {
    const entries = Object.entries(plans || {});
    const used = entries.filter(function (kv) {
      return Object.keys(kv[1].daily_pct || {}).length > 0 || kv[1].share_pct !== null;
    });
    if (!used.length) return null;
    const parts = month.split("-");
    const n = new Date(Number(parts[0]), Number(parts[1]), 0).getDate();
    const keys = [];
    for (let d = 1; d <= n; d++) keys.push([d, month + "-" + (d < 10 ? "0" + d : d)]);
    let top = 0.0001;
    entries.forEach(function (kv) {
      Object.values(kv[1].daily_pct || {}).forEach(function (v) { top = Math.max(top, v); });
    });
    const H = 56;
    const label = function (d) { return new Date(Number(parts[0]), Number(parts[1]) - 1, d).toLocaleDateString(undefined, { month: "short", day: "numeric" }); };
    const slot = function (i) { return "hcc-plan-c" + (i < PLAN_SLOTS ? i : "x"); };
    return h("div", { className: "hcc-chart" },
      h("div", { className: "hcc-chart-head" },
        h("span", null, "Plan use per day, " + month),
        h("span", { className: "hcc-muted" }, "% of each plan's week · top of scale " + pctOf(top))),
      h("div", { className: "hcc-days", style: { height: H + "px" } },
        keys.map(function (k) {
          return h("div", { key: k[1], className: "hcc-day-group" },
            entries.map(function (kv, i) {
              const v = (kv[1].daily_pct || {})[k[1]] || 0;
              return h("div", { key: kv[0], className: "hcc-pday " + (v > 0 ? slot(i) : "hcc-day-empty"),
                title: label(k[0]) + " · " + kv[1].label + ": " + pctOf(v) + " of the week",
                style: { height: (v > 0 ? Math.max(2, (v / top) * H) : 1) + "px" } });
            }));
        })),
      h("div", { className: "hcc-axis" },
        h("span", null, label(1)), h("span", null, label(Math.ceil(n / 2))), h("span", null, label(n))),
      h("div", { className: "hcc-legend" },
        entries.map(function (kv, i) {
          const total = Object.values(kv[1].daily_pct || {}).reduce(function (t, v) { return t + v; }, 0);
          return h("span", { key: kv[0], className: "hcc-legend-item" },
            h("span", { className: "hcc-swatch " + slot(i) }),
            kv[1].label + ": " + pctOf(total) + " of a week this month" +
              (kv[1].share_pct !== null ? " (share " + pctOf(kv[1].share_pct) + " a week)" : ""));
        })),
      h("div", { className: "hcc-muted" }, "Flat-fee plans: not in the dollar spend.")
    );
  }

  function Runs({ name, budget }) {
    const [data, setData] = useState(null);
    const [err, setErr] = useState(null);
    useEffect(function () {
      api("/cost-centers/" + encodeURIComponent(name) + "/runs?limit=25").then(setData).catch(function (e) { setErr(String(e)); });
    }, [name]);
    if (err) return h("div", { className: "hcc-error" }, err);
    if (!data) return h("div", { className: "hcc-muted" }, "Loading runs…");
    return h("div", { className: "hcc-detail" },
      h("div", { className: "hcc-charts" },
        h(Daily, { month: data.month, daily: data.daily_usd, budget: budget }),
        h(PlanDaily, { month: data.month, plans: data.plans })),
      h("table", { className: "hcc-table hcc-runs" },
        h("thead", null, h("tr", null, ["Started", "Cost", "Subagents", "Models", "Run"].map(function (t) { return h("th", { key: t }, t); }))),
        h("tbody", null, data.runs.map(function (r) {
          return h("tr", { key: r.ref },
            h("td", null, when(r.started)),
            h("td", null, money(r.total_usd) + (r.incomplete ? "+" : "")),
            h("td", null, r.subagents.length || ""),
            h("td", null, r.models.join(", ")),
            h("td", { className: "hcc-mono" }, r.ref));
        }))
      ),
      data.run_count > data.runs.length && h("div", { className: "hcc-muted" }, "showing " + data.runs.length + " of " + data.run_count + " runs")
    );
  }

  function Centers({ state }) {
    const [open, setOpen] = useState(null);
    const rows = Object.entries(state.cost_centers).sort(function (a, b) { return b[1].spend_usd - a[1].spend_usd; });
    return h(C.Card, null,
      h(C.CardHeader, null, h(C.CardTitle, null, "Cost centers")),
      h(C.CardContent, null,
        h("table", { className: "hcc-table" },
          h("thead", null, h("tr", null, ["Cost center", "Spend", "Budget", "", "State", "Pace", "Runs"].map(function (t, i) { return h("th", { key: i }, t); }))),
          h("tbody", null, rows.map(function (kv) {
            const name = kv[0], c = kv[1];
            const pace = c.pace ? (c.pace.ahead_of_pace ? "Held until " + when(c.pace.eligible_at) : "On pace") : "";
            const main = h("tr", { key: name, className: "hcc-row", onClick: function () { setOpen(open === name ? null : name); } },
              h("td", null, name, c.sources.length > 1 && h("span", { className: "hcc-muted" }, " (" + c.sources.length + " sources)")),
              h("td", null, money(c.spend_usd) + (c.incomplete ? "+" : "")),
              h("td", null, money(c.budget_usd)),
              h("td", { className: "hcc-barcell" }, h(Bar, { used: c.used_fraction, allowance: c.pace && c.pace.allowance_usd, budget: c.budget_usd })),
              h("td", null, h(C.Badge, null, STATE_LABEL[c.state] || c.state)),
              h("td", null, pace),
              h("td", null, c.runs));
            if (open !== name) return main;
            return [main, h("tr", { key: name + "-detail" }, h("td", { colSpan: 7 }, h(Runs, { name: name, budget: c.budget_usd })))];
          }))
        ),
        rows.some(function (kv) { return kv[1].incomplete; }) &&
          h("div", { className: "hcc-muted" }, "+ has unpriced usage: the spend shown is a floor, not the total.")
      )
    );
  }

  function Unattributed({ state }) {
    const rows = Object.entries(state.unattributed || {});
    if (!rows.length) return null;
    return h(C.Card, null,
      h(C.CardHeader, null, h(C.CardTitle, null, "Unattributed")),
      h(C.CardContent, null,
        h("div", { className: "hcc-muted" }, "Spend from sources no cost center lists. Add them to a cost center in budgets.yaml."),
        h("table", { className: "hcc-table" }, h("tbody", null, rows.map(function (kv) {
          return h("tr", { key: kv[0] }, h("td", null, kv[0]), h("td", null, money(kv[1].spend_usd)), h("td", { className: "hcc-muted" }, kv[1].rows + " rows"));
        })))
      )
    );
  }

  // ---- Plans: subscription quota -------------------------------------------------
  // A plan's usage is a percent of its windows, read now and then. The week's
  // usage is split between cost centers by their runs' weight; a rise while no
  // run was active is unattributed. A cost center past its share is held.

  const READING_OLD_SECONDS = 6 * 3600;

  function pctOf(x) {
    return x === null || x === undefined ? "—" : (Math.round(x * 10) / 10) + "%";
  }

  function Window({ label, w }) {
    return h("div", null,
      h("div", { className: "hcc-big" }, w ? pctOf(w.used_pct) : "—"),
      h("div", { className: "hcc-muted" }, label + (w && w.resets_at ? " · resets " + when(w.resets_at) : "")));
  }

  function Plan({ name, p }) {
    const old = p.age_seconds !== null && p.age_seconds !== undefined && p.age_seconds > READING_OLD_SECONDS;
    const rows = Object.entries(p.cost_centers || {}).sort(function (a, b) {
      if (a[0] === "(no cost center)") return 1;
      if (b[0] === "(no cost center)") return -1;
      return b[1].used_pct - a[1].used_pct;
    });
    return h("div", { className: "hcc-plan" },
      h("div", { className: "hcc-plan-head" },
        h("strong", null, p.label), h("span", { className: "hcc-muted" }, " " + name),
        p.login_ok === false && h("span", { className: "hcc-flag hcc-flag-bad" }, "login failed"),
        p.login_ok === true && h("span", { className: "hcc-muted" }, " · login ok")),
      !p.read_at ? h("div", { className: "hcc-banner" }, "No reading of this plan yet.")
        : old ? h("div", { className: "hcc-banner" }, "Last reading " + ago(p.age_seconds) + " (" + when(p.read_at) + "): these figures are out of date.")
        : null,
      h("div", { className: "hcc-account" },
        h(Window, { label: "five-hour window", w: p.windows && p.windows.five_hour }),
        h(Window, { label: "weekly window", w: p.windows && p.windows.seven_day }),
        p.read_at && !old && h("div", { className: "hcc-muted" }, "read " + ago(p.age_seconds))),
      p.week && h("div", { className: "hcc-muted" }, "Week " + when(p.week.start) + " to " + when(p.week.end)),
      h("table", { className: "hcc-table" },
        h("thead", null, h("tr", null, ["Cost center", "Used of the week", "Share", "", "Runs", ""].map(function (t, i) { return h("th", { key: i }, t); }))),
        h("tbody", null,
          rows.map(function (kv) {
            const c = kv[1];
            return h("tr", { key: kv[0] },
              h("td", null, kv[0]),
              h("td", null, pctOf(c.used_pct)),
              h("td", null, c.share_pct === null ? h("span", { className: "hcc-muted" }, "no share") : pctOf(c.share_pct)),
              h("td", { className: "hcc-barcell" }, c.share_pct ? h(Bar, { used: c.used_pct / c.share_pct, budget: c.share_pct, of: "its share" }) : null),
              h("td", null, c.runs),
              h("td", null, c.spent && h("span", { className: "hcc-flag hcc-flag-bad", title: "its cards on this plan are held until the week resets" }, "Spent")));
          }),
          h("tr", { key: "(unattributed)" },
            h("td", { className: "hcc-muted" }, "unattributed"),
            h("td", null, pctOf(p.unattributed_pct)),
            h("td", { className: "hcc-muted", colSpan: 4 }, "rises while no run was active: use outside this fleet")))));
  }

  function Plans({ state }) {
    if (!("subscriptions" in state)) {
      return h("div", { className: "hcc-muted" }, "No subscription plan is configured (subscriptions: in budgets.yaml).");
    }
    const plans = Object.entries(state.subscriptions || {}).sort(function (a, b) { return a[0] < b[0] ? -1 : 1; });
    return h(C.Card, null,
      h(C.CardHeader, null, h(C.CardTitle, null, "Plans")),
      h(C.CardContent, null,
        state.subscriptions_error && h("div", { className: "hcc-banner" }, "Plan readings not read: " + state.subscriptions_error),
        plans.map(function (kv) { return h(Plan, { key: kv[0], name: kv[0], p: kv[1] }); })));
  }

  // ---- Settings: edit budgets.yaml --------------------------------------------
  // The page sends only what changed, with the version it loaded and a reason.
  // The backend refuses a stale version (409), asks before anything that loosens
  // a limit (428), and validates with the evaluator's own parser (400).

  function numOrNull(text) {
    const t = String(text).trim();
    if (t === "") return null;
    const n = Number(t);
    return isFinite(n) ? n : NaN;
  }

  function listText(xs) { return (xs || []).join(", "); }
  function textList(t) { return String(t).split(",").map(function (x) { return x.trim(); }).filter(Boolean); }

  function draftFrom(cfg) {
    const centers = {};
    Object.entries(cfg.cost_centers).forEach(function (kv) {
      const c = kv[1];
      centers[kv[0]] = {
        monthly_usd: c.monthly_usd === null ? "" : String(c.monthly_usd),
        pace_on: c.pace.on, headroom_days: String(c.pace.headroom_days),
        coding_agents: c.coding_agents,
        quota: Object.fromEntries(Object.keys(cfg.plans || {}).map(function (plan) {
          const v = (c.quota_share || {})[plan];
          return [plan, v === undefined || v === null ? "" : String(v)];
        })),
      };
    });
    return {
      target_usd: cfg.account.target_usd === null ? "" : String(cfg.account.target_usd),
      wrap_up: String(Math.round(cfg.thresholds.wrap_up * 100)),
      admission: cfg.enforce.admission, backstop: cfg.enforce.backstop,
      created_by: listText(cfg.urgent.created_by), answered_by: listText(cfg.urgent.answered_by),
      title_markers: listText(cfg.urgent.title_markers),
      centers: centers,
    };
  }

  // Only fields that differ from what was loaded. Returns [changes, error].
  function diff(cfg, d) {
    const ch = {};
    function put(sec, key, value) { (ch[sec] = ch[sec] || {})[key] = value; }
    const target = numOrNull(d.target_usd);
    if (Number.isNaN(target)) return [null, "Account target must be a number or blank"];
    if (target !== cfg.account.target_usd) put("account", "target_usd", target);
    const wrap = Number(d.wrap_up) / 100;
    if (!(wrap > 0 && wrap <= 1)) return [null, "Wrap-up must be between 1 and 100%"];
    if (Math.abs(wrap - cfg.thresholds.wrap_up) > 1e-9) put("thresholds", "wrap_up", wrap);
    ["admission", "backstop"].forEach(function (k) { if (d[k] !== cfg.enforce[k]) put("enforce", k, d[k]); });
    ["created_by", "answered_by", "title_markers"].forEach(function (k) {
      const v = textList(d[k]);
      if (v.join("\n") !== (cfg.urgent[k] || []).join("\n")) put("urgent", k, v);
    });
    for (const name of Object.keys(d.centers)) {
      const c = d.centers[name], o = cfg.cost_centers[name], f = {};
      const usd = numOrNull(c.monthly_usd);
      if (Number.isNaN(usd)) return [null, name + ": budget must be a number or blank"];
      if (usd !== o.monthly_usd) f.monthly_usd = usd;
      const head = Number(c.headroom_days);
      if (!(head >= 0)) return [null, name + ": headroom must be 0 or more days"];
      if (c.pace_on !== o.pace.on || head !== o.pace.headroom_days) f.pace = { on: c.pace_on, headroom_days: head };
      if (c.coding_agents !== o.coding_agents) f.coding_agents = c.coding_agents;
      // Quota shares go as the whole mapping: a blank share is no share (unlimited).
      const shares = {};
      for (const plan of Object.keys(c.quota || {})) {
        const v = numOrNull(c.quota[plan]);
        if (v === null) continue;
        if (!(v > 0 && v <= 100)) return [null, name + ": a quota share must be more than 0 and at most 100%, or blank"];
        shares[plan] = v;
      }
      const before = o.quota_share || {};
      const same = Object.keys(shares).length === Object.keys(before).length &&
        Object.keys(shares).every(function (k) { return before[k] === shares[k]; });
      if (!same) f.quota_share = shares;
      if (Object.keys(f).length) (ch.cost_centers = ch.cost_centers || {})[name] = f;
    }
    return [ch, null];
  }

  function Field({ label, children, hint }) {
    return h("label", { className: "hcc-field" },
      h("span", { className: "hcc-field-label" }, label), children,
      hint && h("span", { className: "hcc-muted" }, hint));
  }

  function TextIn({ value, onChange, width, disabled, placeholder }) {
    return h("input", { className: "hcc-input", style: width ? { width: width } : null, value: value, disabled: disabled,
      placeholder: placeholder, onChange: function (e) { onChange(e.target.value); } });
  }

  function Check({ checked, onChange, disabled }) {
    return h("input", { type: "checkbox", checked: !!checked, disabled: disabled, onChange: function (e) { onChange(e.target.checked); } });
  }

  function Settings({ onSaved }) {
    const [cfg, setCfg] = useState(null);
    const [draft, setDraft] = useState(null);
    const [reason, setReason] = useState("");
    const [msg, setMsg] = useState(null);
    const [busy, setBusy] = useState(false);
    const [open, setOpen] = useState(false);

    const load = useCallback(function () {
      return api("/config").then(function (c) { setCfg(c); setDraft(draftFrom(c)); })
        .catch(function (e) { setMsg({ error: true, text: "Couldn't load the config: " + failure(e).detail }); });
    }, []);
    useEffect(function () { load(); }, [load]);

    if (!cfg || !draft) return msg ? h("div", { className: "hcc-error" }, msg.text) : null;
    const ro = !cfg.can_edit;
    function set(k, v) { setDraft(Object.assign({}, draft, { [k]: v })); }
    function setC(name, k, v) {
      const centers = Object.assign({}, draft.centers);
      centers[name] = Object.assign({}, centers[name], { [k]: v });
      setDraft(Object.assign({}, draft, { centers: centers }));
    }
    function setQ(name, plan, v) {
      setC(name, "quota", Object.assign({}, draft.centers[name].quota, { [plan]: v }));
    }
    const plans = Object.keys(cfg.plans || {}).sort();
    const [changes, invalid] = diff(cfg, draft);
    const dirty = changes && Object.keys(changes).length > 0;

    function send(confirm) {
      setBusy(true); setMsg(null);
      return api("/config", { method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ version: cfg.version, changes: changes, reason: reason, confirm: confirm }) })
        .then(function (r) {
          setReason("");
          setMsg({ text: "Saved " + r.changes.length + " change" + (r.changes.length === 1 ? "" : "s") + "." });
          return load().then(onSaved);
        })
        .catch(function (e) {
          const f = failure(e);
          if (f.status === 428 && f.detail && f.detail.confirm) {
            if (window.confirm("This loosens a limit:\n\n" + f.detail.confirm.join("\n") + "\n\nSave anyway?")) return send(true);
            setMsg({ text: "Not saved." });
          } else if (f.status === 409) {
            setMsg({ error: true, text: "The config changed since this page loaded it. Reloaded: check the values and save again." });
            return load();
          } else {
            setMsg({ error: true, text: "Not saved: " + (typeof f.detail === "string" ? f.detail : JSON.stringify(f.detail)) });
          }
        })
        .finally(function () { setBusy(false); });
    }

    const names = Object.keys(cfg.cost_centers).sort();
    return h(C.Card, null,
      h(C.CardHeader, null,
        h("div", { className: "hcc-settings-head" },
          h(C.CardTitle, null, "Settings"),
          h("button", { className: "hcc-link", onClick: function () { setOpen(!open); } }, open ? "Hide" : (ro ? "Show" : "Edit")))),
      open && h(C.CardContent, null,
        ro && h("div", { className: "hcc-banner hcc-banner-info" }, "Read-only: " + cfg.why_not),
        h("div", { className: "hcc-grid" },
          h(Field, { label: "Account target ($/month)", hint: "shown, never enforced" },
            h(TextIn, { value: draft.target_usd, width: "7rem", disabled: ro, placeholder: "none", onChange: function (v) { set("target_usd", v); } })),
          h(Field, { label: "Wrap up at (% of budget)" },
            h(TextIn, { value: draft.wrap_up, width: "4rem", disabled: ro, onChange: function (v) { set("wrap_up", v); } })),
          h(Field, { label: "Admission enforced", hint: "off: records what it would hold" },
            h(Check, { checked: draft.admission, disabled: ro, onChange: function (v) { set("admission", v); } })),
          h(Field, { label: "Backstop enforced", hint: "off: records what it would refuse" },
            h(Check, { checked: draft.backstop, disabled: ro, onChange: function (v) { set("backstop", v); } }))),
        h("div", { className: "hcc-grid" },
          h(Field, { label: "Urgent: cards created by", hint: "comma-separated patterns" },
            h(TextIn, { value: draft.created_by, width: "16rem", disabled: ro, onChange: function (v) { set("created_by", v); } })),
          h(Field, { label: "Urgent: answered by" },
            h(TextIn, { value: draft.answered_by, width: "16rem", disabled: ro, onChange: function (v) { set("answered_by", v); } })),
          h(Field, { label: "Urgent: title markers" },
            h(TextIn, { value: draft.title_markers, width: "16rem", disabled: ro, onChange: function (v) { set("title_markers", v); } }))),
        h("table", { className: "hcc-table" },
          h("thead", null, h("tr", null, ["Cost center", "Budget ($/month)", "Pace", "Headroom (days)", "Coding agents"]
            .concat(plans.map(function (plan) { return "Share of " + cfg.plans[plan].label + " (% of week)"; }))
            .concat(["Sources", "Note"]).map(function (t) { return h("th", { key: t }, t); }))),
          h("tbody", null, names.map(function (name) {
            const c = cfg.cost_centers[name], d = draft.centers[name];
            return h("tr", { key: name },
              h("td", null, name, c.kind && h("span", { className: "hcc-muted" }, " " + c.kind)),
              h("td", null, h(TextIn, { value: d.monthly_usd, width: "6rem", disabled: ro, placeholder: "none", onChange: function (v) { setC(name, "monthly_usd", v); } })),
              h("td", null, h(Check, { checked: d.pace_on, disabled: ro, onChange: function (v) { setC(name, "pace_on", v); } })),
              h("td", null, h(TextIn, { value: d.headroom_days, width: "4rem", disabled: ro || !d.pace_on, onChange: function (v) { setC(name, "headroom_days", v); } })),
              h("td", null, h(Check, { checked: d.coding_agents, disabled: ro, onChange: function (v) { setC(name, "coding_agents", v); } })),
              plans.map(function (plan) {
                return h("td", { key: "q-" + plan }, h(TextIn, { value: d.quota[plan], width: "4rem", disabled: ro, placeholder: "no share",
                  onChange: function (v) { setQ(name, plan, v); } }));
              }),
              h("td", { className: "hcc-mono" }, c.sources.length ? c.sources.join(" ") : h("span", { className: "hcc-muted" }, "nothing bills here")),
              h("td", { className: "hcc-note", title: c.note || "" }, c.note || ""));
          }))),
        !ro && h("div", { className: "hcc-save" },
          h(Field, { label: "Reason", hint: "added to the note of each cost center you change, and to the change log" },
            h(TextIn, { value: reason, width: "28rem", onChange: setReason, placeholder: "why this change" })),
          h(C.Button, { disabled: busy || !dirty || !!invalid || !reason.trim(), onClick: function () { send(false); } }, busy ? "Saving…" : "Save"),
          dirty && h("button", { className: "hcc-link", disabled: busy, onClick: function () { setDraft(draftFrom(cfg)); setMsg(null); } }, "Discard")),
        invalid && h("div", { className: "hcc-error" }, invalid),
        msg && h("div", { className: msg.error ? "hcc-error" : "hcc-muted" }, msg.text),
        h("div", { className: "hcc-muted" },
          "Plumbing, changed in the file: ledger " + cfg.plumbing.ledger + " · state " + cfg.plumbing.state +
          " · every " + cfg.plumbing.interval_seconds + "s · " + cfg.plumbing.timezone)));
  }

  function Changes({ tick }) {
    const [rows, setRows] = useState(null);
    useEffect(function () {
      api("/changes?limit=20").then(function (r) { setRows(r.changes); }).catch(function () { setRows([]); });
    }, [tick]);
    if (!rows || !rows.length) return null;
    function show(v) { return v === null || v === undefined ? "none" : Array.isArray(v) ? v.join(", ") || "none" : String(v); }
    return h(C.Card, null,
      h(C.CardHeader, null, h(C.CardTitle, null, "Recent changes")),
      h(C.CardContent, null,
        h("table", { className: "hcc-table" },
          h("thead", null, h("tr", null, ["When", "Who", "Field", "From", "To", "Reason"].map(function (t) { return h("th", { key: t }, t); }))),
          h("tbody", null, rows.map(function (r, i) {
            return h("tr", { key: i },
              h("td", null, when(r.ts)), h("td", null, r.who), h("td", { className: "hcc-mono" }, r.field),
              h("td", null, show(r.old)), h("td", null, show(r.new)), h("td", null, r.reason));
          })))));
  }

  function useBudgetState() {
    const [data, setData] = useState(null);
    const [err, setErr] = useState(null);
    const load = useCallback(function () {
      api("/state").then(function (d) { setData(d); setErr(null); }).catch(function (e) { setErr(String(e)); });
    }, []);
    useEffect(function () {
      load();
      const t = setInterval(load, 30000);
      return function () { clearInterval(t); };
    }, [load]);
    return [data, err];
  }

  function BudgetsPage() {
    const [data, err] = useBudgetState();
    const [tick, setTick] = useState(0);
    if (err) return h("div", { className: "hcc-page" }, h("div", { className: "hcc-banner" }, "Budgets unavailable: " + err));
    if (!data) return h("div", { className: "hcc-page hcc-muted" }, "Loading…");
    if (!data.available) return h("div", { className: "hcc-page" }, h("div", { className: "hcc-banner" }, data.detail + " (" + data.state_path + ")"));
    return h("div", { className: "hcc-page" },
      data.stale && h("div", { className: "hcc-banner" }, "The budget evaluator hasn't run for " + staleFor(data.age_seconds) + ". These figures are out of date."),
      h(Account, { data: data }),
      h(Centers, { state: data.state }),
      h(Plans, { state: data.state }),
      h(Unattributed, { state: data.state }),
      h(Settings, { onSaved: function () { setTick(tick + 1); } }),
      h(Changes, { tick: tick })
    );
  }

  function AnalyticsSummary() {
    const [data] = useBudgetState();
    if (!data || !data.available) return null;
    const a = data.state.account;
    const exhausted = Object.values(data.state.cost_centers).filter(function (c) { return c.state === "exhausted"; }).length;
    let spent = 0;
    Object.values(data.state.subscriptions || {}).forEach(function (p) {
      Object.values(p.cost_centers || {}).forEach(function (c) { if (c.spent) spent += 1; });
    });
    return h("div", { className: "hcc-summary" },
      "Budgets: " + money(a.spend_usd) + (a.target_usd !== null ? " of " + money(a.target_usd) : "") + " this month" +
      (exhausted ? " · " + exhausted + " exhausted" : "") + (spent ? " · " + spent + " quota share" + (spent === 1 ? "" : "s") + " spent" : "") +
      (data.stale ? " · evaluator stale" : ""));
  }

  window.__HERMES_PLUGINS__.register("hermes-cost-centers", BudgetsPage);
  window.__HERMES_PLUGINS__.registerSlot("hermes-cost-centers", "analytics:bottom", AnalyticsSummary);
})();
