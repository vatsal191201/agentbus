"""One detached supervisor per job; queued supervisors survive MCP disconnects."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import gitops, harness, storage as s
from .security import LineScrubber, scrub

_cancelled = False


def cancelled(signum, frame):
    global _cancelled
    _cancelled = True


def claim(job_id: str) -> dict | None:
    while not _cancelled:
        with s.lock():
            rows = s.reconcile()
            meta = s.read(s.job_dir(job_id) / "meta.json")
            if meta["status"] != "queued":
                return None
            active = [r for r in rows if r.get("status") in {"running", "testing", "cancelling"}]
            active += [r for r in rows if "status" not in r
                       and not (s.JOBS / r["job_id"] / "exit_code").exists() and s.legacy_identity(r)]
            limits = s.caps()
            queue = sorted((r for r in rows if r.get("status") == "queued"),
                           key=lambda r: (r["created_epoch"], r["job_id"]))
            available = []
            for row in queue:
                if sum(r["agent"] == row["agent"] for r in active) >= limits[row["agent"]]:
                    continue
                if row.get("worktree") and any(r.get("worktree") == row["worktree"] for r in active):
                    continue
                available.append(row)
            if len(active) < limits["global"] and available and available[0]["job_id"] == job_id:
                meta.update(status="running", started=s.now(), started_epoch=time.time())
                s.save(s.JOBS / job_id / "meta.json", meta)
                return meta
        time.sleep(0.15)
    return None


def pump(pipe, path: Path):
    clean = LineScrubber()
    with path.open("w") as log:
        for line in iter(pipe.readline, ""):
            log.write(clean(line))
            log.flush()
    pipe.close()


def run_process(meta: dict, cmd: list[str], logfile: str, timeout: float, stdin=None) -> tuple[int, bool]:
    jd = s.JOBS / meta["job_id"]
    with s.lock():
        fresh = s.read(jd / "meta.json")
        if fresh["status"] == "cancelling" or _cancelled:
            return -signal.SIGTERM, False
        proc = subprocess.Popen(cmd, cwd=meta["run_dir"], env=harness.environment(meta["depth"]),
                                stdin=stdin or subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, errors="replace", start_new_session=True)
        fresh.update(child_pid=proc.pid, child_identity=s.identity(proc.pid))
        s.save(jd / "meta.json", fresh)
    reader = threading.Thread(target=pump, args=(proc.stdout, jd / logfile), daemon=True)
    reader.start()
    started = time.monotonic()
    timed_out = False
    try:
        while proc.poll() is None:
            timed_out = time.monotonic() - started >= timeout
            if _cancelled or timed_out:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
                # This group was started by us; kill remaining descendants even if leader exited.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                break
            time.sleep(0.1)
        code = proc.wait()
    finally:
        # Disallow background processes from retaining a worktree after job completion.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        reader.join(timeout=3)
    return code, timed_out


def run(job_id: str) -> None:
    os.umask(0o077)
    signal.signal(signal.SIGTERM, cancelled)
    signal.signal(signal.SIGINT, cancelled)
    jd = s.job_dir(job_id)
    try:
        meta = claim(job_id)
        if meta is None:
            with s.lock():
                meta = s.read(jd / "meta.json")
                if meta["status"] in s.ACTIVE:
                    s.finish(meta, "cancelled", -signal.SIGTERM)
            return
        with (jd / "prompt.md").open() as prompt:
            code, timed_out = run_process(meta, harness.command(meta), "output.log",
                                         float(os.environ.get("AGENTBUS_JOB_TIMEOUT", "1800")), prompt)
        report = harness.reported(meta)
        answer = scrub(report.pop("answer"))
        (jd / "answer.md").write_text(answer)
        tests = {"status": "not run"}
        if meta.get("test_cmd") and not _cancelled and not timed_out:
            with s.lock():
                fresh = s.read(jd / "meta.json")
                if fresh["status"] != "cancelling":
                    fresh["status"] = "testing"
                    s.save(jd / "meta.json", fresh)
            start = time.monotonic()
            tc, timeout = run_process(meta, ["bash", "-c", meta["test_cmd"]], "tests.log",
                                      float(os.environ.get("AGENTBUS_TEST_TIMEOUT", "120")))
            tests = {"status": "timeout" if timeout else "pass" if tc == 0 else "fail",
                     "exit_code": tc, "duration_s": round(time.monotonic() - start, 3),
                     "output": s.tail(jd / "tests.log")}
        snap = gitops.snapshot(meta)
        with s.lock():
            fresh = s.read(jd / "meta.json")
            is_cancelled = _cancelled or fresh["status"] == "cancelling"
            fresh.update(report, tests=tests, **snap, timed_out=timed_out)
            status = "cancelled" if is_cancelled else "failed" if (
                code or timed_out or report.get("reported_error")) else "done"
            s.finish(fresh, status, code)
    except Exception as exc:
        with s.lock():
            meta = s.read(jd / "meta.json")
            meta["error"] = scrub(str(exc))[:1000]
            s.finish(meta, "cancelled" if _cancelled else "failed", -1)


if __name__ == "__main__":
    run(sys.argv[1])
