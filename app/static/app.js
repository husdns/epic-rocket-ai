/* EPIC ROCKET AI dashboard - vanilla JS + Chart.js. Virtual simulations only. */
"use strict";

// ------------------------------------------------------------------ helpers
const $ = (id) => document.getElementById(id);
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const C = {
  s1: css("--series-1"), s2: css("--series-2"), s3: css("--series-3"), s4: css("--series-4"),
  s5: css("--series-5"), s6: css("--series-6"), text: css("--text-primary"), text2: css("--text-secondary"),
  grid: css("--grid"), axis: css("--axis"), surface: css("--surface-1"), good: css("--good"), critical: css("--critical"),
};
const SERIES = [C.s1, C.s2, C.s3, C.s4, C.s5, C.s6];
const alpha = (hex, a) => {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
};

function fmt(n, d = 2) {
  if (n === null || n === undefined || Number.isNaN(n)) return "-";
  return Number(n).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
}
const pct = (x, d = 1) => (x === null || x === undefined ? "-" : `${fmt(x * 100, d)}%`);
const signed = (x, d = 2) => (x > 0 ? "+" : "") + fmt(x, d);

function el(tag, attrs = {}, children = []) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = v;
    else if (k === "style") e.setAttribute("style", v);
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v);
  }
  for (const c of [].concat(children)) if (c !== null && c !== undefined) e.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return e;
}

function table(headers, rows) {
  const t = el("table");
  t.append(el("thead", {}, el("tr", {}, headers.map((h) => el("th", { text: h })))));
  const tb = el("tbody");
  rows.forEach((r) => tb.append(el("tr", {}, r.map((c) => (c instanceof Node ? el("td", {}, c) : el("td", { text: c }))))));
  t.append(tb);
  return t;
}

function kv(container, pairs) {
  container.replaceChildren(...pairs.map(([k, v, cls]) => el("div", {}, [el("span", { text: k }), el("span", { text: v, class: cls || "" })])));
}

function legend(container, items) {
  container.replaceChildren(...items.map((it) =>
    el("span", { class: "key" }, [el("span", { class: it.line ? "ln" : "sw", style: `background:${it.color}${it.dashed ? ";opacity:.8" : ""}` }), it.label])));
}

function toast(msg, kind = "info") {
  const t = el("div", { class: `toast ${kind}`, text: msg, role: kind === "error" ? "alert" : "status" });
  $("toast").append(t);
  setTimeout(() => t.remove(), kind === "error" ? 7000 : 4000);
}

async function api(method, path, body) {
  const opts = { method, headers: {} };
  if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  let res;
  try { res = await fetch(path, opts); } catch (e) { throw new Error("Cannot reach the EPIC ROCKET AI server."); }
  const type = res.headers.get("content-type") || "";
  const data = type.includes("json") ? await res.json() : await res.text();
  if (!res.ok) {
    const detail = typeof data === "object" ? data.detail : data;
    const err = new Error(typeof detail === "string" ? detail : `Request failed (${res.status})`);
    err.status = res.status;
    throw err;
  }
  return data;
}

async function busy(button, fn) {
  const prev = button.textContent;
  button.disabled = true;
  button.textContent = "Working...";
  try { return await fn(); }
  catch (e) { toast(e.message, "error"); }
  finally { button.disabled = false; button.textContent = prev; }
}

// --------------------------------------------------------------- Chart.js
Chart.defaults.color = C.text2;
Chart.defaults.font.family = 'system-ui, -apple-system, "Segoe UI", sans-serif';
Chart.defaults.font.size = 11;
Chart.defaults.borderColor = C.grid;
Chart.defaults.animation = { duration: 250 };
Chart.defaults.plugins.legend.display = false; // HTML legends are used
Object.assign(Chart.defaults.plugins.tooltip, {
  backgroundColor: "#262626", borderColor: "rgba(255,255,255,.12)", borderWidth: 1, titleColor: C.text2,
  bodyColor: C.text, padding: 10, boxWidth: 12, boxHeight: 2, usePointStyle: false,
});

// Vertical crosshair that snaps to the tooltip's X.
const crosshair = {
  id: "crosshair",
  afterDatasetsDraw(chart) {
    const active = chart.tooltip && chart.tooltip.getActiveElements();
    if (!active || !active.length || chart.config.type !== "line") return;
    const x = active[0].element.x;
    const { top, bottom } = chart.chartArea;
    const ctx = chart.ctx;
    ctx.save();
    ctx.strokeStyle = C.axis; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(x, top); ctx.lineTo(x, bottom); ctx.stroke();
    ctx.restore();
  },
};
Chart.register(crosshair);

const charts = {};
function ensureCanvas(boxId) {
  const box = $(boxId);
  let canvas = box.querySelector("canvas");
  if (!canvas) { canvas = el("canvas"); box.replaceChildren(canvas); }
  return canvas;
}
function draw(key, canvas, config) {
  if (charts[key]) charts[key].destroy();
  charts[key] = new Chart(canvas, config);
  return charts[key];
}
const axis = (extra = {}) => ({ grid: { color: C.grid }, border: { color: C.axis }, ticks: { color: C.text2 }, ...extra });

// ------------------------------------------------------------ config form
const FIELDS = ["starting_balance", "stake_mode", "stake_percent", "stake_amount", "target_multiplier",
  "max_loss", "max_profit", "rounds", "simulations", "source", "house_edge", "seed"];
let historyCount = 0;

function fillForm(s) {
  for (const f of FIELDS) {
    if (!$(f)) continue;
    let v = s[f];
    if (f === "house_edge") v = v === undefined ? 3 : +(v * 100).toFixed(2);
    $(f).value = v === null || v === undefined ? "" : v;
  }
  $("stake_percent_range").value = $("stake_percent").value;
  syncFormVisibility();
  updateConfigKpis();
}

function syncFormVisibility() {
  const fixed = $("stake_mode").value === "fixed";
  $("field-percent").classList.toggle("hidden", fixed);
  $("field-amount").classList.toggle("hidden", !fixed);
  $("field-edge").classList.toggle("hidden", $("source").value !== "model");
}

function numOrNull(id) {
  const v = $(id).value.trim();
  return v === "" ? null : Number(v);
}

/** Reads and validates the form. Throws Error with a readable message. */
function readConfig() {
  document.querySelectorAll("#cfg-form input").forEach((i) => i.classList.remove("invalid"));
  const bad = (id, msg) => { $(id).classList.add("invalid"); $(id).focus(); throw new Error(msg); };
  const s = {
    starting_balance: numOrNull("starting_balance"),
    stake_mode: $("stake_mode").value,
    stake_percent: numOrNull("stake_percent"),
    stake_amount: numOrNull("stake_amount"),
    target_multiplier: numOrNull("target_multiplier"),
    max_loss: numOrNull("max_loss"),
    max_profit: numOrNull("max_profit"),
    rounds: numOrNull("rounds"),
  };
  if (!(s.starting_balance > 0)) bad("starting_balance", "Starting balance must be greater than 0.");
  if (s.stake_mode === "percent" && !(s.stake_percent >= 1 && s.stake_percent <= 50)) bad("stake_percent", "Stake percentage must be between 1% and 50%.");
  if (s.stake_mode === "fixed") {
    if (!(s.stake_amount >= 0.01)) bad("stake_amount", "Fixed stake must be at least 0.01.");
    if (s.stake_amount > s.starting_balance) bad("stake_amount", "Fixed stake cannot exceed the starting balance.");
  }
  if (s.stake_percent === null) s.stake_percent = 2;
  if (s.stake_amount === null) s.stake_amount = 10;
  if (!(s.target_multiplier >= 1.01 && s.target_multiplier <= 1000)) bad("target_multiplier", "Target multiplier must be between 1.01 and 1000.");
  if (!(Number.isInteger(s.rounds) && s.rounds >= 1 && s.rounds <= 100000)) bad("rounds", "Rounds must be a whole number from 1 to 100,000.");
  if (s.max_loss !== null && (s.max_loss <= 0 || s.max_loss > s.starting_balance)) bad("max_loss", "Max loss must be above 0 and at most the starting balance (leave empty to disable).");
  if (s.max_profit !== null && s.max_profit <= 0) bad("max_profit", "Max profit must be above 0 (leave empty to disable).");
  const simulations = numOrNull("simulations");
  if (!(Number.isInteger(simulations) && simulations >= 1 && simulations <= 5000)) bad("simulations", "Simulations must be a whole number from 1 to 5,000.");
  if (simulations * s.rounds > 2000000) bad("simulations", "Simulations x rounds must be at most 2,000,000 per run.");
  const edgePct = numOrNull("house_edge");
  if (!(edgePct >= 0 && edgePct < 50)) bad("house_edge", "House edge must be between 0% and 49.9%.");
  const seed = numOrNull("seed");
  if (seed !== null && !(Number.isInteger(seed) && seed >= 0 && seed < 2 ** 31)) bad("seed", "Seed must be a whole number from 0 to 2147483647.");
  const source = $("source").value;
  if (source === "bootstrap" && historyCount < 2) bad("source", "Bootstrap needs at least 2 stored historical rounds.");
  return { strategy: s, simulations, source, house_edge: edgePct / 100, seed };
}

function withConfig(fn) {
  try {
    const cfg = readConfig();
    $("cfg-error").textContent = "";
    return fn(cfg);
  } catch (e) {
    $("cfg-error").textContent = e.message;
    return undefined;
  }
}

function stakeLabel(s) {
  return s.stake_mode === "percent" ? `${fmt(s.stake_percent, 1)}%` : fmt(s.stake_amount, 2);
}

