// EnergyTwin AI frontend: state, API calls and the side panels. The 3D scene lives in scene.js.
import { clamp, isNum, fmtMW, fmtPct, fmtTs, tsToIdx } from './util.js';
import { drawChart, chartIndexAt } from './chart.js';
import * as mock from './mock.js';

const $ = (id) => document.getElementById(id);
const FLAGS = ['ok', 'warn', 'blocked'];
const flagClass = (f) => (FLAGS.includes(f) ? f : 'na');
const ACTION_LABELS = { schedule_maintenance: 'Schedule maintenance', shift_load: 'Shift load', add_capacity: 'Add capacity' };
const PLAY_MS = 150;

const state = {
  twin: null, // the object returned by GET /api/twin or POST /api/whatif
  zoneId: null,
  hour: 0,
  mock: false, // true once GET /api/twin has failed and the in-browser mock took over
  busy: false, // a request is in flight
  timer: null, // play/pause interval
  scene: null, // set when scene.js (Three.js) has loaded
  firstLoad: true,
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

const zones = () => state.twin?.zones ?? [];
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
    $('wi-from').value = state.hour;
    $('wi-to').value = clamp(state.hour + 10, 0, horizon() - 1);
  }
  state.hour = clamp(state.hour, 0, horizon() - 1);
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

// ---------- Rendering ----------

function renderAll() {
  const n = horizon();
  $('slider').max = n - 1;
  $('wi-from').max = $('wi-to').max = n - 1;
  $('zone-chips').replaceChildren(...zones().map((z) => el('button', { type: 'button', class: 'chip', 'data-zone': z.id, text: z.name ?? z.id, onclick: () => selectZone(z.id) })));
  const sel = $('wi-zone');
  const keep = zoneById(sel.value) ? sel.value : state.zoneId;
  sel.replaceChildren(...zones().map((z) => el('option', { value: z.id, text: z.name ?? z.id })));
  sel.value = keep;
  renderHeader();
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
    $('whatif-text').textContent = `${zoneById(wi.zone)?.name ?? wi.zone}: ${mwText(wi.mw)} moved from ${fmtTs(wi.from_ts)} to ${fmtTs(wi.to_ts)}. The saved decision is unchanged.`;
  }
}

// Everything that depends on the selected hour or zone. Cheap enough to run on every play tick.
function renderNow() {
  const z = zone(), i = state.hour, h = z?.hours?.[i] ?? {}, peak = z?.design_peak_mw;
  $('slider').value = i;
  $('time-label').textContent = fmtTs(tsAt(i), true);
  $('time-sub').textContent = `hour ${i + 1} of ${horizon()}`;
  for (const chip of $('zone-chips').children) {
    const id = chip.dataset.zone;
    chip.className = `chip ${flagClass(zoneById(id)?.hours?.[i]?.flag)}${id === state.zoneId ? ' active' : ''}`;
  }
  $('zone-name').textContent = z?.name ?? z?.id ?? 'n/a';
  $('zone-id').textContent = z?.id ?? '';
  setBadge('zone-hour-flag', `this hour: ${h.flag ?? 'n/a'}`, flagClass(h.flag));
  setBadge('zone-week-flag', `week: ${z?.status ?? 'n/a'}`, flagClass(z?.status));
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
    ? `Backtest: WAPE ${fmtPct(b.wape)} vs ${fmtPct(b.naive_wape)} seasonal naive, 80% interval covers ${fmtPct(b.coverage80)}`
    : 'Backtest not available for this zone.';
  drawZoneChart();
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
  const verdict = critic.verdict ?? 'UNKNOWN';
  $('verdict').textContent = `Critic: ${String(verdict).replaceAll('_', ' ')}`;
  $('verdict').className = `badge big ${verdict === 'APPROVED' ? 'ok' : verdict === 'BLOCKED_FOR_HUMAN' ? 'blocked' : 'warn'}`;

  const reasons = critic.reasons ?? [];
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
  $('actions').replaceChildren(...(actions.length ? actions.map(actionCard) : [el('li', { class: 'muted', text: 'No actions proposed.' })]));
}

function actionCard(a) {
  const sizes = [
    isNum(a.mw_q90) && `${fmtMW(a.mw_q90)} MW covers the q90`,
    isNum(a.mw_q50) && `${fmtMW(a.mw_q50)} MW covers the median`,
  ].filter(Boolean).join(', ');
  return el('li', { class: 'action', tabindex: '0', role: 'button', title: 'Show this zone and hour', onclick: () => jumpToAction(a), onkeydown: (e) => { if (e.key === 'Enter') jumpToAction(a); } },
    el('div', { class: 'action-head' },
      el('span', { class: 'tag', text: ACTION_LABELS[a.type] ?? a.type ?? 'Action' }),
      el('strong', { text: zoneById(a.zone)?.name ?? a.zone ?? 'n/a' }),
      el('span', { class: 'muted', text: a.id ?? '' })),
    el('div', { text: `${fmtTs(a.start)} to ${fmtTs(a.end)}` }),
    a.to_start && el('div', { text: `Moved to ${fmtTs(a.to_start)} to ${fmtTs(a.to_end)}` }),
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
  renderNow();
  state.scene?.select(id);
}

function setPlaying(on) {
  clearInterval(state.timer);
  state.timer = on ? setInterval(() => setHour((state.hour + 1) % horizon()), PLAY_MS) : null;
  $('play').textContent = on ? 'Pause' : 'Play';
}

function jumpToAction(a) {
  setPlaying(false);
  selectZone(a.zone);
  const i = tsToIdx(a.start, zone()?.hours ?? []);
  if (i != null) setHour(i);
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
  await busyWhile('whatif-error', 'What-if failed', async () => {
    const twin = checkTwin(state.mock ? mock.whatIf(body) : await api('/api/whatif', body));
    // A what-if result must never look like the saved decision, even if the server omits the marker.
    twin.whatif ??= { zone: body.zone, from_ts: body.from_ts, to_ts: body.to_ts, mw: body.mw };
    state.zoneId = zid;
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
