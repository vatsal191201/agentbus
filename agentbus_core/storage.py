"""Atomic local state and cross-process coordination (Linux/POSIX)."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import signal
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

CODE = Path(__file__).resolve().parent.parent
HOME = Path.home()
ROOT = Path(os.environ.get("AGENTBUS_HOME", str(CODE))).expanduser().resolve()
JOBS = ROOT / "jobs"
WORKTREES = ROOT / "worktrees"
FANOUTS = ROOT / "fanouts"
BOARD = ROOT / "board.jsonl"
CONFIG = Path(os.environ.get("AGENTBUS_CONFIG_HOME", str(HOME / ".config/agentbus"))).expanduser()
ACTIVE = {"queued", "running", "testing", "cancelling"}
TERMINAL = {"done", "failed", "cancelled", "lost"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def init() -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    for path in (JOBS, WORKTREES, FANOUTS):
        path.mkdir(mode=0o700, exist_ok=True)


@contextlib.contextmanager
def lock():
    init()
    # Never unlink a flock file: waiters must continue to share the same inode.
    with (ROOT / ".state.lock").open("a") as handle:
        os.chmod(handle.name, 0o600)
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def save(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".atomic-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(value, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def read(path: Path):
    return json.loads(path.read_text())


def valid_id(value: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{12,32}", value):
        raise ValueError("invalid id")
    return value


def job_dir(job_id: str) -> Path:
    path = JOBS / valid_id(job_id)
    if path.is_symlink() or not (path / "meta.json").is_file():
        raise ValueError("no such job")
    return path


def fan_path(fanout_id: str) -> Path:
    path = FANOUTS / (valid_id(fanout_id) + ".json")
    if path.is_symlink() or not path.is_file():
        raise ValueError("no such fanout")
    return path


def metas() -> list[dict]:
    """Readable records only. One truncated or foreign file must not stall the queue."""
    if not JOBS.exists():
        return []
    rows = []
    for path in JOBS.glob("*/meta.json"):
        if path.parent.is_symlink():
            continue
        try:
            meta = read(path)
        except (OSError, ValueError):
            continue
        if isinstance(meta, dict) and meta.get("job_id") == path.parent.name:
            rows.append(meta)
    return rows


def identity(pid: int | None) -> str | None:
    """Boot + /proc start ticks prevent signalling a reused PID after a restart."""
    if not pid:
        return None
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] == "Z":
            return None
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        return f"{boot}:{fields[19]}"
    except (OSError, IndexError):
        return None


def alive(meta: dict, prefix="worker") -> bool:
    expected = meta.get(f"{prefix}_identity")
    return bool(expected and identity(meta.get(f"{prefix}_pid")) == expected)


def legacy_identity(meta: dict) -> str | None:
    """v0.1 wrappers carry unique output paths in their environment. Never print it."""
    pid = meta.get("pid")
    ident = identity(pid)
    if not ident:
        return None
    try:
        values = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        jd = JOBS / valid_id(meta["job_id"])
        expected = {f"AB_OUT={jd / 'output.log'}".encode(), f"AB_EXIT={jd / 'exit_code'}".encode()}
        if expected.issubset(set(values)) and identity(pid) == ident:
            return ident
    except (OSError, ValueError):
        pass
    return None


def signal_owned(meta: dict, prefix="worker", sig=signal.SIGTERM) -> bool:
    if not alive(meta, prefix):
        return False
    try:
        os.killpg(meta[f"{prefix}_pid"], sig)
        return True
    except ProcessLookupError:
        return False


def caps() -> dict:
    return {name: max(1, int(os.environ.get(f"AGENTBUS_MAX_{name.upper()}", default)))
            for name, default in (("claude", "1"), ("codex", "2"), ("global", "3"))}


def finish(meta: dict, status: str, code: int | None) -> None:
    meta.update(status=status, exit_code=code, finished=now(), finished_epoch=time.time())
    meta["duration_s"] = round(max(0, time.time() - meta.get("started_epoch", time.time())), 3)
    save(JOBS / meta["job_id"] / "meta.json", meta)
    if code is not None:
        (JOBS / meta["job_id"] / "exit_code").write_text(str(code))


def reconcile() -> list[dict]:
    """Call under lock. Legacy records are handled by the compatibility reader."""
    rows = metas()
    for meta in rows:
        if meta.get("status") in ACTIVE and not alive(meta):
            # Creator holds this lock until the new worker identity is persisted.
            if signal_owned(meta, "child", signal.SIGKILL):
                meta["recovery_note"] = "orphaned child terminated after worker loss"
            finish(meta, "lost", None)
    return rows


def tail(path: Path, size: int = 16000) -> str:
    if not path.exists():
        return ""
    with path.open("rb") as handle:
        handle.seek(max(0, path.stat().st_size - size))
        return handle.read(size).decode("utf-8", errors="replace")
