#!/usr/bin/env python3
"""SUNOスイープ台帳 → situation-finder data/sweep.json 生成＋検証。

対象: ledger.jsonl の status=complete かつ song_url あり（クリップ実在が
確認できる行）。song_url が無い complete 行は error/not_found クリップの
記録とみなし除外し、レポートに列挙する。
旧テイク（同一計画IDの複数complete行）は別曲として登録する（本人決定）。
最新行 = SW-<id>、旧行 = SW-<id>-old1, -old2 ...（古い順）。
再実行で差分更新できる（残り日割り分は台帳に増えた分だけ追加される）。

使い方:
  python3 build_sweep_index.py --ledger ~/workspace/suno-sweep/ledger.jsonl \
      --plan-dir ~/workspace/suno-sweep --mappings data/mappings.json \
      --out data/sweep.json --report data/sweep_build_report.json
"""
import argparse, collections, csv, json, pathlib, re, sys

def load_plans(plan_dir):
    plans = {}
    for name in ("plan.csv", "plan2.csv", "plan3.csv"):
        p = pathlib.Path(plan_dir) / name
        if p.exists():
            for r in csv.DictReader(open(p, encoding="utf-8")):
                plans[r["id"]] = r
    return plans

def bpm_from_tempo(tempo_feel):
    nums = [int(x) for x in re.findall(r"(\d{2,3})", tempo_feel or "")]
    nums = [n for n in nums if 30 <= n <= 260]
    if not nums:
        return None
    return round(sum(nums) / len(nums))

def parse_key_mode(key_mode):
    """'G major' / 'E-flat major pentatonic' / 'B♭ major' 等 → (key_root, scale)"""
    km = (key_mode or "").strip()
    if not km:
        return None, None
    m = re.match(r"^([A-G])(-sharp|-flat|#|b|♭)?\s+(.*)$", km)
    if not m:
        return None, km.lower().replace(" ", "_")
    root, acc, scale = m.group(1), m.group(2) or "", m.group(3)
    acc = {"-sharp": "#", "-flat": "b", "♭": "b"}.get(acc, acc)
    scale = scale.lower().replace(" ", "_").replace("-", "_")
    scale = {"major_pentatonic": "major_pentatonic", "minor_pentatonic": "minor_pentatonic",
             "harmonic_minor": "harmonic_minor", "phrygian_dominant": "phrygian_dominant",
             "blues_scale": "blues", "whole_tone": "whole_tone",
             "slendro_like_scale": "slendro", "pelog_like_scale": "pelog",
             "ryo_scale": "ryo"}.get(scale, scale)
    return root + acc, scale

def family_of(inst, mappings):
    if not inst:
        return None
    ov = mappings.get("instrument_overrides", {})
    if inst in ov:
        return ov[inst]
    low = inst.lower()
    for rule in mappings["instrument_family_rules"]:
        if any(kw in low for kw in rule["keywords"]):
            return rule["family"]
    return None

def clamp(x, lo=-1.0, hi=1.0):
    return round(max(lo, min(hi, x)), 3)

