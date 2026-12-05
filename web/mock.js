// In-browser stand-in for the backend, used only when GET /api/twin is unavailable.
// It returns objects with the same shape as the real API so the rest of the page cannot tell.
import { parseTs, isoFromMs, fmtTs, fmtMW } from './util.js';

const ORIGIN = '2021-08-25T00:00:00';
const HORIZON = 168;
// id, name, lat, lon, design peak (MW), then trough and peak utilisation of the daily curve.
const ZONES = [
  ['COAST', 'Coast', 29.76, -95.37, 21000, 0.6, 0.945],
  ['EAST', 'East', 32.35, -95.3, 2700, 0.55, 0.84],
  ['FAR_WEST', 'Far West', 31.99, -102.08, 4800, 0.74, 0.83],
  ['NORTH', 'North', 33.91, -98.49, 1600, 0.52, 0.82],
  ['NORTH_C', 'North Central', 32.78, -96.8, 26000, 0.54, 0.89],
  ['SOUTHERN', 'Southern', 27.8, -97.4, 6400, 0.57, 0.85],
  ['SOUTH_C', 'South Central', 29.42, -98.49, 13500, 0.55, 0.85],
  ['WEST', 'West', 32.45, -99.73, 2100, 0.56, 0.83],
];
// Peak multiplier per forecast day: a short heat wave that tops out on day 3.
const HEAT = [1.0, 1.03, 1.07, 1.04, 0.99, 0.97, 0.99, 0.99];
const RANK = { ok: 0, warn: 1, blocked: 2 };
const round1 = (v) => Math.round(v * 10) / 10;
const round3 = (v) => Math.round(v * 1000) / 1000;

