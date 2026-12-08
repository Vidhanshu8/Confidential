"""Tiny in-process background job runner (walk-forward validation, scanner) with progress reporting."""
from __future__ import annotations

import itertools
import threading
import time
import traceback
from typing import Callable

_jobs: dict[str, dict] = {}
_lock = threading.Lock()
_ids = itertools.count(1)
KEEP = 20


def start(kind: str, fn: Callable[[Callable[[int, int, str], None]], dict], meta: dict | None = None) -> dict:
    """fn(progress) runs in a thread; progress(done, total, message). Returns the job record."""
    with _lock:
        running = next((j for j in _jobs.values() if j["kind"] == kind and j["state"] == "running"), None)
        if running:
            return running
        jid = f"{kind}-{next(_ids)}"
        job = {"id": jid, "kind": kind, "state": "running", "done": 0, "total": 0, "message": "starting",
               "startedT": int(time.time() * 1000), "finishedT": None, "result": None, "error": None, "meta": meta or {}}
        _jobs[jid] = job
        for old in sorted(_jobs.values(), key=lambda j: j["startedT"])[:-KEEP]:
            _jobs.pop(old["id"], None)

    def progress(done: int, total: int, message: str = "") -> None:
        job.update(done=done, total=total, message=message)

    def run():
        try:
            job["result"] = fn(progress)
            job["state"] = "done"
        except Exception as e:
            job["error"] = str(e)[:500] or type(e).__name__
            job["trace"] = traceback.format_exc()[-2000:]
            job["state"] = "error"
        finally:
            job["finishedT"] = int(time.time() * 1000)

    threading.Thread(target=run, daemon=True, name=jid).start()
    return job


def get(jid: str) -> dict | None:
    j = _jobs.get(jid)
    return {k: v for k, v in j.items() if k != "trace"} if j else None


def latest(kind: str) -> dict | None:
    js = [j for j in _jobs.values() if j["kind"] == kind]
    return get(max(js, key=lambda j: j["startedT"])["id"]) if js else None
