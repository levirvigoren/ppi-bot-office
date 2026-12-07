/**
 * Showcase excerpt of worker/_worker.js — submit ping and the Jobber/Bouncie relay.
 *
 * The route map stores a Submit, then pings Routes when ROUTES_SUBMIT_TOKEN is set.
 * Jobber and Bouncie webhooks land here. Jobber is checked with HMAC-SHA256 over the
 * raw body. Bouncie is checked with a shared key from the environment. Events are
 * deduped in KV. Trip start/end and completed visits are handled by the worker's
 * crew-status automation; odd or failed ones are forwarded to Field. The forward
 * URL and bearer come from the environment. Nothing in this file is a credential.
 *
 * OAuth callbacks exchange a code and store the token JSON in KV. The HTTP response
 * is a plain "connected" page. The token is not echoed.
 *
 * writeToken and readToken are the fail-closed checks from the full worker.
 * The hooks below use HMAC and the shared key. An unset token never matches.
 * Sanitized: no webhook URL, client id, client secret, device id, or crew name.
 * liveNote, r20ObserveClose, and r20Route are stubs. The full worker implements them
 * (live map refresh, and the crew-status / close path). Sample only. Do not deploy.
 */

// Intentionally empty. The deployed worker reads SUBMIT_TOKEN and READ_TOKEN from
// the environment. An unset or empty token never matches (fail closed).
const WRITE_TOKEN = '';
const READ_TOKEN = '';
const MAX_BYTES = 900000; // request size cap

function writeToken(env) {
  // Fail closed: with no token configured, use a random per-request value that can never match.
  return env.SUBMIT_TOKEN || WRITE_TOKEN || ('unset-' + crypto.randomUUID());
}
function readToken(env) {
  return env.READ_TOKEN || READ_TOKEN || ('unset-' + crypto.randomUUID());
}
const ROUTES_SUBMIT_WEBHOOK_URL = ''; // set via env ROUTES_SUBMIT_WEBHOOK_URL
const FIELD_ROUTINE_URL = ''; // set via env FIELD_ROUTINE_URL
const DEDUPE_TTL = 3600;
const JOBBER_TOKEN_URL = 'https://api.getjobber.com/api/oauth/token';
const BOUNCIE_TOKEN_URL = 'https://auth.bouncie.com/oauth/token';
const KV_MEMO = new Map();

const JOBBER_TOPICS = new Set(['VISIT_COMPLETE', 'JOB_CLOSED', 'VISIT_CREATE', 'APP_CONNECT', 'APP_DISCONNECT']);
const BOUNCIE_EVENTS = new Set(['tripStart', 'tripEnd', 'applicationGeozone', 'battery', 'mil']);
// Topics that already passed auth and are still not worth waking a person.
// VISIT_CREATE fires once per visit our own route rebuilds create.
// JOB_CLOSED is handled in the worker. Field's end-of-day check covers anything left.
// Nothing is dropped for looking stale: one truck's device clock runs behind, and its events must get through.
const RELAY_DROP_JOBBER_TOPICS = new Set(['VISIT_CREATE', 'JOB_CLOSED']);
const RELAY_FORWARD_BOUNCIE = new Set(['tripStart', 'tripEnd']);

const enc = new TextEncoder();

function j(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' },
  });
}
function hasAll(env, names) { return names.every(n => typeof env[n] === 'string' && env[n].length > 0); }
function kvMemoSet(kv, key, val, ttlMs) { KV_MEMO.set(key, { val, kv, exp: Date.now() + ttlMs }); }
function kvMemoDel(key) { KV_MEMO.delete(key); }

function jobberTopics(env) {
  const v = typeof env.JOBBER_FORWARD_TOPICS === 'string' ? env.JOBBER_FORWARD_TOPICS.trim() : '';
  return v ? new Set(v.split(',').map(x => x.trim().toUpperCase()).filter(Boolean)) : JOBBER_TOPICS;
}
function relayFilterJobber(topic) {
  try {
    if (RELAY_DROP_JOBBER_TOPICS.has(String(topic || '').toUpperCase())) return { forward: false, reason: 'junk topic ' + topic };
  } catch (e) { /* fail open */ }
  return { forward: true, reason: '' };
}
function relayFilterBouncie(eventType) {
  if (RELAY_FORWARD_BOUNCIE.has(eventType)) return { forward: true, reason: '' };
  return { forward: false, reason: 'bouncie ' + eventType + ' not forwarded' };
}

