"""MAST (JWST/HST) query + product listing via the MAST Portal API.

Public files are fetched from the AWS mirror (s3://stpubdata, plain HTTPS,
usually much faster); everything else from mast.stsci.edu. For exclusive-access
data set the environment variable MAST_API_TOKEN (never commit it).
"""
from __future__ import annotations

import json
import os
import time
from fnmatch import fnmatch

import requests

API = "https://mast.stsci.edu/api/v0/invoke"
DOWNLOAD = "https://mast.stsci.edu/api/v0.1/Download/file"
PATH_LOOKUP = "https://mast.stsci.edu/api/v0.1/path_lookup/"
S3_HTTP = "https://stpubdata.s3.amazonaws.com/"


def _token_headers() -> dict:
    tok = os.environ.get("MAST_API_TOKEN")
    return {"Authorization": f"token {tok}"} if tok else {}


def invoke(service: str, params: dict, pagesize: int = 50000, timeout=300) -> list[dict]:
    rows, page = [], 1
    while True:
        req = {"service": service, "format": "json", "params": params,
               "pagesize": pagesize, "page": page}
        r = requests.post(API, data={"request": json.dumps(req)},
                          headers=_token_headers(), timeout=timeout)
        r.raise_for_status()
        j = r.json()
        if j.get("status") == "ERROR":
            raise RuntimeError(j.get("msg"))
        rows += j.get("data", [])
        pg = j.get("paging", {})
        if page >= pg.get("pagesFiltered", 1):
            return rows
        page += 1


def mjd_now() -> float:
    return time.time() / 86400.0 + 40587.0


def query_observations(collection=("JWST",), program=None, target=None, instrument=None,
                       filters=None, calib_level=None, released_since_days=None,
                       ra=None, dec=None, radius_arcmin=None, science_only=False,
                       columns="obsid,obs_id,obs_collection,proposal_id,target_name,"
                               "instrument_name,filters,calib_level,t_obs_release,"
                               "t_min,dataproduct_type,s_ra,s_dec,dataRights,"
                               "proposal_pi,obs_title") -> list[dict]:
    f = [{"paramName": "obs_collection", "values": list(collection)}]
    if program:
        f.append({"paramName": "proposal_id", "values": [str(p) for p in program]})
    if target:
        f.append({"paramName": "target_name", "values": [], "freeText": target})
    if instrument:
        f.append({"paramName": "instrument_name", "values": list(instrument)})
    if filters:
        f.append({"paramName": "filters", "values": list(filters)})
    if calib_level is not None:
        f.append({"paramName": "calib_level",
                  "values": [{"min": min(map(int, calib_level)), "max": max(map(int, calib_level))}]})
    if released_since_days is not None:
        now = mjd_now()
        f.append({"paramName": "t_obs_release",
                  "values": [{"min": now - released_since_days, "max": now}]})
    if science_only:  # drop darks, flats, biases etc.
        f.append({"paramName": "intentType", "values": ["science"]})
    params = {"columns": columns, "filters": f}
    service = "Mast.Caom.Filtered"
    if ra is not None:
        service = "Mast.Caom.Filtered.Position"
        params["position"] = f"{ra}, {dec}, {(radius_arcmin or 1.0) / 60.0}"
    return invoke(service, params)


def list_products(obsids: list, batch: int = 20, workers: int = 6) -> list[dict]:
    """Product lists, fetched in parallel batches (the MAST product service is slow)."""
    from concurrent.futures import ThreadPoolExecutor
    obsids = [str(o) for o in obsids]
    batches = [obsids[i:i + batch] for i in range(0, len(obsids), batch)]
    with ThreadPoolExecutor(workers) as ex:
        res = ex.map(lambda b: invoke("Mast.Caom.Products", {"obsid": ",".join(b)}), batches)
        out = [p for r in res for p in r]
    seen, uniq = set(), []
    for p in out:  # products shared between observations appear more than once
        if p["dataURI"] not in seen:
            seen.add(p["dataURI"])
            uniq.append(p)
    return uniq


def filter_products(products, suffixes=None, product_type=("SCIENCE",), calib_level=None,
                    pattern=None):
    """suffixes: e.g. ['rate','cal','i2d','x1d','s2d'] (productSubGroupDescription)."""
    sel = []
    for p in products:
        if product_type and p.get("productType") not in product_type:
            continue
        if suffixes and (p.get("productSubGroupDescription") or "").lower() not in \
                [s.lower() for s in suffixes]:
            continue
        if calib_level is not None and p.get("calib_level") not in calib_level:
            continue
        if pattern and not fnmatch(p["productFilename"], pattern):
            continue
        sel.append(p)
    return sel


def cloud_paths(uris: list[str]) -> dict:
    """dataURI -> path inside s3://stpubdata (None if not in the cloud)."""
    out = {}
    for i in range(0, len(uris), 40):
        chunk = uris[i:i + 40]
        r = requests.get(PATH_LOOKUP, params=[("uri", u) for u in chunk] +
                         [("use_cloud_path", "True")], timeout=120)
        r.raise_for_status()
        j = r.json()
        for u in chunk:
            p = (j.get(u) or {}).get("path")
            out[u] = p.lstrip("/") if p else None
    return out


def make_tasks(products, outdir, use_cloud=True):
    from .downloader import Task
    public = [p["dataURI"] for p in products if p.get("dataRights") == "PUBLIC"]
    paths = cloud_paths(public) if (use_cloud and public) else {}
    tok = _token_headers()
    tasks = []
    for p in products:
        prog = str(p.get("proposal_id") or p.get("obs_collection") or "misc")
        dest = os.path.join(outdir, p.get("obs_collection", "MAST"), prog, p["productFilename"])
        size = int(p["size"]) if p.get("size") else None
        path = paths.get(p["dataURI"])
        if path:
            tasks.append(Task(S3_HTTP + path, dest, size))
        else:
            tasks.append(Task(f"{DOWNLOAD}?uri={p['dataURI']}", dest, size, headers=tok))
    return tasks
