// EnergyTwin AI frontend: state, API calls and the side panels. The 3D scene lives in scene.js.
import { clamp, isNum, fmtMW, fmtPct, fmtTs, tsToIdx } from './util.js';
import { drawChart, chartIndexAt } from './chart.js';
import { drawStrip, stripCellAt, stripActionAt, STRIP_COLORS } from './strip.js';
import * as mock from './mock.js';

const $ = (id) => document.getElementById(id);
const FLAGS = ['ok', 'warn', 'blocked'];
const flagClass = (f) => (FLAGS.includes(f) ? f : 'na');
const ACTION_LABELS = { schedule_maintenance: 'Schedule maintenance', shift_load: 'Shift load', add_capacity: 'Add capacity' };
const PLAY_MS = 150;
const FLAG_WORDS = { ok: 'normal', warn: 'watch', blocked: 'above record' };
const flagWord = (f) => FLAG_WORDS[f] ?? 'n/a';

const state = {
  twin: null, // the object returned by GET /api/twin or POST /api/whatif
  zoneId: null,
  hour: 0,
  mock: false, // true once GET /api/twin has failed and the in-browser mock took over
  busy: false, // a request is in flight
  timer: null, // play/pause interval
  scene: null, // set when scene.js (Three.js) has loaded
  firstLoad: true,
  planView: false, // week strip: false = the forecast, true = the forecast with the plan's effect marked
  risk: null, // week-level numbers derived from the twin, see weekRisk()
  stripActions: [], // the plan's actions in hour indexes, for the week strip
  actionId: null, // the action highlighted on the strip and in the list
  planZones: null, // the zones with the plan's actions applied, see applyPlan()
};

// Tiny DOM builder. API text only ever goes through textContent, never innerHTML.
function el(tag, props = {}, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k === 'text') node.textContent = v;
    else if (k === 'class') node.className = v;
    else if (typeof v === 'function') node.addEventListener(k.replace(/^on/, ''), v);
    else node.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false && kid !== '') node.append(kid);
  return node;
}

// The zones on screen: the forecast, or the forecast with the plan applied while "With plan" is on.
const zones = () => (state.planView && state.planZones) || state.twin?.zones || [];
const zoneById = (id) => zones().find((z) => z.id === id) ?? null;
const zone = () => zoneById(state.zoneId) ?? zones()[0] ?? null;
const refHours = () => zones()[0]?.hours ?? [];
const horizon = () => Math.max(1, refHours().length);
const tsAt = (i) => refHours()[i]?.ts ?? null;
const mwText = (v) => (isNum(v) ? `${fmtMW(v)} MW` : 'n/a');

function showMsg(id, text) {
  $(id).textContent = text || '';
  $(id).hidden = !text;
}
function setBadge(id, text, cls) {
  $(id).textContent = text;
  $(id).className = `badge ${cls}`;
}

// ---------- API ----------

