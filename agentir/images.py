"""Corpus images on local disk, downloaded from COCO on first use.

All 50k search-space images are public COCO `unlabeled2017` files, so hosts without the
19 GB image set (a laptop, Colab) can fetch just the ones they need: the photos a person
is shown in the web app, or the candidate photos the enriched-caption selector looks at.
"""
from __future__ import annotations

import threading
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

COCO_IMAGE_URL = "http://images.cocodataset.org/{path}"  # COCO serves images over http only


def fetch_coco(rel: str, dest: Path) -> bool:
    """Download one corpus image (e.g. "unlabeled2017/000000000139.jpg") to `dest`."""
    if not rel.startswith("unlabeled2017/") or ".." in rel:
        return False
    tmp = dest.with_name(f"{dest.name}.{uuid.uuid4().hex}.part")  # parallel requests may fetch the same image
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(COCO_IMAGE_URL.format(path=rel), timeout=20) as r:
            tmp.write_bytes(r.read())
        tmp.replace(dest)
        return True
    except OSError:
        tmp.unlink(missing_ok=True)
        return dest.exists()


class CocoImageCache:
    """`prefetch` starts downloads in the background (many at once); `get` returns the local
    file, waiting for an in-flight download of the same image instead of starting another."""

    def __init__(self, root: str, workers: int = 16):
        self.root = Path(root).resolve()
        self._pool = ThreadPoolExecutor(workers, thread_name_prefix="coco")
        self._inflight: dict[str, Any] = {}
        self._lock = threading.Lock()

    def _local(self, rel: str) -> Optional[Path]:
        p = (self.root / rel).resolve()
        return p if self.root in p.parents else None

    def _submit(self, rel: str):
        p = self._local(rel)
        if p is None or p.exists() or not rel.startswith("unlabeled2017/"):
            return None
        with self._lock:
            fut = self._inflight.get(rel)
            if fut is None:
                fut = self._inflight[rel] = self._pool.submit(self._download, rel, p)
        return fut

    def _download(self, rel: str, p: Path) -> bool:
        try:
            return fetch_coco(rel, p)
        finally:
            with self._lock:
                self._inflight.pop(rel, None)

    def prefetch(self, rels) -> None:
        for rel in rels:
            self._submit(rel)

    def get(self, rel: str, timeout: float = 30) -> Optional[Path]:
        p = self._local(rel)
        if p is None:
            return None
        fut = self._submit(rel)
        if fut is not None:
            try:
                fut.result(timeout=timeout)
            except Exception:  # noqa: BLE001 - timeout or network error: report as missing
                pass
        return p if p.exists() else None
