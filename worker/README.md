# Suno slot worker — interactive playlist generation

## Why

A static page cannot create Suno playlists, and Suno has no playlist
embed (`suno.com/embed/playlist/<id>` returns 404; only single-clip
embeds exist — verified 2026-12-28). The audio CDN requires signed
URLs. What works: **a Suno playlist page autoplays through its tracks**
after one play press there.

Pre-creating a playlist for every parameter combination would need
unbounded playlists. Instead this worker keeps a **finite pool of 8
reusable public slot playlists** and rewrites one slot's contents per
request (remove all clips, add the selected ones). Verified
2026-12-28: the public playlist page reflects the swap immediately.
Slots rotate with a 40-minute lease so a listener's queue is not
rewritten under them unless all 8 slots are in use.

## Flow

```
player.html (GitHub Pages)
  POST /api/playlist {valence, arousal, bpm, count, seed, genreBucket, mood}
  header X-Passphrase: <shared passphrase>
        |
        v
this worker --select--> tracks.json + sweep.json (GitHub Pages data)
            --MCP-----> playlists-list-clips / remove / add on one slot
        |
        v
{ playlist_url, tracks } -> page shows an "open in Suno" button;
listener presses play once on Suno and it plays through continuously.
```

## Setup (one time, account owner)

1. `cd worker && wrangler kv namespace create STATE` and put the id in
   `wrangler.toml`.
2. `wrangler secret put PASSPHRASE` and `wrangler secret put SETUP_KEY`
   (choose both; the passphrase is what the player page asks for).
3. `wrangler deploy`
4. Open `https://<worker>/oauth/start?key=<SETUP_KEY>` and approve the
   Suno OAuth consent. Scopes requested are minimal:
   `api:v0 library:write offline_access` (no credits, no download).
   The refresh token is stored in KV and rotated on refresh; it never
   reaches the browser.
5. Put the worker URL in `../data/player_config.json` as `worker_url`
   and publish. Until then the player page falls back to
   selection + request-text copy.

Slot playlists already exist (雰囲気スロット｜1〜8, ids in
`wrangler.toml`); recreate/extend with
`python3 tools/create_slot_playlists.py --count 8` (idempotent).

## Security notes

- `/api/playlist` requires the passphrase; without it anyone could
  rewrite the slots (not a data risk, but a nuisance and an API-quota
  risk). CORS is limited to the Pages origin.
- The OAuth setup endpoint requires `SETUP_KEY`; after setup the
  refresh token lives only in KV.
- The worker can only call playlist read/remove/add through the
  official MCP with the granted scopes; it cannot spend credits.

## Tests

`node worker/test/worker.test.mjs` — selection, slot leasing, MCP
parsing, and the full request flow against a fake MCP (no network).
Live Suno behaviour verified separately: slot swap reflected in the
public playlist page immediately (2026-12-28). Worker deployment and
the OAuth consent step require the account owner and are not yet done.
