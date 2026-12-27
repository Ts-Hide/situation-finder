#!/usr/bin/env python3
"""Create the preset mood playlists on Suno via the custom.suno MCP helper.

Idempotent: existing playlists named 雰囲気プレイリスト｜<name> are reused
(and their clips are not re-added). Writes playlist ids back into
mood_playlists_selection.json and data/mood_playlists.json (for the page).
"""
import json, os, subprocess, sys, tempfile

BASE = os.path.expanduser("~/workspace/situation-finder-work")
SEL = os.path.join(BASE, "mood_playlists_selection.json")
CLIENT = os.path.expanduser("~/workspace/custom-connectors/custom.suno/bin/client.py")
PREFIX = "雰囲気プレイリスト｜"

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

def main():
    me = unwrap(call("account-me", {}))
    print("account:", me.get("handle") or me.get("display_name") or me)
    existing = {}
    cursor = None
    while True:
        args = {"query": "雰囲気プレイリスト", "limit": 50}
        if cursor:
            args["cursor"] = cursor
        page = unwrap(call("playlists-list", args))
        for pl in page.get("items", []):
            existing[pl.get("name")] = pl
        cursor = page.get("next_cursor")
        if not cursor:
            break
    print("existing mood playlists:", list(existing))

    data = json.load(open(SEL, encoding="utf-8"))
    for preset in data["presets"]:
        name = PREFIX + preset["name"]
        pl = existing.get(name)
        if pl:
            pid = pl["id"]
            print(f"reuse {name}: {pid}")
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
        preset["embed_url"] = f"https://suno.com/embed/playlist/{pid}"

    with open(SEL, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    # page-facing copy (no need for full track metadata duplication beyond display)
    page = {"generated": data["generated"], "presets": [{
        "key": p["key"], "name": p["name"], "desc": p["desc"],
        "playlist_id": p["playlist_id"], "playlist_url": p["playlist_url"],
        "embed_url": p["embed_url"], "total_sec": p["total_sec"],
        "tracks": [{"id": t["id"], "clip_id": t["clip_id"], "title": t["title"],
                    "genre_label": t["genre_label"], "dur": t["dur"]} for t in p["tracks"]],
    } for p in data["presets"]]}
    out = os.path.join(BASE, "mood_playlists.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(page, f, ensure_ascii=False, indent=1)
    print("wrote", out)

if __name__ == "__main__":
    main()
