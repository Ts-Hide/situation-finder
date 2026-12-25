# situation-finder

場面・ムードから曲を探す検索UI。BPM、ムードXY（valence×arousal）、
ジャンル／地域／楽器族の絞り込みで距離計算し、SUNO埋め込みで再生する。
GitHub Pages: https://ts-hide.github.io/situation-finder/

## データ構成

- `index.html` — UI（`data/` のJSONをfetchして読み込む。file:// 直接オープンは不可）
- `data/tracks.json` — 既存コレクション（907曲）
- `data/sweep.json` — SUNOクレジット使い倒しスイープ曲（台帳から生成）
- `data/mappings.json` — ジャンル→大分類10種／地域、楽器→楽器族、mood・tension導出規則
- `data/clip_existence.json` — song_url無し台帳行のクリップ実在確認結果
- `tools/build_sweep_index.py` — スイープ台帳＋計画表＋mappings → `data/sweep.json` 生成＋検証
- `tools/check_excluded_clips.py` — 実在確認の更新

スイープ曲のIDは `SW-<計画ID>`、再生成前の旧テイクは `SW-<計画ID>-old<n>`。
導出値（genre_bucket、area、instrument_family、valence、arousal、mood_tags、tension）は
レコードの `sweep.derived` に明記してある。

## スイープ曲の追加更新

台帳が増えたら、実在確認→生成の順に再実行して差分をPRにする。

```sh
python3 tools/check_excluded_clips.py
python3 tools/build_sweep_index.py \
  --ledger <ledger.jsonl> --plan-dir <plan.csv等のあるdir> \
  --mappings data/mappings.json --out data/sweep.json \
  --report data/sweep_build_report.json \
  --clip-existence data/clip_existence.json
```
