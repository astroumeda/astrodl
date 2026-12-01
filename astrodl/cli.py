"""Command line interface: astrodl {mast,dja,report}."""
from __future__ import annotations

import argparse
import sys

from .downloader import download_many


def _csv(s):
    return [x.strip() for x in s.split(",") if x.strip()] if s else None


def cmd_mast(a):
    from . import mast
    obs = mast.query_observations(
        collection=_csv(a.collection), program=_csv(a.program), target=a.target,
        instrument=_csv(a.instrument), filters=_csv(a.filters),
        calib_level=[int(x) for x in _csv(a.obs_calib)] if a.obs_calib else None,
        ra=a.ra, dec=a.dec, radius_arcmin=a.radius)
    print(f"{len(obs)} observations", file=sys.stderr)
    if not obs:
        return
    prods = mast.list_products([o["obsid"] for o in obs])
    prods = mast.filter_products(prods, suffixes=_csv(a.suffix),
                                 product_type=_csv(a.product_type),
                                 calib_level=[int(x) for x in _csv(a.calib)] if a.calib else None,
                                 pattern=a.pattern)
    size = sum(int(p.get("size") or 0) for p in prods)
    print(f"{len(prods)} products, {size/1e9:.2f} GB", file=sys.stderr)
    if a.dry_run:
        for p in prods:
            print(p["dataRights"], p.get("size"), p["dataURI"])
        return
    tasks = mast.make_tasks(prods, a.out, use_cloud=not a.no_cloud)
    res = download_many(tasks, workers=a.workers)
    sys.exit(1 if any(r.status == "fail" for r in res) else 0)


def cmd_dja(a):
    from . import dja
    df = dja.load_table(a.version, usecols=["file", "root", "srcid", "grating", "ra", "dec",
                                            "z_best", "grade"], refresh=a.refresh)
    sel = dja.select(df, root=_csv(a.root), grating=_csv(a.grating), zmin=a.zmin, zmax=a.zmax,
                     grade_min=a.grade_min, ra=a.ra, dec=a.dec, radius_arcsec=a.radius,
                     srcid=_csv(a.srcid))
    print(f"DJA v{df.attrs['version']}: {len(sel)} / {len(df)} spectra selected", file=sys.stderr)
    if a.dry_run:
        print(sel.to_string(index=False, max_rows=200))
        return
    res = download_many(dja.make_tasks(sel, a.out), workers=a.workers)
    sys.exit(1 if any(r.status == "fail" for r in res) else 0)


def cmd_report(a):
    from . import report
    md = report.run(statedir=a.state, outfile=a.out, watchfile=a.watch, days=a.days,
                    collections=_csv(a.collection))
    if not a.out:
        print(md)


def main(argv=None):
    p = argparse.ArgumentParser(prog="astrodl", description="Fast MAST / DJA downloader")
    sub = p.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("mast", help="download JWST/HST products from MAST")
    m.add_argument("--collection", default="JWST", help="JWST,HST")
    m.add_argument("--program", help="proposal IDs, comma separated (e.g. 1181,3215)")
    m.add_argument("--target", help="target name (free text, wildcard * ok)")
    m.add_argument("--instrument", help="e.g. NIRSPEC/MSA,NIRCAM/IMAGE")
    m.add_argument("--filters", help="e.g. F444W,CLEAR;PRISM")
    m.add_argument("--obs-calib", default="3",
                   help="observation calib_level (default 3: combined obs, whose product "
                        "lists also contain the per-exposure level-1/2 files)")
    m.add_argument("--ra", type=float); m.add_argument("--dec", type=float)
    m.add_argument("--radius", type=float, default=1.0, help="arcmin")
    m.add_argument("--suffix", help="product suffixes, e.g. rate,cal,x1d,s2d,i2d")
    m.add_argument("--product-type", default="SCIENCE", help="SCIENCE,AUXILIARY,... ('' = all)")
    m.add_argument("--calib", help="product calib_level filter, e.g. 2,3")
    m.add_argument("--pattern", help="filename glob, e.g. '*nrs1*'")
    m.add_argument("--no-cloud", action="store_true", help="don't use the AWS mirror")
    m.set_defaults(func=cmd_mast)

    d = sub.add_parser("dja", help="download DJA NIRSpec (msaexp) spectra")
    d.add_argument("--version", help="table version, e.g. 4.6 (default: newest)")
    d.add_argument("--refresh", action="store_true")
    d.add_argument("--root", help="mask roots, glob ok (e.g. 'rubies-*,capers-*')")
    d.add_argument("--grating", help="PRISM,G395M,G395H,...")
    d.add_argument("--zmin", type=float); d.add_argument("--zmax", type=float)
    d.add_argument("--grade-min", type=int, help="3 = robust redshift")
    d.add_argument("--srcid")
    d.add_argument("--ra", type=float); d.add_argument("--dec", type=float)
    d.add_argument("--radius", type=float, default=1.0, help="arcsec")
    d.set_defaults(func=cmd_dja)

    for s in (m, d):
        s.add_argument("-o", "--out", default="data")
        s.add_argument("-j", "--workers", type=int, default=8)
        s.add_argument("-n", "--dry-run", action="store_true", help="list only")

    r = sub.add_parser("report", help="daily new-data report (Markdown)")
    r.add_argument("--state", default="state")
    r.add_argument("--out", help="output .md file (default: stdout)")
    r.add_argument("--watch", default="watchlist.toml")
    r.add_argument("--days", type=float, default=2.0, help="look-back window")
    r.add_argument("--collection", default="JWST,HST")
    r.set_defaults(func=cmd_report)

    a = p.parse_args(argv)
    a.func(a)


if __name__ == "__main__":
    main()
