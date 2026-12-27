#!/usr/bin/env python3
"""Build preset mood playlist selections for situation-finder player.

Reads repo/data/tracks.json + sweep.json, scores every track against each
preset (valence/arousal/tempo/mood_tags), picks 12 with diversity limits,
orders them on a gentle arousal arc, and writes mood_playlists.json
(selection only; Suno playlist creation is a separate step).
Deterministic: same input -> same selection (seeded jitter).
"""
import json, math, os, random, sys

BASE = os.path.expanduser("~/workspace/situation-finder-work")
DATA = os.path.join(BASE, "repo", "data")
OUT = os.path.join(BASE, "mood_playlists_selection.json")

PRESETS = [
    {"key": "night",     "name": "夜の作業", "desc": "落ち着いて手を動かす", "v": 0.10, "a": -0.20, "bpm": 104, "moods": ["nocturnal", "smooth", "atmospheric"]},
    {"key": "morning",   "name": "朝の出発", "desc": "軽やかに一日を始める", "v": 0.60, "a": 0.35,  "bpm": 104, "moods": ["bright", "warm", "uplifting"]},
    {"key": "fest",      "name": "祭り",     "desc": "にぎやかに盛り上がる", "v": 0.75, "a": 0.85,  "bpm": 132, "moods": ["festive", "energetic", "groovy"]},
    {"key": "sleep",     "name": "眠り",     "desc": "静かに沈んでいく",     "v": 0.15, "a": -0.85, "bpm": 72,  "moods": ["calm", "dreamy", "sparse", "meditative"]},
    {"key": "focus",     "name": "集中",     "desc": "邪魔をしない推進力",   "v": 0.20, "a": -0.10, "bpm": 104, "moods": ["minimal", "hypnotic", "smooth"]},
    {"key": "drive",     "name": "ドライブ", "desc": "景色が流れていく",     "v": 0.55, "a": 0.55,  "bpm": 132, "moods": ["driving", "groovy", "urban"]},
    {"key": "rain",      "name": "雨の日",   "desc": "しっとり物思い",       "v": -0.25, "a": -0.45, "bpm": 72, "moods": ["melancholic", "nostalgic", "warm"]},
    {"key": "celebrate", "name": "祝い",     "desc": "晴れやかに華やぐ",     "v": 0.80, "a": 0.60,  "bpm": 104, "moods": ["festive", "bright", "warm"]},
    {"key": "any",       "name": "おまかせ", "desc": "幅広く良いところを",   "v": 0.30, "a": 0.25,  "bpm": None, "moods": []},
]
N = 12

def load_tracks():
    tracks = []
    for fn in ("tracks.json", "sweep.json"):
        with open(os.path.join(DATA, fn), encoding="utf-8") as f:
            tracks.extend(json.load(f))
    # keep only tracks with a playable clip id
    out = []
    for t in tracks:
        clips = [c for c in (t.get("tracks") or []) if c.get("id")]
        if clips:
            t = dict(t)
            t["clip"] = clips[0]
            out.append(t)
    return out

def score(t, p, rng):
    v = t.get("valence"); a = t.get("arousal"); bpm = t.get("bpm")
    s = 0.0
    # valence/arousal distance (missing = neutral penalty)
    if v is None or a is None:
        s -= 1.25  # unknown mood: only fill in when nothing better exists
    else:
        s -= math.hypot(v - p["v"], a - p["a"]) * 1.6
    if p["bpm"] and bpm:
        s -= abs(math.log2(bpm / p["bpm"])) * 0.55
    elif p["bpm"]:
        s -= 0.25
    tags = set(t.get("mood_tags") or [])
    s += 0.38 * len(tags & set(p["moods"]))
    s += rng.uniform(0, 0.22)  # seeded jitter so presets are not pure top-N
    return s

def select(tracks, p, used_globally):
    rng = random.Random("mood-" + p["key"] + "-20261228")
    ranked = sorted(tracks, key=lambda t: score(t, p, rng), reverse=True)
    picked, bucket_count, label_count = [], {}, {}
    for t in ranked:
        if len(picked) >= N:
            break
        if t["id"] in used_globally:      # presets should not share tracks
            continue
        b, lab = t.get("genre_bucket"), t.get("genre_label")
        if bucket_count.get(b, 0) >= 4:   # diversity cap per bucket
            continue
        if label_count.get(lab, 0) >= 1:  # no same genre_label twice
            continue
        picked.append(t)
        bucket_count[b] = bucket_count.get(b, 0) + 1
        label_count[lab] = label_count.get(lab, 0) + 1
    # gentle arc: sort by arousal, then interleave low->high->low
    picked.sort(key=lambda t: (t.get("arousal") if t.get("arousal") is not None else 0))
    arc = picked[::2] + picked[1::2][::-1]
    return arc

def main():
    tracks = load_tracks()
    print(f"tracks with clips: {len(tracks)}")
    used, result = set(), []
    for p in PRESETS:
        arc = select(tracks, p, used)
        used.update(t["id"] for t in arc)
        total = sum((t["clip"].get("dur") or 0) for t in arc)
        entry = {
            "key": p["key"], "name": p["name"], "desc": p["desc"],
            "playlist_id": None, "playlist_url": None, "embed_url": None,
            "total_sec": round(total),
            "tracks": [{
                "id": t["id"], "clip_id": t["clip"]["id"], "title": t["title"],
                "genre_label": t.get("genre_label"), "genre_bucket": t.get("genre_bucket"),
                "bpm": t.get("bpm"), "valence": t.get("valence"), "arousal": t.get("arousal"),
                "dur": t["clip"].get("dur"),
            } for t in arc],
        }
        result.append(entry)
        print(f"{p['name']}: {len(arc)} tracks, {round(total/60)} min")
        for t in arc:
            print(f"  {t['id']:10s} v={t.get('valence')} a={t.get('arousal')} bpm={t.get('bpm')} {t.get('genre_bucket')}/{t.get('genre_label')}")
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"generated": "2026-12-28", "presets": result}, f, ensure_ascii=False, indent=1)
    print("wrote", OUT)

if __name__ == "__main__":
    main()