function updateConfigKpis() {
  const s = {
    starting_balance: Number($("starting_balance").value), stake_mode: $("stake_mode").value,
    stake_percent: Number($("stake_percent").value), stake_amount: Number($("stake_amount").value),
    target_multiplier: Number($("target_multiplier").value),
  };
  if (!lastSim) { $("kpi-balance").textContent = fmt(s.starting_balance); $("kpi-balance-sub").textContent = "starting virtual balance"; }
  $("kpi-stake").textContent = stakeLabel(s);
  $("kpi-stake-sub").textContent = s.stake_mode === "percent" ? "of current virtual balance" : "fixed virtual amount";
  $("kpi-target").textContent = `${fmt(s.target_multiplier)}x`;
  const edge = Number($("house_edge").value) / 100;
  $("kpi-target-sub").textContent = s.target_multiplier > 1
    ? `break-even hit rate ${pct(1 / s.target_multiplier)}; model ${pct((1 - edge) / s.target_multiplier)}` : "";
  if (lastAnalysis) updateTargetKpi();
}

// ---------------------------------------------------------------- analysis
let lastAnalysis = null;
let lastSim = null;

async function refreshCounts() {
  const h = await api("GET", "/api/health");
  const c = h.rounds;
  historyCount = c.total;
  $("pill-rounds").textContent = c.total.toLocaleString();
  $("synthetic-count").textContent = c.synthetic.toLocaleString();
  $("synthetic-banner").classList.toggle("hidden", c.synthetic === 0);
  return c;
}

async function loadAnalysis() {
  const params = new URLSearchParams();
  const src = $("f-source").value;
  const thr = Number($("f-threshold").value);
  const win = Number($("f-window").value);
  if (!(thr > 1)) { toast("Streak threshold must be greater than 1.", "error"); return; }
  if (!(Number.isInteger(win) && win >= 2)) { toast("Rolling window must be a whole number of at least 2.", "error"); return; }
  params.set("threshold", thr); params.set("window", win);
  if (src) params.set("source", src);
  if (historyCount === 0) { showNoData(); return; }
  document.querySelectorAll("#analysis-body .chart-box").forEach((b) => b.classList.add("loading"));
  try {
    const a = await api("GET", `/api/analysis?${params}`);
    lastAnalysis = a;
    $("analysis-empty").classList.add("hidden");
    $("analysis-body").classList.remove("hidden");
    renderAnalysis(a);
  } catch (e) {
    if (e.status === 404) showNoData(); else toast(e.message, "error");
  } finally {
    document.querySelectorAll("#analysis-body .chart-box").forEach((b) => b.classList.remove("loading"));
  }
}

function showNoData() {
  lastAnalysis = null;
  $("analysis-empty").classList.remove("hidden");
  $("analysis-body").classList.add("hidden");
  $("kpi-median").textContent = "-";
  $("kpi-median-sub").textContent = "no historical data";
}

function updateTargetKpi() {
  const t = Number($("target_multiplier").value);
  if (!lastAnalysis || !(t > 1)) return;
  const values = lastAnalysis.rolling.values;
  const s = lastAnalysis.summary;
  $("kpi-median").textContent = `${fmt(s.median)}x`;
  $("kpi-median-sub").textContent = `historical, n = ${s.count.toLocaleString()}`;
  recentChart(lastAnalysis, t, values);
}

function renderAnalysis(a) {
  const s = a.summary;
  $("summary-n").textContent = `${s.count.toLocaleString()} rounds` + (a.contains_synthetic ? " (includes synthetic)" : "");
  kv($("summary-kv"), [
    ["Mean", `${fmt(s.mean, 3)}x`], ["Median", `${fmt(s.median, 3)}x`], ["Geometric mean", `${fmt(s.geometric_mean, 3)}x`],
    ["Std deviation", fmt(s.std_dev, 3)], ["Coeff. of variation", fmt(s.coefficient_of_variation, 3)],
    ["Log volatility", fmt(s.log_volatility, 3)], ["Min", `${fmt(s.min)}x`], ["Max", `${fmt(s.max)}x`],
    ...Object.entries(s.percentiles).map(([k, v]) => [k.toUpperCase(), `${fmt(v, 3)}x`]),
    ["Lag-1 autocorr. (log)", a.lag1_autocorrelation_log === null ? "-" : signed(a.lag1_autocorrelation_log, 4)],
  ]);
  updateTargetKpi();
  histChart(a.histogram);
  targetsChart(a.targets);

  $("table-targets").replaceChildren(table(
    ["Target", "Hits", "Hit rate", "95% interval", "Break-even", "Historical EV / unit"],
    a.targets.map((t) => [`${t.target}x`, t.hits.toLocaleString(), pct(t.historical_hit_rate, 2),
      `${pct(t.ci95_low, 2)} - ${pct(t.ci95_high, 2)}`, pct(t.break_even_rate, 2), signed(t.historical_ev_per_unit, 4)])));

  const st = a.streaks;
  $("streak-sub").textContent = `threshold ${st.threshold}x`;
  kv($("streak-kv"), [
    ["Rounds at/above", st.rounds_at_or_above.toLocaleString()], ["Rounds below", st.rounds_below.toLocaleString()],
    ["Longest run at/above", st.winning_streaks.longest], ["Longest run below", st.losing_streaks.longest],
    ["Avg run at/above", fmt(st.winning_streaks.average)], ["Avg run below", fmt(st.losing_streaks.average)],
    ["Current run", st.current_streak ? `${st.current_streak.length} ${st.current_streak.above ? "at/above" : "below"}` : "-"],
  ]);
  const rt = st.runs_test;
  $("runs-test").textContent = rt.applicable
    ? `Wald-Wolfowitz runs test: ${rt.observed_runs} runs observed vs ${fmt(rt.expected_runs, 1)} expected if independent (z = ${fmt(rt.z_score, 2)}, p = ${fmt(rt.p_value, 4)}). ${rt.interpretation}`
    : "Runs test not applicable (needs rounds on both sides of the threshold).";
  $("analysis-assumptions").replaceChildren(...a.assumptions.map((x) => el("li", { text: x })));
}

function recentChart(a, target, values) {
  const idx = a.rolling.index;
  const colors = values.map((v) => (v >= target ? C.s1 : C.s2));
  legend($("legend-recent"), [
    { color: C.s1, label: `Reached ${fmt(target)}x` }, { color: C.s2, label: `Below ${fmt(target)}x` },
    { color: C.s3, label: `Rolling mean (${$("f-window").value})`, line: true },
    { color: C.text2, label: "Target", line: true, dashed: true },
  ]);
  draw("recent", $("chart-recent"), {
    type: "bar",
    data: {
      labels: idx,
      datasets: [
        { type: "line", label: "Rolling mean", data: a.rolling.rolling_mean, borderColor: C.s3, borderWidth: 2, pointRadius: 0, order: 0 },
        { type: "line", label: "Target", data: idx.map(() => target), borderColor: C.text2, borderDash: [5, 4], borderWidth: 1, pointRadius: 0, order: 0 },
        { label: "Multiplier", data: values, backgroundColor: colors, borderRadius: 2, categoryPercentage: 1, barPercentage: 0.85, order: 1 },
      ],
    },
    options: {
      responsive: true, maintainAspectRatio: false, interaction: { mode: "index", intersect: false },
      scales: {
        x: axis({ title: { display: true, text: "Round #", color: C.text2 }, ticks: { maxTicksLimit: 12, color: C.text2 }, grid: { display: false } }),
        y: axis({ type: "logarithmic", min: 1, title: { display: true, text: "Multiplier (x, log)", color: C.text2 },
          ticks: { color: C.text2, callback: (v) => ([1, 2, 5, 10, 20, 50, 100, 1000, 10000].includes(v) ? `${v}x` : "") } }),
      },
      plugins: { tooltip: { callbacks: { title: (it) => `Round #${it[0].label}`, label: (c) => ` ${c.dataset.label}: ${fmt(c.parsed.y)}x` } } },
    },
  });
}

function histChart(h) {
  draw("hist", $("chart-hist"), {
    type: "bar",
    data: { labels: h.map((b) => b.label), datasets: [{ label: "Share", data: h.map((b) => b.share * 100), backgroundColor: C.s1, borderRadius: 4, hoverBackgroundColor: alpha(C.s1, 0.75) }] },
    options: {
      responsive: true, maintainAspectRatio: false,
      scales: { x: axis({ grid: { display: false } }), y: axis({ beginAtZero: true, ticks: { color: C.text2, callback: (v) => `${v}%` } }) },
      plugins: { tooltip: { callbacks: { label: (c) => ` ${fmt(c.parsed.y, 2)}% of rounds (${h[c.dataIndex].count.toLocaleString()})` } } },
    },
  });
  $("table-hist").replaceChildren(table(["Bucket", "Rounds", "Share"], h.map((b) => [b.label, b.count.toLocaleString(), pct(b.share, 2)])));
}

function targetsChart(ts) {
  legend($("legend-targets"), [
    { color: C.s1, label: "Historical hit rate", line: true }, { color: alpha(C.s1, 0.35), label: "95% interval" },
    { color: C.s2, label: "Break-even rate (1 / target)", line: true },
  ]);
  const labels = ts.map((t) => `${t.target}x`);
  draw("targets", $("chart-targets"), {
    type: "line",
    data: {
      labels,
      datasets: [
        { label: "95% low", data: ts.map((t) => t.ci95_low * 100), borderWidth: 0, pointRadius: 0, fill: false },
        { label: "95% high", data: ts.map((t) => t.ci95_high * 100), borderWidth: 0, pointRadius: 0, fill: "-1", backgroundColor: alpha(C.s1, 0.2) },
        { label: "Historical hit rate", data: ts.map((t) => t.historical_hit_rate * 100), borderColor: C.s1, backgroundColor: C.s1, borderWidth: 2, pointRadius: 4, pointHoverRadius: 6 },
        { label: "Break-even", data: ts.map((t) => t.break_even_rate * 100), borderColor: C.s2, backgroundColor: C.s2, borderDash: [5, 4], borderWidth: 2, pointRadius: 4, pointHoverRadius: 6 },
      ],
    },
    options: {
      responsive: true, maintainAspectRatio: false, interaction: { mode: "index", intersect: false },
      scales: { x: axis({ title: { display: true, text: "Target", color: C.text2 }, grid: { display: false } }),
        y: axis({ type: "logarithmic", min: 0.5, max: 100, title: { display: true, text: "Rounds reaching target (%, log)", color: C.text2 },
          ticks: { color: C.text2, callback: (v) => ([1, 2, 5, 10, 20, 50, 100].includes(v) ? `${v}%` : "") } }) },
      plugins: { tooltip: { callbacks: { label: (c) => ` ${c.dataset.label}: ${fmt(c.parsed.y, 2)}%` } } },
    },
  });
}

