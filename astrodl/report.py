"""Daily report of newly public / updated data on MAST (JWST, HST) and DJA."""
from __future__ import annotations

import gzip
import json
import math
import os
import re
import time
from collections import defaultdict
from datetime import datetime, timezone

import requests

from . import dja, mast

DJA_FEED = "https://dawn-cph.github.io/dja/feed.xml"
GRIZLI_INDEX = "https://s3.amazonaws.com/grizli-v2/JwstMosaics/v7/index.html"


def _sep_arcmin(ra1, dec1, ra2, dec2):
    r = math.radians
    c = (math.sin(r(dec1)) * math.sin(r(dec2)) +
         math.cos(r(dec1)) * math.cos(r(dec2)) * math.cos(r(ra1 - ra2)))
    return math.degrees(math.acos(max(-1.0, min(1.0, c)))) * 60


def _watch_hit(row, watch) -> list[str]:
    hits = []
    pid = str(row.get("proposal_id") or "")
    if pid and pid in [str(p) for p in watch.get("programs", [])]:
        hits.append(f"program {pid}")
    name = (row.get("target_name") or "").lower()
    for t in watch.get("targets", []):
        if t.lower() in name:
            hits.append(f"target~{t}")
    inst = (row.get("instrument_name") or "").upper()
    for i in watch.get("instruments", []):
        if inst.startswith(i.upper()):
            hits.append(f"instrument:{i}")
    title = (row.get("obs_title") or "").lower()
    for k in watch.get("keywords", []):
        if re.search(k.lower(), title) or k.lower() in name:
            hits.append(f"keyword:{k}")
    ra, dec = row.get("s_ra"), row.get("s_dec")
    if ra is not None and dec is not None:
        for c in watch.get("cones", []):
            if _sep_arcmin(ra, dec, c["ra"], c["dec"]) <= c.get("radius_arcmin", 2.0):
                hits.append(f"cone:{c.get('name', '')}")
    return hits


def _mjd_to_iso(m):
    return datetime.fromtimestamp((m - 40587.0) * 86400, timezone.utc).strftime("%Y-%m-%d")


def mast_section(state, watch, days, collections, max_age_days=550):
    lines = []
    seen = set(state.get("mast_seen", []))
    new_seen = set()
    for coll in collections:
        try:
            rows = mast.query_observations(collection=(coll,), released_since_days=days,
                                          science_only=True)
        except Exception as e:  # noqa: BLE001
            lines.append(f"### {coll}\n\n取得失敗: {e}\n")
            continue
        rows = [r for r in rows if r["obs_id"] not in seen]
        new_seen |= {r["obs_id"] for r in rows}
        # 本当の「新規公開」= 観測からおよそ1年(独占期間)以内に公開されたもの。
        # 古い観測の再処理・高次プロダクト(HSLA, HAP等)は件数だけ示す。
        repro = [r for r in rows if r.get("t_min") and
                 r["t_obs_release"] - r["t_min"] > max_age_days]
        rows = [r for r in rows if r not in repro]
        progs = defaultdict(list)
        for r in rows:
            progs[str(r.get("proposal_id"))].append(r)
        lines.append(f"### {coll}: 新規公開 {len(rows)} 観測 / {len(progs)} プログラム\n")
        if repro:
            rp = defaultdict(int)
            for r in repro:
                rp[str(r.get("proposal_id"))] += 1
            lines.append(f"（ほかに古い観測の再処理・高次プロダクト更新 {len(repro)} 件 / "
                         f"{len(rp)} プログラム。上位: " +
                         ", ".join(f"{k}({v})" for k, v in sorted(rp.items(), key=lambda kv: -kv[1])[:8]) +
                         "）\n")
        hits = [(r, h) for r in rows if (h := _watch_hit(r, watch))]
        if hits:
            lines.append("**ウォッチリストに一致**\n")
            # 露出ごとの行を (program, target, instrument, filters) でまとめる
            grp = {}
            for r, h in hits:
                k = (str(r["proposal_id"]), r["target_name"], r["instrument_name"], r["filters"])
                g = grp.setdefault(k, {"n": 0, "why": set(), "ex": r["obs_id"], "lvl": set()})
                g["n"] += 1
                g["why"] |= set(h)
                g["lvl"].add(r.get("calib_level"))
                if r.get("calib_level") == 3:
                    g["ex"] = r["obs_id"]
            lines.append("| program | target | instrument | filters | #obs | 例 obs_id | 一致理由 |")
            lines.append("|---|---|---|---|---|---|---|")
            for (pid, tg, ins, flt), g in sorted(grp.items())[:150]:
                lines.append(f"| {pid} | {tg} | {ins} | {flt} | {g['n']} | {g['ex']} | "
                             f"{', '.join(sorted(g['why']))} |")
            if len(grp) > 150:
                lines.append(f"| … | ほか {len(grp) - 150} 組 | | | | | |")
            lines.append("")
        if progs:
            lines.append("| program | PI | title | instruments | #obs | targets | released |")
            lines.append("|---|---|---|---|---|---|---|")
            for pid, rs in sorted(progs.items(), key=lambda kv: -len(kv[1])):
                inst = ", ".join(sorted({r["instrument_name"] for r in rs}))
                tg = sorted({r["target_name"] for r in rs})
                tgs = ", ".join(tg[:4]) + (f" (+{len(tg) - 4})" if len(tg) > 4 else "")
                title = (rs[0].get("obs_title") or "")[:70]
                rel = _mjd_to_iso(max(r["t_obs_release"] for r in rs))
                plink = (f"[{pid}](https://www.stsci.edu/{coll.lower()}-program-info/program/?program={pid})"
                         if pid.isdigit() else pid)
                lines.append(f"| {plink} "
                             f"| {rs[0].get('proposal_pi') or ''} | {title} | {inst} | {len(rs)} | {tgs} | {rel} |")
            lines.append("")
    # keep only ids that could still fall in the query window
    state["mast_seen"] = sorted(new_seen)
    return lines