// Small seeded generator (mulberry32) so the mock looks the same on every reload.
function rng(seed) {
  return () => {
    seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function buildZone([id, name, lat, lon, peak, lo, hi], rand) {
  const t0 = parseTs(ORIGIN);
  const hours = [];
  for (let i = 0; i < HORIZON; i++) {
    const ms = t0 + (i + 1) * 3.6e6;
    const d = new Date(ms);
    const daily = 0.5 * (1 - Math.cos((2 * Math.PI * (d.getUTCHours() - 5)) / 24)); // 0 at 05:00, 1 at 17:00
    const heat = 1 + (HEAT[Math.floor((i + 1) / 24)] - 1) * (0.4 + 0.6 * daily);
    const weekend = d.getUTCDay() % 6 === 0 ? 0.96 : 1;
    const q50 = peak * (lo + (hi - lo) * daily ** 1.3) * heat * weekend * (1 + (rand() - 0.5) * 0.01);
    const width = 0.03 + 0.02 * (i / (HORIZON - 1)); // uncertainty grows with lead time
    hours.push({ ts: isoFromMs(ms), q10: round1(q50 * (1 - 0.9 * width)), q50: round1(q50), q90: round1(q50 * (1 + width)), flag: 'ok' });
  }
  const wape = 0.022 + rand() * 0.02;
  return {
    id, name, lat, lon,
    design_peak_mw: peak,
    hist_max_mw: Math.round(peak * 1.02),
    backtest: { wape: round3(wape), naive_wape: round3(wape * (1.8 + rand() * 0.5)), coverage80: round3(0.74 + rand() * 0.1) },
    status: 'ok',
    hours,
  };
}

// Recompute everything that is derived from the zone forecasts: flags, zone status,
// system totals and the critic. Used for the base twin and again after a what-if.
function finalize(twin) {
  const sys = twin.zones[0].hours.map((h) => ({ ts: h.ts, q10: 0, q50: 0, q90: 0 }));
  const reasons = [];
  const checks = [];
  let maxRatio = 0;
  for (const z of twin.zones) {
    let blocked = 0, ratio = 0, widest = 0;
    z.status = 'ok';
    z.hours.forEach((h, i) => {
      const r = h.q90 / z.design_peak_mw;
      h.flag = r > 1 ? 'blocked' : r > 0.95 ? 'warn' : 'ok';
      if (h.flag === 'blocked') blocked++;
      if (RANK[h.flag] > RANK[z.status]) z.status = h.flag;
      ratio = Math.max(ratio, r);
      if (h.q50 > 0) widest = Math.max(widest, (h.q90 - h.q10) / h.q50);
      sys[i].q10 += h.q10;
      sys[i].q50 += h.q50;
      sys[i].q90 += h.q90;
    });
    maxRatio = Math.max(maxRatio, ratio);
    if (blocked) reasons.push(`${z.id}: q90 exceeds design peak for ${blocked} hour${blocked === 1 ? '' : 's'}`);
    checks.push({ name: 'design_peak_headroom', status: z.status, zone: z.id, detail: `max q90 / design peak = ${ratio.toFixed(2)} (limit 1.00)` });
    checks.push({ name: 'uncertainty_width', status: 'ok', zone: z.id, detail: `max (q90-q10)/q50 = ${widest.toFixed(2)} (limit 0.35)` });
  }
  for (const h of sys) Object.assign(h, { q10: round1(h.q10), q50: round1(h.q50), q90: round1(h.q90) });
  const peak = sys.reduce((a, b) => (b.q90 > a.q90 ? b : a));
  twin.system = { hours: sys, peak_ts: peak.ts, peak_q90_mw: peak.q90 };

  const loading = Math.round(885 * maxRatio) / 10; // toy stand-in for the power-flow result
  const violations = loading > 90 ? [`line 3 loading ${loading.toFixed(1)}% > 90%`] : [];
  for (const v of violations) reasons.push(`Power flow: ${v}`);
  checks.push({ name: 'powerflow', status: violations.length ? 'blocked' : 'ok', zone: null, detail: `max line loading ${loading.toFixed(1)}% (limit 90%)` });
  twin.critic = {
    verdict: reasons.length ? 'BLOCKED_FOR_HUMAN' : 'APPROVED',
    reasons,
    checks,
    powerflow: {
      network: 'CIGRE MV benchmark (representative)',
      hour: peak.ts,
      converged: true,
      max_line_loading_pct: loading,
      min_vm_pu: 0.951,
      max_vm_pu: 1.03,
      violations,
    },
  };
  return twin;
}

// Contiguous runs of blocked hours in one zone, with the worst excess over the design peak.
function blockedRuns(zone) {
  const runs = [];
  let cur = null;
  zone.hours.forEach((h, i) => {
    if (h.flag !== 'blocked') { cur = null; return; }
    if (!cur) runs.push((cur = { a: i, b: i, over90: 0, over50: 0 }));
    cur.b = i;
    cur.over90 = Math.max(cur.over90, h.q90 - zone.design_peak_mw);
    cur.over50 = Math.max(cur.over50, h.q50 - zone.design_peak_mw);
  });
  return runs;
}

function draftPlan(twin) {
  const ref = twin.zones[0].hours;
  const ts = (i) => ref[Math.min(i, HORIZON - 1)].ts;
  const size = (mw) => Math.max(0, Math.ceil(mw / 10) * 10);
  const actions = [];

  // 1) Shift load out of the worst blocked windows into the following night.
  const runs = twin.zones.flatMap((z) => blockedRuns(z).map((run) => ({ ...run, zone: z })));
  for (const run of runs.sort((p, q) => q.over90 - p.over90).slice(0, 2)) {
    const len = run.b - run.a + 1;
    let to = run.b + 1;
    while (to < HORIZON - len - 1 && !ts(to).includes('T02:00')) to++;
    const mw90 = size(run.over90), mw50 = size(run.over50);
    actions.push({
      type: 'shift_load', zone: run.zone.id,
      start: ts(run.a), end: ts(run.b + 1), to_start: ts(to), to_end: ts(to + len),
      mw_q50: mw50, mw_q90: mw90,
      rationale: `q90 exceeds the design peak by ${fmtMW(run.over90)} MW; shifting ${fmtMW(mw90)} MW covers the q90, ${fmtMW(mw50)} MW covers the median.`,
    });
  }

  // 2) Add short-term capacity where the margin is thin but nothing is blocked.
  const thin = twin.zones.filter((z) => z.status === 'warn')
    .map((z) => ({ z, at: z.hours.reduce((best, h, i) => (h.q90 > z.hours[best].q90 ? i : best), 0) }))
    .sort((p, q) => q.z.hours[q.at].q90 / q.z.design_peak_mw - p.z.hours[p.at].q90 / p.z.design_peak_mw)[0];
  if (thin) {
    const { z, at } = thin;
    const target = 0.95 * z.design_peak_mw;
    const mw90 = size(z.hours[at].q90 - target), mw50 = size(z.hours[at].q50 - target);
    actions.push({
      type: 'add_capacity', zone: z.id,
      start: ts(Math.max(0, at - 2)), end: ts(at + 3), to_start: null, to_end: null,
      mw_q50: mw50, mw_q90: mw90,
      rationale: `q90 comes within 5% of the design peak; ${fmtMW(mw90)} MW of extra capacity restores the 5% margin at the q90, ${fmtMW(mw50)} MW at the median.`,
    });
  }

  // 3) Put maintenance in the lowest-load six hours of a zone that has no flagged hours.
  const calm = twin.zones.find((z) => z.id === 'WEST' && z.status === 'ok') ?? twin.zones.find((z) => z.status === 'ok');
  if (calm) {
    let best = 0, bestSum = Infinity;
    for (let i = 0; i + 6 <= HORIZON; i++) {
      const sum = calm.hours.slice(i, i + 6).reduce((s, h) => s + h.q90, 0);
      if (sum < bestSum) { bestSum = sum; best = i; }
    }
    actions.push({
      type: 'schedule_maintenance', zone: calm.id,
      start: ts(best), end: ts(best + 6), to_start: null, to_end: null,
      mw_q50: null, mw_q90: null,
      rationale: `Lowest forecast load of the week in ${calm.name}; q90 averages ${fmtMW(bestSum / 6)} MW across the window.`,
    });
  }

  actions.forEach((a, i) => { a.id = `a${i + 1}`; });
  const blockedZones = twin.zones.filter((z) => z.status === 'blocked').map((z) => z.name);
  twin.plan = {
    summary: `Mock Drafter: a short heat wave drives the system peak on ${fmtTs(twin.system.peak_ts)}. `
      + `${blockedZones.join(', ') || 'No zone'} exceeds its design peak at the q90, so the plan moves load out of the evening peak, `
      + 'adds short-term capacity where the margin is thin, and places maintenance in the calmest window. '
      + 'Every quantity is sized twice: once for the q90 and once for the median.',
    actions,
  };
}

let base = null; // the "saved" decision; what-ifs never modify it

function generate() {
  const rand = rng(20210825);
  const twin = {
    decision_id: 'dec_mock_20210825',
    run_id: 'mock_20210825',
    generated_at: new Date().toISOString(),
    origin: ORIGIN,
    horizon_hours: HORIZON,
    units: 'MW',
    model: { name: 'mistralai/Timestral-209M', size: '209M', covariates: 'calendar' },
    zones: ZONES.map((spec) => buildZone(spec, rand)),
    human: { status: 'PENDING', actor: null, note: null, decided_at: null },
    trace: { langfuse_trace_id: null, langfuse_url: null, cost_usd: null, latency_ms: null },
    whatif: null,
  };
  finalize(twin);
  draftPlan(twin);
  return twin;
}

// GET /api/twin
export function getTwin() {
  base ??= generate();
  return structuredClone(base);
}

// POST /api/whatif: move `mw` from one hour to another in one zone, recompute, do not save.
export function whatIf({ zone, from_ts, to_ts, mw }) {
  const twin = getTwin();
  const z = twin.zones.find((q) => q.id === zone);
  const from = z?.hours.find((h) => h.ts === from_ts);
  const to = z?.hours.find((h) => h.ts === to_ts);
  if (!from || !to) throw new Error('unknown zone or hour');
  for (const k of ['q10', 'q50', 'q90']) {
    from[k] = Math.max(0, round1(from[k] - mw));
    to[k] = round1(to[k] + mw);
  }
  finalize(twin);
  twin.whatif = { zone, from_ts, to_ts, mw };
  return twin;
}

// POST /api/decisions/{decision_id}/human
export function decide(decisionId, { status, actor, note }) {
  base ??= generate();
  if (decisionId !== base.decision_id) throw new Error(`unknown decision ${decisionId}`);
  if (base.human.status !== 'PENDING') throw new Error('this decision has already been recorded');
  base.human = { status, actor, note: note || null, decided_at: new Date().toISOString() };
  return { ok: true, human: { ...base.human } };
}
