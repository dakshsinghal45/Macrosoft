/* Reviewer console. Every number comes from the local API (vc/web.py), which reads the same
   SQLite store, cost ledger and run log as the CLI. Nothing is computed or invented here. */
"use strict";

// ---------- helpers ----------
const $ = (s, el = document) => el.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const rs = (n) => (n == null ? "n/a" : "Rs " + Number(n).toFixed(2));
const clock = (ts) => (ts ? new Date(ts * 1000).toLocaleTimeString("en-GB", { hour12: false }) : "");
const clockMs = (ts) => (ts ? clock(ts) + "." + String(Math.floor((ts % 1) * 1000)).padStart(3, "0") : "");
const VERDICT_TEXT = { CLEARED: "CLEARED", HOLD: "HELD", REJECTED: "REJECTED", CANNOT_VERIFY: "CANNOT VERIFY", OPEN: "RUNNING" };
const ACTION_TEXT = { ACTIVATE_VENDOR: "Activate vendor", ADD_PAYOUT_ACCOUNT: "Add payout account",
  SEND_ONBOARDING_EMAIL: "Send onboarding email", SEND_REJECTION_EMAIL: "Send rejection email" };
const badge = (code, text) => `<span class="badge ${esc(code)}">${esc(text ?? VERDICT_TEXT[code] ?? code)}</span>`;
// Ledger statuses: OK billed, CACHED free replay, IN_FLIGHT / ERROR_MAYBE_BILLED possibly billed, ERROR not billed.
const ledgerBadge = (st) => badge(st === "OK" ? "DONE" : st === "CACHED" ? "NA" : ["IN_FLIGHT", "ERROR_MAYBE_BILLED"].includes(st) ? "PENDING" : "FAIL", st);
const blocks = (checks) => `<span class="blocks">${checks.map((c) =>
  `<i class="o-${esc(c.outcome)}" title="${esc(c.check)}: ${esc(c.outcome)}"></i>`).join("")}</span>`;

