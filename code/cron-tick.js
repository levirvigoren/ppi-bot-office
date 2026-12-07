// Showcase copy of workers/ppi-route-cron/cron-worker.js
// Cloudflare Worker (separate from the Pages project). No business logic.
// Every 5 minutes it POSTs /api/admin/tick?job=ar and ?job=close-scan on the route-map
// Pages worker. The Pages worker gates on Mountain time (Mon-Sat 6:00-18:30 MT) and on
// each move's KV mode (default dry: log only, no tracker writes, no wake POSTs).
// TICK_TOKEN comes from the environment (same value as the Pages ROUTE_WEBHOOK_TOKEN).
// The live host is not in this file. Set TICK_URL to the route-map origin.
const DEFAULT_URL = 'https://ROUTE_MAP_HOST/api/admin/tick';
const DEFAULT_JOBS = 'ar,close-scan';

async function tick(env, job) {
  const base = (env.TICK_URL || DEFAULT_URL).replace(/\/+$/, '');
  const url = base + (base.includes('?') ? '&' : '?') + 'job=' + encodeURIComponent(job);
  const r = await fetch(url, {
    method: 'POST',
    headers: { authorization: 'Bearer ' + env.TICK_TOKEN, 'content-type': 'application/json' },
    signal: AbortSignal.timeout(25000),
  });
  const text = await r.text();
  return { job, status: r.status, body: text.slice(0, 500) };
}

export default {
  async scheduled(event, env, ctx) {
    if (!env.TICK_TOKEN) return;
    const jobs = String(env.TICK_JOBS || DEFAULT_JOBS).split(',').map(s => s.trim()).filter(Boolean);
    ctx.waitUntil(Promise.all(jobs.map(j => tick(env, j).catch(e => ({ job: j, error: String(e && e.message || e).slice(0, 160) })))));
  },
  // Manual: GET /health  (no auth) -> {ok, configured}. POST /run?job=ar  Bearer TICK_TOKEN -> one tick (Office test).
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === '/health' && request.method === 'GET') {
      return Response.json({ ok: true, configured: typeof env.TICK_TOKEN === 'string' && env.TICK_TOKEN.length >= 24, url: Boolean(env.TICK_URL || DEFAULT_URL) });
    }
    if (url.pathname === '/run' && request.method === 'POST') {
      const auth = request.headers.get('authorization') || '';
      const given = /^bearer\s+/i.test(auth) ? auth.replace(/^bearer\s+/i, '').trim() : '';
      if (!env.TICK_TOKEN || given !== env.TICK_TOKEN) return Response.json({ ok: false, error: 'bad token' }, { status: 401 });
      const job = url.searchParams.get('job') || 'ar';
      const out = await tick(env, job);
      return Response.json({ ok: out.status === 200, ...out });
    }
    return new Response('not found', { status: 404 });
  },
};