// --- stubs: implemented in the full worker, not in this excerpt ---
function liveNote() {}
function r20ObserveClose() { return Promise.resolve(); }
function r20Route() { return Promise.resolve(); }

async function pingWebhook(env, rec) {
  // Routes only. Skipped when the bearer is unset. The URL has no default in source.
  if (!env.ROUTES_SUBMIT_TOKEN) return;
  const hook = env.ROUTES_SUBMIT_WEBHOOK_URL || ROUTES_SUBMIT_WEBHOOK_URL;
  if (!hook || !/^https:\/\//.test(hook)) return;
  try {
    await fetch(hook, {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'authorization': 'Bearer ' + env.ROUTES_SUBMIT_TOKEN },
      body: JSON.stringify({
        event: 'route-submit',
        id: rec.test ? 'TEST' : rec.id,
        storedId: rec.id,
        date: rec.payload.date || '',
        routeDate: rec.routeDate || rec.payload.date || '',
        mapId: rec.mapId,
        dateLabel: rec.workDate,
        crews: rec.payload.crews.filter(c => c && c.jobCount).length,
        resubmit: rec.resubmit,
        revision: rec.revision,
        ts: rec.receivedAt,
        test: rec.test,
      }),
    });
  } catch (e) { /* save already stored; a missed ping is ignored */ }
}

function fieldVisitReady(env) {
  return typeof env.FIELD_ROUTINE_SECRET === 'string' && env.FIELD_ROUTINE_SECRET.length >= 16;
}
function fieldTarget(env) {
  if (!fieldVisitReady(env)) return { url: env.PING_ROUTINE_URL, secret: env.PING_ROUTINE_SECRET, route: 'boss-fallback' };
  const override = typeof env.FIELD_ROUTINE_URL === 'string' ? env.FIELD_ROUTINE_URL.trim() : '';
  const url = (override && /^https:\/\//.test(override)) ? override : FIELD_ROUTINE_URL;
  if (!url) return { url: env.PING_ROUTINE_URL, secret: env.PING_ROUTINE_SECRET, route: 'boss-fallback' };
  return { url, secret: env.FIELD_ROUTINE_SECRET, route: 'field' };
}
function isTripMsg(msg) {
  return !!(msg && msg.source === 'bouncie' && (msg.eventType === 'tripStart' || msg.eventType === 'tripEnd'));
}
function targetForMsg(env, msg, opts) {
  // Completed visits and new action-required items go to Field.
  // Trip messages go to Field. The old coordinator target remains only for the kill switch.
  if (msg && (msg.topic === 'VISIT_COMPLETE' || msg.type === 'AR_NEW')) return fieldTarget(env);
  if (isTripMsg(msg) && !(opts && opts.killSwitch)) return fieldTarget(env);
  return { url: env.PING_ROUTINE_URL, secret: env.PING_ROUTINE_SECRET, route: 'boss' };
}

async function ctEqual(a, b) {
  const [ha, hb] = await Promise.all([
    crypto.subtle.digest('SHA-256', enc.encode(String(a))),
    crypto.subtle.digest('SHA-256', enc.encode(String(b))),
  ]);
  const x = new Uint8Array(ha), y = new Uint8Array(hb);
  let diff = 0;
  for (let i = 0; i < x.length; i++) diff |= x[i] ^ y[i];
  return diff === 0;
}
function b64(buf) {
  const u = new Uint8Array(buf);
  let s = '';
  for (let i = 0; i < u.length; i++) s += String.fromCharCode(u[i]);
  return btoa(s);
}
async function hmacB64(secret, raw) {
  const key = await crypto.subtle.importKey('raw', enc.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  return b64(await crypto.subtle.sign('HMAC', key, raw));
}
function dedupeKey(src, topic, itemId, occurredAt) {
  return ['hook', src, topic, itemId, occurredAt]
    .map(s => String(s == null ? '' : s).replace(/[^A-Za-z0-9_.:@=-]/g, '_').slice(0, 120))
    .join(':');
}

async function relayForward(env, kv, key, msg, opts) {
  let memoOnly = false;
  try {
    memoOnly = msg && msg.topic === 'VISIT_CREATE';
    if (memoOnly) {
      const h = KV_MEMO.get('dd:' + key);
      if (h && h.kv === kv && h.exp > Date.now()) return 'dup';
      kvMemoSet(kv, 'dd:' + key, '1', DEDUPE_TTL * 1000);
    } else {
      if (await kv.get(key)) return 'dup';
      await kv.put(key, '1', { expirationTtl: DEDUPE_TTL });
    }
    const body = JSON.stringify(msg);
    const tgt = targetForMsg(env, msg, opts);
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        const r = await fetch(tgt.url, {
          method: 'POST',
          headers: { 'content-type': 'application/json', 'authorization': 'Bearer ' + tgt.secret },
          body,
          signal: AbortSignal.timeout(10000),
        });
        if (r.ok) return 'sent';
      } catch (e) { /* retry once */ }
      if (attempt === 0) await new Promise(res => setTimeout(res, 1500));
    }
    if (memoOnly) kvMemoDel('dd:' + key);
    else await kv.delete(key);
    await kv.put('hookfail:' + new Date().toISOString() + ':' + Math.random().toString(36).slice(2, 6),
      JSON.stringify({ key, source: msg.source, receivedAt: msg.receivedAt }), { expirationTtl: 60 * 60 * 24 * 7 });
    return 'failed';
  } catch (e) { return 'error'; }
}
function later(ctx, promise) { if (ctx && ctx.waitUntil) ctx.waitUntil(promise); else promise.catch(() => {}); }