def dja_section(state, watch, statedir):
    lines = ["### DJA (msaexp NIRSpec spectra)\n"]
    ver = dja.latest_version()
    url = dja.TABLE.format(v=ver)
    code, etag, lm = dja.head(url)
    prev = state.get("dja", {})
    lines.append(f"- 最新テーブル: `{os.path.basename(url)}` (Last-Modified: {lm})")
    if prev and prev.get("version") != ver:
        lines.append(f"- **新しいバージョン**: v{prev.get('version')} → v{ver}")
    files_fn = os.path.join(statedir, "dja_files.txt.gz")
    if prev.get("etag") == etag:
        lines.append("- 前回から変更なし\n")
    else:
        df = dja.load_table(ver, usecols=["file", "root", "grating", "ra", "dec", "z_best", "grade"])
        old = set()
        if os.path.exists(files_fn):
            old = set(gzip.open(files_fn, "rt").read().split())
        new = df[~df["file"].isin(old)] if old else df.iloc[0:0]
        if not old:
            lines.append(f"- 初回実行: {len(df)} スペクトルを記録（次回から差分を報告）")
        else:
            lines.append(f"- **テーブル更新**: 新規 {len(new)} スペクトル "
                         f"([グレード付き一覧](https://s3.amazonaws.com/msaexp-nirspec/extractions/nirspec_graded_v3.html))")
            byroot = new.groupby("root").size().sort_values(ascending=False)
            for root, n in byroot.head(30).items():
                lines.append(f"  - `{root}`: {n} 件")
            hits = []
            for c in watch.get("cones", []):
                d = dja.select(new, ra=c["ra"], dec=c["dec"],
                               radius_arcsec=c.get("radius_arcmin", 2.0) * 60)
                hits += [(c.get("name", ""), r) for r in d.itertuples()]
            zr = watch.get("dja_z_range")
            if zr:
                d = new[(new.z_best >= zr[0]) & (new.z_best <= zr[1]) & (new.grade >= 3)]
                hits += [(f"z={zr[0]}-{zr[1]}", r) for r in d.itertuples()]
            if hits:
                lines.append("\n**ウォッチリストに一致 (DJA)**\n")
                lines.append("| 理由 | file | grating | z | grade |")
                lines.append("|---|---|---|---|---|")
                for why, r in hits[:200]:
                    lines.append(f"| {why} | [{r.file}]({dja.S3}{r.root}/{r.file}) | {r.grating} "
                                 f"| {r.z_best:.3f} | {r.grade:.0f} |")
        with gzip.open(files_fn, "wt") as f:
            f.write("\n".join(df["file"]))
        lines.append("")
    state["dja"] = {"version": ver, "etag": etag, "last_modified": lm}

    # blog
    try:
        xml = requests.get(DJA_FEED, timeout=60).text
        entries = re.findall(r"<entry><title[^>]*>(.*?)</title><link href=\"(.*?)\".*?"
                             r"<published>(.*?)</published>", xml, re.S)
        last = state.get("dja_blog_last", "")
        newe = [e for e in entries if e[2] > last]
        if newe and last:
            lines.append("**DJAブログ新着**\n")
            for t, link, p in newe:
                lines.append(f"- [{t}]({link}) ({p[:10]})")
            lines.append("")
        if entries:
            state["dja_blog_last"] = max(e[2] for e in entries)
    except Exception as e:  # noqa: BLE001
        lines.append(f"DJAブログ取得失敗: {e}")

    # grizli mosaics
    _, etag2, lm2 = dja.head(GRIZLI_INDEX)
    if state.get("grizli_etag") and state["grizli_etag"] != etag2:
        lines.append(f"- **grizli JWSTモザイク (v7) の一覧が更新**: {lm2} — {GRIZLI_INDEX}")
    state["grizli_etag"] = etag2
    return lines


def run(statedir="state", outfile=None, watchfile=None, days=2.0,
        collections=("JWST", "HST")):
    os.makedirs(statedir, exist_ok=True)
    sfn = os.path.join(statedir, "state.json")
    state = json.load(open(sfn)) if os.path.exists(sfn) else {}
    watch = {}
    if watchfile and os.path.exists(watchfile):
        import tomllib
        watch = tomllib.load(open(watchfile, "rb"))
    today = time.strftime("%Y-%m-%d", time.gmtime())
    lines = [f"# 新着データレポート {today} (UTC)\n", "## MAST\n"]
    lines += mast_section(state, watch, days, collections)
    lines += ["## DJA\n"]
    lines += dja_section(state, watch, statedir)
    json.dump(state, open(sfn, "w"), indent=1)
    md = "\n".join(lines) + "\n"
    if outfile:
        os.makedirs(os.path.dirname(os.path.abspath(outfile)), exist_ok=True)
        open(outfile, "w").write(md)
    return md
