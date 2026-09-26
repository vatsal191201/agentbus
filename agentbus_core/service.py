"""Public operations shared by MCP, CLI and the loopback cockpit."""
from __future__ import annotations

import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import gitops, harness, storage as s
from .security import scrub
from .org import org_context

ANSWER_CAP = 12000


def personal_context() -> str:
    """The owner's private standing rules. Old installations keep their fallback."""
    for path in (s.CONFIG / "PERSONAL.md", s.ROOT / "PERSONAL.md"):
        if path.is_file():
            return path.read_text()
    return "(no personal context file)"


def _supervised() -> bool:
    """True when any ancestor process is an agentbus job supervisor. Unlike the
    environment marker, a delegate cannot clear this by editing its own environment."""
    pid, seen = os.getpid(), set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        try:
            if b"agentbus_core.worker" in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0"):
                return True
            pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            return False
    return False


def _guard():
    if int(os.environ.get("AGENTBUS_DEPTH", "0") or 0) >= 1 or _supervised():
        raise ValueError("delegation refused: this agent was itself delegated (depth limit 1)")


def _validate(agent, task, cwd, model, effort, mode):
    _guard()
    agent = agent.strip().lower()
    if agent not in harness.AGENTS:
        raise ValueError("unknown agent; use codex or claude")
    model = model.strip() or harness.AGENTS[agent]["default"]
    if model not in harness.AGENTS[agent]["models"]:
        raise ValueError(f"model not available for {agent}: {model}")
    if effort not in harness.EFFORTS:
        raise ValueError(f"effort must be one of {harness.EFFORTS}")
    if mode not in ("read", "write"):
        raise ValueError("mode must be read or write")
    if not task.strip():
        raise ValueError("empty task")
    base = Path(cwd).expanduser().resolve() if cwd else s.HOME
    if not base.is_dir():
        raise ValueError("cwd does not exist")
    if mode == "write" and base.is_relative_to(s.HOME / ".paperclip"):
        raise ValueError("delegates must never edit Paperclip data")
    org_context(str(base))  # Validate private context before creating any worktree.
    return agent, model, base


def _wrap(meta, task):
    rules = ("Read and answer only. Do NOT edit files or run commands." if meta["mode"] == "read" else
             "Edit files and run commands only in the working directory. Do NOT commit or push. "
             "Leave changes uncommitted for review.")
    return (f"[agentbus] A coding agent delegated this task to you ({meta['agent']}).\n"
            f"Working directory: {meta['run_dir']}\n{rules}\n"
            "Do not delegate again, send messages, or use external connectors. Never edit Paperclip data.\n"
            "Only your FINAL answer is returned; make it self-contained.\n\n"
            f"--- PRIVATE STANDING RULES ---\n{personal_context()}\n\n"
            f"--- PROJECT CONTEXT ---\n{json.dumps(org_context(meta['cwd']), indent=2)}\n\n"
            f"--- TASK ---\n{task}\n")