async function jobberHook(request, env, ctx) {
  const kv = env.SUBMISSIONS;
  if (!kv || !hasAll(env, ['JOBBER_CLIENT_SECRET', 'PING_ROUTINE_URL', 'PING_ROUTINE_SECRET'])) return j({ ok: false, error: 'not configured' }, 503);
  const raw = await request.arrayBuffer();
  if (raw.byteLength > MAX_BYTES) return j({ ok: false, error: 'too large' }, 413);
  const sig = request.headers.get('x-jobber-hmac-sha256') || '';
  const want = await hmacB64(env.JOBBER_CLIENT_SECRET, raw);
  if (!sig || !(await ctEqual(sig.trim(), want))) return j({ ok: false, error: 'bad signature' }, 401);
  let body;
  try { body = JSON.parse(new TextDecoder().decode(raw)); } catch (e) { return j({ ok: true, ignored: 'bad json' }); }
  const ev = (body && body.data && body.data.webHookEvent) || {};
  const topic = String(ev.topic || '');
  if (!jobberTopics(env).has(topic)) return j({ ok: true, ignored: topic || 'no topic' });
  const receivedAt = new Date().toISOString();
  const key = dedupeKey('jobber', topic, ev.itemId, ev.occurredAt);
  let causedByApi = false;
  try { causedByApi = !!(ev.itemId && await kv.get('apiwrite:' + String(ev.itemId).slice(0, 120))); } catch (e) { /* stays false */ }
  const m = { source: 'jobber', receivedAt, topic, itemId: ev.itemId || null, occurredAt: ev.occurredAt || null, causedByApi, payload: body };
  if (topic === 'JOB_CLOSED' && !causedByApi) later(ctx, r20ObserveClose(env, kv, m));
  const f = relayFilterJobber(topic);
  if (!f.forward) { liveNote('jobber', topic); return j({ ok: true, ignored: topic + ' (filtered)' }); }
  liveNote('jobber', topic);
  later(ctx, topic === 'VISIT_COMPLETE' && !causedByApi ? r20Route(env, kv, key, m, 'close') : relayForward(env, kv, key, m));
  return j({ ok: true, accepted: topic });
}

