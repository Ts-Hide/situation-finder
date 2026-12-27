// Suno slot-playlist worker for situation-finder.
//
// Why this exists: Suno has no playlist embed (suno.com/embed/playlist/<id>
// returns 404; only single-clip embeds exist) and the audio CDN requires
// signed URLs, so a static page cannot do interactive continuous playback.
// What does work: a Suno playlist page autoplays through its tracks once
// the listener presses play there. So this worker keeps a small pool of
// reusable public "slot" playlists and, per request, rewrites one slot's
// contents to the interactively selected tracks, then hands back the
// playlist URL. Verified 2026-12-28: remove/add via the official MCP is
// reflected in the public playlist page immediately.
//
// Finite playlists (pool size, default 8), unlimited interactive selections.
//
// Secrets / bindings (see worker/README.md):
//   KV binding: STATE            (OAuth client, refresh token, slot leases)
//   secret:     PASSPHRASE       (shared passphrase for /api/playlist)
//   secret:     SETUP_KEY        (guards the one-time OAuth setup)
//   var:        SLOT_PLAYLIST_IDS  comma-separated Suno playlist ids
//   var:        DATA_BASE_URL      e.g. https://ts-hide.github.io/situation-finder
//   var:        ALLOWED_ORIGIN     e.g. https://ts-hide.github.io

const MCP_URL = "https://api.suno.com/mcp";
const AUTH_BASE = "https://studio-api-prod.suno.com/api/v2/external/oauth";
const SCOPES = "api:v0 library:write offline_access";
const LEASE_MS = 40 * 60 * 1000; // a slot handed out recently is left alone

/* ---------------- pure helpers (unit-tested) ---------------- */

