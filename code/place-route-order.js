/**
 * Showcase excerpt of worker/_worker.js — Submit placement (/api/place).
 *
 * When the office submits a day's routes, the map worker places each crew's
 * existing Jobber visits in that order. Times are spread evenly from the start
 * of the window to the end (default 8:00 AM to 6:00 PM, America/Denver).
 * A visit time only sets route order. Notifications stay off. The visit is
 * edited in place.
 *
 * reorder-route (see jobber-reorder-route.py) is the fallback for a visit this
 * function refuses to edit.
 *
 * Sanitized: no host, token, crew name, shop id, or customer stop.
 * Sample only. Not a deployable worker.
 */

const PLACE_TZ = 'America/Denver';
const PLACE_GATES = ['hold', 'open', 'off'];

function placeDefaultGate(env) {
  const g = String((env && env.PLACE_DEFAULT_GATE) || '').toLowerCase();
  return PLACE_GATES.includes(g) ? g : 'open';
}

function placeHm(v, dflt) {
  const m = /^(\d{1,2}):(\d{2})$/.exec(String(v == null ? '' : v).trim());
  return m && +m[1] < 24 && +m[2] < 60 ? +m[1] * 60 + +m[2] : dflt;
}

function placeInt(v, dflt, lo, hi) {
  const n = parseInt(v, 10);
  return Number.isFinite(n) && n >= lo && n <= hi ? n : dflt;
}

function placeCfg(env) {
  env = env || {};
  let aliases = {};
  try {
    const a = env.PLACE_ALIASES ? JSON.parse(env.PLACE_ALIASES) : {};
    if (a && typeof a === 'object') {
      for (const k of Object.keys(a)) aliases[String(k).toLowerCase().replace(/\.$/, '')] = String(a[k]);
    }
  } catch (e) { aliases = {}; }
  return {
    enabled: env.PLACE_ENABLED !== '0',
    dates: (env.PLACE_DATES == null || env.PLACE_DATES === '' || env.PLACE_DATES === '*')
      ? '*'
      : String(env.PLACE_DATES).split(',').map(x => x.trim()).filter(Boolean),
    allowTest: env.PLACE_ALLOW_TEST === '1',
    startMin: placeHm(env.PLACE_START, 8 * 60),
    endMin: placeHm(env.PLACE_END, 18 * 60),
    blockers: env.PLACE_BLOCKERS === 'field' ? 'field' : 'strict',
    formsStrict: env.PLACE_FORMS_STRICT === '1',
    overwriteTimed: env.PLACE_OVERWRITE_TIMED !== '0',
    createMissing: env.PLACE_CREATE_MISSING !== '0',
    chunk: placeInt(env.PLACE_CHUNK, 6, 1, 10),
    aliases,
  };
}

const pad2 = n => String(n).padStart(2, '0');

function placeAddDays(date, d) {
  const t = new Date(date + 'T12:00:00Z');
  t.setUTCDate(t.getUTCDate() + d);
  return t.toISOString().slice(0, 10);
}

function placeClock(date, mins) {
  const d = Math.floor(mins / 1440), m = mins - d * 1440;
  return { date: placeAddDays(date, d), time: pad2(Math.floor(m / 60)) + ':' + pad2(m % 60) };
}

// n stops share [startMin, endMin] evenly. Stop 1 starts at the opening minute.
// The last stop ends on the closing minute. Neighboring slots differ by at most one minute.
function placeTimes(date, n, cfg) {
  const out = [], w = cfg.endMin - cfg.startMin;
  for (let i = 0; i < n; i++) {
    const a = cfg.startMin + Math.round(i * w / n);
    const b = cfg.startMin + Math.round((i + 1) * w / n);
    out.push({ start: placeClock(date, a), end: placeClock(date, b) });
  }
  return out;
}

function placeLocal(iso) {
  if (!iso) return null;
  const dt = new Date(iso);
  if (isNaN(dt)) return null;
  const p = {};
  for (const x of new Intl.DateTimeFormat('en-CA', {
    timeZone: PLACE_TZ, year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).formatToParts(dt)) p[x.type] = x.value;
  return { date: p.year + '-' + p.month + '-' + p.day, time: p.hour + ':' + p.minute };
}

// Visits that must be left alone: clocked in, invoiced, in progress, or completed
// work from another day. Notes, photos, and a filled form are edited in place.
function placeMustLeave(v, routeDate) {
  if ((v.timeSheetEntries && v.timeSheetEntries.nodes || []).length) return 'has clock-in/time entries';
  if (v.invoice) return 'invoiced';
  if (v.isComplete || v.completedAt || v.visitStatus === 'COMPLETED') {
    const d = placeLocal(v.startAt);
    return (!d || d.date !== routeDate) ? 'completed work from another day' : 'completed';
  }
  if (v.visitStatus === 'ACTIVE') return 'visit is in progress';
  return '';
}

function placeBlockers(v, mode, routeDate, formsStrict) {
  const hard = placeMustLeave(v, routeDate);
  const r = hard ? [hard] : [];
  const job = v.job || {};
  if (['archived', 'requires_invoicing'].includes(job.jobStatus)) r.push('job ' + job.jobStatus);
  if (mode === 'field') return r;
  if (formsStrict && (job.visitChecklistRules || []).length && !(v.incompleteJobFormsCount || 0)) {
    r.push('form rule on job but no open form on visit (form may be filled)');
  }
  return r;
}
