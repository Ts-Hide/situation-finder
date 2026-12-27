#!/usr/bin/env python3
"""Quantized mood-grid selections: the no-server fallback.

Interactive selection cannot create Suno playlists from a static page.
The slot worker (worker/) solves it properly with a finite pool of
reusable playlists. If no server is available, the parameter space can
instead be quantized ahead of time:

  valence 5 steps (-0.6 .. 0.8) x arousal 5 steps (-0.75 .. 0.9)
  x 2 redraw variants = 50 playlists of 12 tracks.

Measured on the current 1,431 tracks (2026-12-28):
  - snapping a slider point to the nearest cell centre moves it at most
    (0.17, 0.21), distance <= 0.27 in valence/arousal space;
  - adjacent cells share on average 1.6 of 12 tracks, so moving one step
    audibly changes the list;
  - tempo is folded into arousal (arousal/bpm correlation 0.62), and the
    count is fixed at 12; genre/mood filters are not representable.
  - variants exclude the previous variant's picks, so a redraw is a
    genuinely different list (plain reseeding overlapped ~6/12).

50 public playlists is finite but clutters the profile; that is why this
is the fallback and the slot worker (8 playlists, exact parameters) is
the recommendation. This script only writes selections; creating the
playlists is tools/create_mood_playlists.py --selection ... (idempotent).
"""
import json, math, os, random, sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(BASE, "data")
OUT = os.path.join(BASE, "mood_grid_selection.json")

VALENCES = [-0.6, -0.25, 0.1, 0.45, 0.8]
AROUSALS = [-0.75, -0.34, 0.08, 0.49, 0.9]
VARIANTS = 2
N = 12
V_LABELS = ["沈んだ", "陰り", "穏やか", "明るい", "晴れやか"]
A_LABELS = ["静止", "落ち着き", "歩行", "推進", "高揚"]


def load_tracks():
    tracks = []
    for fn in ("tracks.json", "sweep.json"):
        with open(os.path.join(DATA, fn), encoding="utf-8") as f:
            tracks.extend(json.load(f))
    out = []
    for t in tracks:
        clips = [c for c in (t.get("tracks") or []) if c.get("id")]
        if clips:
            t = dict(t)
            t["clip"] = clips[0]
            out.append(t)
    return out


def bpm_target(arousal):
    # arousal/bpm correlation is 0.62 in this corpus; fold tempo in.
    return round(max(64, min(150, 104 + arousal * 42)))


def select(tracks, v0, a0, seed, exclude_ids):
    rng = random.Random(seed)
    bpm0 = bpm_target(a0)
    scored = []
    for t in tracks:
        if t["id"] in exclude_ids:
            continue
        v, a, bpm = t.get("valence"), t.get("arousal"), t.get("bpm")
        s = -1.25 if (v is None or a is None) else -math.hypot(v - v0, a - a0) * 1.6
        if bpm:
            s -= abs(math.log2(bpm / bpm0)) * 0.55
        else:
            s -= 0.25
        s += rng.uniform(0, 0.22)
        scored.append((s, t))
    scored.sort(key=lambda x: -x[0])
    picked, bucket, label = [], {}, {}
    for _, t in scored:
        if len(picked) >= N:
            break
        if bucket.get(t["genre_bucket"], 0) >= 4:
            continue
        if label.get(t["genre_label"], 0) >= 1:
            continue
        picked.append(t)
        bucket[t["genre_bucket"]] = bucket.get(t["genre_bucket"], 0) + 1
        label[t["genre_label"]] = label.get(t["genre_label"], 0) + 1
    picked.sort(key=lambda t: t.get("arousal") if t.get("arousal") is not None else 0)
    return picked[::2] + picked[1::2][::-1]


def main():
    tracks = load_tracks()
    presets = []
    for ai, a0 in enumerate(AROUSALS):
        for vi, v0 in enumerate(VALENCES):
            exclude = set()
            for variant in range(VARIANTS):
                arc = select(tracks, v0, a0,
                             f"grid-v{vi}-a{ai}-r{variant}-20261228", exclude)
                exclude.update(t["id"] for t in arc)
                name = f"{V_LABELS[vi]}×{A_LABELS[ai]}"
                if variant:
                    name += f" その{variant + 1}"
                presets.append({
                    "key": f"grid-v{vi}-a{ai}-r{variant}",
                    "name": name,
                    "desc": f"明るさ{v0:+.2f}・熱量{a0:+.2f}付近（量子化セル）",
                    "valence": v0, "arousal": a0, "variant": variant,
                    "playlist_id": None, "playlist_url": None,
                    "total_sec": round(sum((t["clip"].get("dur") or 0) for t in arc)),
                    "tracks": [{
                        "id": t["id"], "clip_id": t["clip"]["id"], "title": t["title"],
                        "genre_label": t.get("genre_label"),
                        "genre_bucket": t.get("genre_bucket"),
                        "bpm": t.get("bpm"), "valence": t.get("valence"),
                        "arousal": t.get("arousal"), "dur": t["clip"].get("dur"),
                    } for t in arc],
                })
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"generated": "2026-12-28", "presets": presets}, f,
                  ensure_ascii=False, indent=1)
    print(f"wrote {OUT}: {len(presets)} selections "
          f"({len(VALENCES)}x{len(AROUSALS)} cells x {VARIANTS} variants)")
    overlaps = []
    by_cell = {}
    for p in presets:
        by_cell.setdefault((p["valence"], p["arousal"]), []).append(
            {t["id"] for t in p["tracks"]})
    for variants in by_cell.values():
        if len(variants) == 2:
            overlaps.append(len(variants[0] & variants[1]))
    print(f"variant overlap per cell: max {max(overlaps)}/12 (exclusion working)")


if __name__ == "__main__":
    main()
