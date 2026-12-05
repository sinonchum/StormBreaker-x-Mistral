// Shared formatting and timestamp helpers. No DOM access, so the mock can be exercised in Node.

export const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
export const isNum = (v) => typeof v === 'number' && Number.isFinite(v);

// MW: thousands separators, no decimals. Fractions: percent with one decimal.
export const fmtMW = (v) => (isNum(v) ? (Math.round(v) || 0).toLocaleString('en-US') : 'n/a');
export const fmtPct = (v) => (isNum(v) ? `${(v * 100).toFixed(1)}%` : 'n/a');

const DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const pad = (n) => String(n).padStart(2, '0');

// Forecast timestamps are naive local-time ISO strings. They are parsed as if they were UTC and
// read back with UTC getters, so the viewer's own timezone (and its DST rules) never shifts them.
export function parseTs(ts) {
  const m = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/.exec(typeof ts === 'string' ? ts : '');
  return m ? Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]) : NaN;
}

export function isoFromMs(ms) {
  const d = new Date(ms);
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}T${pad(d.getUTCHours())}:00:00`;
}

// "Fri 27 Aug, 17:00" or, with the year, "Fri 27 Aug 2021, 17:00".
export function fmtTs(ts, withYear = false) {
  const ms = parseTs(ts);
  if (Number.isNaN(ms)) return ts ? String(ts) : 'n/a';
  const d = new Date(ms);
  const year = withYear ? ` ${d.getUTCFullYear()}` : '';
  return `${DAYS[d.getUTCDay()]} ${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}${year}, ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
}

// "Fri 27"
export function fmtDay(ts) {
  const ms = parseTs(ts);
  if (Number.isNaN(ms)) return '';
  const d = new Date(ms);
  return `${DAYS[d.getUTCDay()]} ${d.getUTCDate()}`;
}

// Index of a timestamp within an hourly `hours` array (clamped to the horizon), or null.
export function tsToIdx(ts, hours) {
  const t = parseTs(ts);
  const t0 = parseTs(hours?.[0]?.ts);
  if (Number.isNaN(t) || Number.isNaN(t0)) return null;
  return clamp(Math.round((t - t0) / 3.6e6), 0, hours.length - 1);
}