export function hashSeed(str) {
  let h = 2166136261;
  for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 16777619); }
  return h >>> 0;
}
export function mulberry32(seed) {
  let a = seed >>> 0;
  return function () {
    a |= 0; a = (a + 0x6D2B79F5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export function selectTracks(tracks, params) {
  const { valence = 0.3, arousal = 0.25, bpm = null, count = 12,
          seed = "default", genreBucket = null, mood = null } = params || {};
  const n = Math.max(1, Math.min(30, Math.floor(count) || 12));
  const rng = mulberry32(hashSeed(String(seed)));
  const scored = [];
  for (const t of tracks) {
    const clips = (t.tracks || []).filter(c => c && c.id);
    if (!clips.length) continue;
    if (genreBucket && t.genre_bucket !== genreBucket) continue;
    let s = 0;
    if (t.valence == null || t.arousal == null) s -= 1.25;
    else s -= Math.hypot(t.valence - valence, t.arousal - arousal) * 1.6;
    if (bpm && t.bpm) s -= Math.abs(Math.log2(t.bpm / bpm)) * 0.55;
    else if (bpm) s -= 0.25;
    if (mood && (t.mood_tags || []).includes(mood)) s += 0.38;
    s += rng() * 0.22; // redraw varies with seed
    scored.push({ t, clip: clips[0], s });
  }
  scored.sort((a, b) => b.s - a.s);
  const picked = [], bucket = {}, label = {};
  for (const { t, clip } of scored) {
    if (picked.length >= n) break;
    if (!genreBucket && (bucket[t.genre_bucket] || 0) >= Math.ceil(n / 3)) continue;
    if ((label[t.genre_label] || 0) >= 1) continue;
    picked.push({ id: t.id, clip_id: clip.id, title: t.title,
                  genre_label: t.genre_label, genre_bucket: t.genre_bucket,
                  bpm: t.bpm, valence: t.valence, arousal: t.arousal,
                  dur: clip.dur || null });
    bucket[t.genre_bucket] = (bucket[t.genre_bucket] || 0) + 1;
    label[t.genre_label] = (label[t.genre_label] || 0) + 1;
  }
  // Gentle arousal arc: low -> high -> low.
  picked.sort((a, b) => (a.arousal ?? 0) - (b.arousal ?? 0));
  return picked.filter((_, i) => i % 2 === 0)
    .concat(picked.filter((_, i) => i % 2 === 1).reverse());
}

// Least-recently-handed-out slot wins; slots leased within LEASE_MS are
// avoided unless every slot is leased (then the oldest lease is reused and
// the caller is told, so the UI can warn that a previous listener's queue
// may change).
export function chooseSlot(slotIds, leases, now) {
  let best = null, bestAt = Infinity, allLeased = true;
  for (const id of slotIds) {
    const at = leases[id] || 0;
    if (now - at >= LEASE_MS) allLeased = false;
    if (at < bestAt) { bestAt = at; best = id; }
  }
  return { slotId: best, reusedWhileLeased: allLeased && slotIds.length > 0 };
}

export function parseMcpBody(text, contentType, requestId) {
  const messages = [];
  if ((contentType || "").includes("text/event-stream")) {
    for (const block of text.split(/\r?\n\r?\n/)) {
      const data = block.split(/\r?\n/)
        .filter(l => l.startsWith("data:")).map(l => l.slice(5).trim()).join("\n");
      if (data) { try { messages.push(JSON.parse(data)); } catch { /* keepalive */ } }
    }
  } else if (text.trim()) {
    messages.push(JSON.parse(text));
  }
  const msg = messages.find(m => m && m.id === requestId) || messages[messages.length - 1];
  if (!msg) throw new Error("MCP returned no message");
  if (msg.error) throw new Error("MCP error: " + JSON.stringify(msg.error).slice(0, 300));
  return msg.result;
}

export function unwrapToolResult(result) {
  if (!result || typeof result !== "object") return result;
  if (result.structuredContent && typeof result.structuredContent === "object")
    return result.structuredContent;
  const content = result.content;
  if (Array.isArray(content)) {
    for (const item of content) {
      if (item && item.type === "text") {
        try { return JSON.parse(item.text); } catch { return { text: item.text }; }
      }
    }
  }
  return result;
}

/* ---------------- Suno MCP client ---------------- */

class SunoMcp {
  constructor(accessToken, fetchImpl = fetch) {
    this.token = accessToken;
    this.fetch = fetchImpl;
    this.session = null;
    this.seq = 0;
    this.protocol = "2025-11-25";
  }
  async send(method, params, notification = false) {
    this.seq += 1;
    const id = notification ? undefined : this.seq;
    const body = { jsonrpc: "2.0", method, params, ...(id ? { id } : {}) };
    const headers = {
      "Content-Type": "application/json",
      "Accept": "application/json, text/event-stream",
      "MCP-Protocol-Version": this.protocol,
      "Authorization": `Bearer ${this.token}`,
      "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    };
    if (this.session) headers["Mcp-Session-Id"] = this.session;
    const res = await this.fetch(MCP_URL, { method: "POST", headers, body: JSON.stringify(body) });
    const session = res.headers.get("Mcp-Session-Id");
    if (session) this.session = session;
    if (notification) {
      if (res.status !== 202 && !res.ok) throw new Error(`MCP notification HTTP ${res.status}`);
      return null;
    }
    const text = await res.text();
    if (!res.ok) throw new Error(`MCP HTTP ${res.status}: ${text.slice(0, 200)}`);
    return parseMcpBody(text, res.headers.get("Content-Type"), id);
  }
  async initialize() {
    const result = await this.send("initialize", {
      protocolVersion: this.protocol, capabilities: {},
      clientInfo: { name: "situation-finder-slot-worker", version: "1" },
    });
    if (result && typeof result.protocolVersion === "string")
      this.protocol = result.protocolVersion;
    await this.send("notifications/initialized", {}, true);
  }
  async callTool(name, args) {
    const result = await this.send("tools/call", { name, arguments: args });
    if (result && result.isError)
      throw new Error(`tool ${name} failed: ${JSON.stringify(unwrapToolResult(result)).slice(0, 300)}`);
    return unwrapToolResult(result);
  }
}

/* ---------------- OAuth (refresh token held in KV) ---------------- */

async function sha256B64Url(text) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return btoa(String.fromCharCode(...new Uint8Array(digest)))
    .replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}
function randomToken(bytes = 32) {
  const buf = new Uint8Array(bytes);
  crypto.getRandomValues(buf);
  return btoa(String.fromCharCode(...buf)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

async function ensureClient(env, redirectUri) {
  let clientId = await env.STATE.get("oauth_client_id");
  if (clientId) return clientId;
  const res = await fetch(`${AUTH_BASE}/register/`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      client_name: "situation-finder slot worker",
      redirect_uris: [redirectUri],
      grant_types: ["authorization_code", "refresh_token"],
      response_types: ["code"],
      token_endpoint_auth_method: "none",
      scope: SCOPES,
    }),
  });
  if (!res.ok) throw new Error(`client registration HTTP ${res.status}`);
  const data = await res.json();
  clientId = data.client_id;
  if (!clientId) throw new Error("client registration returned no client_id");
  await env.STATE.put("oauth_client_id", clientId);
  return clientId;
}

async function getAccessToken(env) {
  const cached = await env.STATE.get("access_token", "json");
  if (cached && cached.expires_at > Date.now() + 60_000) return cached.token;
  const refresh = await env.STATE.get("refresh_token");
  if (!refresh) throw new Error("not set up: run /oauth/start once (see worker/README.md)");
  const clientId = await env.STATE.get("oauth_client_id");
  const res = await fetch(`${AUTH_BASE}/token/`, {
    method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "refresh_token", refresh_token: refresh, client_id: clientId || "",
    }),
  });
  if (!res.ok) throw new Error(`token refresh HTTP ${res.status}; re-run /oauth/start`);
  const data = await res.json();
  if (data.refresh_token) await env.STATE.put("refresh_token", data.refresh_token); // rotation
  await env.STATE.put("access_token", JSON.stringify({
    token: data.access_token,
    expires_at: Date.now() + (data.expires_in || 3600) * 1000,
  }));
  return data.access_token;
}

