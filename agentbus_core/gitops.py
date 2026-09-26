"""Git snapshots never modify the user's checkout or the candidate's real index."""
from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

from . import storage as s


def git(args: list[str], cwd: Path | str, *, env=None, input=None, check=True):
    result = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=cwd,
                            env=env, input=input, text=True, capture_output=True, timeout=60)
    if check and result.returncode:
        raise ValueError(f"git {args[0]} failed: {result.stderr.strip()[:500]}")
    return result


def isolate(cwd: Path, branch: str, job_id: str, base_commit: str | None = None) -> dict:
    repo = git(["rev-parse", "--show-toplevel"], cwd, check=False)
    if repo.returncode:
        raise ValueError("isolated write/fanout requires a git repository with a commit")
    root = Path(repo.stdout.strip()).resolve()
    base = base_commit or git(["rev-parse", "HEAD"], root).stdout.strip()
    wt = s.WORKTREES / job_id
    git(["worktree", "add", "-q", "-b", branch, str(wt), base], root)
    return {"repo_root": str(root), "base_commit": base, "branch": branch,
            "worktree": str(wt), "run_dir": str(wt / cwd.relative_to(root))}


def tree(meta: dict) -> str:
    wt = Path(meta["worktree"])
    if not wt.is_dir():
        raise ValueError("worktree no longer exists")
    fd, name = tempfile.mkstemp(prefix=".index-", dir=s.ROOT)
    os.close(fd)
    Path(name).unlink()
    env = {**os.environ, "GIT_INDEX_FILE": name}
    try:
        git(["read-tree", meta["base_commit"]], wt, env=env)
        git(["add", "-A", "--", "."], wt, env=env)
        return git(["write-tree"], wt, env=env).stdout.strip()
    finally:
        Path(name).unlink(missing_ok=True)
        Path(name + ".lock").unlink(missing_ok=True)


def changes(meta: dict, tree_id: str | None = None) -> dict:
    if not meta.get("worktree"):
        return {"diff": "", "files": [], "diffstat": {"files": 0, "added": 0, "removed": 0}}
    tree_id = tree_id or tree(meta)
    base, cwd = meta["base_commit"], meta["repo_root"]
    diff = git(["diff", "--no-ext-diff", "--no-textconv", base, tree_id, "--"], cwd).stdout
    rows = git(["diff", "--numstat", "-z", "--no-renames", base, tree_id, "--"], cwd).stdout
    added = removed = 0
    files = []
    for row in rows.split("\0"):
        if not row:
            continue
        plus, minus, name = row.split("\t", 2)
        files.append(name)
        added += int(plus) if plus.isdigit() else 0
        removed += int(minus) if minus.isdigit() else 0
    return {"tree": tree_id, "diff": diff, "files": files,
            "diffstat": {"files": len(files), "added": added, "removed": removed}}


def commit_tree(meta: dict, tree_id: str, message: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "agentbus", "GIT_AUTHOR_EMAIL": "agentbus@localhost",
           "GIT_COMMITTER_NAME": "agentbus", "GIT_COMMITTER_EMAIL": "agentbus@localhost"}
    return git(["-c", "commit.gpgsign=false", "commit-tree", tree_id, "-p", meta["base_commit"]],
               meta["repo_root"], env=env, input=message + "\n").stdout.strip()


def snapshot(meta: dict) -> dict:
    result = changes(meta)
    if meta.get("worktree"):
        commit = commit_tree(meta, result["tree"], "agentbus completion snapshot")
        git(["update-ref", f"refs/agentbus/snapshots/{meta['job_id']}", commit], meta["repo_root"])
        result["snapshot_commit"] = commit
    (s.JOBS / meta["job_id"] / "diff.patch").write_text(result.pop("diff"))
    return result
