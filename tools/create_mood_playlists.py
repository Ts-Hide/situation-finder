#!/usr/bin/env python3
"""Create mood playlists on Suno via the custom.suno MCP helper.

Idempotent: existing playlists named <prefix><name> are reused (and their
clips are not re-added). Writes playlist ids back into the selection file
and, with --page-out, a page-facing JSON copy.

Defaults reproduce the original preset flow:
  python3 tools/create_mood_playlists.py
Quantized grid fallback (50 playlists; see tools/build_mood_grid.py):
  python3 tools/build_mood_grid.py
  python3 tools/create_mood_playlists.py \
      --selection mood_grid_selection.json \
      --prefix '雰囲気グリッド｜' --page-out data/mood_grid.json

Note: Suno has no playlist embed (suno.com/embed/playlist/<id> is 404,
verified 2026-12-28). Playback happens on the playlist page itself,
which autoplays through its tracks after one play press. So no
embed_url is emitted any more.
"""
import argparse, json, os, subprocess, sys, tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = os.path.expanduser("~/workspace/situation-finder-work")
CLIENT = os.path.expanduser("~/workspace/custom-connectors/custom.suno/bin/client.py")


def call(tool, args):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(args, f)
        path = f.name
    try:
        r = subprocess.run([sys.executable, CLIENT, "call-tool", "--name", tool,
                            "--arguments-file", path],
                           capture_output=True, text=True, timeout=120)
    finally:
        os.unlink(path)
    if r.returncode != 0:
        raise RuntimeError(f"{tool} failed: {r.stderr[-500:]} {r.stdout[-500:]}")
    return json.loads(r.stdout)


def unwrap(resp):
    # MCP result may nest JSON text; normalise to dict
    if isinstance(resp, dict):
        for key in ("structuredContent", "result"):
            if isinstance(resp.get(key), dict):
                return unwrap(resp[key])
        content = resp.get("content")
        if isinstance(content, list):
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    try:
                        return json.loads(item["text"])
                    except Exception:
                        return {"text": item["text"]}
    return resp


def resolve(path):
    if os.path.isabs(path) or os.path.exists(path):
        return path
    for base in (REPO, WORK):
        cand = os.path.join(base, path)
        if os.path.exists(cand):
            return cand
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selection", default="mood_playlists_selection.json")
    ap.add_argument("--prefix", default="雰囲気プレイリスト｜")
    ap.add_argument("--page-out", default="data/mood_playlists.json")
    ap.add_argument("--dry-run", action="store_true",
                    help="list what would be created/reused, write nothing")
    args = ap.parse_args()
    sel_path = resolve(args.selection)

    me = unwrap(call("account-me", {}))
    print("account:", me.get("handle") or me.get("display_name") or me)
    existing = {}
    cursor = None
    while True:
        q = {"query": args.prefix.rstrip("｜"), "limit": 50}
        if cursor:
            q["cursor"] = cursor
        page = unwrap(call("playlists-list", q))
        for pl in page.get("playlists") or page.get("items") or []:
            existing[pl.get("name")] = pl
        cursor = page.get("next_cursor")
        if not cursor:
            break
    print("existing:", sorted(existing))

    data = json.load(open(sel_path, encoding="utf-8"))
    for preset in data["presets"]:
        name = args.prefix + preset["name"]
        pl = existing.get(name)
        if pl:
            pid = pl["id"]
            print(f"reuse {name}: {pid}")
        elif args.dry_run:
            print(f"would create {name} ({len(preset['tracks'])} tracks)")
            continue
        else:
            created = unwrap(call("playlists-create", {
                "name": name,
                "description": f"{preset['desc']}。situation-finder の雰囲気プレイリスト（{len(preset['tracks'])}曲）。",
                "visibility": "public",
            }))
            pid = created.get("id") or created.get("playlist_id")
            if not pid:
                raise RuntimeError(f"create {name}: no id in {created}")
            print(f"created {name}: {pid}")
            clip_ids = [t["clip_id"] for t in preset["tracks"]]
            added = unwrap(call("playlists-add-clips", {"id": pid, "clip_ids": clip_ids}))
            print(f"  add-clips: {json.dumps(added, ensure_ascii=False)[:300]}")
        preset["playlist_id"] = pid
        preset["playlist_url"] = f"https://suno.com/playlist/{pid}"
        preset.pop("embed_url", None)  # playlist embed does not exist (404)

    if args.dry_run:
        print("dry-run: nothing written")
        return
    with open(sel_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    page = {"generated": data["generated"], "presets": [{
        "key": p["key"], "name": p["name"], "desc": p["desc"],
        "valence": p.get("valence"), "arousal": p.get("arousal"),
        "variant": p.get("variant"),
        "playlist_id": p["playlist_id"], "playlist_url": p["playlist_url"],
        "total_sec": p["total_sec"],
        "tracks": [{"id": t["id"], "clip_id": t["clip_id"], "title": t["title"],
                    "genre_label": t["genre_label"], "dur": t["dur"]} for t in p["tracks"]],
    } for p in data["presets"]]}
    out = args.page_out if os.path.isabs(args.page_out) else os.path.join(REPO, args.page_out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(page, f, ensure_ascii=False, indent=1)
    print("wrote", out)


if __name__ == "__main__":
    main()