// ------------------------------------------------------------ simulation
async function runMonteCarlo() {
  const cfg = withConfig((c) => c);
  if (!cfg) return;
  await busy($("btn-mc"), async () => {
    $("box-mc").classList.add("loading");
    try {
      const r = await api("POST", "/api/simulate/monte-carlo", { ...cfg, save: $("save-runs").checked });
      renderMonteCarlo(r);
      selectTab("sim");
      toast(`Monte Carlo finished: ${r.summary.simulations} virtual paths.`, "ok");
      if (r.run_id) loadRuns();
    } finally { $("box-mc").classList.remove("loading"); }
  });
}

function renderMonteCarlo(r) {
  const s = r.summary;
  const start = r.config.starting_balance;
  lastSim = r;
  $("kpi-balance").textContent = fmt(s.median_final_balance);
  $("kpi-balance-sub").textContent = `median virtual end balance (start ${fmt(start)})`;
  const ret = (s.median_final_balance - start) / start;
  $("kpi-last").textContent = pct(s.prob_profit, 1);
  $("kpi-last-sub").textContent = `of virtual paths ended in profit; median ${ret >= 0 ? "+" : ""}${pct(ret, 1)}`;

  const srcText = r.source === "model" ? `model, house edge ${pct(r.house_edge, 1)}` : "bootstrap of stored history";
  $("mc-sub").textContent = `${r.strategy} | ${s.simulations.toLocaleString()} paths x ${r.config.rounds.toLocaleString()} rounds | ${srcText} | seed ${r.seed}`;

  const b = r.bands;
  legend($("legend-mc"), [
    { color: alpha(C.s1, 0.18), label: "5th - 95th percentile" }, { color: alpha(C.s1, 0.38), label: "25th - 75th percentile" },
    { color: C.s1, label: "Median", line: true }, { color: "rgba(239,239,239,.35)", label: "Sample paths", line: true },
    { color: C.s2, label: "Starting balance", line: true, dashed: true },
  ]);
  const paths = (r.sample_paths || []).map((p, i) => ({
    label: `Path ${i + 1}`, data: p, borderColor: "rgba(239,239,239,0.13)", borderWidth: 1, pointRadius: 0, fill: false, sample: true, order: 5,
  }));
  draw("mc", ensureCanvas("box-mc"), {
    type: "line",
    data: {
      labels: b.round,
      datasets: [
        ...paths,
        { label: "5th pct", data: b.p5, borderWidth: 0, pointRadius: 0, fill: false, order: 4 },
        { label: "95th pct", data: b.p95, borderWidth: 0, pointRadius: 0, fill: "-1", backgroundColor: alpha(C.s1, 0.16), order: 4 },
        { label: "25th pct", data: b.p25, borderWidth: 0, pointRadius: 0, fill: false, order: 3 },
        { label: "75th pct", data: b.p75, borderWidth: 0, pointRadius: 0, fill: "-1", backgroundColor: alpha(C.s1, 0.3), order: 3 },
        { label: "Median", data: b.p50, borderColor: C.s1, borderWidth: 2, pointRadius: 0, pointHoverRadius: 4, order: 1 },
        { label: "Starting balance", data: b.round.map(() => start), borderColor: C.s2, borderDash: [5, 4], borderWidth: 1.5, pointRadius: 0, order: 2 },
      ],
    },
    options: {
      responsive: true, maintainAspectRatio: false, interaction: { mode: "index", intersect: false },
      scales: { x: axis({ title: { display: true, text: "Round", color: C.text2 }, ticks: { maxTicksLimit: 10, color: C.text2 }, grid: { display: false } }),
        y: axis({ title: { display: true, text: "Virtual balance", color: C.text2 } }) },
      plugins: { tooltip: {
        filter: (it) => !it.dataset.sample,
        itemSort: (a, b2) => b2.parsed.y - a.parsed.y,
        callbacks: { title: (it) => `After round ${it[0].label}`, label: (c) => ` ${c.dataset.label}: ${fmt(c.parsed.y)}` },
      } },
    },
  });
  const step = Math.max(1, Math.ceil(b.round.length / 21));
  const rows = [];
  for (let i = 0; i < b.round.length; i += step) rows.push([b.round[i], fmt(b.p5[i]), fmt(b.p25[i]), fmt(b.p50[i]), fmt(b.p75[i]), fmt(b.p95[i]), fmt(b.mean[i])]);
  $("table-mc").replaceChildren(table(["Round", "P5", "P25", "Median", "P75", "P95", "Mean"], rows));

  const stops = Object.entries(s.stop_reasons).map(([k, v]) => `${k.replace(/_/g, " ")}: ${v}`).join(", ");
  kv($("mc-kv"), [
    ["Mean end balance", fmt(s.mean_final_balance)], ["Median end balance", fmt(s.median_final_balance)],
    ["5th / 95th pct", `${fmt(s.p5_final_balance)} / ${fmt(s.p95_final_balance)}`],
    ["Mean return", `${signed(s.mean_return_pct, 2)}%`, s.mean_return_pct >= 0 ? "delta-up" : "delta-down"],
    ["P(profit)", pct(s.prob_profit)], ["P(loss)", pct(s.prob_loss)],
    ["P(max loss hit)", pct(s.prob_hit_max_loss)], ["P(max profit hit)", pct(s.prob_hit_max_profit)],
    ["P(bankrupt)", pct(s.prob_bankrupt)], ["Mean max drawdown", `${fmt(s.mean_max_drawdown_pct, 1)}%`],
    ["95th pct drawdown", `${fmt(s.p95_max_drawdown_pct, 1)}%`], ["Mean rounds played", fmt(s.mean_rounds_played, 1)],
    ["Simulated win rate", pct(s.overall_win_rate, 2)], ["Assumed win prob.", pct(r.assumed_win_probability, 2)],
    ["Assumed EV / unit", signed(r.assumed_ev_per_unit, 4), r.assumed_ev_per_unit >= 0 ? "delta-up" : "delta-down"],
    ["Kelly fraction", r.kelly_fraction > 0 ? pct(r.kelly_fraction, 2) : "0% (no edge)"],
    ["Longest loss streak", `${fmt(s.mean_longest_loss_streak, 1)} avg / ${s.max_longest_loss_streak} max`],
    ["Stop reasons", stops],
  ]);

  const fh = r.final_balance_histogram;
  draw("final", ensureCanvas("box-final"), {
    type: "bar",
    data: { labels: fh.labels, datasets: [{ label: "Simulations", data: fh.counts, backgroundColor: C.s1, borderRadius: 3, hoverBackgroundColor: alpha(C.s1, 0.75) }] },
    options: { responsive: true, maintainAspectRatio: false,
      scales: { x: axis({ title: { display: true, text: "Virtual end balance", color: C.text2 }, grid: { display: false }, ticks: { maxRotation: 50, color: C.text2 } }),
        y: axis({ beginAtZero: true, title: { display: true, text: "Simulations", color: C.text2 } }) },
      plugins: { tooltip: { callbacks: { label: (c) => ` ${c.parsed.y} simulations` } } } },
  });
  $("mc-assumptions").replaceChildren(...r.assumptions.map((x) => el("li", { text: x })));
}

async function runBacktest() {
  const cfg = withConfig((c) => c);
  if (!cfg) return;
  if (historyCount < 1) { $("cfg-error").textContent = "A backtest needs stored historical rounds. Add or import some first."; return; }
  await busy($("btn-backtest"), async () => {
    const r = await api("POST", "/api/simulate/backtest", { strategy: cfg.strategy, save: $("save-runs").checked });
    renderBacktest(r);
    selectTab("sim");
    $("bt-assumptions").scrollIntoView({ behavior: "smooth", block: "nearest" });
    toast(`Backtest finished: ${r.result.rounds_played} rounds replayed.`, "ok");
    if (r.run_id) loadRuns();
  });
}

function renderBacktest(r) {
  const res = r.result;
  const start = r.config.starting_balance;
  $("bt-sub").textContent = `${r.strategy} | ${res.rounds_played.toLocaleString()} of ${r.rounds_available.toLocaleString()} stored rounds`;
  draw("bt", ensureCanvas("box-bt"), {
    type: "line",
    data: { labels: res.equity_curve.round, datasets: [
      { label: "Virtual balance", data: res.equity_curve.balance, borderColor: C.s1, backgroundColor: C.s1, borderWidth: 2, pointRadius: 0, pointHoverRadius: 4 },
      { label: "Starting balance", data: res.equity_curve.round.map(() => start), borderColor: C.s2, borderDash: [5, 4], borderWidth: 1.5, pointRadius: 0 },
    ] },
    options: { responsive: true, maintainAspectRatio: false, interaction: { mode: "index", intersect: false },
      scales: { x: axis({ title: { display: true, text: "Round", color: C.text2 }, ticks: { maxTicksLimit: 10, color: C.text2 }, grid: { display: false } }),
        y: axis({ title: { display: true, text: "Virtual balance", color: C.text2 } }) },
      plugins: { tooltip: { callbacks: { title: (it) => `After round ${it[0].label}`, label: (c) => ` ${c.dataset.label}: ${fmt(c.parsed.y)}` } } } },
  });
  kv($("bt-kv"), [
    ["End balance", fmt(res.final_balance)], ["Profit", signed(res.profit), res.profit >= 0 ? "delta-up" : "delta-down"],
    ["Return", `${signed(res.return_pct)}%`], ["Peak", fmt(res.peak_balance)], ["Max drawdown", `${fmt(res.max_drawdown)} (${fmt(res.max_drawdown_pct, 1)}%)`],
    ["Wins / losses", `${res.wins} / ${res.losses}`], ["Win rate", pct(res.win_rate, 2)],
    ["Longest win / loss streak", `${res.longest_win_streak} / ${res.longest_loss_streak}`],
    ["Total staked", fmt(res.total_staked)], ["Stopped by", res.stop_reason.replace(/_/g, " ")],
  ]);
  $("bt-assumptions").replaceChildren(...r.assumptions.map((x) => el("li", { text: x })));
}

