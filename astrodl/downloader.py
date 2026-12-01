"""Parallel, resumable HTTP downloader (threads + HTTP Range)."""
from __future__ import annotations

import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

import requests
from requests.adapters import HTTPAdapter

CHUNK = 1 << 20  # 1 MiB
_local = threading.local()


def _session() -> requests.Session:
    s = getattr(_local, "s", None)
    if s is None:
        s = requests.Session()
        s.mount("https://", HTTPAdapter(pool_connections=4, pool_maxsize=4))
        s.headers["User-Agent"] = "astrodl/0.1"
        _local.s = s
    return s


@dataclass
class Task:
    url: str
    dest: str
    size: int | None = None          # approximate size (progress display only)
    headers: dict = field(default_factory=dict)


@dataclass
class Result:
    task: Task
    status: str                       # "ok" | "skip" | "fail"
    nbytes: int = 0
    error: str = ""


class _Progress:
    def __init__(self, total_files: int, total_bytes: int | None):
        self.lock = threading.Lock()
        self.n = 0
        self.total_files = total_files
        self.total_bytes = total_bytes
        self.bytes = 0
        self.t0 = time.time()
        self.last = 0.0

    def add(self, nbytes: int):
        with self.lock:
            self.bytes += nbytes
            self._print()

    def done(self):
        with self.lock:
            self.n += 1
            self._print(force=True)

    def _print(self, force=False):
        now = time.time()
        if not force and now - self.last < 0.5:
            return
        self.last = now
        rate = self.bytes / max(now - self.t0, 1e-3) / 1e6
        tb = f"/{self.total_bytes/1e9:.2f}" if self.total_bytes else ""
        sys.stderr.write(f"\r[{self.n}/{self.total_files} files] "
                         f"{self.bytes/1e9:.2f}{tb} GB  {rate:6.1f} MB/s   ")
        sys.stderr.flush()


def _fetch(task: Task, prog: _Progress, retries: int, timeout: float) -> Result:
    dest = task.dest
    # completed files are renamed from *.part only after a verified transfer,
    # so an existing dest file is complete
    if os.path.exists(dest):
        return Result(task, "skip")
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    part = dest + ".part"
    err = ""
    for attempt in range(retries):
        try:
            have = os.path.getsize(part) if os.path.exists(part) else 0
            expect = None
            hdr = dict(task.headers)
            if have:
                hdr["Range"] = f"bytes={have}-"
            with _session().get(task.url, headers=hdr, stream=True, timeout=timeout) as r:
                if r.status_code == 416:      # already complete
                    pass
                elif r.status_code in (401, 403, 404):
                    return Result(task, "fail", error=f"HTTP {r.status_code}")
                else:
                    r.raise_for_status()
                    resumed = bool(have and r.status_code == 206)
                    mode = "ab" if resumed else "wb"
                    clen = r.headers.get("Content-Length")
                    if clen is not None:
                        expect = int(clen) + (have if resumed else 0)
                    with open(part, mode) as f:
                        for chunk in r.iter_content(CHUNK):
                            f.write(chunk)
                            prog.add(len(chunk))
            got = os.path.getsize(part)
            if expect is not None and got != expect:
                raise IOError(f"incomplete transfer {got} != {expect}")
            os.replace(part, dest)
            return Result(task, "ok", nbytes=got)
        except Exception as e:  # noqa: BLE001
            err = str(e)
            time.sleep(min(2 ** attempt, 30))
    return Result(task, "fail", error=err)


def download_many(tasks: list[Task], workers: int = 8, retries: int = 5,
                  timeout: float = 60.0) -> list[Result]:
    """Download tasks in parallel. Existing complete files are skipped,
    partial files (*.part) are resumed."""
    sizes = [t.size for t in tasks]
    total = sum(sizes) if all(s for s in sizes) else None
    prog = _Progress(len(tasks), total)
    out: list[Result] = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_fetch, t, prog, retries, timeout) for t in tasks]
        for f in as_completed(futs):
            out.append(f.result())
            prog.done()
    sys.stderr.write("\n")
    n = {k: sum(r.status == k for r in out) for k in ("ok", "skip", "fail")}
    dt = time.time() - prog.t0
    sys.stderr.write(f"done: {n['ok']} downloaded, {n['skip']} skipped, {n['fail']} failed "
                     f"({prog.bytes/1e9:.2f} GB in {dt:.0f} s)\n")
    for r in out:
        if r.status == "fail":
            sys.stderr.write(f"  FAIL {r.task.url}: {r.error}\n")
    return out
