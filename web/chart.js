// Hand-drawn 2D forecast chart for one zone: q10-q90 band, q50 line, design-peak line,
// plan-action spans and a marker for the selected hour.
import { fmtMW, fmtDay, isNum } from './util.js';

const PAD = { l: 50, r: 10, t: 8, b: 20 };
const FLAG_COLORS = { warn: '#f59e0b', blocked: '#ef4444' };
const SPAN_COLORS = { action: 'rgba(245, 158, 11, 0.25)', target: 'rgba(96, 165, 250, 0.25)', whatif: 'rgba(192, 132, 252, 0.7)' };

function niceStep(raw) {
  const pow = 10 ** Math.floor(Math.log10(raw));
  const f = raw / pow;
  return (f > 5 ? 10 : f > 2 ? 5 : f > 1 ? 2 : 1) * pow;
}

// spans: [{ a, b, kind }] with hour indices; kind is "action", "target" or "whatif".
export function drawChart(canvas, zone, selIdx, spans = []) {
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w || !h) return;
  const dpr = window.devicePixelRatio || 1;
  if (canvas.width !== Math.round(w * dpr)) canvas.width = Math.round(w * dpr);
  if (canvas.height !== Math.round(h * dpr)) canvas.height = Math.round(h * dpr);
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  ctx.font = '10px system-ui, sans-serif';
  ctx.lineWidth = 1;

  const hours = zone?.hours ?? [];
  const n = hours.length;
  const peak = zone?.design_peak_mw;
  let lo = Infinity, hi = -Infinity;
  for (const p of hours) {
    for (const v of [p.q10, p.q50, p.q90]) if (isNum(v)) { lo = Math.min(lo, v); hi = Math.max(hi, v); }
  }
  if (!n || lo === Infinity) {
    ctx.fillStyle = '#8a9bb0';
    ctx.fillText('No forecast data for this zone.', PAD.l, h / 2);
    return;
  }
  if (isNum(peak)) hi = Math.max(hi, peak);
  const margin = (hi - lo) * 0.08 || 1;
  lo = Math.max(0, lo - margin);
  hi += margin;

  const x0 = PAD.l, x1 = w - PAD.r, y0 = PAD.t, y1 = h - PAD.b;
  const X = (i) => x0 + (n > 1 ? i / (n - 1) : 0.5) * (x1 - x0);
  const Y = (v) => y1 - ((v - lo) / (hi - lo)) * (y1 - y0);
  const hourW = n > 1 ? (x1 - x0) / (n - 1) : 4;
  const line = (xa, ya, xb, yb) => { ctx.beginPath(); ctx.moveTo(xa, ya); ctx.lineTo(xb, yb); ctx.stroke(); };

  // Horizontal grid with MW labels.
  ctx.textAlign = 'right';
  ctx.textBaseline = 'middle';
  const step = niceStep((hi - lo) / 4);
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) {
    ctx.strokeStyle = '#1c2835';
    line(x0, Y(v), x1, Y(v));
    ctx.fillStyle = '#8a9bb0';
    ctx.fillText(fmtMW(v), x0 - 6, Y(v));
  }
  // Vertical line and weekday label at every midnight.
  ctx.textAlign = 'left';
  ctx.textBaseline = 'top';
  hours.forEach((p, i) => {
    if (!String(p.ts ?? '').includes('T00:00')) return;
    ctx.strokeStyle = '#243344';
    line(X(i), y0, X(i), y1);
    const label = fmtDay(p.ts);
    ctx.fillStyle = '#8a9bb0';
    if (X(i) + 3 + ctx.measureText(label).width <= w) ctx.fillText(label, X(i) + 3, y1 + 6);
  });

  // Plan-action windows (and what-if hours) as shaded vertical spans.
  for (const s of spans) {
    if (s.a == null || s.b == null) continue;
    const xa = X(Math.min(s.a, s.b)), xb = X(Math.max(s.a, s.b));
    ctx.fillStyle = SPAN_COLORS[s.kind] ?? SPAN_COLORS.action;
    ctx.fillRect(xa - 1, y0, Math.max(3, xb - xa + 2), y1 - y0);
  }

  // q10-q90 band.
  ctx.beginPath();
  let started = false;
  hours.forEach((p, i) => {
    if (!isNum(p.q90)) return;
    if (started) ctx.lineTo(X(i), Y(p.q90)); else ctx.moveTo(X(i), Y(p.q90));
    started = true;
  });
  for (let i = n - 1; i >= 0; i--) if (isNum(hours[i].q10)) ctx.lineTo(X(i), Y(hours[i].q10));
  ctx.closePath();
  ctx.fillStyle = 'rgba(45, 212, 191, 0.22)';
  ctx.fill();

  // q50 line.
  ctx.beginPath();
  started = false;
  hours.forEach((p, i) => {
    if (!isNum(p.q50)) return;
    if (started) ctx.lineTo(X(i), Y(p.q50)); else ctx.moveTo(X(i), Y(p.q50));
    started = true;
  });
  ctx.strokeStyle = '#5eead4';
  ctx.lineWidth = 1.5;
  ctx.stroke();
  ctx.lineWidth = 1;

  // Design-peak line.
  if (isNum(peak)) {
    ctx.setLineDash([5, 4]);
    ctx.strokeStyle = '#f87171';
    line(x0, Y(peak), x1, Y(peak));
    ctx.setLineDash([]);
    ctx.fillStyle = '#f87171';
    ctx.textAlign = 'right';
    ctx.textBaseline = 'top';
    ctx.fillText('record load', x1 - 2, Y(peak) + 2);
  }

  // Strip along the bottom marking warn / blocked hours.
  hours.forEach((p, i) => {
    if (!FLAG_COLORS[p.flag]) return;
    ctx.fillStyle = FLAG_COLORS[p.flag];
    ctx.fillRect(X(i) - hourW / 2, y1 - 3, Math.max(1, hourW), 3);
  });

  // Selected hour.
  if (selIdx >= 0 && selIdx < n) {
    ctx.strokeStyle = '#ffffff';
    line(X(selIdx), y0, X(selIdx), y1);
    const q50 = hours[selIdx].q50;
    if (isNum(q50)) {
      ctx.fillStyle = '#ffffff';
      ctx.beginPath();
      ctx.arc(X(selIdx), Y(q50), 3, 0, Math.PI * 2);
      ctx.fill();
    }
  }
}

// Hour index under a pointer position (clientX), for click and drag on the chart.
export function chartIndexAt(canvas, clientX, n) {
  const rect = canvas.getBoundingClientRect();
  const f = (clientX - rect.left - PAD.l) / Math.max(1, rect.width - PAD.l - PAD.r);
  return Math.max(0, Math.min(n - 1, Math.round(f * (n - 1))));
}