// ------------------------------------------------------------ comparison
const QUEUE_KEY = "epic-rocket-compare-queue";
let queue = [];
try { queue = JSON.parse(localStorage.getItem(QUEUE_KEY) || "[]"); if (!Array.isArray(queue)) queue = []; } catch { queue = []; }

function saveQueue() { localStorage.setItem(QUEUE_KEY, JSON.stringify(queue)); renderQueue(); }

function queueLabel(s) {
  const parts = [`${stakeLabel(s)} @ ${fmt(s.target_multiplier)}x`];
  if (s.max_loss) parts.push(`SL ${fmt(s.max_loss, 0)}`);
  if (s.max_profit) parts.push(`TP ${fmt(s.max_profit, 0)}`);
  return parts.join(", ");
}

function renderQueue() {
  $("queue").replaceChildren(...queue.map((s, i) => el("div", { class: "queue-item" }, [
    el("span", {}, [el("span", { class: "dot", style: `background:${SERIES[i]}` }), `${i + 1}. ${queueLabel(s)} | ${s.rounds} rounds | start ${fmt(s.starting_balance, 0)}`]),
    el("button", { class: "danger", type: "button", text: "Remove", "aria-label": `Remove strategy ${i + 1}`, onclick: () => { queue.splice(i, 1); saveQueue(); } }),
  ])));
  $("queue-empty").classList.toggle("hidden", queue.length > 0);
  $("btn-compare").disabled = queue.length < 2;
}

function addToQueue() {
  withConfig((cfg) => {
    if (queue.length >= 6) throw new Error("At most 6 strategies can be compared.");
    const s = { ...cfg.strategy, label: queueLabel(cfg.strategy) };
    if (queue.some((q) => JSON.stringify({ ...q, label: "" }) === JSON.stringify({ ...s, label: "" }))) throw new Error("This exact strategy is already in the comparison list.");
    queue.push(s);
    saveQueue();
    toast(`Added strategy ${queue.length} to the comparison.`, "ok");
  });
}

async function runCompare() {
  $("compare-error").textContent = "";
  if (queue.length < 2) { $("compare-error").textContent = "Add at least 2 strategies."; return; }
  const cfg = withConfig((c) => c);
  if (!cfg) { $("compare-error").textContent = "Fix the configuration form first (simulation settings are shared)."; return; }
  const totalRounds = queue.reduce((a, s) => a + s.rounds, 0) * cfg.simulations;
  if (totalRounds > 2000000) { $("compare-error").textContent = `Too much work: ${totalRounds.toLocaleString()} simulated rounds (max 2,000,000). Lower simulations or rounds.`; return; }
  await busy($("btn-compare"), async () => {
    const r = await api("POST", "/api/simulate/compare", {
      strategies: queue, simulations: cfg.simulations, source: cfg.source, house_edge: cfg.house_edge, seed: cfg.seed, save: $("save-runs").checked,
    });
    renderCompare(r);
    toast("Comparison finished.", "ok");
    if (r.run_id) loadRuns();
  });
  $("btn-compare").disabled = queue.length < 2;
}

function renderCompare(r) {
  $("cmp-sub").textContent = `${r.simulations.toLocaleString()} paths each | ${r.source === "model" ? `model, edge ${pct(r.house_edge, 1)}` : "bootstrap"} | seed ${r.seed}`;
  legend($("legend-cmp"), r.strategies.map((s, i) => ({ color: SERIES[i], label: `${i + 1}. ${s.strategy}`, line: true })));
  const longest = r.strategies.reduce((a, s) => (s.band_rounds.length > a.band_rounds.length ? s : a), r.strategies[0]);
  // x axis = round numbers; each strategy plotted as {x, y} so differing round counts align.
  draw("cmp", ensureCanvas("box-cmp"), {
    type: "line",
    data: { datasets: r.strategies.map((s, i) => ({
      label: `${i + 1}. ${s.strategy}`, data: s.band_rounds.map((x, j) => ({ x, y: s.median_band[j] })),
      borderColor: SERIES[i], backgroundColor: SERIES[i], borderWidth: 2, pointRadius: 0, pointHoverRadius: 4,
    })) },
    options: { responsive: true, maintainAspectRatio: false, interaction: { mode: "nearest", axis: "x", intersect: false },
      scales: { x: axis({ type: "linear", min: 0, max: longest.band_rounds[longest.band_rounds.length - 1], title: { display: true, text: "Round", color: C.text2 }, grid: { display: false } }),
        y: axis({ title: { display: true, text: "Median virtual balance", color: C.text2 } }) },
      plugins: { tooltip: { mode: "x", intersect: false, callbacks: { title: (it) => `Round ~${Math.round(it[0].parsed.x)}`, label: (c) => ` ${c.dataset.label}: ${fmt(c.parsed.y)}` } } } },
  });
  $("table-cmp").replaceChildren(table(
    ["Strategy", "Median end", "P5 / P95 end", "Mean return", "P(profit)", "P(max loss)", "P(bankrupt)", "Mean max DD", "Assumed EV/unit"],
    r.strategies.map((s, i) => {
      const m = s.summary;
      return [el("span", {}, [el("span", { class: "dot", style: `display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px;background:${SERIES[i]}` }), `${i + 1}. ${s.strategy}`]),
        fmt(m.median_final_balance), `${fmt(m.p5_final_balance)} / ${fmt(m.p95_final_balance)}`, `${signed(m.mean_return_pct)}%`,
        pct(m.prob_profit), pct(m.prob_hit_max_loss), pct(m.prob_bankrupt), `${fmt(m.mean_max_drawdown_pct, 1)}%`, signed(s.assumed_ev_per_unit, 4)];
    })));
  $("cmp-assumptions").replaceChildren(...r.assumptions.map((x) => el("li", { text: x })));
}

// --------------------------------------------------------------- reports
async function loadRuns() {
  try {
    const { runs } = await api("GET", "/api/runs?limit=100");
    if (!runs.length) { $("table-runs").replaceChildren(el("span", { class: "muted small", text: "No saved runs yet. Runs are saved when 'Save runs to performance reports' is ticked." })); return; }
    $("table-runs").replaceChildren(table(["#", "Type", "Strategy", "Key result", "Created (UTC)", ""], runs.map((r) => {
      const s = r.summary;
      let key = "";
      if (r.kind === "monte_carlo") key = `median ${fmt(s.median_final_balance)}, P(profit) ${pct(s.prob_profit)}`;
      else if (r.kind === "backtest") key = `end ${fmt(s.final_balance)} (${signed(s.return_pct)}%), ${s.stop_reason.replace(/_/g, " ")}`;
      else key = (s.rows || []).map((x) => `${x.strategy}: ${pct(x.prob_profit)}`).join("; ");
      return [String(r.id), r.kind.replace("_", " "), r.label, key, r.created_at.replace("T", " ").replace("+00:00", ""),
        el("span", { class: "btn-row", style: "justify-content:flex-end;flex-wrap:nowrap" }, [
          el("button", { type: "button", text: "View", onclick: () => viewRun(r.id) }),
          el("button", { type: "button", class: "danger", text: "Delete", onclick: () => deleteRun(r.id) }),
        ])];
    })));
  } catch (e) { toast(e.message, "error"); }
}

async function viewRun(id) {
  try {
    const r = await api("GET", `/api/runs/${id}`);
    $("run-detail").textContent = JSON.stringify(r, null, 2);
    $("run-detail").classList.remove("hidden");
  } catch (e) { toast(e.message, "error"); }
}

async function deleteRun(id) {
  if (!confirm(`Delete saved run #${id}?`)) return;
  try { await api("DELETE", `/api/runs/${id}`); $("run-detail").classList.add("hidden"); loadRuns(); toast("Run deleted.", "ok"); }
  catch (e) { toast(e.message, "error"); }
}

let roundsOffset = 0;
const ROUNDS_PAGE = 50;
async function loadRounds() {
  try {
    const { counts, rounds } = await api("GET", `/api/rounds?limit=${ROUNDS_PAGE}&offset=${roundsOffset}`);
    $("rounds-sub").textContent = `${counts.total.toLocaleString()} total (manual ${counts.manual}, csv ${counts.csv}, feed ${counts.feed}, synthetic ${counts.synthetic}) | showing ${counts.total ? roundsOffset + 1 : 0}-${roundsOffset + rounds.length}, newest first`;
    $("btn-rounds-prev").disabled = roundsOffset === 0;
    $("btn-rounds-next").disabled = roundsOffset + ROUNDS_PAGE >= counts.total;
    if (!rounds.length) { $("table-rounds").replaceChildren(el("span", { class: "muted small", text: "No stored rounds." })); return; }
    $("table-rounds").replaceChildren(table(["Row", "Round ID", "Multiplier", "Source", "Finished", "Added (UTC)", ""], rounds.map((r) => [
      String(r.id), r.round_id || "-", `${fmt(r.multiplier)}x`, r.source + (r.verified ? " ✓ verified" : ""), r.played_at ? localTime(r.played_at) : "-",
      r.created_at.replace("T", " ").replace("+00:00", ""),
      el("button", { type: "button", class: "danger", text: "Delete", "aria-label": `Delete round ${r.id}`, onclick: async () => {
        try { await api("DELETE", `/api/rounds/${r.id}`); await afterDataChange(); } catch (e) { toast(e.message, "error"); }
      } }),
    ])));
  } catch (e) { toast(e.message, "error"); }
}