def _create(agent, task, base, model, effort, mode, isolate=True, *, fanout_id=None,
            n=None, test_cmd="", parent=None, fanout_base=None):
    """Caller holds state lock. Only launch after the complete record is durable."""
    job_id = uuid.uuid4().hex[:12]
    jd = s.JOBS / job_id
    jd.mkdir(mode=0o700)
    project = org_context(str(base)).get("project") or {}
    topic = project.get("name") or base.name
    meta = {"job_id": job_id, "agent": agent, "model": model, "effort": effort,
            "task": task, "original_task": parent["original_task"] if parent else task,
            "mode": mode, "cwd": str(base), "run_dir": str(base), "branch": None,
            "repo_root": None, "worktree": None, "base_commit": None,
            "created": s.now(), "created_epoch": time.time(), "status": "queued",
            "depth": 1, "fanout_id": fanout_id, "candidate": n, "test_cmd": test_cmd,
            "parent_job": parent["job_id"] if parent else None,
            "topic": parent.get("topic", topic) if parent else topic,
            "thread_id": parent.get("thread_id", parent["job_id"]) if parent else job_id}
    try:
        if parent:
            for key in ("run_dir", "branch", "repo_root", "worktree", "base_commit", "fanout_id", "candidate"):
                meta[key] = parent.get(key)
        elif (mode == "write" and isolate) or fanout_id:
            top = gitops.git(["rev-parse", "--show-toplevel"], base, check=False)
            if top.returncode == 0 or fanout_id:
                branch = f"agentbus/{fanout_id}/{n}" if fanout_id else f"agentbus/{job_id}"
                meta.update(gitops.isolate(base, branch, job_id, fanout_base))
        (jd / "prompt.md").write_text(_wrap(meta, task))
        os.chmod(jd / "prompt.md", 0o600)
        s.save(jd / "meta.json", meta)
    except Exception:
        if meta.get("worktree") and not parent:
            gitops.git(["worktree", "remove", "--force", meta["worktree"]], meta["repo_root"])
            gitops.git(["update-ref", "-d", f"refs/heads/{meta['branch']}"], meta["repo_root"])
        shutil.rmtree(jd)
        raise
    try:
        proc = subprocess.Popen([sys.executable, "-m", "agentbus_core.worker", job_id], cwd=s.CODE,
                                env=harness.environment(1), start_new_session=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        meta.update(worker_pid=proc.pid, worker_identity=s.identity(proc.pid), pid=proc.pid)
        s.save(jd / "meta.json", meta)
    except OSError as exc:
        meta["error"] = scrub(str(exc))
        s.finish(meta, "failed", -1)
    return {k: meta[k] for k in ("job_id", "agent", "model", "mode", "status", "run_dir", "branch", "parent_job", "thread_id")}


def delegate(agent: str, task: str, cwd: str = "", model: str = "", effort: str = "high",
             mode: str = "read", isolate: bool = True) -> dict:
    """Start an async delegate. Write mode in a Git repo defaults to a fresh worktree.
    Excess jobs queue. Call job_result to wait. v0.1 parameters remain supported."""
    try:
        agent, model, base = _validate(agent, task, cwd, model, effort, mode)
        with s.lock():
            result = _create(agent, task, base, model, effort, mode, isolate)
        result["next"] = f"call job_result(job_id='{result['job_id']}') to wait for the answer"
        return result
    except ValueError as exc:
        return {"error": str(exc)}


def _legacy(meta, jd):
    """Read original v0.1 records without migrating or relaunching them."""
    exit_file = jd / "exit_code"
    out = dict(meta)
    if exit_file.exists():
        out["exit_code"] = int(exit_file.read_text().strip())
        out["status"] = "done" if out["exit_code"] == 0 else "failed"
        out.update(harness.reported(meta))
        out["finished_epoch"] = exit_file.stat().st_mtime
        out["finished"] = datetime.fromtimestamp(out["finished_epoch"], timezone.utc).isoformat(timespec="seconds")
        out["duration_s"] = round(max(0, out["finished_epoch"] - meta["started_epoch"]), 3)
    else:
        out["status"] = "running" if s.legacy_identity(meta) else "lost"
    return out


def result(job_id: str, *, full=False) -> dict:
    jd = s.job_dir(job_id)
    meta = s.read(jd / "meta.json")
    if "status" not in meta:
        meta = _legacy(meta, jd)
    out = dict(meta)
    out["elapsed_s"] = out.get("duration_s", round(max(0, time.time() - out.get("started_epoch", time.time())), 3))
    out.setdefault("usage", None)
    out.setdefault("cost_usd_equiv", None)
    out.setdefault("tests", {"status": "not run"})
    if out["status"] not in s.ACTIVE:
        answer = (jd / "answer.md").read_text(errors="replace") if (jd / "answer.md").exists() else out.get("answer", "")
        out["answer"] = answer if full else answer[:ANSWER_CAP] + ("\n[answer truncated]" if len(answer) > ANSWER_CAP else "")
        out["log_tail"] = s.tail(jd / "output.log", 2000)
    out["changed_files"] = out.get("files", [])
    if full:
        out["prompt"] = (jd / "prompt.md").read_text() if (jd / "prompt.md").exists() else ""
        out["diff"] = (jd / "diff.patch").read_text(errors="replace") if (jd / "diff.patch").exists() else ""
    return out


def job_result(job_id: str, wait_seconds: int = 50) -> dict:
    """Wait at most 55 seconds, returning final answer and captured test/diff/usage facts."""
    deadline = time.monotonic() + max(0, min(int(wait_seconds), 55))
    while True:
        with s.lock():
            s.reconcile()
            out = result(job_id)
        if out["status"] not in s.ACTIVE or time.monotonic() >= deadline:
            return out
        time.sleep(0.15)


def job_list(limit: int = 10) -> list[dict]:
    """Most recent jobs, including parent_job and thread_id for continuation threads."""
    with s.lock():
        rows = s.reconcile()
    rows.sort(key=lambda m: m.get("created_epoch", m.get("started_epoch", 0)), reverse=True)
    output = []
    for meta in rows[:max(1, min(limit, 500))]:
        item = result(meta["job_id"])
        for key in ("answer", "log_tail", "worker_identity", "child_identity"):
            item.pop(key, None)
        output.append(item)
    return output


def job_cancel(job_id: str) -> dict:
    """Cancel a queued or active job, signalling only its verified supervisor group."""
    with s.lock():
        s.reconcile()
        jd = s.job_dir(job_id)
        meta = s.read(jd / "meta.json")
        if "status" not in meta:
            if (jd / "exit_code").exists():
                return {"job_id": job_id, "status": "already finished"}
            ident = s.legacy_identity(meta)
            if not ident:
                return {"error": "legacy process identity cannot be verified; no process signalled"}
            meta.update(worker_pid=meta["pid"], worker_identity=ident)
            s.signal_owned(meta)
            # Old wrappers do not trap TERM or write exit_code on cancellation.
            # Escalate only while the verified wrapper group still belongs to this job.
            s.signal_owned(meta, sig=signal.SIGKILL)
            s.finish(meta, "cancelled", -signal.SIGTERM)
            return {"job_id": job_id, "status": "cancelled"}
        if meta["status"] not in s.ACTIVE:
            return {"job_id": job_id, "status": "already finished"}
        if meta["status"] == "queued":
            # The worker may still be importing, before it installs SIGTERM handlers.
            # Its first locked claim observes this terminal record and exits itself.
            s.finish(meta, "cancelled", -signal.SIGTERM)
            return {"job_id": job_id, "status": "cancelled"}
        meta["status"] = "cancelling"
        s.save(jd / "meta.json", meta)
        s.signal_owned(meta)
    return {"job_id": job_id, "status": "cancelling"}


def fanout(task: str, agents: list[dict], cwd: str, test_cmd: str = "", mode: str = "write") -> dict:
    """Run N candidates on branches agentbus/<fanout_id>/<n>, n starts at 1."""
    try:
        if not agents or len(agents) > 16:
            raise ValueError("provide 1 to 16 candidates")
        configs = []
        for spec in agents:
            effort = spec.get("effort", "high")
            agent, model, base = _validate(spec.get("agent", ""), task, cwd, spec.get("model", ""), effort, mode)
            configs.append((agent, model, base, effort))
        fanout_base = gitops.git(["rev-parse", "HEAD"], configs[0][2]).stdout.strip()
        fanout_id = uuid.uuid4().hex[:12]
        with s.lock():
            record = {"fanout_id": fanout_id, "task": task, "cwd": str(base), "created": s.now(),
                      "test_cmd": test_cmd, "jobs": [], "picked": None, "base_commit": fanout_base}
            path = s.FANOUTS / f"{fanout_id}.json"
            s.save(path, record)
            try:
                for n, (agent, model, base, effort) in enumerate(configs, 1):
                    job = _create(agent, task, base, model, effort, mode, fanout_id=fanout_id,
                                  n=n, test_cmd=test_cmd, fanout_base=fanout_base)
                    record["jobs"].append(job["job_id"])
                    s.save(path, record)
            except Exception as exc:
                record["error"] = scrub(str(exc))
                s.save(path, record)
                # Already-created jobs are retained and discoverable, never hidden/orphaned.
                return {"fanout_id": fanout_id, "jobs": record["jobs"], "error": record["error"]}
        return record
    except ValueError as exc:
        return {"error": str(exc)}


def _latest(job_id: str, rows: list[dict]) -> dict:
    current = next((r for r in rows if r["job_id"] == job_id), None)
    if current is None:
        raise ValueError(f"candidate job record {job_id} is missing")
    while True:
        children = [r for r in rows if r.get("parent_job") == current["job_id"]]
        if not children:
            return current
        current = children[0]


def compare(fanout_id: str) -> dict:
    """Structured comparison table plus the first 40 lines of each candidate diff."""
    record = s.read(s.fan_path(fanout_id))
    with s.lock():
        rows = s.reconcile()
    candidates = []
    for n, job_id in enumerate(record["jobs"], 1):
        leaf = _latest(job_id, rows)
        item = result(leaf["job_id"], full=True)
        candidates.append({"n": n, **{k: item.get(k) for k in (
            "job_id", "agent", "model", "status", "tests", "diffstat", "elapsed_s", "usage",
            "cost_usd_equiv", "discarded", "parent_job")},
            "diff_preview": "\n".join(item["diff"].splitlines()[:40])})
    header = "n | agent | model | status | tests | diffstat | seconds | tokens | cost USD equiv"
    table = [header, "--- | --- | --- | --- | --- | --- | --- | --- | ---"]
    for row in candidates:
        table.append(" | ".join(str(v) for v in (row["n"], row["agent"], row["model"], row["status"],
                     row["tests"]["status"], row["diffstat"], row["elapsed_s"],
                     row["usage"] if row["usage"] is not None else "not reported",
                     row["cost_usd_equiv"] if row["cost_usd_equiv"] is not None else "not reported")))
    return {**record, "candidates": candidates, "table": "\n".join(table)}


def _owned(record: dict, n: int, meta: dict) -> None:
    """Refuse candidates whose recorded paths are not the ones agentbus created.
    Job records are plain files; never trust them to name what may be deleted."""
    expected_wt = (s.WORKTREES / s.valid_id(record["jobs"][n - 1])).resolve()
    worktree = Path(meta.get("worktree") or "")
    if (meta.get("branch") != f"agentbus/{record['fanout_id']}/{n}" or not meta.get("worktree")
            or worktree.is_symlink() or worktree.resolve() != expected_wt):
        raise ValueError(f"candidate {n} worktree or branch was not created by agentbus; refusing to touch it")


def pick(fanout_id: str, n: int) -> dict:
    """Commit the selected completion snapshot to a separate pick branch; no checkout changes."""
    _guard()
    with s.lock():
        path = s.fan_path(fanout_id)
        record = s.read(path)
        if n < 1 or n > len(record["jobs"]):
            raise ValueError("candidate number out of range")
        branch = f"agentbus/pick-{fanout_id}"
        if record.get("picked"):
            if record["picked"] != n:
                raise ValueError("a different candidate was already picked")
            return record["pick_result"]
        rows = s.reconcile()
        meta = _latest(record["jobs"][n - 1], rows)
        if meta["status"] in s.ACTIVE or meta.get("discarded"):
            raise ValueError("candidate is active or discarded")
        _owned(record, n, meta)
        if not meta.get("tree"):
            raise ValueError("candidate has no completion snapshot")
        if gitops.tree(meta) != meta["tree"]:
            raise ValueError("worktree changed since completion; continue the job before picking")
        commit = gitops.commit_tree(meta, meta["tree"], f"agentbus: pick candidate {n} from {fanout_id}")
        gitops.git(["update-ref", f"refs/heads/{branch}", commit, "0" * 40], meta["repo_root"])
        merge = f"git -C {shlex.quote(meta['repo_root'])} merge {shlex.quote(branch)}"
        output = {"branch": branch, "commit": commit, "merge_command": merge, "n": n}
        record.update(picked=n, picked_job=meta["job_id"], pick_result=output)
        s.save(path, record)
        return output


def discard(fanout_id: str) -> dict:
    """Remove all unpicked candidate worktrees and branches. Active chains are refused."""
    _guard()
    with s.lock():
        path = s.fan_path(fanout_id)
        record = s.read(path)
        rows = s.reconcile()
        targets = [(n, _latest(job, rows)) for n, job in enumerate(record["jobs"], 1)
                   if n != record.get("picked")]
        if any(m["status"] in s.ACTIVE for _, m in targets):
            raise ValueError("cancel or wait for active candidates before discarding")
        for n, meta in targets:  # Validate every target before removing any.
            if not meta.get("discarded"):
                _owned(record, n, meta)
        removed = []
        for n, meta in targets:
            if meta.get("discarded"):
                continue
            wt = Path(meta["worktree"])
            if wt.is_dir():
                gitops.git(["worktree", "remove", "--force", str(wt)], meta["repo_root"])
            ref = f"refs/heads/{meta['branch']}"
            gitops.git(["update-ref", "-d", ref], meta["repo_root"])
            for item in rows:
                if item.get("worktree") == meta["worktree"]:
                    item["discarded"] = True
                    s.save(s.JOBS / item["job_id"] / "meta.json", item)
            removed.append(n)
        record["discarded"] = True
        s.save(path, record)
        return {"fanout_id": fanout_id, "removed": removed, "kept": record.get("picked")}


def continue_job(job_id: str, instruction: str, agent: str = "", model: str = "", effort: str = "") -> dict:
    """Continue in the same directory, with a capped handoff packet and parent link."""
    try:
        _guard()
        with s.lock():
            rows = s.reconcile()
            parent = s.read(s.job_dir(job_id) / "meta.json")
            if "original_task" not in parent:
                raise ValueError("legacy job has no handoff base; start a new delegate")
            if parent.get("status") not in s.TERMINAL:
                raise ValueError("wait for the parent job to finish")
            if parent.get("discarded") or not Path(parent["run_dir"]).is_dir():
                raise ValueError("parent worktree was discarded or removed")
            if any(r.get("parent_job") == job_id for r in rows):
                raise ValueError("parent already continued; continue the latest job in the thread")
            if parent.get("fanout_id"):
                fan = s.read(s.fan_path(parent["fanout_id"]))
                if fan.get("picked") == parent["candidate"]:
                    raise ValueError("picked candidate is frozen")
            if any(r.get("run_dir") == parent["run_dir"] and r.get("status") in s.ACTIVE for r in rows):
                raise ValueError("working directory is in use by another job")
            target = agent or parent["agent"]
            selected = model or (parent["model"] if target == parent["agent"] else "")
            target, selected, base = _validate(target, instruction, parent["cwd"], selected,
                                               effort or parent["effort"], parent["mode"])
            previous = result(job_id)
            changed = gitops.changes(parent)
            project = org_context(parent["cwd"]).get("project") or {}
            topic = parent.get("topic") or project.get("name") or Path(parent["cwd"]).name
            notes = board_read(topic=topic, limit=10)
            if not notes and topic != Path(parent["cwd"]).name:
                notes = board_read(topic=Path(parent["cwd"]).name, limit=10)
            task = (f"--- ORIGINAL TASK ---\n{parent['original_task'][:12000]}\n"
                    f"--- PREVIOUS ANSWER ---\n{previous.get('answer', '')[:ANSWER_CAP]}\n"
                    f"--- FILES TOUCHED ---\n{json.dumps(changed['files'])[:8000]}\n"
                    f"--- DIFF VS BASE {parent.get('base_commit')} (capped at 24000 chars) ---\n"
                    f"{changed['diff'][:24000]}\n--- TOPIC BOARD NOTES ---\n{json.dumps(notes)[:8000]}\n"
                    f"--- CONTINUE INSTRUCTION ---\n{instruction}")
            return _create(target, task, base, selected, effort or parent["effort"], parent["mode"],
                           parent=parent, test_cmd=parent.get("test_cmd", ""))
    except ValueError as exc:
        return {"error": str(exc)}


def board_post(note: str, author: str, topic: str = "") -> dict:
    """Append a private handoff note to the local shared board."""
    if not note.strip():
        return {"error": "empty note"}
    entry = {"ts": s.now(), "author": scrub(author.strip()[:40]) or "unknown",
             "topic": scrub(topic.strip()[:80]), "note": scrub(note.strip()[:4000])}
    with s.lock():
        with s.BOARD.open("a") as handle:
            os.chmod(s.BOARD, 0o600)
            handle.write(json.dumps(entry) + "\n")
    return {"posted": entry}


def board_read(topic: str = "", limit: int = 20) -> list[dict]:
    """Read recent board notes, optionally filtered by case-insensitive topic substring."""
    if not s.BOARD.exists():
        return []
    rows = []
    for line in s.BOARD.read_text().splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not topic or topic.lower() in row.get("topic", "").lower():
            rows.append(row)
    return rows[-max(1, min(limit, 200)):]