async function api(path, opts = {}) {
  const r = await fetch(path, opts.body ? { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(opts.body) } : opts);
  const data = await r.json().catch(() => ({ error: `HTTP ${r.status}` }));
  if (!r.ok && data.error) throw new Error(data.error);
  return data;
}
function toast(msg, bad = false) {
  const t = document.createElement("div");
  t.className = "toast" + (bad ? " bad" : "");
  t.textContent = msg;
  document.body.appendChild(t);
  setTimeout(() => t.remove(), 5200);
}
const store = {
  get(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
};

// ---------- shell ----------
const state = { reviewers: [], running: false, view: null, timer: null };

function setShell({ nav, crumbs, actions = "", rules = false }) {
  document.querySelectorAll("[data-nav]").forEach((a) => a.classList.toggle("active", a.dataset.nav === nav));
  if ($("#crumbs").dataset.h !== crumbs) { $("#crumbs").innerHTML = crumbs; $("#crumbs").dataset.h = crumbs; }
  if ($("#top-actions").dataset.h !== actions) { $("#top-actions").innerHTML = actions; $("#top-actions").dataset.h = actions; }
  $("#side-rules").classList.toggle("hidden", !rules);
}
const searchBtn = `<button class="search-btn" onclick="openPalette()">
  <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="7" cy="7" r="5"/><path d="M11 11l3.5 3.5"/></svg>
  Search vendors, GSTIN, jobs <kbd>Ctrl</kbd><kbd>K</kbd></button>`;

function reviewer() { return $("#reviewer").value; }
function renderSide(policy, pending) {
  if (policy) {
    if (!state.reviewers.length) {
      state.reviewers = policy.reviewers;
      const saved = store.get("vc.reviewer", policy.reviewers[0]);
      $("#reviewer").innerHTML = policy.reviewers.map((r) => `<option ${r === saved ? "selected" : ""}>${esc(r)}</option>`).join("");
      const sync = () => { $("#who-initials").textContent = reviewer().slice(0, 2).toUpperCase(); store.set("vc.reviewer", reviewer()); };
      $("#reviewer").onchange = sync; sync();
    }
    $("#side-budget").innerHTML = `<div class="row"><span>Per-job limits</span><b>${rs(policy.max_cost)}</b></div>
      <div class="meter"><i style="width:100%"></i></div>
      <div class="faint">${esc(policy.max_cost)} Rs and ${esc(policy.max_seconds)} s per vendor · policy ${esc(policy.policy_version)}</div>`;
  }
  if (pending != null) {
    const c = $("#nav-pending");
    c.textContent = pending; c.classList.toggle("hidden", !pending);
  }
}

// ---------- router ----------
const routes = { overview: viewOverview, reports: viewReports, approvals: viewApprovals, runs: viewRuns, ledger: viewLedger, policy: viewPolicy };
async function route(quiet = false) {
  const [name, arg] = (location.hash.replace(/^#\/?/, "") || "overview").split("/");
  state.view = name;
  const fn = routes[name] || viewOverview;
  try { await fn(arg, quiet); } catch (e) { $("#view").innerHTML = `<div class="card empty">Could not load: ${esc(e.message)}</div>`; }
}
window.addEventListener("hashchange", () => { window.scrollTo(0, 0); route(); });

// Light polling: pending count and whether a run is in progress; live views refresh while it is.
async function poll() {
  try {
    const r = await api("/api/runs");
    const running = r.processes.some((p) => p.running);
    if (running || state.running) {
      if (["overview", "runs", "reports"].includes(state.view)) route(true);
    }
    state.running = running;
  } catch { /* server restarting */ }
}

// ---------- overview ----------
async function viewOverview(batchArg, quiet) {
  const d = await api("/api/overview" + (batchArg ? `?batch=${encodeURIComponent(batchArg)}` : ""));
  renderSide(d.policy, d.pending);
  setShell({ nav: "overview", crumbs: `Clearance / <b>Overview</b>`,
    actions: `${searchBtn}<button class="btn" onclick="resumeJobs()">Resume open jobs</button>
              <button class="btn primary" onclick="openNewRequest()">+ New request</button>` });
  if (d.empty) {
    $("#view").innerHTML = `<div class="page-h"><div><h1>Overview</h1><p>No batches yet.</p></div></div>
      <div class="card empty">Run a clearance to see verdicts here. <br><br>
      <button class="btn primary" onclick="openNewRequest()">+ New request</button></div>`;
    return;
  }
  const b = d.batch, k = d.kpis;
  const series = (key) => d.batches.map((x) => x.counts[key] || 0);
  const spark = (vals, lastOn = true) => {
    const m = Math.max(1, ...vals);
    return `<div class="spark">${vals.map((v, i) => `<i class="${lastOn && i === vals.length - 1 ? "on" : ""}" style="height:${Math.max(12, (v / m) * 100)}%"></i>`).join("")}</div>`;
  };
  const filter = store.get("vc.filter", "ALL");
  const counts = { ALL: d.rows.length, CLEARED: k.cleared, HOLD: k.held, REJECTED: k.rejected, CANNOT_VERIFY: k.cannot_verify };
  const tabs = [["ALL", "All"], ["CLEARED", "Cleared"], ["HOLD", "Held"], ["REJECTED", "Rejected"], ["CANNOT_VERIFY", "Cannot verify"]];
  $("#view").innerHTML = `
    <div class="page-h">
      <div><h1>Overview</h1>
        <p>Batch <span class="mono">${esc(b.batch_id)}</span> · ${b.vendors} vendors${b.request_id ? ` · request ${esc(b.request_id)}` : ""}
        ${k.open ? ` · <b>${k.open} running</b>` : b.finished_at ? ` · finished ${clock(b.finished_at)}` : ""}</p></div>
      <select class="input" onchange="location.hash='#/overview/'+this.value">${d.batches.slice().reverse().map((x) =>
        `<option value="${esc(x.batch_id)}" ${x.batch_id === b.batch_id ? "selected" : ""}>${esc(x.batch_id)} · ${x.vendors} vendors</option>`).join("")}</select>
    </div>
    <div class="kpis">
      <div class="card kpi"><div class="t"><span>Cleared</span><span>this batch</span></div>
        <div class="v">${k.cleared} of ${k.total}</div>${spark(series("CLEARED"))}<div class="n">Every clearance waits for approval before onboarding</div></div>
      <div class="card kpi"><div class="t"><span>Held for review</span><span>needs a person</span></div>
        <div class="v">${k.held}</div>${spark(series("HOLD"))}<div class="n">${k.cannot_verify} cannot verify · ${k.rejected} rejected</div></div>
      <div class="card kpi"><div class="t"><span>Cost per vendor</span><span>from ledger</span></div>
        <div class="v">${rs(k.cost_per_vendor)}</div>${spark(k.series_cost)}<div class="n">Limit ${rs(d.policy.max_cost)}; timeouts billed conservatively</div></div>
      <div class="card kpi"><div class="t"><span>Lookups re-billed</span><span>after kill</span></div>
        <div class="v">${k.rebilled}</div>${spark(d.batches.map(() => 0), false)}<div class="n">${k.kills} kill, ${k.resumes} resume, ${k.skipped} steps skipped</div></div>
    </div>
    <div class="grid-2">
      <div class="card"><div class="card-h"><div><h3>Verdicts by batch</h3><div class="faint" style="font-size:12px">Last ${d.batches.length} batches</div></div>
        <div class="legend"><span><i style="background:var(--v-cleared)"></i>Cleared</span><span><i style="background:var(--v-held)"></i>Held</span>
        <span><i style="background:var(--v-rejected)"></i>Rejected</span><span><i style="background:var(--v-cannot)"></i>Cannot verify</span></div></div>
        <div class="card-b chart" id="vchart"></div></div>
      <div class="card why"><div class="card-h"><div><h3>Why vendors did not clear</h3><div class="faint" style="font-size:12px">Checks that failed, held or could not verify · last ${d.batches.length} batches</div></div></div>
        <div class="card-b">${d.why.length ? d.why.slice(0, 7).map(([c, n]) =>
          `<div class="item"><div class="l"><span>${esc(c)}</span><span>${n}</span></div><div class="bar"><i style="width:${(n / d.why[0][1]) * 100}%"></i></div></div>`).join("")
          : `<div class="faint">Every vendor in these batches cleared.</div>`}</div></div>
    </div>
    <div class="card tbl-wrap">
      <div class="tbl-tools">
        <div class="tabs">${tabs.map(([key, t]) => `<button class="${filter === key ? "on" : ""}" onclick="setFilter('${key}')">${t} ${counts[key]}</button>`).join("")}</div>
        <div style="flex:1"></div>
        <input class="input" id="tfilter" placeholder="Filter vendor or GSTIN" style="width:230px" value="${esc(store.get("vc.q", ""))}" oninput="store.set('vc.q', this.value); filterRows()">
      </div>
      <table class="t"><thead><tr><th>Vendor</th><th>Verdict</th><th>Deciding reason</th><th>Checks</th><th class="num">Cost</th><th></th></tr></thead>
      <tbody id="vrows">${d.rows.map((r) => `
        <tr class="click" data-v="${esc(r.verdict)}" data-q="${esc((r.name + " " + r.gstin + " " + r.vendor_id).toLowerCase())}" onclick="location.hash='#/reports/${esc(r.job_id)}'">
          <td class="vname"><b>${esc(r.name)}</b><small>${esc(r.gstin || "no GSTIN")} · ${esc(r.vendor_id || "-")}</small></td>
          <td>${badge(r.verdict)}</td><td class="reason">${esc(r.reason)}</td><td>${blocks(r.checks)}</td>
          <td class="num">${rs(r.cost)}</td><td><button class="btn sm" onclick="event.stopPropagation();location.hash='#/reports/${esc(r.job_id)}'">Open</button></td></tr>`).join("")}
      </tbody></table>
      <div class="tbl-foot"><span id="tcount"></span><span class="faint">Checks: <i class="o-PASS" style="display:inline-block;width:8px;height:8px"></i> pass
        <i class="o-HOLD" style="display:inline-block;width:8px;height:8px;margin-left:8px"></i> hold
        <i class="o-FAIL" style="display:inline-block;width:8px;height:8px;margin-left:8px"></i> fail
        <i class="o-UNKNOWN" style="display:inline-block;width:8px;height:8px;margin-left:8px"></i> cannot verify
        <i class="o-NA" style="display:inline-block;width:8px;height:8px;margin-left:8px"></i> not applicable</span></div>
    </div>`;
  drawVerdictChart(d.batches);
  filterRows();
}
window.setFilter = (f) => { store.set("vc.filter", f); route(true); };
window.filterRows = () => {
  const f = store.get("vc.filter", "ALL"), q = ($("#tfilter")?.value || "").toLowerCase();
  let n = 0, total = 0;
  document.querySelectorAll("#vrows tr").forEach((tr) => {
    total++;
    const show = (f === "ALL" || tr.dataset.v === f) && (!q || tr.dataset.q.includes(q));
    tr.classList.toggle("hidden", !show); if (show) n++;
  });
  if ($("#tcount")) $("#tcount").textContent = `${n} of ${total} vendors`;
};

function drawVerdictChart(batches) {
  const el = $("#vchart"); if (!el) return;
  const keys = [["CLEARED", "--v-cleared", "Cleared"], ["HOLD", "--v-held", "Held"], ["REJECTED", "--v-rejected", "Rejected"],
    ["CANNOT_VERIFY", "--v-cannot", "Cannot verify"], ["OPEN", "--v-open", "Running"]];
  const W = 640, H = 230, padB = 26, padT = 22, n = batches.length;
  const max = Math.max(1, ...batches.map((b) => b.vendors));
  const slot = W / Math.max(n, 1), bw = Math.min(46, slot * 0.5);
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Verdicts by batch, stacked">`;
  svg += `<line x1="0" x2="${W}" y1="${H - padB}" y2="${H - padB}" stroke="#2c2c31"/>`;
  batches.forEach((b, i) => {
    const x = i * slot + (slot - bw) / 2;
    let y = H - padB;
    keys.forEach(([k, color, label]) => {
      const v = b.counts[k] || 0; if (!v) return;
      const h = (v / max) * (H - padB - padT);
      y -= h;
      svg += `<rect x="${x}" y="${y + 1}" width="${bw}" height="${Math.max(1, h - 2)}" rx="3" fill="var(${color})"
        data-tip="${esc(b.batch_id)}|${label}|${v}" class="seg"/>`;
    });
    svg += `<text x="${x + bw / 2}" y="${y - 6}" text-anchor="middle" fill="#ededef">${b.vendors}</text>`;
    svg += `<text x="${x + bw / 2}" y="${H - 8}" text-anchor="middle">${esc(b.batch_id.slice(0, 5))}</text>`;
  });
  el.innerHTML = svg + "</svg>";
  const tip = $("#tip");
  el.querySelectorAll(".seg").forEach((r) => {
    r.addEventListener("mousemove", (e) => {
      const [bid, label, v] = r.dataset.tip.split("|");
      tip.innerHTML = `<div class="faint mono">${esc(bid)}</div><div class="r"><span>${esc(label)}</span><b>${esc(v)}</b></div>`;
      tip.style.left = e.clientX + 14 + "px"; tip.style.top = e.clientY + 14 + "px"; tip.classList.remove("hidden");
    });
    r.addEventListener("mouseleave", () => tip.classList.add("hidden"));
  });
}

// ---------- reports ----------
async function viewReports(jobId, quiet) {
  if (jobId) return viewReport(jobId, quiet);
  const d = await api("/api/runs");
  setShell({ nav: "reports", crumbs: `Clearance / <b>Reports</b>`, actions: searchBtn });
  $("#view").innerHTML = `<div class="page-h"><div><h1>Reports</h1><p>Every vendor job, newest first. Open one to see its trace, evidence and cost.</p></div></div>
    <div class="card"><table class="t"><thead><tr><th>Vendor</th><th>Verdict</th><th>Status</th><th>Job</th><th>Batch</th><th class="num">Cost</th></tr></thead><tbody>
    ${d.jobs.map((j) => `<tr class="click" onclick="location.hash='#/reports/${esc(j.job_id)}'"><td class="vname"><b>${esc(j.name)}</b></td>
      <td>${badge(j.verdict || "OPEN")}</td><td class="faint">${esc(j.status)}</td><td class="mono">${esc(j.job_id)}</td>
      <td class="mono faint">${esc(j.batch_id)}</td><td class="num">${rs(j.cost)}</td></tr>`).join("") || `<tr><td colspan="6" class="empty">No jobs yet.</td></tr>`}
    </tbody></table></div>`;
}

async function viewReport(jobId, quiet) {
  const d = await api(`/api/jobs/${encodeURIComponent(jobId)}`);
  const rep = d.report, row = d.row, v = rep.verdict || {};
  const required = rep.findings.filter((f) => f.check !== "duplicate_note");
  const passed = required.filter((f) => ["PASS", "NA"].includes(f.outcome)).length;
  const pend = d.pending.length;
  setShell({ nav: "reports", crumbs: `Clearance / <a href="#/reports">Reports</a> / <b>${esc(row.name)}</b>`,
    actions: `<a class="btn" href="/api/jobs/${esc(jobId)}/report.json">Download report JSON</a>
      ${rep.status === "NEEDS_REVIEW" ? `<button class="btn" onclick="recheckJob('${esc(jobId)}')" title="Re-decide from cached responses after missing data was added (for example the vendor master). Only a registry lookup that gave no answer is billed again.">Re-check</button>
        <button class="btn" onclick="openClose('${esc(jobId)}')">Close after review</button>` : ""}
      ${pend ? `<a class="btn primary" href="#/approvals">Review ${pend} action${pend > 1 ? "s" : ""}</a>` : ""}` });
  const tab = store.get("vc.rtab", "trace");
  $("#view").innerHTML = `
    <div class="card head-card">
      <h1>${esc(row.name)} ${badge(row.verdict)}</h1>
      <div class="ids"><span>Vendor <b>${esc(row.vendor_id || "-")}</b></span><span>GSTIN <b>${esc(row.gstin || "-")}</b></span>
        ${row.cin ? `<span>CIN <b>${esc(row.cin)}</b></span>` : ""}<span>Job <b>${esc(rep.job_id)}</b></span><span>Status <b>${esc(rep.status)}</b></span></div>
      ${(v.reasons || []).concat(v.review || [], v.missing || []).length ? `<div style="margin-top:12px;color:var(--muted)">${
        (v.reasons || []).map((x) => `<div>Reason: ${esc(x)}</div>`).join("") + (v.review || []).map((x) => `<div>Needs review: ${esc(x)}</div>`).join("")
        + (v.missing || []).map((x) => `<div>Cannot verify: ${esc(x)}</div>`).join("")}</div>` : ""}
      ${rep.review ? `<div style="margin-top:8px" class="faint">Closed by ${esc(rep.review.closed_by)}: ${esc(rep.review.note)}</div>` : ""}
      <div class="stats"><div><small>Checks</small><b>${passed} / ${required.length}</b></div><div><small>Evidence</small><b>${d.evidence_count}</b></div>
        <div><small>Active time</small><b>${d.trace.active_seconds} s</b></div><div><small>Cost</small><b>${rs(rep.cost_inr)}</b></div></div>
    </div>
    <div class="tabs" style="margin-top:16px">${[["trace", "Trace"], ["checks", "Checks and evidence"], ["ledger", "Cost ledger"], ["actions", "Actions"]].map(([k, t]) =>
      `<button class="${tab === k ? "on" : ""}" onclick="store.set('vc.rtab','${k}');route(true)">${t}</button>`).join("")}</div>
    <div id="rtab"></div>`;
  if (tab === "trace") renderTrace(d);
  else if (tab === "checks") renderChecks(rep);
  else if (tab === "ledger") renderJobLedger(rep);
  else renderJobActions(rep);
}

function renderTrace(d) {
  const t = d.trace, items = t.items;
  if (!items.length) { $("#rtab").innerHTML = `<div class="card empty" style="margin-top:14px">No steps recorded yet.</div>`; return; }
  // Round tick values (0, 10, 20, 30 s ...) and an axis end that is a whole number of steps, so every
  // label sits exactly on its gridline and bars read against round numbers.
  const raw = Math.max(t.active_seconds, 0.05);
  const step = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 20, 30, 60, 120, 300].find((s) => raw / s <= 5) || 600;
  const span = Math.ceil(raw / step - 1e-9) * step || step;
  const ticks = Array.from({ length: Math.round(span / step) + 1 }, (_, i) => +(i * step).toFixed(3));
  const tickLabel = (x) => (step < 1 ? x.toFixed(step < 0.1 ? 2 : 1) : String(x)) + " s";
  const kills = items.filter((i) => i.kind === "killed").length;
  const rechecks = items.filter((i) => i.kind === "rechecked").length;
  const sel = Number(store.get("vc.sel", 0)) < items.length ? Number(store.get("vc.sel", 0)) : 0;
  const pos = (x) => `${(x / span) * 100}%`;
  const rows = items.map((it, i) => {
    if (it.kind === "killed") return `<div class="row killed ${i === sel ? "sel" : ""}" onclick="selSpan(${i})"><span>process killed</span>
      <div class="lane">${ticks.map((x) => `<span class="gl" style="left:${pos(x)}"></span>`).join("")}<span class="kill" style="left:calc(${pos(it.x0)} - 3px)"></span></div><span class="c"></span></div>`;
    if (it.kind === "resumed" || it.kind === "rechecked") return `<div class="row resumed ${i === sel ? "sel" : ""}" onclick="selSpan(${i})"><span>${it.kind === "rechecked" ? "re-check" : "resume"}: skip ${it.skipped}</span>
      <div class="lane">${ticks.map((x) => `<span class="gl" style="left:${pos(x)}"></span>`).join("")}<span class="res" style="left:calc(${pos(it.x0)} - 6px)"></span></div><span class="c">0.00</span></div>`;
    return `<div class="row ${i === sel ? "sel" : ""}${it.superseded ? " superseded" : ""}" onclick="selSpan(${i})" title="${it.superseded ? `earlier run, superseded by ${esc(it.superseded)}. ` : ""}${esc(it.step)}: starts at ${it.x0.toFixed(2)} s, runs ${(it.x1 - it.x0).toFixed(2)} s, Rs ${it.cost.toFixed(2)}"><span>${esc(it.step)}${it.attempts > 1 ? ` <span class="faint">×${it.attempts}</span>` : ""}${it.superseded && it.step !== "earlier calls" ? ` <span class="faint">earlier</span>` : ""}</span>
      <div class="lane">${ticks.map((x) => `<span class="gl" style="left:${pos(x)}"></span>`).join("")}
      <span class="bar" style="left:${pos(it.x0)};width:max(5px, ${((it.x1 - it.x0) / span) * 100}%)"></span></div><span class="c">${it.cost.toFixed(2)}</span></div>`;
  }).join("");
  $("#rtab").innerHTML = `<div class="trace-grid">
    <div class="card"><div class="card-h"><div><h3>Agent trace</h3><div class="faint" style="font-size:12.5px">${kills || rechecks ?
      `${kills + rechecks + 1} process runs of one job${rechecks ? ` (${rechecks} re-check${rechecks > 1 ? "s" : ""}; faded steps are the earlier run it replaced)` : ""}. Downtime between runs is not counted against the ${t.time_limit} s limit.` :
      `One process run. Time limit ${t.time_limit} s of active work.`}</div></div>
      <span class="mono faint">${clock(t.started)} to ${clock(t.ended)}</span></div>
      <div class="trace"><div class="hdr"><span>span</span><div class="lane axis">${ticks.map((x, i) => `<span style="left:${pos(x)};transform:translateX(${i === 0 ? "0" : i === ticks.length - 1 ? "-100%" : "-50%"})">${tickLabel(x)}</span>`).join("")}</div><span style="text-align:right">Rs</span></div>${rows}</div></div>
    <div class="card" id="spanbox"></div></div>`;
  window.selSpan = (i) => { store.set("vc.sel", i); renderTrace(d); };
  const it = items[sel];
  let html;
  if (it.kind === "span") {
    const ledger = it.ledger.map((l) => `${l.call} ${l.status} ${rs(l.cost_inr)} · ${l.latency_ms} ms`).join("\n") || "no external calls";
    const res = it.result ? JSON.stringify(it.result, null, 1) : "";
    html = `<div class="card-h"><h3 class="mono">${esc(it.step)}</h3>${badge(it.status === "DONE" ? "RAN" : it.status, it.status === "DONE" ? "RAN" : it.status)}</div>
      <div class="card-b"><dl class="kv"><dt>Started</dt><dd>${clockMs(it.start)}</dd><dt>Duration</dt><dd>${(it.end - it.start).toFixed(2)} s</dd>
      <dt>Attempts</dt><dd>${it.attempts}${it.attempts > 1 ? " (re-run after a restart)" : ""}</dd><dt>Ledger</dt><dd>${esc(ledger).replace(/\n/g, "<br>")}</dd></dl>
      ${res ? `<div class="code">${esc(res)}</div>` : ""}
      ${it.ledger.some((l) => l.cost_inr > 0) ? `<p class="faint" style="margin:12px 0 0;font-size:13px">Response cached in the same transaction as its ledger entry, so a kill after this point cannot re-bill it.</p>` : ""}</div>`;
  } else if (it.kind === "killed") {
    html = `<div class="card-h"><h3>process killed</h3>${badge("FAIL", "KILLED")}</div><div class="card-b"><dl class="kv"><dt>At</dt><dd>${clock(it.start)}</dd><dt>Process</dt><dd>pid ${it.pid}</dd></dl>
      <p class="faint" style="font-size:13px">The job was left open. <span class="mono">resume</span> replays DONE steps from the store and re-runs only the unfinished one.</p></div>`;
  } else {
    html = `<div class="card-h"><h3>${it.kind === "rechecked" ? "re-check" : "resume"}</h3>${badge("NA", "SKIPPED")}</div><div class="card-b"><dl class="kv"><dt>At</dt><dd>${clock(it.start)}</dd><dt>Skipped</dt><dd>${it.skipped} steps already done</dd><dt>Process</dt><dd>pid ${it.pid}</dd></dl>
      <p class="faint" style="font-size:13px">${it.kind === "rechecked" ? "A reviewer re-checked this job after missing data was added. Decision steps re-ran; registry and search responses came from this job's cache (ledger rows marked CACHED, Rs 0)." : "Skipped steps cost nothing: their saved results were reused."}</p></div>`;
  }
  $("#spanbox").innerHTML = html;
}

function renderChecks(rep) {
  $("#rtab").innerHTML = `<div class="card" style="margin-top:14px">${rep.findings.map((f) => `
    <div class="finding"><div class="fh">${badge(f.outcome)}<code>${esc(f.check)}</code></div><p>${esc(f.reason)}</p>
      ${f.sources.map((s) => `<div class="src"><table>
        <tr><td>Source</td><td>${/^https?:/.test(s.source) ? `<a href="${esc(s.source)}" target="_blank" rel="noopener">${esc(s.source)}</a>` : esc(s.source)}</td></tr>
        ${s.record_ref ? `<tr><td>Record</td><td>${esc(s.record_ref)}</td></tr>` : ""}
        <tr><td>Field</td><td>${esc(s.field)}</td></tr><tr><td>Value</td><td>${esc(s.value)}</td></tr>
        ${s.passage ? `<tr><td>Passage</td><td class="passage">"${esc(s.passage)}"</td></tr>` : ""}
        <tr><td>Record date</td><td>${esc(s.record_date || "n/a")}, ${esc(s.date_basis || "")}</td></tr>
        <tr><td>Retrieved</td><td>${esc(s.retrieved_at)}</td></tr>${s.raw_ref ? `<tr><td>Raw</td><td>${esc(s.raw_ref)}</td></tr>` : ""}
      </table></div>`).join("")}</div>`).join("")}</div>`;
}
function renderJobLedger(rep) {
  $("#rtab").innerHTML = `<div class="card" style="margin-top:14px"><table class="t"><thead><tr><th>#</th><th>Call</th><th>Status</th><th class="num">Latency</th><th class="num">Cost</th><th>At</th></tr></thead><tbody>
    ${rep.cost_ledger.map((l) => `<tr><td class="mono faint">${l.entry_id}</td><td class="mono">${esc(l.call)}</td><td>${ledgerBadge(l.status)}</td>
      <td class="num">${l.latency_ms} ms</td><td class="num">${rs(l.cost_inr)}</td><td class="mono faint">${clock(l.at)}</td></tr>`).join("") || `<tr><td colspan="6" class="empty">No external calls.</td></tr>`}
    </tbody></table><div class="tbl-foot"><span>Total</span><span class="mono">${rs(rep.cost_inr)}</span></div></div>`;
}
function renderJobActions(rep) {
  $("#rtab").innerHTML = `<div class="card" style="margin-top:14px">${rep.actions.map((a) => `<div class="ap"><div><h4>${esc(ACTION_TEXT[a.action_type] || a.action_type)} ${badge(a.status)}</h4>
    <div class="keys">key ${esc(a.action_key)}${a.decided_by ? ` · decided by ${esc(a.decided_by)}` : ""}</div></div></div>`).join("") || `<div class="empty">No actions proposed for this verdict.</div>`}</div>`;
}

// ---------- approvals ----------
async function viewApprovals() {
  const d = await api("/api/approvals");
  const pending = d.actions.filter((a) => a.status === "PENDING");
  const other = d.actions.filter((a) => a.status !== "PENDING").reverse();
  renderSide(null, pending.length);
  setShell({ nav: "approvals", crumbs: `Clearance / <b>Approvals</b>`, rules: true,
    actions: `<button class="btn" onclick="openReset()">Reset demo</button><button class="btn primary" onclick="executeApproved()">▶ Execute approved</button>` });
  const card = (a, actionable) => `<div class="ap"><div>
      <h4>${esc(ACTION_TEXT[a.type] || a.type)} ${badge(a.status)}</h4>
      <div class="sub">${esc(a.vendor)} · <a class="mono" href="#/reports/${esc(a.job_id)}">${esc(a.job_id)}</a></div>
      <div class="keys">key ${esc(a.key.slice(0, 12))} · hash ${esc(a.hash)}${a.depends_type ? ` · after ${a.depends_type === "ACTIVATE_VENDOR" ? "activation" : esc(a.depends_type)}` : ""}${a.decided_by ? ` · ${esc(a.decided_by)}` : ""}</div>
      ${a.depends_type && actionable ? `<div class="dep">Depends on ${esc(ACTION_TEXT[a.depends_type] || a.depends_type)}. Rejecting that blocks this ${a.type.includes("EMAIL") ? "email" : "action"}.</div>` : ""}
      ${a.result && a.result.reason ? `<div class="dep">${esc(a.result.reason)}</div>` : ""}
    </div>${actionable ? `<div><button class="btn" onclick='openApprove(${JSON.stringify(a.key)})'>Review and approve</button></div>` : ""}</div>`;
  state.approvals = d.actions;
  $("#view").innerHTML = `<div class="page-h"><div><h1>Approvals</h1><p style="max-width:740px">Irreversible actions proposed by the agent. Open one, check the payload, and confirm its hash to approve. If the payload changes after approval, execution is refused.</p></div></div>
    <div class="ap-grid"><div>
      <div class="card">${pending.map((a) => card(a, true)).join("") || `<div class="empty">Nothing waiting for a reviewer.</div>`}</div>
      ${other.length ? `<div class="eyebrow" style="margin:18px 2px 8px">History</div><div class="card">${other.slice(0, 30).map((a) => card(a, false)).join("")}</div>` : ""}
    </div>
    <div class="card"><div class="card-h"><h3>Execution log</h3><span class="faint" style="font-size:12.5px">exactly once</span></div>
      <div class="logbox" id="exlog">${d.log.map((l) => `<div><span class="ts">${clock(l.at)}</span>${esc(l.text)}</div>`).join("") ||
        `<div><span class="ts">${clock(Date.now() / 1000)}</span>${pending.length} action(s) proposed, waiting for a reviewer</div>`}</div></div></div>`;
  const box = $("#exlog"); box.scrollTop = box.scrollHeight;
}

window.openApprove = (key) => {
  const a = state.approvals.find((x) => x.key === key);
  const root = $("#overlay-root");
  root.innerHTML = `<div class="overlay" onclick="if(event.target===this)closeOverlay()"><div class="modal">
    <h3>Approve: ${esc(ACTION_TEXT[a.type] || a.type)}</h3>
    <div class="muted">${esc(a.vendor)} · ${esc(a.job_id)}. Check the payload, then type the first four characters of the payload hash to confirm.</div>
    <div class="code payload">${esc(JSON.stringify(a.payload, null, 2))}</div>
    <div class="hashbox" style="position:relative">
      <input id="hashin" maxlength="4" autocomplete="off" spellcheck="false" aria-label="First four characters of the payload hash"
        style="position:absolute;left:0;top:0;width:206px;height:50px;opacity:0;cursor:text">
      ${[0, 1, 2, 3].map((i) => `<input class="hb" data-i="${i}" tabindex="-1" readonly>`).join("")}<span id="hashmsg" class="no">hash ${esc(a.hash)}</span></div>
    <div class="faint" style="font-size:12.5px">Reviewer: <b>${esc(reviewer())}</b> (change at the bottom left)</div>
    <div class="foot"><button class="btn danger" id="rejectbtn">Reject</button><div style="flex:1"></div><button class="btn" onclick="closeOverlay()">Cancel</button>
      <button class="btn primary" id="approvebtn" disabled>Approve and queue</button></div></div></div>`;
  // One real input (typing, paste, backspace all work) drives four display boxes.
  const hin = $("#hashin"), boxes = [...root.querySelectorAll(".hashbox .hb")];
  const typed = () => hin.value.trim().toLowerCase().slice(0, 4);
  const check = () => {
    const t = typed();
    boxes.forEach((b, i) => { b.value = t[i] || ""; b.style.borderColor = i === Math.min(t.length, 3) ? "var(--text)" : ""; });
    const ok = t.length === 4 && a.hash.startsWith(t);
    $("#approvebtn").disabled = !ok; $("#rejectbtn").disabled = t.length !== 4;
    $("#hashmsg").className = ok ? "ok" : "no";
    $("#hashmsg").textContent = ok ? `Matches ${a.hash}` : t.length === 4 ? "Does not match" : `hash ${a.hash}`;
  };
  hin.addEventListener("input", check);
  hin.focus(); check();
  const send = async (decision) => {
    const r = await api(`/api/approvals/${encodeURIComponent(key)}`, { body: { decision, by: reviewer(), hash: typed() } });
    toast(r.message, !r.ok); closeOverlay(); route();
  };
  $("#approvebtn").onclick = () => send("approve");
  $("#rejectbtn").onclick = () => send("reject");
};
window.executeApproved = async () => {
  const r = await api("/api/execute", { body: {} });
  toast(r.ran.length ? `${r.ran.length} action(s) executed` : r.log[r.log.length - 1] || "nothing to execute");
  route();
};
window.openReset = () => {
  $("#overlay-root").innerHTML = `<div class="overlay" onclick="if(event.target===this)closeOverlay()"><div class="modal">
    <h3>Reset demo</h3><div class="muted">Moves the store, raw responses, reports, outbox, results and run log into <span class="mono">data/archive/&lt;time&gt;/</span>. Nothing is deleted, and the vendor master is not touched. Type RESET to confirm.</div>
    <input class="input" id="resetin" style="width:100%" placeholder="RESET"><div class="foot"><button class="btn" onclick="closeOverlay()">Cancel</button>
    <button class="btn primary" onclick="doReset()">Archive and reset</button></div></div></div>`;
  $("#resetin").focus();
};
window.doReset = async () => {
  const r = await api("/api/reset", { body: { confirm: $("#resetin").value } });
  toast(r.message, !r.ok); if (r.ok) { closeOverlay(); location.hash = "#/overview"; route(); }
};
window.openClose = (jobId) => {
  $("#overlay-root").innerHTML = `<div class="overlay" onclick="if(event.target===this)closeOverlay()"><div class="modal">
    <h3>Close after review</h3><div class="muted">The verdict does not change. Closing records who reviewed it and why, then redacts the stored request and deletes raw responses.</div>
    <textarea class="input" id="closenote" rows="3" style="width:100%;font-family:var(--sans)" placeholder="What did you check, and what was decided?"></textarea>
    <div class="faint" style="font-size:12.5px;margin-top:6px">Reviewer: <b>${esc(reviewer())}</b></div>
    <div class="foot"><button class="btn" onclick="closeOverlay()">Cancel</button><button class="btn primary" id="closego">Close job</button></div></div></div>`;
  $("#closego").onclick = async () => {
    const r = await api(`/api/jobs/${encodeURIComponent(jobId)}/close`, { body: { by: reviewer(), note: $("#closenote").value } });
    toast(r.message, !r.ok); if (r.ok) { closeOverlay(); route(); }
  };
};
window.recheckJob = async (jobId) => {
  const r = await api(`/api/jobs/${encodeURIComponent(jobId)}/recheck`, { body: {} });
  if (!r.ok) return toast(r.message, true);
  toast(`Re-check started (pid ${r.pid}); cached responses are reused, only an unanswered registry lookup is billed again`);
  setTimeout(() => route(true), 2500); setTimeout(() => route(true), 6000);
};
window.closeOverlay = () => { $("#overlay-root").innerHTML = ""; };

// ---------- runs ----------
async function viewRuns(arg, quiet) {
  const d = await api("/api/runs");
  setShell({ nav: "runs", crumbs: `Agent / <b>Runs and traces</b>`,
    actions: `<button class="btn" onclick="resumeJobs()">Resume open jobs</button><button class="btn primary" onclick="openNewRequest()">+ New request</button>` });
  // Build the page once; on refresh, replace a section only when its content changed, so a click
  // on "Kill process" is never swallowed by a re-render.
  if (!$("#runs-procs")) {
    $("#view").innerHTML = `<div class="page-h"><div><h1>Runs and traces</h1><p>Runs started here are real <span class="mono">main.py</span> processes. Kill one to see the restart guarantee: <span class="mono">resume</span> finishes the job and repeats nothing.</p></div></div>
      <div class="card"><div class="card-h"><h3>Processes</h3><span class="faint" style="font-size:12.5px">started from this console</span></div><div class="card-b" id="runs-procs"></div></div>
      <div class="grid-2" style="grid-template-columns:1.2fr 1fr">
        <div class="card"><div class="card-h"><h3>Jobs</h3></div><table class="t" style="margin-top:8px"><thead><tr><th>Vendor</th><th>Status</th><th class="num">Steps</th><th class="num">Re-runs</th><th class="num">Cost</th></tr></thead><tbody id="runs-jobs"></tbody></table></div>
        <div class="card"><div class="card-h"><h3>Run log</h3><span class="mono faint" style="font-size:11.5px">data/logs/run.log</span></div>
          <div class="logbox" id="runlog" style="max-height:560px"></div></div>
      </div>`;
  }
  const set = (sel, html) => { const el = $(sel); if (el && el.dataset.h !== html) { el.innerHTML = html; el.dataset.h = html; return true; } return false; };
  set("#runs-procs", d.processes.length ? `<table class="t"><thead><tr><th>pid</th><th>Command</th><th>Started</th><th>State</th><th></th></tr></thead><tbody>${d.processes.map((p) =>
      `<tr><td class="mono">${p.pid}</td><td class="mono">${esc(p.cmd.replace(/\S*\//g, ""))}</td><td class="mono faint">${clock(p.started)}</td>
      <td>${p.running ? badge("PENDING", "RUNNING") : p.killed ? badge("FAIL", "KILLED") : badge(p.exit_code === 0 ? "DONE" : "FAIL", `EXIT ${p.exit_code}`)}</td>
      <td>${p.running ? `<button class="btn sm danger" onclick="killProc(${p.pid})">Kill process</button>` : ""}</td></tr>`).join("")}</tbody></table>`
      : `<div class="faint">No runs started from the console yet. CLI runs still appear below and in the log.</div>`);
  set("#runs-jobs", d.jobs.slice(0, 40).map((j) => `<tr class="click" onclick="location.hash='#/reports/${esc(j.job_id)}'"><td class="vname"><b>${esc(j.name)}</b><small>${esc(j.job_id)}</small></td>
        <td>${j.verdict ? badge(j.verdict) : badge("OPEN", j.status)}</td><td class="num">${j.steps_done}/9</td><td class="num">${j.reruns}</td><td class="num">${rs(j.cost)}</td></tr>`).join("") || `<tr><td colspan="5" class="empty">No jobs yet.</td></tr>`);
  const box = $("#runlog"); const atBottom = !box.dataset.h || box.scrollTop + box.clientHeight >= box.scrollHeight - 20;
  if (set("#runlog", d.log.map((l) => `<div><span class="ts">${clock(l.at)}</span><span class="faint">${l.pid}</span> ${esc(l.text)}</div>`).join("")) && atBottom) box.scrollTop = box.scrollHeight;
}
window.killProc = async (pid) => { const r = await api(`/api/processes/${pid}/kill`, { body: {} }); toast(r.message, !r.ok); route(); };
window.resumeJobs = async () => { const r = await api("/api/resume", { body: {} }); toast(`resume started (pid ${r.pid})`); location.hash = "#/runs"; };

// ---------- new request ----------
// Identifier checks, the same rules as vc/match.py, so a typo is caught before any trial call is spent.
const B36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ";
const GSTIN_RE = /^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$/, PAN_RE = /^[A-Z]{5}[0-9]{4}[A-Z]$/,
  CIN_RE = /^[LU][0-9]{5}[A-Z]{2}[0-9]{4}[A-Z]{3}[0-9]{6}$/, DIN_RE = /^[0-9]{8}$/, IFSC_RE = /^[A-Z]{4}0[A-Z0-9]{6}$/;
const clean = (v) => String(v || "").replace(/\s+/g, "").toUpperCase();
function gstinState(g) {
  if (!g) return ["missing", "No GSTIN: the result will be CANNOT VERIFY (no registry lookup)."];
  if (!GSTIN_RE.test(g)) return ["bad", "Not a 15-character GSTIN: REJECTED before any API call (Rs 0)."];
  let t = 0;
  for (let i = 0; i < 14; i++) { const v = B36.indexOf(g[i]) * (i % 2 ? 2 : 1); t += Math.floor(v / 36) + (v % 36); }
  if (B36[(36 - (t % 36)) % 36] !== g[14]) return ["bad", "Check digit is wrong: REJECTED before any API call (Rs 0). Check for a typo."];
  return ["ok", `Valid format and check digit · PAN ${g.slice(2, 12)} · state code ${g.slice(0, 2)}`];
}

const blankVendor = (i) => ({ vendor_id: `V-${String(i + 1).padStart(3, "0")}`, name: "", gstin: "", pan: "", cin: "",
  city: "", email: "", bank_account: "", account_holder: "", ifsc: "", directors: [{ name: "", din: "" }] });
const form = { request_id: "", vendors: [], screening: false };

function vendorCard(v, i) {
  const f = (key, label, ph, hint = "", wide = false) => `<label class="fld${wide ? " wide" : ""}"><span>${label}</span>
    <input class="input" data-v="${i}" data-k="${key}" value="${esc(v[key])}" placeholder="${esc(ph)}" autocomplete="off"><small id="h-${i}-${key}" class="hint">${hint}</small></label>`;
  return `<div class="vcard" data-card="${i}">
    <div class="vcard-h"><b>Vendor ${i + 1}</b>${form.vendors.length > 1 ? `<button class="btn sm" onclick="formRemove(${i})">Remove</button>` : ""}</div>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px">
      ${[["gst_certificate", "Read GST certificate"], ["cheque", "Read cancelled cheque"]].map(([k, t]) =>
        `<label class="btn sm">${t}<input type="file" class="hidden" data-doc="${k}" data-v="${i}" accept=".pdf,.jpg,.jpeg,.png,.webp"></label>`).join("")}
      <small class="hint" id="doc-${i}">Claude copies the text into the form. Check every field before you run it.</small></div>
    <div class="fgrid">
      ${f("name", "Company name *", "As written on its GST record, e.g. Delhivery Limited", "", true)}
      ${f("gstin", "GSTIN", "15 characters, e.g. 06AAPCS9575E1ZR")}
      ${f("vendor_id", "Vendor ID", "Your reference")}
      ${f("pan", "PAN (optional)", "10 characters")}
      ${f("cin", "CIN (optional)", "21 characters")}
      ${f("city", "City (optional)", "Helps tell namesakes apart")}
      ${f("email", "Contact email (optional)", "Onboarding email goes to the outbox only")}
      ${f("bank_account", "Bank account (optional)", "As printed on the cheque")}
      ${f("account_holder", "Account holder's name", "As printed on the cheque")}
      ${f("ifsc", "IFSC (optional)", "11 characters")}
    </div>
    <div class="dirs${form.screening ? "" : " hidden"}"><span class="flabel">Directors / proprietor (optional; screened in the news)</span>
      ${v.directors.map((d, j) => `<div class="drow">
        <input class="input" data-v="${i}" data-d="${j}" data-dk="name" value="${esc(d.name)}" placeholder="Full name" autocomplete="off">
        <input class="input din" data-v="${i}" data-d="${j}" data-dk="din" value="${esc(d.din)}" placeholder="DIN (8 digits, optional)" autocomplete="off">
        ${v.directors.length > 1 ? `<button class="btn sm" onclick="formDirRemove(${i},${j})" title="Remove">✕</button>` : ""}</div>`).join("")}
      <button class="btn sm" onclick="formDirAdd(${i})">+ Add director</button></div>
  </div>`;
}

function renderForm() {
  $("#vform").innerHTML = form.vendors.map(vendorCard).join("") +
    `<button class="btn" onclick="formAdd()" style="margin-top:4px">+ Add another vendor</button>`;
  $("#vform").querySelectorAll("input[data-k]").forEach((el) => el.addEventListener("input", () => {
    form.vendors[+el.dataset.v][el.dataset.k] = el.value; validate(+el.dataset.v);
  }));
  $("#vform").querySelectorAll("input[data-d]").forEach((el) => el.addEventListener("input", () => {
    form.vendors[+el.dataset.v].directors[+el.dataset.d][el.dataset.dk] = el.value; estimate();
  }));
  $("#vform").querySelectorAll("input[data-doc]").forEach((el) => el.addEventListener("change", () => readDocument(el)));
  form.vendors.forEach((_, i) => validate(i));
}

// Send one document to Claude (through vc/documents.py) and fill the fields it could read.
async function readDocument(el) {
  const file = el.files[0], i = +el.dataset.v, v = form.vendors[i];
  if (!file) return;
  $(`#doc-${i}`).textContent = `Reading ${file.name}...`;
  let r;
  try {
    const url = await new Promise((ok, no) => { const fr = new FileReader(); fr.onload = () => ok(fr.result); fr.onerror = no; fr.readAsDataURL(file); });
    r = await api("/api/read-document", { body: { kind: el.dataset.doc, media_type: file.type, data: url.split(",")[1] || "" } });
  } catch (e) { r = { ok: false, message: e.message || "could not read the file" }; }
  if (form.vendors[i] !== v || !$("#vform")) return;          // the form changed while Claude was reading
  if (r.ok) { for (const [k, x] of Object.entries(r.fields)) if (x) v[k] = x; renderForm(); }
  const note = $(`#doc-${i}`);
  note.className = "hint " + (r.ok && !r.warnings.length ? "ok" : "warn");
  note.textContent = !r.ok ? `Not read: ${r.message}` : `Filled from ${file.name}. Check every field.` + (r.warnings.length ? ` Look at ${r.warnings.join("; ")}.` : "");
}

// Live hints per field; returns problems that must be fixed before running.
function validate(i) {
  const v = form.vendors[i], set = (k, cls, msg) => { const el = $(`#h-${i}-${k}`); if (el) { el.className = "hint " + cls; el.textContent = msg; } };
  const errs = [];
  if (!v.name.trim()) { set("name", "warn", "Required. Compared with the GST legal name."); errs.push(`Vendor ${i + 1}: company name is required`); }
  else set("name", "", "Compared with the GST legal name; the legal name decides identity.");
  const g = clean(v.gstin), [st, msg] = gstinState(g);
  set("gstin", st === "ok" ? "ok" : "warn", msg);
  const pan = clean(v.pan);
  if (pan && !PAN_RE.test(pan)) set("pan", "warn", "Not a valid PAN format: REJECTED.");
  else if (pan && st === "ok" && g.slice(2, 12) !== pan) set("pan", "warn", "Differs from the PAN inside the GSTIN: REJECTED.");
  else set("pan", pan && st === "ok" ? "ok" : "", pan && st === "ok" ? "Matches the PAN inside the GSTIN." : "");
  const cin = clean(v.cin);
  set("cin", cin && !CIN_RE.test(cin) ? "warn" : cin ? "warn" : "", cin && !CIN_RE.test(cin) ? "Not a valid CIN format: REJECTED."
    : cin ? "No live company registry is configured, so a CIN makes the result CANNOT VERIFY." : "");
  const bank = clean(v.bank_account), ifsc = clean(v.ifsc);
  set("ifsc", ifsc && !IFSC_RE.test(ifsc) ? "warn" : "", ifsc && !IFSC_RE.test(ifsc) ? "IFSC looks wrong (4 letters, 0, 6 characters)." : "");
  set("account_holder", bank && !v.account_holder.trim() ? "warn" : "", bank && !v.account_holder.trim()
    ? "Needed with a bank account; without it the result is CANNOT VERIFY." : bank ? "Compared with the GST legal name." : "");
  v.directors.forEach((d) => { if (d.din && !DIN_RE.test(clean(d.din))) errs.push(`Vendor ${i + 1}: DIN for ${d.name || "a director"} must be 8 digits`); });
  estimate();
  return errs;
}

function estimate() {
  let gst = 0, searches = 0;
  form.vendors.forEach((v) => {
    if (gstinState(clean(v.gstin))[0] === "ok") gst++;
    searches += v.directors.filter((d) => d.name.trim()).length;
  });
  const el = $("#vestimate");
  if (el) el.innerHTML = `This run makes about <b>${gst}</b> GST lookup${gst === 1 ? "" : "s"} (KnowYourGST).` + (!form.screening ? "" : ` It also makes about <b>${searches}</b> news search${searches === 1 ? "" : "es"} (Crustdata credits). A proprietor is screened by the GST name even with no director listed.`);
}

function formToRequest() {
  return { request_id: form.request_id.trim() || undefined, vendors: form.vendors.map((v) => {
    const out = {};
    for (const k of ["vendor_id", "name", "gstin", "pan", "cin", "city", "email", "bank_account", "account_holder", "ifsc"]) if (String(v[k]).trim()) out[k] = String(v[k]).trim();
    const dirs = v.directors.filter((d) => d.name.trim()).map((d) => (d.din.trim() ? { name: d.name.trim(), din: clean(d.din) } : d.name.trim()));
    if (dirs.length) out.directors = dirs;
    return out;
  }) };
}

window.formAdd = () => { form.vendors.push(blankVendor(form.vendors.length)); renderForm(); };
window.formRemove = (i) => { form.vendors.splice(i, 1); renderForm(); };
window.formDirAdd = (i) => { form.vendors[i].directors.push({ name: "", din: "" }); renderForm(); };
window.formDirRemove = (i, j) => { form.vendors[i].directors.splice(j, 1); renderForm(); };

window.openNewRequest = async (mode = "form") => {
  const now = new Date();
  form.request_id = `REQ-${now.toISOString().slice(0, 10)}-${now.toTimeString().slice(0, 8).replace(/:/g, "")}`;
  form.vendors = [blankVendor(0)];
  form.screening = await api("/api/policy").then((p) => p.screening.enabled, () => false);
  $("#overlay-root").innerHTML = `<div class="overlay" style="padding-top:5vh" onclick="if(event.target===this)closeOverlay()"><div class="modal" style="width:min(820px,95vw)">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:12px"><h3>New clearance request</h3>
      <div class="tabs"><button id="tab-form" class="on" onclick="reqTab('form')">Form</button><button id="tab-json" onclick="reqTab('json')">JSON (advanced)</button></div></div>
    <div class="muted">Each vendor is checked against the live GST registry and the vendor master. Nothing irreversible happens until a reviewer approves it.</div>
    <div id="pane-form">
      <label class="fld" style="max-width:340px"><span>Request ID</span><input class="input" id="reqid" value="${esc(form.request_id)}" autocomplete="off"></label>
      <div id="vform" class="vform"></div>
      <div class="estimate" id="vestimate"></div>
    </div>
    <div id="pane-json" class="hidden">
      <div class="faint" style="font-size:12.5px;margin-bottom:8px">Paste a request in any format; it is mapped by <span class="mono">config.toml [io.input]</span>.</div>
      <textarea class="input" id="reqtext" rows="16" style="width:100%"></textarea>
    </div>
    <div class="foot"><label class="btn hidden" id="reqfilebtn" style="margin-right:auto">Load JSON file<input type="file" accept=".json,application/json" class="hidden" id="reqfile"></label>
      <span style="flex:1"></span><button class="btn" onclick="closeOverlay()">Cancel</button><button class="btn primary" id="reqgo">Run clearance</button></div></div></div>`;
  $("#reqid").oninput = (e) => { form.request_id = e.target.value; };
  renderForm();
  setTimeout(() => $('#vform input[data-k="name"]')?.focus(), 30);
  window.reqTab = async (t) => {
    $("#tab-form").classList.toggle("on", t === "form"); $("#tab-json").classList.toggle("on", t === "json");
    $("#pane-form").classList.toggle("hidden", t !== "form"); $("#pane-json").classList.toggle("hidden", t !== "json");
    $("#reqfilebtn").classList.toggle("hidden", t !== "json");
    if (t === "json" && !$("#reqtext").value) {
      const hasInput = form.vendors.some((v) => v.name.trim() || v.gstin.trim());
      $("#reqtext").value = JSON.stringify(hasInput ? formToRequest() : await api("/api/sample-request").catch(() => ({})), null, 2);
    }
  };
  $("#reqfile").onchange = async (e) => { const f = e.target.files[0]; if (f) $("#reqtext").value = await f.text(); };
  $("#reqgo").onclick = async () => {
    const jsonMode = !$("#pane-json").classList.contains("hidden");
    let r;
    if (jsonMode) {
      let body;
      try { body = JSON.parse($("#reqtext").value); } catch (e) { return toast("Not valid JSON: " + e.message, true); }
      r = await api("/api/run", { body });
    } else {
      const errs = form.vendors.flatMap((_, i) => validate(i));
      if (errs.length) return toast(errs[0], true);
      r = await api("/api/run-form", { body: formToRequest() });
    }
    if (!r.ok) return toast(r.message, true);
    toast(`Run started: ${r.vendors} vendor(s), pid ${r.pid}`); closeOverlay(); location.hash = "#/runs";
  };
  if (mode === "json") reqTab("json");
};

// ---------- ledger ----------
async function viewLedger() {
  const d = await api("/api/ledger"), s = d.summary;
  setShell({ nav: "ledger", crumbs: `Agent / <b>Cost ledger</b>`, actions: searchBtn });
  $("#view").innerHTML = `<div class="page-h"><div><h1>Cost ledger</h1><p>Every external call, logged with its cost before the next one is allowed. Prices per call type are set in <span class="mono">config.toml [costs]</span>.</p></div></div>
    <div class="kpis">
      <div class="card kpi"><div class="t"><span>Total measured cost</span></div><div class="v">${rs(s.total_cost_inr)}</div><div class="n">${s.jobs} jobs, ${s.decided_jobs} decided</div></div>
      <div class="card kpi"><div class="t"><span>Cost per cleared vendor</span><span>all spend / cleared</span></div><div class="v">${rs(s.cost_per_cleared_vendor_inr)}</div><div class="n">${s.cleared_jobs} cleared</div></div>
      <div class="card kpi"><div class="t"><span>Average per decided job</span></div><div class="v">${rs(s.avg_cost_per_decided_job_inr)}</div><div class="n">Limit ${rs(d.limits.max_cost_inr_per_job)} per job</div></div>
      <div class="card kpi"><div class="t"><span>Gross margin</span><span>per cleared vendor</span></div><div class="v">${rs(s.gross_margin_per_cleared_vendor_inr)}</div><div class="n">At a price of ${rs(s.price_inr_per_cleared_vendor)}</div></div>
    </div>
    <div class="grid-2"><div class="card"><div class="card-h"><h3>Entries</h3><span class="faint" style="font-size:12.5px">latest 500</span></div>
      <table class="t" style="margin-top:8px"><thead><tr><th>#</th><th>Job</th><th>Call</th><th>Status</th><th class="num">Latency</th><th class="num">Cost</th></tr></thead><tbody>
      ${d.rows.map((l) => `<tr class="click" onclick="location.hash='#/reports/${esc(l.job_id)}'"><td class="mono faint">${l.entry_id}</td><td class="mono">${esc(l.job_id)}</td><td class="mono">${esc(l.call)}</td>
        <td>${ledgerBadge(l.status)}</td><td class="num">${l.latency_ms} ms</td><td class="num">${rs(l.cost_inr)}</td></tr>`).join("") || `<tr><td colspan="6" class="empty">No calls yet.</td></tr>`}
      </tbody></table></div>
      <div class="card"><div class="card-h"><h3>By call type</h3></div><table class="t" style="margin-top:8px"><thead><tr><th>Call</th><th class="num">Calls</th><th class="num">Billed</th><th class="num">Cost</th></tr></thead><tbody>
      ${Object.entries(s.by_call).map(([k, x]) => `<tr><td class="mono">${esc(k)}</td><td class="num">${x.calls}</td><td class="num">${x.billed_calls}</td><td class="num">${rs(x.cost_inr)}</td></tr>`).join("") || `<tr><td colspan="4" class="empty">No calls yet.</td></tr>`}
      </tbody></table>
      <div class="card-b faint" style="font-size:12.5px">Configured prices: GST lookup ${rs(d.prices.gstin_lookup)}, Crustdata credit ${rs(d.prices.crustdata_credit_inr)}. Timeouts are billed at full cost because the provider may have charged them.</div></div></div>`;
}

// ---------- policy ----------
async function viewPolicy() {
  const p = await api("/api/policy");
  setShell({ nav: "policy", crumbs: `Agent / <b>Policy and limits</b>`, actions: searchBtn });
  const kv = (obj) => `<dl class="kv">${Object.entries(obj).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(Array.isArray(v) ? v.join(", ") : typeof v === "object" ? JSON.stringify(v) : v)}</dd>`).join("")}</dl>`;
  const card = (title, obj, note = "") => `<div class="card"><div class="card-h"><h3>${title}</h3></div><div class="card-b">${note ? `<p class="faint" style="margin:0 0 10px;font-size:12.5px">${note}</p>` : ""}${kv(obj)}</div></div>`;
  $("#view").innerHTML = `<div class="page-h"><div><h1>Policy and limits</h1><p>Read from <span class="mono">${esc(p.config_path)}</span>. Policy version <span class="mono">${esc(p.policy_version)}</span>: a change re-decides open jobs without re-billing. Edit the file to change a rule.</p></div></div>
    <div class="grid-2" style="grid-template-columns:1fr 1fr">
      ${card("Limits", p.limits, "Checked before every external call.")}
      ${card("Sources", p.sources, "Which live provider answers each registry.")}
      ${card("Verdict", { required: p.verdict.required, precedence: p.verdict.precedence, labels: p.verdict.labels })}
      ${card("Matching", p.matching)}
      ${card("Screening", p.screening)}
      ${card("Reviewers and privacy", { reviewers: p.reviewers, ...p.privacy })}
      ${card("Costs per call", p.costs)}
    </div>`;
}

// ---------- search palette ----------
window.openPalette = () => {
  $("#overlay-root").innerHTML = `<div class="overlay" onclick="if(event.target===this)closeOverlay()"><div class="palette">
    <input id="palq" placeholder="Search vendors, GSTIN, jobs, batches" autocomplete="off"><div class="res" id="palres"><div class="empty">Type to search</div></div></div></div>`;
  const q = $("#palq"); q.focus();
  let n = 0, sel = 0, results = [];
  const draw = () => { $("#palres").innerHTML = results.map((r, i) => `<a href="#/reports/${esc(r.job_id)}" class="${i === sel ? "on" : ""}" onclick="closeOverlay()">
    <span class="vname"><b>${esc(r.name)}</b><small>${esc(r.gstin || "")} · ${esc(r.vendor_id || "")} · ${esc(r.job_id)}</small></span>${badge(r.verdict || "OPEN")}</a>`).join("") || `<div class="empty">No match</div>`; };
  q.oninput = async () => { const my = ++n; const r = await api("/api/search?q=" + encodeURIComponent(q.value)); if (my === n) { results = r; sel = 0; draw(); } };
  q.onkeydown = (e) => {
    if (e.key === "ArrowDown") { sel = Math.min(sel + 1, results.length - 1); draw(); e.preventDefault(); }
    if (e.key === "ArrowUp") { sel = Math.max(sel - 1, 0); draw(); e.preventDefault(); }
    if (e.key === "Enter" && results[sel]) { location.hash = "#/reports/" + results[sel].job_id; closeOverlay(); }
  };
};
document.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openPalette(); }
  if (e.key === "Escape") closeOverlay();
});

// ---------- start ----------
api("/api/policy").then((p) => renderSide({ reviewers: p.reviewers, max_cost: p.limits.max_cost_inr_per_job,
  max_seconds: p.limits.max_seconds_per_job, policy_version: p.policy_version.slice(0, 8) }, null)).catch(() => {});
api("/api/approvals").then((a) => renderSide(null, a.actions.filter((x) => x.status === "PENDING").length)).catch(() => {});
route();
setInterval(poll, 3000);
try { if (sessionStorage.getItem("vc.new")) { sessionStorage.removeItem("vc.new"); openNewRequest(); } } catch { /* storage blocked */ }