/* ---------------- track data ---------------- */

let trackCache = { at: 0, tracks: null };
async function loadTracks(env) {
  if (trackCache.tracks && Date.now() - trackCache.at < 3600_000) return trackCache.tracks;
  const base = (env.DATA_BASE_URL || "").replace(/\/$/, "");
  if (!base) throw new Error("DATA_BASE_URL is not configured");
  const [a, b] = await Promise.all([
    fetch(`${base}/data/tracks.json`).then(r => { if (!r.ok) throw new Error("tracks.json " + r.status); return r.json(); }),
    fetch(`${base}/data/sweep.json`).then(r => { if (!r.ok) throw new Error("sweep.json " + r.status); return r.json(); }),
  ]);
  trackCache = { at: Date.now(), tracks: a.concat(b) };
  return trackCache.tracks;
}

/* ---------------- HTTP handler ---------------- */

function corsHeaders(env, request) {
  const origin = request.headers.get("Origin") || "";
  const allowed = (env.ALLOWED_ORIGIN || "").split(",").map(s => s.trim()).filter(Boolean);
  const ok = allowed.includes(origin) || /^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/.test(origin);
  return {
    "Access-Control-Allow-Origin": ok ? origin : (allowed[0] || "null"),
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, X-Passphrase",
    "Vary": "Origin",
  };
}
function json(env, request, status, obj) {
  return new Response(JSON.stringify(obj), {
    status, headers: { "Content-Type": "application/json", ...corsHeaders(env, request) },
  });
}
function timingSafeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

