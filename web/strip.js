// Week risk strip: one row per zone, one cell per forecast hour, coloured by the Critic's flag for
// that hour. It answers "where and when is the problem" without scrubbing through the week.
import { clamp, isNum, parseTs, fmtDay } from './util.js';

const ROW = 11, GAP = 2, AXIS = 16;
export const ROW_PITCH = ROW + GAP;
export const STRIP_COLORS = { blocked: '#ef4444', fixed: '#2dd4bf', target: '#7aa7ff', maint: '#aeb9c7', warn: 'rgba(245, 158, 11, 0.5)' };
const BG = '#0a0e14';

const rowsHeight = (n) => n * ROW_PITCH - GAP;

// `marks[zoneId][hourIndex]` is 'fixed', 'target', 'maint' or null; pass null to draw the plain forecast.
// Returns the width of one cell in CSS pixels (0 if the canvas is not laid out yet).
export function drawStrip(canvas, zones, { hour, zoneId, marks }) {
  const dpr = window.devicePixelRatio || 1, w = canvas.clientWidth, h = rowsHeight(zones.length) + AXIS;
  if (!w || !zones.length) return 0;
  canvas.style.height = `${h}px`;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
  }
  const g = canvas.getContext('2d');
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);
  const n = zones[0].hours?.length || 1, cw = w / n;
  const edge = (i) => Math.round(i * cw * dpr) / dpr; // snap to device pixels so cells leave no seams

  zones.forEach((z, r) => {
    const y = r * ROW_PITCH, peak = z.design_peak_mw, zoneMarks = marks?.[z.id];
    (z.hours ?? []).forEach((hr, i) => {
      const x = edge(i), width = edge(i + 1) - x, mark = zoneMarks?.[i];
      if (mark === 'fixed' && hr.flag !== 'blocked') {
        g.fillStyle = STRIP_COLORS.fixed; // was above record, the plan brings it back under
      } else if (hr.flag === 'blocked') {
        g.fillStyle = STRIP_COLORS.blocked;
      } else if (hr.flag === 'warn') {
        g.fillStyle = STRIP_COLORS.warn;
      } else {
        // Normal hours stay neutral; a higher share of the record load is a little brighter.
        const u = isNum(peak) && peak > 0 && isNum(hr.q90) ? clamp((hr.q90 / peak - 0.4) / 0.55, 0, 1) : 0;
        g.fillStyle = `rgba(132, 160, 190, ${(0.07 + 0.26 * u).toFixed(3)})`;
      }
      g.fillRect(x, y, width, ROW);
      if (mark === 'target' || mark === 'maint') {
        g.fillStyle = STRIP_COLORS[mark];
        g.fillRect(x, y + ROW - 3, width, 3);
      }
    });
  });

  // Day boundaries and labels.
  g.font = '10px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';
  g.textBaseline = 'top';
  let lastLabelEnd = -1;
  (zones[0].hours ?? []).forEach((hr, i) => {
    const ms = parseTs(hr.ts);
    if (Number.isNaN(ms)) return;
    const midnight = new Date(ms).getUTCHours() === 0;
    if (i !== 0 && !midnight) return;
    const x = edge(i);
    if (midnight && i !== 0) {
      g.fillStyle = BG;
      g.fillRect(x - 0.5, 0, 1, rowsHeight(zones.length));
    }
    const label = fmtDay(hr.ts);
    if (x > lastLabelEnd && x + g.measureText(label).width < w) {
      g.fillStyle = '#93a1b3';
      g.fillText(label, x + 3, rowsHeight(zones.length) + 4);
      lastLabelEnd = x + g.measureText(label).width + 10;
    }
  });

  // Cursor for the selected hour, and a ring around the selected zone's cell.
  const cx = edge(hour), cwSnap = edge(hour + 1) - cx;
  g.fillStyle = 'rgba(255, 255, 255, 0.85)';
  g.fillRect(cx + cwSnap / 2 - 0.5, 0, 1, rowsHeight(zones.length));
  const row = zones.findIndex((z) => z.id === zoneId);
  if (row >= 0) {
    g.strokeStyle = '#fff';
    g.lineWidth = 1.5;
    g.strokeRect(cx - 1, row * ROW_PITCH - 1, Math.max(cwSnap, 3) + 2, ROW + 2);
  }
  return cw;
}

// Which cell is under the pointer: { hour, row }. `row` is null below the zone rows (on the day labels).
export function stripCellAt(canvas, clientX, clientY, zoneCount, hourCount) {
  const rect = canvas.getBoundingClientRect();
  const hour = clamp(Math.floor(((clientX - rect.left) / rect.width) * hourCount), 0, hourCount - 1);
  const r = Math.floor((clientY - rect.top) / ROW_PITCH);
  return { hour, row: r >= 0 && r < zoneCount ? r : null };
}