async function api(path, body) {
  const opts = body === undefined
    ? { headers: { Accept: 'application/json' } }
    : { method: 'POST', headers: { Accept: 'application/json', 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    const d = data?.detail ?? data?.error ?? data?.message;
    throw new Error(`${res.status} ${res.statusText}${d ? `: ${typeof d === 'string' ? d : JSON.stringify(d)}` : ''}`.trim());
  }
  if (data == null || typeof data !== 'object') throw new Error('the server did not return JSON');
  return data;
}

function checkTwin(twin) {
  if (!Array.isArray(twin?.zones) || !twin.zones.length) throw new Error('the response has no zones');
  return twin;
}
const fetchTwin = async (decisionId) => checkTwin(await api(`/api/twin${decisionId ? `?decision_id=${encodeURIComponent(decisionId)}` : ''}`));

async function loadInitial() {
  let twin;
  try {
    twin = await fetchTwin(new URLSearchParams(location.search).get('decision_id'));
  } catch (err) {
    console.warn('GET /api/twin failed; using in-browser mock data instead.', err);
    state.mock = true;
    $('mock-badge').title = `GET /api/twin failed (${err.message}). This data is generated in the browser.`;
    twin = mock.getTwin();
  }
  applyTwin(twin);
}

function applyTwin(twin) {
  state.twin = twin;
  if (!zoneById(state.zoneId)) state.zoneId = (zones().find((z) => z.status === 'blocked') ?? zones()[0]).id;
  if (state.firstLoad) {
    // Start on the system peak hour: it is the most informative view of the week.
    state.firstLoad = false;
    state.hour = tsToIdx(twin.system?.peak_ts, refHours()) ?? 0;
  }
  state.hour = clamp(state.hour, 0, horizon() - 1);
  state.risk = weekRisk(twin);
  state.planZones = applyPlan(twin);
  state.stripActions = (twin.plan?.actions ?? []).map((a) => {
    const row = twin.zones.findIndex((z) => z.id === a.zone), hrs = twin.zones[row]?.hours ?? [];
    return { id: a.id, type: a.type, row, a: tsToIdx(a.start, hrs), b: tsToIdx(a.end ?? a.start, hrs), ta: a.to_start ? tsToIdx(a.to_start, hrs) : null, tb: a.to_start ? tsToIdx(a.to_end ?? a.to_start, hrs) : null, action: a };
  }).filter((x) => x.row >= 0 && x.a != null && x.b != null);
  if (!state.stripActions.some((x) => x.id === state.actionId)) state.actionId = null;
  if (!twin.whatif) state.savedRisk = state.risk; // what a test is compared against
  renderAll();
}

// Runs one request with the buttons disabled, and always shows a failure in `errorId`.
async function busyWhile(errorId, prefix, fn) {
  showMsg(errorId, '');
  state.busy = true;
  renderBusy();
  try {
    await fn();
  } catch (err) {
    console.error(err);
    showMsg(errorId, `${prefix}: ${err.message}`);
  } finally {
    state.busy = false;
    renderBusy();
  }
}

// ---------- Week-level view ----------

// What the whole week looks like: how many zone-hours have q90 above the zone's record, the worst of
// them, and which cells the plan touches. "Fixed" is the Critic's own finding (critic.with_plan), it
// is not recomputed in the browser.
function weekRisk(twin) {
  const resolves = twin.critic?.with_plan?.resolves_limits === true;
  const risk = { overHours: 0, overZones: 0, worst: null, marks: {}, resolves, shifts: 0, maintenance: 0, other: 0, zone: {} };
  for (const z of twin.zones) {
    const hrs = z.hours ?? [], marks = (risk.marks[z.id] = new Array(hrs.length).fill(null));
    let over = 0, maxExcess = 0;
    hrs.forEach((h, i) => {
      if (!isNum(h.q90) || !isNum(z.design_peak_mw) || h.q90 <= z.design_peak_mw) return;
      over += 1;
      const excess = h.q90 - z.design_peak_mw;
      maxExcess = Math.max(maxExcess, excess);
      if (!risk.worst || excess > risk.worst.excess) risk.worst = { zone: z, i, excess };
    });
    risk.overHours += over;
    risk.zone[z.id] = { over, maxExcess };
    if (over) risk.overZones += 1;
    for (const a of twin.plan?.actions ?? []) {
      if (a.zone !== z.id) continue;
      const fill = (from, to, kind) => {
        const lo = tsToIdx(from, hrs), hi = tsToIdx(to ?? from, hrs);
        if (lo != null && hi != null) for (let i = lo; i <= hi; i += 1) marks[i] = kind;
      };
      if (a.type === 'schedule_maintenance') fill(a.start, a.end, 'maint');
      else if (a.to_start) fill(a.to_start, a.to_end, 'target');
    }
    if (resolves) hrs.forEach((h, i) => { if (h.flag === 'blocked') marks[i] = 'fixed'; });
  }
  for (const a of twin.plan?.actions ?? []) {
    if (a.type === 'shift_load') risk.shifts += 1;
    else if (a.type === 'schedule_maintenance') risk.maintenance += 1;
    else risk.other += 1;
  }
  return risk;
}

// The forecast after the plan, computed the way the backend does it (planner.apply_actions and
// critic.hour_flags): a load shift moves its high-case MW out of the source hours into the target
// hours on all three quantiles; add_capacity raises the limit for its hours. The two thresholds are
// the backend defaults (WARN_FRACTION, MAX_RELATIVE_SPREAD).
const WARN_FRACTION = 0.95, MAX_RELATIVE_SPREAD = 0.35;
function applyPlan(twin) {
  const actions = twin.plan?.actions ?? [];
  return twin.zones.map((z) => {
    const hours = (z.hours ?? []).map((h) => ({ ...h })), boost = new Array(hours.length).fill(0);
    const range = (from, to) => {
      const lo = tsToIdx(from, hours), hi = tsToIdx(to ?? from, hours);
      return lo == null || hi == null ? [] : Array.from({ length: hi - lo + 1 }, (_, k) => lo + k);
    };
    for (const a of actions) {
      if (a.zone !== z.id || !isNum(a.mw_q90)) continue;
      if (a.type === 'shift_load' && a.to_start) {
        for (const [idx, sign] of [[range(a.start, a.end), -1], [range(a.to_start, a.to_end), 1]]) {
          for (const i of idx) for (const q of ['q10', 'q50', 'q90']) if (isNum(hours[i][q])) hours[i][q] = Math.max(0, hours[i][q] + sign * a.mw_q90);
        }
      } else if (a.type === 'add_capacity') {
        for (const i of range(a.start, a.end)) boost[i] += a.mw_q90;
      }
    }
    let status = 'ok';
    hours.forEach((h, i) => {
      if (!isNum(h.q90) || !isNum(z.design_peak_mw)) return;
      const limit = z.design_peak_mw + boost[i], spread = (h.q90 - h.q10) / Math.max(h.q50, 1e-9);
      // The API rounds MW to one decimal, so a shift sized to the exact excess can leave a rounding residue.
      h.flag = h.q90 > limit + 0.05 ? 'blocked' : h.q90 > WARN_FRACTION * limit || spread > MAX_RELATIVE_SPREAD ? 'warn' : 'ok';
      if (h.flag === 'blocked' || (h.flag === 'warn' && status === 'ok')) status = h.flag;
    });
    return { ...z, hours, status };
  });
}

// One status for the whole decision, in plain words. The human decision wins over the Critic's verdict.
function overallStatus() {
  const t = state.twin, h = t.human ?? {}, verdict = t.critic?.verdict ?? 'UNKNOWN';
  if (t.whatif) return { text: 'What-if, not saved', cls: 'whatif' };
  if (h.status === 'APPROVED') return { text: `Approved${h.actor ? ` by ${h.actor}` : ''}`, cls: 'ok' };
  if (h.status === 'REJECTED') return { text: `Rejected${h.actor ? ` by ${h.actor}` : ''}`, cls: 'blocked' };
  if (verdict === 'BLOCKED_FOR_HUMAN') return { text: 'Needs human approval', cls: 'warn' };
  if (verdict === 'APPROVED') return { text: 'Critic passed, awaiting sign-off', cls: 'ok' };
  return { text: `Critic: ${String(verdict).replaceAll('_', ' ')}`, cls: 'warn' };
}

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

function renderSummary() {
  const t = state.twin, r = state.risk, wp = t?.critic?.with_plan;
  if (!t || !r) return;
  const status = overallStatus();
  setBadge('sum-status', status.text, status.cls);
  $('sum-run').textContent = t.generated_at ? `run of ${new Date(t.generated_at).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })}` : '';
  $('sum-headline').textContent = r.overHours
    ? `${r.overZones} of ${zones().length} zones could go above their record load this week.`
    : 'No zone is forecast to go above its record load this week.';
  $('sum-worst').textContent = r.worst
    ? `Worst: ${r.worst.zone.name ?? r.worst.zone.id}, ${mwText(r.worst.excess)} above its record of ${mwText(r.worst.zone.design_peak_mw)} on ${fmtTs(r.worst.zone.hours[r.worst.i].ts)}, in the high-demand case (q90).`
    : 'Even the high-demand case (q90) stays at or below every zone record.';
  $('sum-before').textContent = r.overHours;
  $('sum-before').className = r.overHours ? 'bad' : 'good';
  $('sum-after').textContent = !wp ? 'n/a' : r.resolves ? '0' : 'not all';
  $('sum-after').className = !wp ? '' : r.resolves ? 'good' : 'bad';
  const parts = [r.shifts && plural(r.shifts, 'load shift'), r.maintenance && plural(r.maintenance, 'maintenance window'), r.other && plural(r.other, 'other action')].filter(Boolean);
  $('sum-actions').textContent = parts.length ? parts.join(', ') : 'No actions';
  $('sum-effect').textContent = !wp ? 'The Critic did not check the plan.'
    : wp.resolves_all ? 'With it applied, every Critic check passes.'
    : `Not everything is cleared: ${(wp.remaining ?? []).join('; ') || wp.summary || 'see the Critic reasons'}`;
  $('sum-show').disabled = !r.worst;
  $('sum-review').textContent = (t.human?.status ?? 'PENDING') === 'PENDING' ? 'Review and approve' : 'See the decision';
}

function renderStripFrame() {
  $('strip-zones').replaceChildren(...zones().map((z) => el('button', { type: 'button', 'data-zone': z.id, title: `${z.name ?? z.id}: ${flagWord(z.status)} over the week`, onclick: () => selectZone(z.id) },
    el('i', { class: `dot ${flagClass(z.status)}` }), z.name ?? z.id)));
  const r = state.risk, sw = (color, text, bar) => el('span', {}, el('i', { class: `swatch${bar ? ' sw-bar' : ''}`, style: `background:${color}` }), text);
  const legend = [sw(STRIP_COLORS.blocked, 'above record (high case)'), sw(STRIP_COLORS.warn, 'within 5% of record, or wide uncertainty'), sw('rgba(132, 160, 190, 0.3)', 'normal')];
  if (state.planView) {
    if (r.resolves) legend.push(sw(STRIP_COLORS.fixed, 'cleared by the plan'));
  }
  legend.push(sw(STRIP_COLORS.target, 'load shift: from the dot to the bar', true), sw(STRIP_COLORS.maint, 'maintenance window', true),
    el('span', { text: 'Click a cell or an action.' }));
  $('strip-legend').replaceChildren(...legend);
  const after = (state.planZones ?? []).reduce((n, z) => n + z.hours.filter((h) => h.flag === 'blocked').length, 0);
  $('strip-count').textContent = state.planView
    ? `${r.overHours} \u2192 ${after} zone-hours above record`
    : `${plural(r.overHours, 'zone-hour')} above record`;
  $('view-forecast').setAttribute('aria-pressed', String(!state.planView));
  $('view-plan').setAttribute('aria-pressed', String(state.planView));
  $('view-note').hidden = !state.planView;
}

function drawWeekStrip() {
  if (!state.twin) return;
  const cell = drawStrip($('strip'), zones(), { hour: state.hour, zoneId: state.zoneId, marks: state.planView ? state.risk.marks : null, actions: state.stripActions, activeId: state.actionId });
  if (cell) { // the 14px thumb's centre sits on the centre of the selected hour's cell
    const inset = (cell / 2 - 7).toFixed(2);
    $('slider').style.margin = `0 ${inset}px`;
    $('slider').style.width = `calc(100% - ${2 * inset}px)`;
  }
  for (const b of $('strip-zones').children) b.classList.toggle('active', b.dataset.zone === state.zoneId);
}

function showStripTip(e) {
  const zs = zones(), { hour, row } = stripCellAt($('strip'), e.clientX, e.clientY, zs.length, horizon());
  const z = row == null ? null : zs[row], h = z?.hours?.[hour];
  if (!h) return void ($('strip-tip').hidden = true);
  const share = isNum(z.design_peak_mw) && z.design_peak_mw > 0 ? ` = ${fmtPct(h.q90 / z.design_peak_mw)} of record` : '';
  const mark = state.planView ? state.risk.marks[z.id]?.[hour] : null;
  const note = mark === 'fixed' ? 'cleared by the plan' : flagWord(h.flag);
  const hit = stripActionAt($('strip'), e.clientX, e.clientY, state.stripActions, zs.length, horizon()), a = hit?.action;
  const actText = !a ? '' : a.type === 'schedule_maintenance'
    ? `${a.id}: maintenance window, ${fmtTs(a.start)} to ${fmtTs(a.end)}`
    : `${a.id}: move ${mwText(a.mw_q90)} from ${fmtTs(a.start)} to ${fmtTs(a.to_start)}`;
  $('strip').style.cursor = 'pointer';
  const tip = $('strip-tip'), wrap = $('strip-wrap').getBoundingClientRect();
  tip.replaceChildren(el('b', { text: `${z.name ?? z.id} \u00b7 ${fmtTs(h.ts)}` }), el('span', { text: `High case ${mwText(h.q90)}${share} \u00b7 ${note}` }),
    actText && el('span', { class: 'tip-action', text: actText }));
  tip.hidden = false;
  tip.style.left = `${clamp(e.clientX - wrap.left, tip.offsetWidth / 2, wrap.width - tip.offsetWidth / 2)}px`;
}

// Before and after of a test, for the zone it touches: hours above record and the largest excess.
function whatIfDelta(wi) {
  const before = state.savedRisk?.zone?.[wi.zone], after = state.risk?.zone?.[wi.zone];
  return before && after ? { before, after } : null;
}
function whatIfBetter(wi) {
  const d = whatIfDelta(wi);
  return !!d && d.after.over <= d.before.over && d.after.maxExcess < d.before.maxExcess;
}
function whatIfEffect(wi) {
  const d = whatIfDelta(wi), name = zoneById(wi.zone)?.name ?? wi.zone;
  if (!d) return '';
  if (!d.before.over && !d.after.over) return `${name} stays at or below its record either way.`;
  return `${name}: hours above record ${d.before.over} \u2192 ${d.after.over}, largest excess ${mwText(d.before.maxExcess)} \u2192 ${mwText(d.after.maxExcess)}.`;
}

// ---------- Rendering ----------

function renderAll() {
  const n = horizon();
  $('slider').max = n - 1;
  // Hour pickers show dates, not indexes. Defaults: out of the selected (peak) hour, into ten hours later.
  for (const [id, fallback] of [['wi-from', state.hour], ['wi-to', clamp(state.hour + 10, 0, n - 1)]]) {
    const pick = $(id), keepHour = pick.options.length ? pick.value : String(fallback);
    pick.replaceChildren(...refHours().map((h, i) => el('option', { value: i, text: fmtTs(h.ts) })));
    pick.value = keepHour;
  }
  $('zone-chips').replaceChildren(...zones().map((z) => el('button', { type: 'button', class: 'chip', 'data-zone': z.id, text: z.name ?? z.id, onclick: () => selectZone(z.id) })));
  const sel = $('wi-zone');
  const keep = zoneById(sel.value) ? sel.value : state.zoneId;
  sel.replaceChildren(...zones().map((z) => el('option', { value: z.id, text: z.name ?? z.id })));
  sel.value = keep;
  renderHeader();
  renderStripFrame();
  renderPlan();
  renderBusy();
  renderWhatIfHints();
  renderNow();
  syncScene();
  document.body.classList.remove('loading');
}

function renderHeader() {
  const t = state.twin, model = t.model ?? {}, trace = t.trace ?? {}, wi = t.whatif;
  const items = [
    ['Model', [model.name, model.size, model.covariates && `covariates: ${model.covariates}`].filter(Boolean).join(' · ') || 'n/a'],
    ['Forecast origin', fmtTs(t.origin, true)],
    ['Decision', t.decision_id ?? 'n/a'],
  ];
  if (isNum(trace.cost_usd)) items.push(['Cost', `$${trace.cost_usd.toFixed(4)}`]);
  if (isNum(trace.latency_ms)) items.push(['Latency', `${(trace.latency_ms / 1000).toFixed(1)} s`]);
  const meta = $('meta');
  meta.replaceChildren(...items.map(([k, v]) => el('span', {}, el('span', { class: 'k', text: k }), el('span', { text: v }))));
  if (/^https?:\/\//i.test(trace.langfuse_url ?? '')) {
    meta.append(el('a', { href: trace.langfuse_url, target: '_blank', rel: 'noopener noreferrer', text: 'Langfuse trace' }));
  }
  $('mock-badge').hidden = !state.mock;
  $('whatif-banner').hidden = !wi;
  if (wi) {
    $('whatif-text').textContent = `${zoneById(wi.zone)?.name ?? wi.zone}: ${mwText(wi.mw)} moved from ${fmtTs(wi.from_ts)} to ${fmtTs(wi.to_ts)}. ${whatIfEffect(wi)} The saved decision is unchanged.`;
  }
  showMsg('whatif-result', wi ? whatIfEffect(wi) : '');
  if (wi) $('whatif-result').className = `callout ${whatIfBetter(wi) ? 'ok' : 'warn'}`;
}

// Everything that depends on the selected hour or zone. Cheap enough to run on every play tick.
function renderNow() {
  const z = zone(), i = state.hour, h = z?.hours?.[i] ?? {}, peak = z?.design_peak_mw;
  $('slider').value = i;
  $('slider').style.setProperty('--p', `${(i / Math.max(1, horizon() - 1)) * 100}%`); // played part of the track
  $('time-label').textContent = fmtTs(tsAt(i), true);
  $('time-sub').textContent = `hour ${i + 1} of ${horizon()}`;
  for (const chip of $('zone-chips').children) {
    const id = chip.dataset.zone;
    chip.className = `chip ${flagClass(zoneById(id)?.hours?.[i]?.flag)}${id === state.zoneId ? ' active' : ''}`;
  }
  $('zone-name').textContent = z?.name ?? z?.id ?? 'n/a';
  $('zone-id').textContent = z?.id ?? '';
  setBadge('zone-hour-flag', `this hour: ${flagWord(h.flag)}`, flagClass(h.flag));
  setBadge('zone-week-flag', `week: ${flagWord(z?.status)}`, flagClass(z?.status));
  $('s-q10').textContent = mwText(h.q10);
  $('s-q50').textContent = mwText(h.q50);
  $('s-q90').textContent = mwText(h.q90);
  $('s-dp').textContent = mwText(peak);
  const headroom = isNum(peak) && isNum(h.q90) ? peak - h.q90 : null;
  $('s-head').textContent = mwText(headroom);
  $('s-head').classList.toggle('neg', headroom != null && headroom < 0);
  $('s-util').textContent = isNum(peak) && peak > 0 && isNum(h.q50) ? fmtPct(h.q50 / peak) : 'n/a';
  const b = z?.backtest;
  $('zone-backtest').textContent = b
    ? `Backtest: average error ${fmtPct(b.wape)} (WAPE; a same-hour-last-week baseline gets ${fmtPct(b.naive_wape)}). The low-to-high range held ${fmtPct(b.coverage80)} of actual hours.`
    : 'Backtest not available for this zone.';
  drawZoneChart();
  drawWeekStrip();
  renderZoneCard();
}

// A small card that rides on the selected gauge's label in the 3D scene.
const zoneCard = el('div', { id: 'zone-card' });
function renderZoneCard() {
  const z = zone(), h = z?.hours?.[state.hour], host = document.querySelector('#labels .zone-label.selected');
  if (!z || !h || !host) return void zoneCard.remove();
  const row = (k, v, cls) => el('div', { class: 'zc-row' }, el('em', { text: k }), el('strong', { class: cls, text: v }));
  const room = isNum(z.design_peak_mw) && isNum(h.q90) ? z.design_peak_mw - h.q90 : null;
  const over = z.hours.filter((x) => x.flag === 'blocked').length;
  const acts = (state.twin.plan?.actions ?? []).filter((a) => a.zone === z.id);
  const shifts = acts.filter((a) => a.type === 'shift_load').length, other = acts.length - shifts;
  zoneCard.replaceChildren(...[
    row('High case', mwText(h.q90)),
    row('Record load', mwText(z.design_peak_mw)),
    row(room != null && room < 0 ? 'Above record by' : 'Room left', room == null ? 'n/a' : mwText(Math.abs(room)), room != null && room < 0 ? 'bad' : 'good'),
    row('Hours above record', `${over} this week`, over ? 'bad' : 'good'),
    row('Plan', acts.length ? [shifts && plural(shifts, 'shift'), other && plural(other, 'other action')].filter(Boolean).join(', ') : 'no action'),
    state.planView && el('div', { class: 'zc-note', text: 'with the plan applied' }),
  ].filter(Boolean));
  if (zoneCard.parentNode !== host) host.append(zoneCard);
}

function drawZoneChart() {
  const z = zone();
  if (!z) return;
  const hrs = z.hours ?? [], spans = [];
  for (const a of state.twin.plan?.actions ?? []) {
    if (a.zone !== z.id) continue;
    spans.push({ a: tsToIdx(a.start, hrs), b: tsToIdx(a.end ?? a.start, hrs), kind: 'action' });
    if (a.to_start) spans.push({ a: tsToIdx(a.to_start, hrs), b: tsToIdx(a.to_end ?? a.to_start, hrs), kind: 'target' });
  }
  const wi = state.twin.whatif;
  if (wi && wi.zone === z.id) {
    for (const ts of [wi.from_ts, wi.to_ts]) spans.push({ a: tsToIdx(ts, hrs), b: tsToIdx(ts, hrs), kind: 'whatif' });
  }
  drawChart($('chart'), z, state.hour, spans);
}

function renderPlan() {
  const critic = state.twin.critic ?? {}, plan = state.twin.plan ?? {};
  const verdict = critic.verdict ?? 'UNKNOWN', status = overallStatus();
  $('verdict').textContent = status.text;
  $('verdict').className = `badge big ${status.cls}`;
  $('verdict').title = `Critic verdict: ${verdict}`;

  // The Critic's finding about the plan is the good news: show it first, not as the last reason.
  const withPlan = critic.with_plan?.summary;
  showMsg('with-plan', critic.with_plan?.resolves_all ? 'With the proposed plan applied, every Critic check passes.' : withPlan);
  $('with-plan').className = `callout ${critic.with_plan?.resolves_all ? 'ok' : 'warn'}`;
  const reasons = (critic.reasons ?? []).filter((r) => r !== withPlan);
  $('reasons').replaceChildren(...(reasons.length
    ? reasons.map((r) => el('li', { text: String(r) }))
    : [el('li', { class: 'none', text: 'The Critic reported no blocking reasons.' })]));

  const checks = critic.checks ?? [];
  const notOk = checks.filter((c) => c?.status !== 'ok').length;
  $('checks-wrap').hidden = !checks.length;
  $('checks-summary').textContent = `Critic checks (${checks.length}, ${notOk ? `${notOk} not ok` : 'all ok'})`;
  $('checks').replaceChildren(...checks.map((c) => el('li', {},
    el('i', { class: `dot ${flagClass(c?.status)}` }),
    el('strong', { text: `${c?.name ?? 'check'}${c?.zone ? ` [${c.zone}]` : ''}` }),
    ` ${c?.detail ?? ''}`)));

  const pf = critic.powerflow;
  if (!pf) {
    $('powerflow').replaceChildren(el('p', { class: 'muted', text: 'Power-flow check not available for this run.' }));
  } else {
    const row = (k, v) => el('div', { class: 'kv' }, el('span', { class: 'k', text: k }), el('span', { text: v }));
    const pu = (v) => (isNum(v) ? v.toFixed(3) : 'n/a');
    const violations = pf.violations ?? [];
    $('powerflow').replaceChildren(
      row('Network', pf.network ?? 'n/a'),
      row('Hour checked', fmtTs(pf.hour)),
      row('Converged', pf.converged == null ? 'n/a' : pf.converged ? 'yes' : 'NO'),
      row('Max line loading', isNum(pf.max_line_loading_pct) ? `${pf.max_line_loading_pct.toFixed(1)}%` : 'n/a'),
      row('Voltage min / max', `${pu(pf.min_vm_pu)} / ${pu(pf.max_vm_pu)} pu`),
      violations.length
        ? el('ul', { class: 'bad' }, violations.map((v) => el('li', { text: String(v) })))
        : el('p', { class: 'muted', text: 'No violations reported.' }),
    );
  }

  $('plan-summary').textContent = plan.summary ?? 'The Drafter did not write a summary.';
  const actions = plan.actions ?? [];
  $('actions-title').textContent = `Actions (${actions.length})`;
  $('actions').replaceChildren(...(actions.length ? actions.map(actionCard) : [el('li', { class: 'muted', text: 'No actions proposed.' })]));
}

// The plan panel's badge follows the human decision, so "approved" and "needs approval" never show together.
function renderPlanStatus() {
  const status = overallStatus();
  $('verdict').textContent = status.text;
  $('verdict').className = `badge big ${status.cls}`;
}

function actionCard(a) {
  // A shift is sized per case; a maintenance window reports the load expected while the work is done.
  const maint = a.type === 'schedule_maintenance';
  const sizes = [
    isNum(a.mw_q90) && (maint ? `Expected load up to ${fmtMW(a.mw_q90)} MW in the high case` : `Move ${fmtMW(a.mw_q90)} MW in the high case (q90)`),
    isNum(a.mw_q50) && (maint ? `${fmtMW(a.mw_q50)} MW typical` : `${fmtMW(a.mw_q50)} MW in the typical case`),
  ].filter(Boolean).join(', ');
  return el('li', { class: `action${a.id === state.actionId ? ' current' : ''}`, 'data-action': a.id, tabindex: '0', role: 'button', title: 'Show this zone and hour', onclick: () => jumpToAction(a), onkeydown: (e) => { if (e.key === 'Enter') jumpToAction(a); } },
    el('div', { class: 'action-head' },
      el('span', { class: 'tag', text: ACTION_LABELS[a.type] ?? a.type ?? 'Action' }),
      el('strong', { text: zoneById(a.zone)?.name ?? a.zone ?? 'n/a' }),
      el('span', { class: 'muted', text: a.id ?? '' })),
    el('div', { text: `${fmtTs(a.start)} to ${fmtTs(a.end)}` }),
    a.to_start && el('div', { text: `\u2192 moved to ${fmtTs(a.to_start)} to ${fmtTs(a.to_end)}` }),
    sizes && el('div', { class: 'action-mw', text: sizes }),
    a.rationale && el('div', { class: 'muted', text: a.rationale }));
}

function renderApproval() {
  const h = state.twin?.human ?? {}, status = h.status ?? 'PENDING', whatIf = !!state.twin?.whatif;
  setBadge('human-status', status, status === 'APPROVED' ? 'ok' : status === 'REJECTED' ? 'blocked' : 'warn');
  const when = new Date(h.decided_at ?? NaN);
  const whenText = Number.isNaN(when.getTime()) ? (h.decided_at ?? 'unknown time') : when.toLocaleString('en-US', { dateStyle: 'medium', timeStyle: 'short' });
  $('human-detail').textContent = status === 'PENDING'
    ? 'Waiting for a human decision.'
    : `${status} by ${h.actor || 'unknown'} on ${whenText}${h.note ? `. Note: ${h.note}` : ''}`;
  $('approve').disabled = $('reject').disabled = state.busy || status !== 'PENDING' || whatIf;
  $('actor').disabled = $('note').disabled = status !== 'PENDING';
  $('approval-hint').hidden = !(whatIf && status === 'PENDING');
  renderSummary();
  if (state.twin) renderPlanStatus();
}

function renderBusy() {
  $('wi-run').disabled = $('wi-reset').disabled = $('banner-reset').disabled = state.busy;
  renderApproval();
}

function readHour(id) {
  const raw = $(id).value.trim(), v = Number(raw);
  return raw !== '' && Number.isInteger(v) && v >= 0 && v < horizon() ? v : null;
}
function renderWhatIfHints() {
  for (const k of ['from', 'to']) {
    const i = readHour(`wi-${k}`);
    $(`wi-${k}-ts`).textContent = i == null ? `enter 0 to ${horizon() - 1}` : fmtTs(tsAt(i));
  }
}

function syncScene() {
  if (!state.scene || !state.twin) return;
  state.scene.setData(zones());
  state.scene.select(state.zoneId);
  state.scene.setHour(state.hour);
}

// ---------- Interaction ----------

function setHour(i) {
  if (!state.twin || !Number.isFinite(i)) return;
  state.hour = clamp(Math.round(i), 0, horizon() - 1);
  renderNow();
  state.scene?.setHour(state.hour);
}

function selectZone(id) {
  if (!zoneById(id)) return;
  state.zoneId = id;
  $('wi-zone').value = id;
  state.scene?.select(id, true);
  renderNow();
}

function setPlaying(on) {
  clearInterval(state.timer);
  state.timer = on ? setInterval(() => setHour((state.hour + 1) % horizon()), PLAY_MS) : null;
  $('play').textContent = on ? 'Pause' : 'Play';
}

// One action is "current" at a time: highlighted on the strip and in the list.
function markAction(id) {
  state.actionId = id;
  for (const card of $('actions').children) card.classList.toggle('current', card.dataset.action === id);
}

function jumpToAction(a, hour) {
  setPlaying(false);
  markAction(a.id);
  selectZone(a.zone);
  const i = hour ?? tsToIdx(a.start, zone()?.hours ?? []);
  if (i != null) setHour(i);
}

// From the strip: also bring the action's card into view and open its reasoning.
function openActionCard(a, hour) {
  jumpToAction(a, hour);
  const card = [...$('actions').children].find((c) => c.dataset.action === a.id);
  if (!card) return;
  card.focus({ preventScroll: true });
  card.scrollIntoView({ behavior: 'smooth', block: 'center' });
}

async function decide(status) {
  const actor = $('actor').value.trim();
  if (!actor) return showMsg('approval-error', 'Enter your name before approving or rejecting.');
  await busyWhile('approval-error', 'The decision was NOT recorded', async () => {
    const id = state.twin.decision_id;
    const body = { status, actor, note: $('note').value.trim() };
    const res = state.mock ? mock.decide(id, body) : await api(`/api/decisions/${encodeURIComponent(id)}/human`, body);
    if (res.ok === false || !res.human) throw new Error('unexpected response from the server');
    state.twin.human = res.human;
  });
}

async function runWhatIf() {
  const zid = $('wi-zone').value, from = readHour('wi-from'), to = readHour('wi-to'), mw = Number($('wi-mw').value);
  const hrs = zoneById(zid)?.hours ?? [];
  if (from == null || to == null) return showMsg('whatif-error', `Hours must be whole numbers from 0 to ${horizon() - 1}.`);
  if (from === to) return showMsg('whatif-error', 'Pick two different hours.');
  if (!(mw > 0)) return showMsg('whatif-error', 'MW must be a positive number.');
  if (!hrs[from]?.ts || !hrs[to]?.ts) return showMsg('whatif-error', 'There is no forecast for that zone and hour.');
  const body = { decision_id: state.twin.decision_id, zone: zid, from_ts: hrs[from].ts, to_ts: hrs[to].ts, mw };
  await busyWhile('whatif-error', 'The test failed', async () => {
    const twin = checkTwin(state.mock ? mock.whatIf(body) : await api('/api/whatif', body));
    // A what-if result must never look like the saved decision, even if the server omits the marker.
    twin.whatif ??= { zone: body.zone, from_ts: body.from_ts, to_ts: body.to_ts, mw: body.mw };
    state.zoneId = zid;
    state.hour = from; // show the hour the load was taken out of
    setPlaying(false);
    applyTwin(twin);
  });
}

// Drop the what-if and reload the saved decision. If the id lookup fails, fall back to the default twin.
function resetWhatIf() {
  showMsg('whatif-error', '');
  return busyWhile('global-error', 'Could not reload the twin', async () => {
    if (state.mock) return applyTwin(mock.getTwin());
    const id = state.twin?.decision_id;
    applyTwin(await fetchTwin(id).catch((err) => {
      if (!id) throw err;
      return fetchTwin();
    }));
  });
}

function wire() {
  $('slider').addEventListener('input', (e) => setHour(Number(e.target.value)));
  $('play').addEventListener('click', () => setPlaying(!state.timer));
  const chart = $('chart');
  const scrub = (e) => setHour(chartIndexAt(chart, e.clientX, horizon()));
  chart.addEventListener('pointerdown', (e) => { chart.setPointerCapture?.(e.pointerId); scrub(e); });
  chart.addEventListener('pointermove', (e) => { if (e.buttons & 1) scrub(e); });
  new ResizeObserver(() => { if (state.twin) drawZoneChart(); }).observe(chart);
  const strip = $('strip');
  const pick = (e, withZone) => {
    const zs = zones(), cell = stripCellAt(strip, e.clientX, e.clientY, zs.length, horizon());
    if (withZone && cell.row != null) selectZone(zs[cell.row].id);
    setHour(cell.hour);
  };
  strip.addEventListener('pointerdown', (e) => {
    if (!state.twin) return;
    setPlaying(false);
    strip.setPointerCapture?.(e.pointerId);
    const zs = zones(), hit = stripActionAt(strip, e.clientX, e.clientY, state.stripActions, zs.length, horizon());
    if (hit) return openActionCard(hit.action, stripCellAt(strip, e.clientX, e.clientY, zs.length, horizon()).hour);
    markAction(null);
    pick(e, true);
  });
  strip.addEventListener('pointermove', (e) => { if (!state.twin) return; if (e.buttons & 1) pick(e, false); showStripTip(e); });
  strip.addEventListener('pointerleave', () => { $('strip-tip').hidden = true; });
  new ResizeObserver(drawWeekStrip).observe(strip);
  const setView = (plan) => { state.planView = plan; renderStripFrame(); renderNow(); syncScene(); };
  $('view-forecast').addEventListener('click', () => setView(false));
  $('view-plan').addEventListener('click', () => setView(true));
  $('sum-show').addEventListener('click', () => {
    const w = state.risk?.worst;
    if (!w) return;
    setPlaying(false);
    selectZone(w.zone.id);
    setHour(w.i);
  });
  $('sum-review').addEventListener('click', () => $('approval-panel').scrollIntoView({ behavior: 'smooth', block: 'start' }));
  $('approve').addEventListener('click', () => decide('APPROVED'));
  $('reject').addEventListener('click', () => decide('REJECTED'));
  $('wi-run').addEventListener('click', runWhatIf);
  $('wi-reset').addEventListener('click', resetWhatIf);
  $('banner-reset').addEventListener('click', resetWhatIf);
  for (const k of ['from', 'to']) {
    $(`wi-${k}`).addEventListener('input', renderWhatIfHints);
    $(`wi-${k}-sel`).addEventListener('click', () => { $(`wi-${k}`).value = state.hour; renderWhatIfHints(); });
  }
}

async function init() {
  wire();
  // The 3D scene loads separately so that a CDN or WebGL failure cannot take the panels down with it.
  import('./scene.js')
    .then(({ createScene }) => {
      state.scene = createScene($('scene'), $('labels'), selectZone);
      syncScene();
      renderZoneCard();
    })
    .catch((err) => {
      console.error(err);
      showMsg('scene-msg', `3D view unavailable (${err.message}). The time slider and the panels on the right still work.`);
    });
  try {
    await loadInitial();
  } catch (err) {
    console.error(err);
    $('loading').hidden = true;
    showMsg('global-error', `Could not start: ${err.message}`);
  }
}

init();
