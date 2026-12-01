"""DAWN JWST Archive (DJA): NIRSpec MSA spectra (msaexp) via public S3 tables."""
from __future__ import annotations

import gzip
import io
import json
import os
from fnmatch import fnmatch

import requests

S3 = "https://s3.amazonaws.com/msaexp-nirspec/extractions/"
TABLE = S3 + "dja_msaexp_emission_lines_v{v}.csv.gz"
KNOWN_VERSION = (4, 6)
CACHE = os.path.expanduser(os.environ.get("ASTRODL_CACHE", "~/.cache/astrodl"))


def head(url):
    r = requests.head(url, timeout=30)
    return r.status_code, r.headers.get("ETag"), r.headers.get("Last-Modified")


def latest_version(start=KNOWN_VERSION, probe=4):
    """Probe for newer table versions (v4.7, v4.8, ..., v5.0 ...)."""
    major, minor = start
    best = f"{major}.{minor}"
    cands = [(major, minor + i) for i in range(1, probe + 1)] + \
            [(major + 1, i) for i in range(0, probe)]
    for M, m in cands:
        if head(TABLE.format(v=f"{M}.{m}"))[0] == 200:
            best = f"{M}.{m}"
    return best


def load_table(version=None, usecols=None, refresh=False):
    import pandas as pd
    version = version or latest_version()
    url = TABLE.format(v=version)
    os.makedirs(CACHE, exist_ok=True)
    fn = os.path.join(CACHE, os.path.basename(url))
    meta_fn = fn + ".json"
    _, etag, lm = head(url)
    meta = json.load(open(meta_fn)) if os.path.exists(meta_fn) else {}
    if refresh or not os.path.exists(fn) or meta.get("etag") != etag:
        r = requests.get(url, timeout=600)
        r.raise_for_status()
        open(fn, "wb").write(r.content)
        json.dump({"etag": etag, "last_modified": lm, "url": url}, open(meta_fn, "w"))
    df = pd.read_csv(fn, usecols=usecols, low_memory=False)
    df.attrs.update(version=version, url=url, etag=etag, last_modified=lm)
    return df


def select(df, root=None, grating=None, zmin=None, zmax=None, grade_min=None,
           ra=None, dec=None, radius_arcsec=None, srcid=None):
    import numpy as np
    m = np.ones(len(df), bool)
    if root:
        m &= df["root"].map(lambda r: any(fnmatch(r, p) for p in root)).values
    if grating:
        m &= df["grating"].str.upper().isin([g.upper() for g in grating]).values
    if zmin is not None:
        m &= (df["z_best"] >= zmin).values
    if zmax is not None:
        m &= (df["z_best"] <= zmax).values
    if grade_min is not None:
        m &= (df["grade"] >= grade_min).values
    if srcid:
        m &= df["srcid"].isin([int(s) for s in srcid]).values
    if ra is not None:
        dra = (df["ra"] - ra) * np.cos(np.deg2rad(dec))
        m &= (np.hypot(dra, df["dec"] - dec) * 3600 <= (radius_arcsec or 1.0)).values
    return df[m]


def make_tasks(sel, outdir):
    """One *.spec.fits per row (msaexp 1D + 2D spectrum)."""
    from .downloader import Task
    tasks = []
    for root, fn in zip(sel["root"], sel["file"]):
        tasks.append(Task(f"{S3}{root}/{fn}", os.path.join(outdir, "DJA", root, fn)))
    return tasks
