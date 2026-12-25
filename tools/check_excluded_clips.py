#!/usr/bin/env python3
"""台帳 complete だが song_url 無しの行のクリップ実在を SUNO audio-retrieve で確認し、
data/clip_existence.json に保存する（build_sweep_index.py が参照）。
生存判定は status が complete/streaming のものだけ（error クリップは再生不可）。
既存の確認結果は再利用し、未確認分だけ並行確認する。"""
import concurrent.futures, json, pathlib, subprocess
CLIENT = "/home/hatch/workspace/custom-connectors/custom.suno/bin/client.py"
ledger = pathlib.Path.home() / "workspace/suno-sweep/ledger.jsonl"
rows = [json.loads(l) for l in open(ledger, encoding="utf-8")]
excl = [r for r in rows if r.get("status") == "complete" and not r.get("song_url")]
clips = sorted({c for r in excl for c in (r.get("clip_ids") or [])})
out_path = pathlib.Path(__file__).resolve().parent.parent / "data/clip_existence.json"
result = json.load(open(out_path)) if out_path.exists() else {}

def check(cid):
    fn = f"/tmp/suno_args_{cid[:8]}.json"
    pathlib.Path(fn).write_text(json.dumps({"id": cid}))
    try:
        p = subprocess.run(["python3", CLIENT, "call-tool", "--name", "audio-retrieve",
                            "--arguments-file", fn],
                           capture_output=True, text=True, timeout=100)
    except subprocess.TimeoutExpired:
        return cid, {"exists": None, "status": "timeout"}
    if p.returncode != 0:
        return cid, {"exists": False,
                     "status": "not_found" if "not_found" in p.stderr + p.stdout else "error"}
    inner = json.loads(json.loads(p.stdout)["content"][0]["text"])
    return cid, {"exists": inner.get("status") in ("complete", "streaming"),
                 "status": inner.get("status"),
                 "duration": (inner.get("metadata") or {}).get("duration")}

todo = [c for c in clips if c not in result]
with concurrent.futures.ThreadPoolExecutor(8) as ex:
    for cid, r in ex.map(check, todo):
        result[cid] = r
        print(cid, r, flush=True)
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
print("total", len(result), "alive",
      sum(1 for v in result.values() if v.get("exists")))