def build(ledger_path, plan_dir, mappings, clip_existence=None):
    plans = load_plans(plan_dir)
    rows = [json.loads(l) for l in open(ledger_path, encoding="utf-8")]
    comp = [r for r in rows if r.get("status") == "complete"]
    # song_url 無しの complete 行は、clip_existence.json（audio-retrieve 実測）で
    # 実在クリップが1つ以上ある行だけ登録する（片テイク欠落・回収行の救済）。
    # 実測が無いクリップは未確認として除外し、レポートに残す。
    clip_existence = clip_existence or {}
    excluded, valid = [], []
    for r in comp:
        if r.get("song_url"):
            valid.append(r)
            continue
        alive = [c for c in (r.get("clip_ids") or [])
                 if (clip_existence.get(c) or {}).get("status") in ("complete", "streaming")]
        if alive:
            r = dict(r); r["clip_ids"] = alive
            r["_recovered_no_song_url"] = True
            valid.append(r)
        else:
            excluded.append(r)
    # 同一計画IDでクリップ集合が他行の部分集合の行は重複記録として除く
    by_id_tmp = collections.defaultdict(list)
    for r in valid:
        by_id_tmp[r["id"]].append(r)
    deduped = []
    for pid, group in by_id_tmp.items():
        sets = [set(r.get("clip_ids") or []) for r in group]
        for i, r in enumerate(group):
            if any(i != j and sets[i] and sets[i] <= sets[j]
                   for j in range(len(group))):
                excluded.append(r)
            else:
                deduped.append(r)
    valid = deduped
    by_id = collections.defaultdict(list)
    for r in valid:
        by_id[r["id"]].append(r)
    records, unclassified, unknown_genres = [], [], []
    for pid in sorted(by_id):
        group = sorted(by_id[pid], key=lambda r: r["ts"])
        for idx, r in enumerate(group):
            is_latest = idx == len(group) - 1
            rec_id = f"SW-{pid}" if is_latest else f"SW-{pid}-old{idx+1}"
            plan = plans.get(pid, {})
            def get(k, default=""):
                return r.get(k) or plan.get(k) or default
            genre = get("genre")
            gmap = mappings["genres"].get(genre)
            if gmap is None:
                unknown_genres.append((pid, genre))
                gmap = {"bucket": "ポップス", "area": None, "valence_base": 0.0,
                        "arousal_base": 0.0, "mood_tags": ["atmospheric"]}
            inst = get("signature_instrument")
            fam = family_of(inst, mappings)
            if inst and fam is None:
                unclassified.append(inst)
            tempo_feel = get("tempo_feel")
            bpm = bpm_from_tempo(tempo_feel)
            derived = ["genre_bucket", "area", "instrument_family",
                       "valence", "arousal", "mood_tags", "tension"]
            if bpm is None:
                bpm = mappings.get("bpm_fallback", 100)
                derived.append("bpm")
            tension = clamp((bpm - 124) / 88)  # 既存907曲のbpm→tension式と全481件一致
            key_root, scale = parse_key_mode(get("key_mode"))
            # mood導出（mappings.mood_derivation の規則）
            v = gmap["valence_base"]
            if scale in ("major", "lydian", "mixolydian", "major_pentatonic"):
                v += 0.1
            elif scale in ("minor", "harmonic_minor", "phrygian", "phrygian_dominant", "hijaz"):
                v -= 0.15
            elif scale == "dorian":
                v -= 0.05
            valence = clamp(v)
            arousal = clamp(gmap["arousal_base"] + (bpm - 110) / 200)
            tags = list(gmap["mood_tags"])
            scene = get("scene")
            for kw, extra in mappings.get("scene_tag_keywords", {}).items():
                if kw in scene.lower():
                    for t in extra:
                        if t not in tags:
                            tags.append(t)
            tags = tags[:4]
            # title再構成（run_sweep.py の規則）
            set_id = get("set_id")
            if set_id:
                title = (f"[sweep2 {pid}] {get('set_name')} "
                         f"{plan.get('scene_index','')}/6 {get('scene_name')} "
                         f"/ {genre} / {r.get('source','')}")
            else:
                title = f"[sweep {pid}] {genre} / {r.get('source','')}"
            if not is_latest:
                title += " (旧テイク)"
            styles = r.get("description") or ""
            if not styles:
                styles = " ".join(x for x in [plan.get("core", ""), get("subgenre"), scene] if x)
                derived.append("styles")
            clips = r.get("clip_ids") or []
            tracks = [{"id": c, "dur": (r.get("duration") if i == 0 else None)}
                      for i, c in enumerate(clips)]
            sweep = {
                "plan_id": pid, "source": r.get("source"), "phase": r.get("phase"),
                "era": plan.get("era"), "subgenre": get("subgenre") or None,
                "scene": scene or None, "tempo_feel": tempo_feel or None,
                "key_mode": get("key_mode") or None,
                "signature_instrument": inst or None,
                "structure_form": r.get("structure_form"),
                "inst_summary": r.get("inst_summary"),
                "kotouta_words": plan.get("kotouta_words") or None,
                "generated_at": r["ts"][:10],
                "is_latest_take": is_latest,
                "recovered_no_song_url": bool(r.get("_recovered_no_song_url")),
                "source_url": r.get("source_url"),
                "source_label": r.get("source_label"),
                "derived": derived,
            }
            if set_id:
                sweep["set"] = {"set_id": set_id, "set_name": get("set_name"),
                                "scene_name": get("scene_name"),
                                "leitmotif": get("leitmotif"),
                                "transform": get("transform"),
                                "fixed_axis": get("fixed_axis") or None}
            records.append({
                "id": rec_id, "title": title, "genre_label": genre,
                "genre_bucket": gmap["bucket"],
                "area": [gmap["area"]] if gmap["area"] else None,
                "instrument_family": [fam] if fam else None,
                "scale": scale, "key_root": key_root, "bpm": bpm,
                "tension": tension, "mood_tags": tags,
                "valence": valence, "arousal": arousal,
                "tracks": tracks, "styles": styles, "sweep": sweep,
            })
    report = {
        "ledger_complete_rows": len(comp),
        "excluded_no_song_url": [{"id": r["id"], "ts": r["ts"],
                                  "clip_ids": r.get("clip_ids")} for r in excluded],
        "records": len(records),
        "unique_plan_ids": len(by_id),
        "old_take_records": sum(1 for x in records if not x["sweep"]["is_latest_take"]),
        "unclassified_instruments": sorted(set(unclassified)),
        "unknown_genres": unknown_genres,
    }
    return records, report