async function downloadReport() {
  const params = new URLSearchParams({ threshold: $("f-threshold").value || "2" });
  if ($("f-source").value) params.set("source", $("f-source").value);
  await busy($("btn-report"), async () => {
    const res = await fetch(`/api/report.md?${params}`);
    if (!res.ok) { const d = await res.json().catch(() => ({})); throw new Error(d.detail || "Report failed."); }
    const blob = await res.blob();
    const a = el("a", { href: URL.createObjectURL(blob), download: "epic_rocket_report.md" });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    toast("Report downloaded.", "ok");
  });
}

// ------------------------------------------------------------ data input
function parsePasted(text) {
  const tokens = text.split(/[\s,;]+/).map((t) => t.trim()).filter(Boolean);
  const out = [];
  const bad = [];
  for (const t of tokens) {
    const v = Number(t.replace(/x$/i, ""));
    if (!Number.isFinite(v) || v < 1 || v > 1e6) bad.push(t); else out.push(v);
  }
  return { out, bad };
}

async function afterDataChange() {
  await refreshCounts();
  roundsOffset = 0;
  await Promise.all([loadAnalysis(), loadRounds(), loadEstimate()]);
}

async function addPasted() {
  const { out, bad } = parsePasted($("paste-input").value);
  if (bad.length) { toast(`Not valid multipliers (must be numbers >= 1): ${bad.slice(0, 5).join(", ")}${bad.length > 5 ? "..." : ""}`, "error"); return; }
  if (!out.length) { toast("Enter at least one multiplier.", "error"); return; }
  await busy($("btn-add"), async () => {
    const r = await api("POST", "/api/rounds", { multipliers: out, source: "manual" });
    $("paste-input").value = "";
    toast(`Added ${r.added} rounds.`, "ok");
    await afterDataChange();
  });
}

function importFile(file) {
  if (!file) return;
  if (file.size > 5_000_000) { toast("File is larger than 5 MB.", "error"); return; }
  const reader = new FileReader();
  reader.onload = async () => {
    try {
      const r = await api("POST", "/api/rounds/import-csv", { text: String(reader.result) });
      toast(`Imported ${r.added.toLocaleString()} rounds from ${file.name}.`, "ok");
      await afterDataChange();
    } catch (e) { toast(e.message, "error"); }
    finally { $("csv-file").value = ""; }
  };
  reader.onerror = () => toast("Could not read the file.", "error");
  reader.readAsText(file);
}

async function addSynthetic() {
  const count = Number($("syn-count").value);
  const edge = Number($("syn-edge").value);
  if (!(Number.isInteger(count) && count >= 1 && count <= 100000)) { toast("Synthetic rounds must be 1 - 100,000.", "error"); return; }
  if (!(edge >= 0 && edge < 50)) { toast("House edge must be 0 - 49.9%.", "error"); return; }
  await busy($("btn-synthetic"), async () => {
    const r = await api("POST", "/api/rounds/synthetic", { count, house_edge: edge / 100 });
    toast(`Generated ${r.added.toLocaleString()} SYNTHETIC rounds (not real results).`, "ok");
    await afterDataChange();
  });
}

async function clearRounds(source) {
  const what = source ? `all ${source} rounds` : "ALL stored rounds";
  if (!confirm(`Delete ${what}? This cannot be undone.`)) return;
  const btn = source ? $("btn-clear-syn") : $("btn-clear-all");
  await busy(btn, async () => {
    const q = new URLSearchParams({ confirm: "true" });
    if (source) q.set("source", source);
    const r = await api("DELETE", `/api/rounds?${q}`);
    toast(`Deleted ${r.deleted.toLocaleString()} rounds.`, "ok");
    await afterDataChange();
  });
}

async function saveSettings() {
  const cfg = withConfig((c) => c);
  if (!cfg) return;
  await busy($("btn-save-settings"), async () => {
    await api("PUT", "/api/settings", { ...cfg.strategy, simulations: cfg.simulations, source: cfg.source, house_edge: cfg.house_edge });
    toast("Settings saved.", "ok");
  });
}

// -------------------------------------------------------- next-round estimate
const MODEL_LABELS = {
  historical_all: "Historical frequency (baseline)", theoretical: "Theoretical model (baseline)",
  recent_window: "Recent window", streak_conditional: "Streak-conditional", volatility_conditional: "Volatility-conditional",
};
const fmtX = (v) => (v === null || v === undefined ? "-" : `${v >= 100 ? fmt(v, 0) : fmt(v, 2)}x`);
const roundName = (r) => (r ? (r.round_id ? `#${r.round_id}` : `row ${r.id} (no round ID)`) : "-");
const localTime = (iso) => (iso ? new Date(iso).toLocaleString() : "");
let estState = { current: null, backtest: null, history: [], live: null };

async function loadEstimate() {
  const body = $("est-body");
  body.classList.add("loading");
  try {
    const cur = await api("GET", "/api/estimate/current");
    if (!cur.available) {
      $("est-empty-text").textContent = `${cur.message} Available: ${cur.rounds_available}. Record rounds above, or add/import history in the sidebar.`;
      $("est-empty").classList.remove("hidden"); body.classList.add("hidden"); estState.current = null; return;
    }
    $("est-empty").classList.add("hidden");
    body.classList.remove("hidden");
    const [bt, hist, ev] = await Promise.all([
      api("GET", "/api/estimate/backtest"), api("GET", "/api/estimate/history?limit=200"), api("GET", "/api/estimate/evaluation"),
    ]);
    estState = { current: cur, backtest: bt, history: hist.history, live: ev.live, counts: hist.counts };
    renderEstimate();
  } catch (e) { toast(e.message, "error"); }
  finally { body.classList.remove("loading"); }
}

function renderEstimate() {
  const c = estState.current;
  const live = estState.live;
  const latest = c.latest_round;
  $("est-latest").textContent = latest ? fmtX(latest.multiplier) : "-";
  $("est-latest-sub").textContent = latest ? `${roundName(latest)}${latest.played_at ? " · " + localTime(latest.played_at) : ""}` : "";
  const [lo80, hi80] = c.intervals["80"];
  $("est-range").textContent = `${fmtX(lo80)} - ${fmtX(hi80)}`;
  $("est-range-sub").textContent = `median ${fmtX(c.median)} · ${c.calibrated ? `calibrated on ${c.calibration_rounds} out-of-sample rounds` : "nominal (not yet calibrated)"}`;
  $("est-p2").textContent = pct(c.p_at_least["2"], 1);
  $("est-p2-sub").textContent = `break-even for 2x is 50.0% · model: ${MODEL_LABELS[c.primary_model]}`;
  const [lo90, hi90] = c.intervals["90"];
  $("est-unc").textContent = `${fmtX(lo90)} - ${fmtX(hi90)}`;
  $("est-unc-sub").textContent = `entropy ${fmt(c.uncertainty.entropy_nats, 2)} of max ${fmt(c.uncertainty.max_entropy_nats, 2)} nats · ${c.n_history.toLocaleString()} rounds`;
  if (live && live.n) {
    const cov = live.primary.coverage_calibrated_80;
    const d = live.primary_vs_baseline_log_loss;
    $("est-acc").textContent = pct(cov, 0);
    $("est-acc-sub").textContent = `${live.n} scored estimates (target 80%) · log loss vs baseline ${d.mean_diff === null ? "-" : signed(d.mean_diff, 3)}`;
  } else {
    $("est-acc").textContent = "-";
    $("est-acc-sub").textContent = "no scored estimates yet";
  }
  $("est-verdict-text").textContent = `${c.label} ${c.verdict.text}`;
  $("est-verdict").classList.toggle("warn", c.verdict.status === "possible_structure");
  $("est-synthetic").classList.toggle("hidden", !c.includes_synthetic);
  $("est-synthetic-text").textContent = c.includes_synthetic
    ? `This estimate is built from history that includes ${c.includes_synthetic.toLocaleString()} synthetic (model-generated) rounds. Exclude them in Engine settings to use real rounds only.` : "";

  renderEstDist(c);
  renderReach(c);
  renderAvsE();
  renderEstHistory();
  renderEvaluation();
  $("est-models").replaceChildren(...Object.entries(c.models).map(([m, info]) =>
    el("li", {}, [el("strong", { text: `${MODEL_LABELS[m]}${m === c.primary_model ? " (primary)" : ""}: ` }), info.description])));
  const st = c.state;
  kv($("est-state"), [
    ["Rounds used", st.rounds.toLocaleString()],
    ["Current streak", st.streak ? `${st.streak.length} ${st.streak.side} ${fmt(st.streak.threshold)}x` : "-"],
    ["Times this streak state occurred", st.streak ? st.streak.state_rounds_seen.toLocaleString() : "-"],
    ["Recent volatility (20 rds)", st.recent_volatility === null ? "-" : fmt(st.recent_volatility, 3)],
    ["Volatility regime", st.volatility_regime || "-"],
    ["Primary model reason", c.primary_reason],
  ]);
}

