// Mock tests for the slot worker: selection, slot leasing, MCP parsing,
// and the full /api/playlist flow with a fake Suno MCP (no network).
// Run: node worker/test/worker.test.mjs
import assert from "node:assert";
import worker, { selectTracks, chooseSlot, parseMcpBody, unwrapToolResult, handlePlaylist }
  from "../src/index.js";

const tracks = [];
for (let i = 0; i < 200; i++) {
  tracks.push({
    id: "T" + i, title: "曲" + i,
    genre_label: "g" + (i % 40), genre_bucket: ["ロック", "ポップス", "ジャズ", "電子系"][i % 4],
    bpm: 60 + (i % 100), valence: -0.8 + (i % 17) / 10, arousal: -0.9 + (i % 19) / 10,
    mood_tags: i % 5 === 0 ? ["calm"] : [],
    tracks: [{ id: "clip-" + i, dur: 180 }],
  });
}

// selection: count, diversity, seed redraw varies, exact params honoured
const a = selectTracks(tracks, { valence: 0.6, arousal: 0.5, bpm: 120, count: 12, seed: "s1" });
assert.equal(a.length, 12);
assert.equal(new Set(a.map(t => t.genre_label)).size, 12, "no repeated genre_label");
const b = selectTracks(tracks, { valence: 0.6, arousal: 0.5, bpm: 120, count: 12, seed: "s2" });
assert.notDeepEqual(a.map(t => t.id), b.map(t => t.id), "redraw with new seed differs");
const calm = selectTracks(tracks, { valence: 0, arousal: -0.8, count: 8, seed: "s1", mood: "calm" });
assert.equal(calm.length, 8);
assert.equal(selectTracks(tracks, { count: 99, seed: "s1" }).length, 30, "count clamped");

// slot leasing: LRU wins, leased slots avoided, all-leased flagged
const now = 1_000_000_000;
assert.deepEqual(chooseSlot(["s1", "s2"], { s1: now - 1000, s2: 0 }, now),
  { slotId: "s2", reusedWhileLeased: false });
assert.deepEqual(chooseSlot(["s1", "s2"], { s1: now - 1000, s2: now - 2000 }, now),
  { slotId: "s2", reusedWhileLeased: true });

// MCP body parsing: JSON and SSE, error propagation
assert.deepEqual(parseMcpBody('{"jsonrpc":"2.0","id":3,"result":{"ok":1}}', "application/json", 3), { ok: 1 });
const sse = 'event: message\ndata: {"jsonrpc":"2.0","id":2,"result":{"ok":2}}\n\n';
assert.deepEqual(parseMcpBody(sse, "text/event-stream", 2), { ok: 2 });
assert.throws(() => parseMcpBody('{"jsonrpc":"2.0","id":1,"error":{"code":-1}}', "application/json", 1));
assert.deepEqual(unwrapToolResult({ content: [{ type: "text", text: '{"items":[]}' }] }), { items: [] });

// full flow with fake KV + fake MCP
function fakeEnv() {
  const store = new Map();
  return {
    PASSPHRASE: "pw", SETUP_KEY: "setup",
    SLOT_PLAYLIST_IDS: "slot-a,slot-b",
    DATA_BASE_URL: "https://example.invalid",
    ALLOWED_ORIGIN: "https://ts-hide.github.io",
    STATE: {
      async get(k, type) { const v = store.get(k); return type === "json" && v ? JSON.parse(v) : (v ?? null); },
      async put(k, v) { store.set(k, v); },
      async delete(k) { store.delete(k); },
    },
    _store: store,
  };
}
const calls = [];
const fakeMcp = {
  async callTool(name, args) {
    calls.push([name, args]);
    if (name === "playlists-list-clips") return { items: [{ id: "old-1" }, { id: "old-2" }] };
    if (name === "playlists-remove-clips") return { removed: args.clip_ids };
    if (name === "playlists-add-clips") return { added: args.clip_ids, failed: [] };
    throw new Error("unexpected tool " + name);
  },
};
const env = fakeEnv();
const req = (pw) => new Request("https://worker.example/api/playlist", {
  method: "POST",
  headers: { "Content-Type": "application/json", "X-Passphrase": pw, "Origin": "https://ts-hide.github.io" },
  body: JSON.stringify({ valence: 0.2, arousal: 0.1, bpm: 104, count: 12, seed: "abc" }),
});
let res = await handlePlaylist(env, req("wrong"), { tracks, mcp: fakeMcp });
assert.equal(res.status, 401, "wrong passphrase rejected");
res = await handlePlaylist(env, req("pw"), { tracks, mcp: fakeMcp });
assert.equal(res.status, 200);
const out = await res.json();
assert.equal(out.playlist_url, "https://suno.com/playlist/slot-a");
assert.equal(out.tracks.length, 12);
assert.deepEqual(calls.map(c => c[0]),
  ["playlists-list-clips", "playlists-remove-clips", "playlists-add-clips"]);
assert.deepEqual(calls[1][1].clip_ids, ["old-1", "old-2"], "slot cleared first");
assert.equal(calls[2][1].clip_ids.length, 12, "selected clips added in order");
// second request goes to the other slot (lease rotation)
res = await handlePlaylist(env, req("pw"), { tracks, mcp: fakeMcp });
assert.equal((await res.json()).playlist_id, "slot-b", "slots rotate");

// health + 404 through the default handler
res = await worker.fetch(new Request("https://worker.example/health"), env);
assert.equal(res.status, 200);
res = await worker.fetch(new Request("https://worker.example/nope"), env);
assert.equal(res.status, 404);

console.log("worker tests: all passed");