def verify(records):
    errs = []
    ids = [r["id"] for r in records]
    if len(ids) != len(set(ids)):
        errs.append("SW-ID重複あり")
    clips = [t["id"] for r in records for t in r["tracks"]]
    if len(clips) != len(set(clips)):
        errs.append("クリップID重複あり（スイープ内）")
    uuid_re = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
    for r in records:
        if not (1 <= len(r["tracks"]) <= 2):
            errs.append(f"{r['id']}: tracks {len(r['tracks'])}件")
        for t in r["tracks"]:
            if not uuid_re.match(t["id"]):
                errs.append(f"{r['id']}: clip id形式不正 {t['id']}")
        if not (40 <= r["bpm"] <= 220):
            errs.append(f"{r['id']}: bpm値域外 {r['bpm']}")
        for k in ("tension",):
            if not (-1 <= r[k] <= 1):
                errs.append(f"{r['id']}: {k}値域外 {r[k]}")
        for k in ("valence", "arousal"):
            if not (-1 <= r[k] <= 1):
                errs.append(f"{r['id']}: {k}値域外 {r[k]}")
    fill = {}
    for k in ("genre_bucket", "area", "instrument_family", "bpm", "tension",
              "key_root", "scale", "valence", "arousal", "mood_tags", "styles"):
        fill[k] = sum(1 for r in records if r.get(k) not in (None, [], ""))
    return errs, fill

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger", required=True)
    ap.add_argument("--plan-dir", required=True)
    ap.add_argument("--mappings", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--report", default=None)
    ap.add_argument("--clip-existence", default=None,
                    help="check_excluded_clips.py の出力JSON")
    a = ap.parse_args()
    mappings = json.load(open(a.mappings, encoding="utf-8"))
    clip_existence = (json.load(open(a.clip_existence, encoding="utf-8"))
                      if a.clip_existence else {})
    records, report = build(a.ledger, a.plan_dir, mappings, clip_existence)
    errs, fill = verify(records)
    report["verify_errors"] = errs
    report["fill_counts"] = fill
    pathlib.Path(a.out).write_text(
        json.dumps(records, ensure_ascii=False, indent=1), encoding="utf-8")
    if a.report:
        pathlib.Path(a.report).write_text(
            json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: report[k] for k in
          ("ledger_complete_rows", "records", "unique_plan_ids",
           "old_take_records", "verify_errors", "fill_counts")},
          ensure_ascii=False, indent=1))
    print("excluded(no song_url):", len(report["excluded_no_song_url"]))
    print("unclassified instruments:", report["unclassified_instruments"])
    print("unknown genres:", report["unknown_genres"])
    return 1 if errs else 0

if __name__ == "__main__":
    sys.exit(main())