function renderEstDist(c) {
  const theo = c.models.theoretical.buckets;
  const hist = c.models.historical_all.buckets;
  const prim = c.buckets;
  const showHist = c.primary_model !== "historical_all";
  const sets = [{ label: `Estimate (${MODEL_LABELS[c.primary_model]})`, data: prim.map((b) => b.prob * 100), backgroundColor: C.s1 }];
  if (showHist) sets.push({ label: "Historical frequency", data: hist.map((b) => b.prob * 100), backgroundColor: C.s3 });
  sets.push({ label: `Theoretical model (${pct(c.config.house_edge, 1)} edge)`, data: theo.map((b) => b.prob * 100), backgroundColor: C.s2 });
  legend($("legend-est-dist"), sets.map((s) => ({ color: s.backgroundColor, label: s.label })));
  $("est-dist-sub").textContent = `${c.n_history.toLocaleString()} rounds`;
  draw("estDist", $("chart-est-dist"), {
    type: "bar",
    data: { labels: prim.map((b) => b.label), datasets: sets.map((s) => ({ ...s, borderRadius: 3, categoryPercentage: 0.8, barPercentage: 0.9 })) },
    options: { responsive: true, maintainAspectRatio: false, interaction: { mode: "index", intersect: false },
      scales: { x: axis({ grid: { display: false } }), y: axis({ beginAtZero: true, ticks: { color: C.text2, callback: (v) => `${v}%` } }) },
      plugins: { tooltip: { callbacks: { label: (x) => ` ${x.dataset.label}: ${fmt(x.parsed.y, 2)}%` } } } },
  });
  $("table-est-dist").replaceChildren(table(["Range", ...sets.map((s) => s.label)],
    prim.map((b, i) => [b.label, ...sets.map((s) => `${fmt(s.data[i], 2)}%`)])));
}

function renderReach(c) {
  const hist = c.models.historical_all.p_at_least;
  const theo = c.models.theoretical.p_at_least;
  $("table-est-reach").replaceChildren(table(["Target", "Estimate", "Historical", "Theoretical", "Break-even"],
    Object.keys(c.p_at_least).map((t) => [`${t}x`, pct(c.p_at_least[t], 2), pct(hist[t], 2), pct(theo[t], 2), pct(1 / Number(t), 2)])));
}

function renderAvsE() {
  const mode = $("avse-mode").value;
  let pts;
  if (mode === "live") {
    pts = estState.history.slice().reverse().map((h) => ({
      label: h.round && h.round.round_id ? `#${h.round.round_id}` : `row ${h.round ? h.round.id : "?"}`,
      actual: h.actual, median: h.estimate.median, lo: h.estimate.intervals["80"][0], hi: h.estimate.intervals["80"][1], inside: h.inside_80,
    }));
  } else {
    pts = (estState.backtest ? estState.backtest.series : []).map((s) => ({
      label: `${s.index}`, actual: s.actual, median: s.median, lo: s.lo80, hi: s.hi80, inside: s.actual >= s.lo80 && s.actual <= s.hi80,
    }));
  }
  if (!pts.length) {
    if (charts.avse) { charts.avse.destroy(); delete charts.avse; }
    $("box-avse").replaceChildren(el("div", { class: "empty", text: mode === "live"
      ? "No scored estimates yet. Each time you record a completed round, the estimate shown before it is scored here."
      : "Not enough history for a walk-forward backtest (needs more rounds than the minimum training size)." }));
    $("legend-avse").replaceChildren();
    return;
  }
  const inside = pts.filter((p) => p.inside).length;
  legend($("legend-avse"), [
    { color: alpha(C.s1, 0.3), label: "Estimated 80% range" }, { color: C.s1, label: "Estimated median", line: true },
    { color: C.s2, label: `Actual (inside range ${inside}/${pts.length} = ${pct(inside / pts.length, 0)})` },
  ]);
  draw("avse", ensureCanvas("box-avse"), {
    type: "line",
    data: { labels: pts.map((p) => p.label), datasets: [
      { label: "80% low", data: pts.map((p) => p.lo), borderWidth: 0, pointRadius: 0, fill: false },
      { label: "80% high", data: pts.map((p) => p.hi), borderWidth: 0, pointRadius: 0, fill: "-1", backgroundColor: alpha(C.s1, 0.22) },
      { label: "Estimated median", data: pts.map((p) => p.median), borderColor: C.s1, borderWidth: 2, pointRadius: 0, pointHoverRadius: 4 },
      { label: "Actual", data: pts.map((p) => p.actual), showLine: false, pointRadius: pts.length > 120 ? 3 : 4, pointHoverRadius: 6,
        pointBackgroundColor: C.s2, pointBorderColor: C.surface, pointBorderWidth: 1.5 },
    ] },
    options: { responsive: true, maintainAspectRatio: false, interaction: { mode: "index", intersect: false },
      scales: { x: axis({ title: { display: true, text: mode === "live" ? "Round" : "Round # (walk-forward)", color: C.text2 }, ticks: { maxTicksLimit: 12, color: C.text2 }, grid: { display: false } }),
        y: axis({ type: "logarithmic", min: 1, title: { display: true, text: "Multiplier (x, log)", color: C.text2 },
          ticks: { color: C.text2, callback: (v) => ([1, 2, 5, 10, 20, 50, 100, 1000].includes(v) ? `${v}x` : "") } }) },
      plugins: { tooltip: { callbacks: {
        title: (it) => `Round ${it[0].label}`,
        label: (x) => ` ${x.dataset.label}: ${fmtX(x.parsed.y)}`,
        afterBody: (it) => (pts[it[0].dataIndex].inside ? "Actual inside the 80% range" : "Actual outside the 80% range"),
      } } } },
  });
}

function renderEstHistory() {
  const h = estState.history;
  const counts = estState.counts || {};
  $("est-hist-sub").textContent = `${counts.resolved || 0} scored · ${counts.void || 0} voided (history changed before the next round)`;
  if (!h.length) {
    $("table-est-hist").replaceChildren(el("span", { class: "muted small", text: "No scored estimates yet. Record the next completed round to score the current estimate." }));
    return;
  }
  $("table-est-hist").replaceChildren(table(
    ["Round", "Finished", "Actual", "Est. median", "Est. 80% range", "Inside 80%", "PIT", "Log loss vs baseline"],
    h.slice(0, 50).map((r) => [roundName(r.round), localTime(r.round && (r.round.played_at || r.round.created_at)),
      fmtX(r.actual), fmtX(r.estimate.median), `${fmtX(r.estimate.intervals["80"][0])} - ${fmtX(r.estimate.intervals["80"][1])}`,
      el("span", { class: "status-tag", text: r.inside_80 ? "✓ inside" : "✗ outside" }), fmt(r.pit, 3), signed(r.log_loss_vs_baseline, 3)])));
}

function renderEvaluation() {
  const mode = $("eval-mode").value;
  const c = estState.current;
  const bt = estState.backtest;
  const live = estState.live;
  let models, comps, n, pitHist, primary;
  if (mode === "backtest") {
    if (!bt) return;
    models = bt.models; n = bt.n_evaluated; primary = bt.primary_model;
    comps = Object.fromEntries(Object.entries(bt.models).map(([m, v]) => [m, v.vs_baseline_log_loss]));
    pitHist = bt.models[primary] && bt.models[primary].pit_histogram;
    $("eval-sub").textContent = `Walk-forward: ${n.toLocaleString()} rounds evaluated (from round ${bt.eval_start_round}), each forecast built only from earlier rounds. ${bt.primary_reason}`;
    $("eval-method").replaceChildren(...bt.method.map((x) => el("li", { text: x })));
  } else {
    n = live ? live.n : 0; primary = c.primary_model;
    models = live && live.n ? live.models : {};
    comps = live && live.n ? live.models_vs_baseline_log_loss : {};
    pitHist = live && live.n ? live.primary.pit_histogram : null;
    $("eval-sub").textContent = n ? `Live record: ${n} estimates, each stored before its result was entered.` : "No live estimates scored yet.";
    $("eval-method").replaceChildren(el("li", { text: "Each live estimate was saved before you entered the result it is scored against, so this record cannot contain look-ahead." }),
      el("li", { text: "A small live record is noisy. Compare models only after a few hundred rounds." }));
  }
  const rows = Object.keys(MODEL_LABELS).filter((m) => models[m] && models[m].n).map((m) => {
    const v = models[m];
    const cmp = comps[m];
    const dz = cmp && cmp.mean_diff !== null && cmp.mean_diff !== undefined
      ? `${signed(cmp.mean_diff, 4)}${cmp.z === null ? "" : ` (z ${fmt(cmp.z, 1)})`}` : "baseline";
    return [`${MODEL_LABELS[m]}${m === primary ? " ★" : ""}`, v.n.toLocaleString(), fmt(v.log_loss, 4), dz, fmt(v.rps, 4),
      fmt(v.brier_2x, 4), pct(v.top_bucket_hit, 1), pct(v.coverage_raw_80, 1), v.coverage_calibrated_80 === null ? "-" : pct(v.coverage_calibrated_80, 1)];
  });
  $("table-eval").replaceChildren(rows.length ? table(
    ["Model", "Rounds", "Log loss", "Δ log loss vs baseline", "RPS", "Brier (2x)", "Top-range hit", "80% cov. nominal", "80% cov. calibrated"], rows)
    : el("span", { class: "muted small", text: "Nothing to evaluate yet." }));
  if (!pitHist || !n) {
    if (charts.pit) { charts.pit.destroy(); delete charts.pit; }
    $("box-pit").replaceChildren(el("div", { class: "empty", text: "Not enough evaluated rounds." }));
    $("legend-pit").replaceChildren();
    return;
  }
  legend($("legend-pit"), [{ color: C.s1, label: `PIT share (${MODEL_LABELS[primary]})` }, { color: C.s2, label: "Perfect calibration (10%)", line: true, dashed: true }]);
  const labels = pitHist.map((_, i) => `${i * 10}-${i * 10 + 10}%`);
  draw("pit", ensureCanvas("box-pit"), {
    type: "bar",
    data: { labels, datasets: [
      { type: "line", label: "Perfect calibration", data: labels.map(() => 10), borderColor: C.s2, borderDash: [5, 4], borderWidth: 1.5, pointRadius: 0 },
      { label: "PIT share", data: pitHist.map((v) => v * 100), backgroundColor: C.s1, borderRadius: 3, hoverBackgroundColor: alpha(C.s1, 0.75) },
    ] },
    options: { responsive: true, maintainAspectRatio: false,
      scales: { x: axis({ title: { display: true, text: "PIT decile", color: C.text2 }, grid: { display: false } }),
        y: axis({ beginAtZero: true, ticks: { color: C.text2, callback: (v) => `${v}%` } }) },
      plugins: { tooltip: { callbacks: { label: (x) => ` ${x.dataset.label}: ${fmt(x.parsed.y, 1)}%` } } } },
  });
}

