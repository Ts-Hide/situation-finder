#!/usr/bin/env python3
"""Create the reusable slot playlists for the slot worker (idempotent).

The pool is finite (default 8): the worker rewrites a slot's contents per
interactive selection instead of creating a new playlist each time.
Prints SLOT_PLAYLIST_IDS=... for worker/wrangler.toml.
"""
import argparse, json, os, subprocess, sys, tempfile

CLIENT = os.path.expanduser("~/workspace/custom-connectors/custom.suno/bin/client.py")
PREFIX = "雰囲気スロット｜"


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
    d = json.loads(r.stdout)
    txt = d["content"][0]["text"]
    try:
        return json.loads(txt)
    except Exception:
        return {"text": txt}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=8)
    args = ap.parse_args()

    existing = {}
    cursor = None
    while True:
        q = {"query": "雰囲気スロット", "limit": 50}
        if cursor:
            q["cursor"] = cursor
        page = call("playlists-list", q)
        for pl in page.get("playlists") or page.get("items") or []:
            existing[pl.get("name")] = pl
        cursor = page.get("next_cursor")
        if not cursor:
            break

    ids = []
    for i in range(1, args.count + 1):
        name = f"{PREFIX}{i}"
        if name in existing:
            pid = existing[name]["id"]
            print(f"reuse {name}: {pid}")
        else:
            created = call("playlists-create", {
                "name": name,
                "description": "situation-finder インタラクティブ選曲用の再利用スロット。中身は選曲のたびに差し替わります。",
                "visibility": "public",
            })
            pid = created.get("id") or created.get("playlist_id")
            if not pid:
                raise RuntimeError(f"create {name}: no id in {created}")
            print(f"created {name}: {pid}")
        ids.append(pid)
    print("SLOT_PLAYLIST_IDS=" + ",".join(ids))


if __name__ == "__main__":
    main()