// Device id field from the GPS vendor payload. No device id is hardcoded.
function bouncieIds(b) {
  const t = b.eventType;
  if (t === 'tripStart') return { itemId: b.transactionId || b.imei, occurredAt: b.start && b.start.timestamp };
  if (t === 'tripEnd') return { itemId: b.transactionId || b.imei, occurredAt: b.end && b.end.timestamp };
  if (t === 'applicationGeozone') { const g = b.geozone || {}; return { itemId: [b.imei, g.id, g.event].join('|'), occurredAt: g.timestamp }; }
  if (t === 'battery') return { itemId: b.imei, occurredAt: b.battery && b.battery.timestamp };
  if (t === 'mil') return { itemId: b.imei, occurredAt: b.mil && b.mil.timestamp };
  return { itemId: b.imei, occurredAt: '' };
}
async function bouncieHook(request, env, ctx) {
  const kv = env.SUBMISSIONS;
  if (!kv || !hasAll(env, ['BOUNCIE_AUTH_KEY', 'PING_ROUTINE_URL', 'PING_ROUTINE_SECRET'])) return j({ ok: false, error: 'not configured' }, 503);
  const a1 = request.headers.get('authorization') || '';
  const a2 = request.headers.get('x-bouncie-authorization') || '';
  const ok1 = await ctEqual(a1, env.BOUNCIE_AUTH_KEY), ok2 = await ctEqual(a2, env.BOUNCIE_AUTH_KEY);
  if (!((a1 && ok1) || (a2 && ok2))) return j({ ok: false, error: 'bad key' }, 401);
  const text = await request.text();
  if (text.length > MAX_BYTES) return j({ ok: false, error: 'too large' }, 413);
  let b;
  try { b = JSON.parse(text); } catch (e) { return j({ ok: true, ignored: 'bad json' }); }
  const t = String((b && b.eventType) || '');
  // Never set an Authorization header on this response. Bouncie treats that as a key rotation.
  if (!BOUNCIE_EVENTS.has(t)) return j({ ok: true, ignored: t || 'no eventType' });
  const f = relayFilterBouncie(t);
  if (!f.forward) return j({ ok: true, ignored: f.reason });
  const { itemId, occurredAt } = bouncieIds(b);
  const receivedAt = new Date().toISOString();
  const key = dedupeKey('bouncie', t, itemId, occurredAt);
  liveNote('bouncie', t);
  const m = { source: 'bouncie', receivedAt, eventType: t, payload: b };
  later(ctx, (t === 'tripStart' || t === 'tripEnd') ? r20Route(env, kv, key, m, 'trip') : relayForward(env, kv, key, m));
  return j({ ok: true, accepted: t });
}

async function oauthCallback(request, env, url, which) {
  const cfg = which === 'jobber'
    ? { idVar: 'JOBBER_CLIENT_ID', secretVar: 'JOBBER_CLIENT_SECRET', tokenUrl: JOBBER_TOKEN_URL, kvKey: 'jobber:oauth', name: 'Jobber' }
    : { idVar: 'BOUNCIE_CLIENT_ID', secretVar: 'BOUNCIE_CLIENT_SECRET', tokenUrl: BOUNCIE_TOKEN_URL, kvKey: 'bouncie:oauth', name: 'Bouncie' };
  const kv = env.SUBMISSIONS;
  if (request.method !== 'GET') return j({ ok: false, error: 'method' }, 405);
  if (!kv || !hasAll(env, [cfg.idVar, cfg.secretVar])) return new Response(cfg.name + ' connection is not configured yet', { status: 503 });
  if (url.searchParams.get('error')) return new Response(cfg.name + ' connection was not approved', { status: 400 });
  const code = url.searchParams.get('code') || '';
  if (!code) return new Response('Missing authorization code', { status: 400 });
  const redirectUri = url.origin + url.pathname;
  const fields = { client_id: env[cfg.idVar], client_secret: env[cfg.secretVar], grant_type: 'authorization_code', code, redirect_uri: redirectUri };
  const init = which === 'jobber'
    ? { method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded', accept: 'application/json' }, body: new URLSearchParams(fields).toString() }
    : { method: 'POST', headers: { 'content-type': 'application/json', accept: 'application/json' }, body: JSON.stringify(fields) };
  let r, tok;
  try {
    r = await fetch(cfg.tokenUrl, { ...init, signal: AbortSignal.timeout(15000) });
    tok = await r.json();
  } catch (e) { return new Response(cfg.name + ' token exchange failed (no response)', { status: 502 }); }
  if (!r.ok || !tok || !tok.access_token) return new Response(cfg.name + ' token exchange failed', { status: 502 });
  const now = Date.now();
  const rec = { ...tok, obtainedAt: new Date(now).toISOString(), expiresAt: tok.expires_in ? new Date(now + Number(tok.expires_in) * 1000).toISOString() : null, redirectUri };
  // Stored in KV only. The private Bouncie callback also keeps the authorization code
  // in that record so a lapsed refresh can be re-minted. The code is not copied here,
  // and neither value is written into the HTTP response.
  await kv.put(cfg.kvKey, JSON.stringify(rec));
  return new Response(cfg.name + ' connected', { headers: { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store', 'referrer-policy': 'no-referrer' } });
}