async function recordLiveRound(ev) {
  ev.preventDefault();
  $("live-error").textContent = "";
  ["live-mult", "live-id", "live-time"].forEach((id) => $(id).classList.remove("invalid"));
  const mult = Number($("live-mult").value);
  const rid = $("live-id").value.trim();
  const t = $("live-time").value;
  const fail = (id, msg) => { $(id).classList.add("invalid"); $(id).focus(); $("live-error").textContent = msg; };
  if ($("live-mult").value.trim() === "" || !Number.isFinite(mult) || mult < 1 || mult > 1e6) return fail("live-mult", "Enter the final multiplier: a number of at least 1.00.");
  if (rid && !/^[A-Za-z0-9_\-:#.]{1,64}$/.test(rid)) return fail("live-id", "Round ID: 1-64 letters, digits or _ - : # .");
  const body = { multiplier: mult };
  if (rid) body.round_id = rid;
  if (t) {
    const d = new Date(t);
    if (Number.isNaN(d.getTime())) return fail("live-time", "Invalid date/time.");
    body.played_at = d.toISOString();
  }
  await busy($("btn-live"), async () => {
    const r = await api("POST", "/api/live/round", body);
    $("live-mult").value = ""; $("live-id").value = ""; $("live-time").value = "";
    const res = r.resolved_estimate;
    if (res) {
      const [lo, hi] = res.estimate.intervals["80"];
      toast(`Recorded ${fmtX(r.round.multiplier)}. The estimate shown before it (80% range ${fmtX(lo)} - ${fmtX(hi)}) was ${res.primary.inside_80 ? "inside ✓" : "outside ✗"}.`, res.primary.inside_80 ? "ok" : "info");
    } else if (r.voided_estimate) {
      toast(`Recorded ${fmtX(r.round.multiplier)}. ${r.voided_estimate}`, "info");
    } else {
      toast(`Recorded ${fmtX(r.round.multiplier)}.${r.message ? " " + r.message : ""}`, "ok");
    }
    await refreshCounts();
    await Promise.all([loadEstimate(), loadAnalysis()]);
    $("live-mult").focus();
  });
}

async function loadEngineConfig() {
  const c = await api("GET", "/api/estimate/config");
  $("eng-edge").value = +(c.house_edge * 100).toFixed(2);
  $("eng-window").value = c.recent_window;
  $("eng-thr").value = c.streak_threshold;
  $("eng-steps").value = c.max_eval_steps;
  $("eng-train").value = c.min_train;
  $("eng-syn").value = String(c.include_synthetic);
}

async function saveEngineConfig(ev) {
  ev.preventDefault();
  $("engine-error").textContent = "";
  const v = {
    house_edge: Number($("eng-edge").value) / 100, recent_window: Number($("eng-window").value),
    streak_threshold: Number($("eng-thr").value), max_eval_steps: Number($("eng-steps").value),
    min_train: Number($("eng-train").value), include_synthetic: $("eng-syn").value === "true",
  };
  const checks = [
    [v.house_edge >= 0 && v.house_edge < 0.5, "House edge must be 0 - 49.9%."],
    [Number.isInteger(v.recent_window) && v.recent_window >= 10 && v.recent_window <= 10000, "Recent window must be a whole number from 10 to 10,000."],
    [v.streak_threshold >= 1.01 && v.streak_threshold <= 1000, "Streak threshold must be 1.01 - 1000."],
    [Number.isInteger(v.max_eval_steps) && v.max_eval_steps >= 100 && v.max_eval_steps <= 20000, "Rounds evaluated must be 100 - 20,000."],
    [Number.isInteger(v.min_train) && v.min_train >= 10 && v.min_train <= 10000, "Minimum training rounds must be 10 - 10,000."],
  ];
  const bad = checks.find(([ok]) => !ok);
  if (bad) { $("engine-error").textContent = bad[1]; return; }
  await busy($("btn-engine"), async () => {
    await api("PUT", "/api/estimate/config", v);
    toast("Engine settings saved; estimate rebuilt.", "ok");
    await loadEstimate();
  });
}

async function refreshEstimateNow() {
  await busy($("btn-est-refresh"), async () => {
    await api("POST", "/api/estimate/refresh");
    await loadEstimate();
    toast("Estimate recomputed.", "ok");
  });
}

async function clearEstimateRecord() {
  if (!confirm("Delete all stored estimates and their live evaluation record? Rounds are kept.")) return;
  await busy($("btn-est-clear"), async () => {
    const r = await api("DELETE", "/api/estimate/records?confirm=true");
    toast(`Deleted ${r.deleted} estimate records.`, "ok");
    await loadEstimate();
  });
}

// ------------------------------------------------------------- telegram account & game-data source
// The Telegram account (identity) and the game-data source are separate and shown separately.
const TG_ERRORS = {
  // Log In with Telegram (OpenID Connect)
  oidc_not_configured: "Log In with Telegram is not configured on this server.",
  access_denied: "The Telegram login was cancelled.",
  provider_error: "Telegram returned an error for this login. Please try again.",
  bad_state: "The login attempt expired or was started in another browser. Please try again.",
  token_exchange_failed: "The login could not be completed with Telegram. Please try again.",
  bad_id_token: "Telegram's identity token could not be verified, so you were not connected.",
  missing_claims: "Telegram's identity token did not contain your account ID.",
  // legacy widget
  legacy_disabled: "The legacy Telegram Login Widget is disabled on this server.",
  not_configured: "Telegram login is not configured on this server.",
  missing_fields: "The Telegram login data was incomplete.",
  invalid_format: "The Telegram login data was malformed.",
  bad_hash: "The Telegram login signature was invalid, so you were not connected.",
  expired: "The Telegram login expired. Please connect again.",
  future_date: "The Telegram login timestamp was in the future. Check this computer's clock.",
  replayed: "That Telegram login was already used. Please connect again.",
};
// Only the two "receiving_*" states mean that authorised game data is actually arriving.
const SYNC_STATES = {
  not_available: ["✗", "No game-data source", "tag-muted", "none"],
  awaiting_data: ["…", "Feed configured – no data yet", "tag-warn", "no data yet"],
  stale: ["…", "Feed silent – not receiving", "tag-warn", "not receiving"],
  error: ["✗", "Feed error – not receiving", "tag-bad", "error"],
  receiving_unverified: ["!", "Receiving – unverified", "tag-warn", "unverified feed"],
  receiving_verified: ["✓", "Receiving – signature verified", "tag-good", "verified feed"],
};
const METHOD_LABEL = { oidc: "Log In with Telegram (OpenID Connect)", legacy_widget: "Legacy Telegram Login Widget" };
let tg = null;
let gameData = null;

function tagEl(container, [icon, label, cls]) {
  container.className = `status-tag ${cls}`;
  container.textContent = `${icon} ${label}`;
}

async function apiTg(method, path, body) {
  if (!tg || !tg.csrf_token) throw new Error("Log in with Telegram first.");
  const opts = { method, headers: { "X-CSRF-Token": tg.csrf_token, "Content-Type": "application/json" }, credentials: "same-origin" };
  if (body !== undefined) opts.body = JSON.stringify(body);
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) { const e = new Error(typeof data.detail === "string" ? data.detail : `Request failed (${res.status})`); e.status = res.status; throw e; }
  return data;
}

async function loadTelegram() {
  await Promise.all([
    (async () => {
      try { tg = await api("GET", "/api/telegram/status"); renderTelegram(); }
      catch (e) { $("pill-telegram-state").textContent = "unavailable"; toast(e.message, "error"); }
    })(),
    loadGameData(),
  ]);
}

async function loadGameData() {
  try {
    gameData = await api("GET", "/api/game-data/status");
    renderSync(gameData);
    loadSyncRuns();
  } catch (e) { $("pill-gamedata-state").textContent = "unavailable"; toast(e.message, "error"); }
}

function renderTelegram() {
  const A = tg.auth;
  const method = A.method;
  $("pill-telegram-state").textContent = !method ? "not configured" : tg.connected ? `logged in${tg.user.username ? " @" + tg.user.username : ""}` : "not logged in";
  $("tg-not-configured").classList.toggle("hidden", !!method);
  $("tg-login").classList.toggle("hidden", method !== "oidc" || tg.connected);
  $("tg-legacy").classList.toggle("hidden", method !== "legacy_widget" || tg.connected);
  $("tg-connected").classList.toggle("hidden", !tg.connected);
  tagEl($("tg-state"), tg.connected ? ["●", "Logged in (identity only)", "tag-good"] : method ? ["○", "Not logged in", "tag-muted"] : ["✗", "Not configured", "tag-muted"]);
  const problems = [...A.oidc.problems, ...(A.legacy_widget.enabled ? A.legacy_widget.problems.map((p) => `Legacy widget: ${p}`) : [])];
  $("tg-problems").replaceChildren(...problems.map((p) => el("li", { text: p })));
  if (method === "legacy_widget" && !tg.connected) { $("tg-legacy-note").textContent = A.legacy_widget.note; injectWidget(A.legacy_widget); }
  if (tg.connected) {
    const u = tg.user;
    $("tg-name").textContent = [u.first_name, u.last_name].filter(Boolean).join(" ");
    $("tg-username").textContent = u.username ? `@${u.username} · Telegram ID ${u.id}` : `Telegram ID ${u.id}`;
    if (u.photo_url && u.photo_url.startsWith("https://")) { $("tg-photo").src = u.photo_url; $("tg-photo").classList.remove("hidden"); }
    else $("tg-photo").classList.add("hidden");
    kv($("tg-session-kv"), [
      ["Logged in since", new Date(u.connected_at * 1000).toLocaleString()],
      ["Session expires", new Date(u.session_expires_at * 1000).toLocaleString()],
      ["Login method", METHOD_LABEL[u.auth_method] || u.auth_method],
      ["Game data access", "none – login is identity only"],
    ]);
  }
  const m = tg.mini_app;
  $("mini-methods").replaceChildren(table(["How", "Note"], m.open_methods.map((o) => [o.method, o.note])));
  $("mini-findings").replaceChildren(...m.access_findings.map((x) => el("li", { text: x })));
  $("client-summary").textContent = m.separate_client.summary;
  $("client-reqs").replaceChildren(...m.separate_client.requirements.map((x) => el("li", { text: x })));
  $("client-why").textContent = m.separate_client.why_not;
}

function injectWidget(L) {
  const box = $("tg-widget");
  if (box.querySelector("script, iframe") || !L.widget_script) return;
  const s = document.createElement("script");
  s.async = true;
  s.src = L.widget_script;
  s.setAttribute("data-telegram-login", L.bot_username);
  s.setAttribute("data-size", "large");
  s.setAttribute("data-radius", "8");
  s.setAttribute("data-userpic", "false");
  s.setAttribute("data-auth-url", `${window.location.origin}${L.callback_path}`);
  s.onload = () => { $("tg-widget-note").textContent = "Press the button, then confirm the login in Telegram."; };
  s.onerror = () => { $("tg-widget-note").textContent = "Could not load the Telegram widget from telegram.org. Check your network connection or ad blocker."; };
  box.append(s);
}

function renderSync(st) {
  const tag = SYNC_STATES[st.state] || ["?", st.state, "tag-muted", st.state];
  tagEl($("sync-state"), tag);
  $("pill-gamedata-state").textContent = tag[3];
  $("sync-text").textContent = st.text;
  const last = st.last_run;
  kv($("sync-kv"), [
    ["Authorised feed", st.feed_configured ? st.feed_host : "not configured"],
    ["Signature check", st.signature_required ? "required (HMAC-SHA256)" : "off – rounds stay unverified"],
    ["Automatic polling", !st.feed_configured ? "off (no feed)" : st.poll_seconds ? `every ${st.poll_seconds}s${st.polling_active ? "" : " (not running)"}` : "off (manual sync)"],
    ["Last sync", last ? `${localTime(last.finished_at)} · ${last.status === "ok" ? "✓ ok" : "✗ error"}` : "never"],
    ["Last data received", st.last_data_at ? localTime(st.last_data_at) : "never"],
    ["Feed rounds stored", `${st.feed_rounds.toLocaleString()} (${st.verified_rounds.toLocaleString()} verified)`],
  ]);
  $("btn-sync").disabled = !st.feed_configured;
  $("sync-hint").textContent = last && last.status !== "ok" ? `Last error: ${last.error}`
    : !st.feed_configured ? `There is nothing to synchronise: Epic Gift publishes no results API, and no operator-authorised feed (EPIC_FEED_URL) is configured. ${st.feed_problems.join(" ")} Enter rounds on the Next-round estimate tab or import a CSV.`
    : "Every new round is scored against the pending estimate and triggers a new estimate.";
  const r = st.latest_round;
  if (r) kv($("sync-latest"), [["Round ID", r.round_id], ["Multiplier", fmtX(r.multiplier)], ["Finished", localTime(r.played_at)], ["Verified", r.verified ? "✓ feed signature verified" : "✗ not verified"]]);
  else $("sync-latest").replaceChildren(el("span", { class: "muted small", text: "None yet." }));
}

async function loadSyncRuns() {
  try {
    const { runs } = await api("GET", "/api/game-data/runs?limit=20");
    if (!runs.length) { $("sync-runs").replaceChildren(el("span", { class: "muted small", text: "No synchronisation yet." })); return; }
    $("sync-runs").replaceChildren(table(["#", "Trigger", "Finished", "Status", "Fetched", "New", "Bulk", "Skipped", "Estimates scored", "Verified", "Error"],
      runs.map((r) => [String(r.id), r.trigger, localTime(r.finished_at), r.status === "ok" ? "✓ ok" : "✗ error", String(r.fetched), String(r.new_rounds),
        String(r.bulk_rounds), String(r.skipped), String(r.estimates_scored), r.verified ? "✓" : "✗", r.error || ""])));
  } catch (e) { toast(e.message, "error"); }
}

async function syncNow() {
  await busy($("btn-sync"), async () => {
    const res = await fetch("/api/game-data/sync", { method: "POST", headers: { "X-Epic-Action": "sync" }, credentials: "same-origin" });
    const r = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(typeof r.detail === "string" ? r.detail : `Request failed (${res.status})`);
    const run = r.run;
    if (run.status === "ok") toast(`Sync finished: ${run.new_rounds} new rounds${run.skipped ? `, ${run.skipped} out of order skipped` : ""}, ${run.estimates_scored} estimates scored.`, "ok");
    else toast(`Sync failed: ${run.error}`, "error");
    gameData = r.status;
    renderSync(r.status);
    loadSyncRuns();
    if (run.new_rounds) await afterDataChange();
  });
  $("btn-sync").disabled = !(gameData && gameData.feed_configured);
}

async function disconnectTelegram() {
  const forget = $("tg-forget").checked;
  if (!confirm(forget ? "Log out of Telegram and delete your stored profile from this server?" : "Log out of Telegram on EPIC ROCKET AI?")) return;
  await busy($("btn-tg-disconnect"), async () => {
    await apiTg("POST", "/api/telegram/disconnect", { forget_profile: forget });
    toast(forget ? "Logged out and profile deleted." : "Logged out of Telegram.", "ok");
    $("tg-forget").checked = false;
    await loadTelegram();
  });
}

function handleTelegramRedirect() {
  const q = new URLSearchParams(window.location.search);
  const t = q.get("telegram");
  if (!t) return false;
  if (t === "connected") toast("Logged in with Telegram. This identifies you only; it does not connect any game data.", "ok");
  else toast(TG_ERRORS[q.get("code")] || "Telegram login failed.", "error");
  window.history.replaceState(null, "", window.location.pathname);
  return true;
}

// ------------------------------------------------------------------ tabs
function selectTab(name) {
  for (const t of ["estimate", "analysis", "sim", "compare", "reports", "telegram"]) {
    const on = t === name;
    $(`tab-${t}`).setAttribute("aria-selected", String(on));
    $(`panel-${t}`).classList.toggle("hidden", !on);
  }
  if (name === "reports") { loadRuns(); loadRounds(); }
  if (name === "telegram") loadTelegram();
  Object.values(charts).forEach((c) => c.resize());
}

// ------------------------------------------------------------------ wire
function wire() {
  for (const t of ["estimate", "analysis", "sim", "compare", "reports", "telegram"]) $(`tab-${t}`).addEventListener("click", () => selectTab(t));
  $("pill-telegram").addEventListener("click", () => selectTab("telegram"));
  $("pill-gamedata").addEventListener("click", () => selectTab("telegram"));
  $("btn-tg-disconnect").addEventListener("click", disconnectTelegram);
  $("btn-sync").addEventListener("click", syncNow);
  $("btn-sync-refresh").addEventListener("click", loadTelegram);
  $("live-form").addEventListener("submit", recordLiveRound);
  $("engine-form").addEventListener("submit", saveEngineConfig);
  $("btn-est-refresh").addEventListener("click", refreshEstimateNow);
  $("btn-est-clear").addEventListener("click", clearEstimateRecord);
  $("avse-mode").addEventListener("change", renderAvsE);
  $("eval-mode").addEventListener("change", renderEvaluation);
  $("stake_mode").addEventListener("change", () => { syncFormVisibility(); updateConfigKpis(); });
  $("source").addEventListener("change", syncFormVisibility);
  $("stake_percent_range").addEventListener("input", () => { $("stake_percent").value = $("stake_percent_range").value; updateConfigKpis(); });
  $("stake_percent").addEventListener("input", () => { $("stake_percent_range").value = $("stake_percent").value; updateConfigKpis(); });
  ["starting_balance", "stake_amount", "target_multiplier", "house_edge"].forEach((id) => $(id).addEventListener("input", updateConfigKpis));
  $("btn-mc").addEventListener("click", runMonteCarlo);
  $("btn-backtest").addEventListener("click", runBacktest);
  $("btn-queue").addEventListener("click", addToQueue);
  $("btn-save-settings").addEventListener("click", saveSettings);
  $("btn-add").addEventListener("click", addPasted);
  $("csv-file").addEventListener("change", (e) => importFile(e.target.files[0]));
  $("btn-synthetic").addEventListener("click", addSynthetic);
  $("btn-clear-syn").addEventListener("click", () => clearRounds("synthetic"));
  $("btn-clear-all").addEventListener("click", () => clearRounds(null));
  $("btn-refresh").addEventListener("click", loadAnalysis);
  $("f-source").addEventListener("change", loadAnalysis);
  $("btn-compare").addEventListener("click", runCompare);
  $("btn-queue-clear").addEventListener("click", () => { queue = []; saveQueue(); });
  $("btn-report").addEventListener("click", downloadReport);
  $("btn-runs-refresh").addEventListener("click", loadRuns);
  $("btn-rounds-prev").addEventListener("click", () => { roundsOffset = Math.max(0, roundsOffset - ROUNDS_PAGE); loadRounds(); });
  $("btn-rounds-next").addEventListener("click", () => { roundsOffset += ROUNDS_PAGE; loadRounds(); });
}

async function init() {
  wire();
  renderQueue();
  try {
    fillForm(await api("GET", "/api/settings"));
    const ds = await api("GET", "/api/data-source");
    $("data-source-note").textContent = ds.notice;
    const fromTelegram = handleTelegramRedirect();
    await refreshCounts();
    await Promise.all([loadAnalysis(), loadEngineConfig(), loadEstimate(), loadTelegram()]);
    if (fromTelegram) selectTab("telegram");
  } catch (e) { toast(e.message, "error"); }
}

init();
