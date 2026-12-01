# astrodl — MAST (JWST/HST) と DJA の高速ダウンロード＋新着データ日次レポート

## インストール
```bash
pip install -e .          # 依存: requests, pandas, numpy (Python >= 3.11)
```

## 1. MAST からダウンロード
```bash
# プログラム 1433 の NIRSpec x1d/s2d を一覧だけ表示
astrodl mast --program 1433 --suffix x1d,s2d -n
# 16 並列でダウンロード（公開データは AWS ミラー s3://stpubdata から取得）
astrodl mast --program 1433 --suffix x1d,s2d -o data -j 16
# 座標検索 (半径 arcmin)、装置・フィルタ指定
astrodl mast --ra 15.0543 --dec 28.0405 --radius 2 --instrument NIRSPEC/IFU --suffix s3d,x1d
# HST
astrodl mast --collection HST --program 17710 --suffix flc,drc
```
- `--suffix` は MAST の productSubGroupDescription（uncal, rate, cal, i2d, s2d, x1d, s3d, flc, drc ...）
- 既定は calib_level=3 の観測から製品一覧を取る（レベル1/2の個別露出ファイルも含まれる）。
- 中断しても再実行すれば `*.part` から続き（HTTP Range）を取得、完了済みはスキップ。
- 非公開（独占期間中）データ: `export MAST_API_TOKEN=...` を**自分のシェルで**設定（https://auth.mast.stsci.edu/token）。トークンはコードやリポジトリに書かない。

## 2. DJA (msaexp NIRSpec スペクトル)
```bash
# z>6, grade 3 の CAPERS PRISM スペクトルを一覧
astrodl dja --root 'capers-*' --grating PRISM --zmin 6 --grade-min 3 -n
# 32 並列でダウンロード
astrodl dja --root 'capers-*' --grating PRISM --zmin 6 --grade-min 3 -o data -j 32
# 座標 (半径 arcsec) で
astrodl dja --ra 150.1165 --dec 2.1971 --radius 1
```
テーブル（`dja_msaexp_emission_lines_vX.Y.csv.gz`）は最新版を自動検出し `~/.cache/astrodl` にキャッシュ（ETag で更新判定）。

## 3. 新着データ日次レポート
```bash
astrodl report --watch watchlist.toml --state state --out reports/today.md
```
- MAST: 直近 `--days` 日に公開になった JWST/HST の science 観測をプログラム別に集計。
  古い観測の再処理・高次プロダクト更新は件数のみ。
- DJA: 最新テーブルのバージョン/更新を検出し、前回からの新規スペクトルを mask (root) 別に集計。DJA ブログの新着、grizli モザイク一覧の更新も報告。
- `watchlist.toml` の programs / targets / keywords / cones / dja_z_range に一致したものは別表で強調。
- 定期実行: `.github/workflows/daily-report.yml`（GitHub Actions、無料）か、Mac の launchd/cron。