export async function handlePlaylist(env, request, deps = {}) {
  if (!env.PASSPHRASE || !timingSafeEqual(request.headers.get("X-Passphrase") || "", env.PASSPHRASE))
    return json(env, request, 401, { error: "passphrase required" });
  let params;
  try { params = await request.json(); } catch { return json(env, request, 400, { error: "invalid JSON" }); }
  const slotIds = (env.SLOT_PLAYLIST_IDS || "").split(",").map(s => s.trim()).filter(Boolean);
  if (!slotIds.length) return json(env, request, 500, { error: "SLOT_PLAYLIST_IDS is not configured" });

  const tracks = deps.tracks || await loadTracks(env);
  const picked = selectTracks(tracks, params);
  if (!picked.length) return json(env, request, 422, { error: "no tracks matched" });

  const leases = (await env.STATE.get("slot_leases", "json")) || {};
  const { slotId, reusedWhileLeased } = chooseSlot(slotIds, leases, Date.now());

  const mcp = deps.mcp || new SunoMcp(await getAccessToken(env));
  if (!deps.mcp) await mcp.initialize();

  // Clear the slot, then fill it. Order of addition is playlist order.
  const existing = [];
  let cursor = null;
  do {
    const page = await mcp.callTool("playlists-list-clips",
      { id: slotId, limit: 50, ...(cursor ? { cursor } : {}) });
    for (const item of page.items || []) if (item.id) existing.push(item.id);
    cursor = page.next_cursor || null;
  } while (cursor);
  if (existing.length)
    await mcp.callTool("playlists-remove-clips", { id: slotId, clip_ids: existing.slice(0, 100) });
  const added = await mcp.callTool("playlists-add-clips",
    { id: slotId, clip_ids: picked.map(t => t.clip_id) });
  const failed = (added && added.failed) || [];

  leases[slotId] = Date.now();
  await env.STATE.put("slot_leases", JSON.stringify(leases));

  return json(env, request, 200, {
    playlist_id: slotId,
    playlist_url: `https://suno.com/playlist/${slotId}`,
    reused_while_leased: reusedWhileLeased,
    failed,
    tracks: picked,
  });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "OPTIONS")
      return new Response(null, { status: 204, headers: corsHeaders(env, request) });
    try {
      if (url.pathname === "/health")
        return json(env, request, 200, { ok: true });
      if (url.pathname === "/api/playlist" && request.method === "POST")
        return await handlePlaylist(env, request);
      if (url.pathname === "/oauth/start") {
        if (!env.SETUP_KEY || !timingSafeEqual(url.searchParams.get("key") || "", env.SETUP_KEY))
          return new Response("setup key required", { status: 401 });
        const redirectUri = `${url.origin}/oauth/callback`;
        const clientId = await ensureClient(env, redirectUri);
        const verifier = randomToken(48);
        const state = randomToken(24);
        await env.STATE.put("oauth_pending", JSON.stringify({ verifier, state, redirectUri }),
          { expirationTtl: 600 });
        const auth = new URL(`${AUTH_BASE}/authorize/`);
        auth.search = new URLSearchParams({
          response_type: "code", client_id: clientId, redirect_uri: redirectUri,
          scope: SCOPES, state, code_challenge: await sha256B64Url(verifier),
          code_challenge_method: "S256", resource: MCP_URL,
        }).toString();
        return Response.redirect(auth.toString(), 302);
      }
      if (url.pathname === "/oauth/callback") {
        const pending = await env.STATE.get("oauth_pending", "json");
        const code = url.searchParams.get("code");
        if (!pending || !code || url.searchParams.get("state") !== pending.state)
          return new Response("invalid or expired setup state; start again", { status: 400 });
        const clientId = await env.STATE.get("oauth_client_id");
        const res = await fetch(`${AUTH_BASE}/token/`, {
          method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" },
          body: new URLSearchParams({
            grant_type: "authorization_code", code, client_id: clientId || "",
            redirect_uri: pending.redirectUri, code_verifier: pending.verifier,
          }),
        });
        if (!res.ok) return new Response(`token exchange failed HTTP ${res.status}`, { status: 502 });
        const data = await res.json();
        if (!data.refresh_token)
          return new Response("no refresh token returned; check offline_access scope", { status: 502 });
        await env.STATE.put("refresh_token", data.refresh_token);
        await env.STATE.delete("oauth_pending");
        await env.STATE.delete("access_token");
        return new Response("Suno slot worker is set up. You can close this tab.",
          { headers: { "Content-Type": "text/plain; charset=utf-8" } });
      }
      return json(env, request, 404, { error: "not found" });
    } catch (e) {
      return json(env, request, 500, { error: String(e && e.message || e) });
    }
  },
};
