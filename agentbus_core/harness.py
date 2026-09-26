"""CLI adapters. No inferred token counts or estimated costs."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import storage as s

AGENTS = {
    "codex": {"models": ["gpt-6-astra", "gpt-5.6-sol", "gpt-5.6-luna"], "default": "gpt-6-astra"},
    "claude": {"models": ["opus", "sonnet", "haiku"], "default": "opus"},
}
EFFORTS = ["low", "medium", "high", "xhigh", "max"]


# Any name component or suffix that usually marks a credential. Harness CLIs keep
# their own login state on disk; AGENTBUS_PASS_ENV lists names to pass through anyway.
SECRET_PARTS = {"KEY", "APIKEY", "TOKEN", "TOKENS", "SECRET", "SECRETS", "PASSWORD", "PASSWD",
                "PASSPHRASE", "CREDENTIAL", "CREDENTIALS", "PAT"}
SECRET_SUFFIX = re.compile(r"(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?)$", re.I)


def secret_name(name: str) -> bool:
    return bool(SECRET_SUFFIX.search(name)) or bool(SECRET_PARTS & set(name.upper().split("_")))


def extra_path() -> list[str]:
    """Extra PATH entries: AGENTBUS_EXTRA_PATH, else the private config file `extra_path`."""
    value = os.environ.get("AGENTBUS_EXTRA_PATH")
    if value is None:
        path = s.CONFIG / "extra_path"
        value = path.read_text().strip() if path.is_file() else ""
    return [str(Path(p).expanduser()) for p in value.split(":") if p.strip()]


def environment(depth: int) -> dict:
    keep = {n.strip() for n in os.environ.get("AGENTBUS_PASS_ENV", "").split(",") if n.strip()}
    env = {k: v for k, v in os.environ.items()
           if (k in keep or not secret_name(k)) and k not in {"CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"}}
    # Respect PATH order, notably fake harnesses in tests; configured entries go last.
    env["PATH"] = ":".join([env.get("PATH", "/usr/bin:/bin"), *extra_path()])
    env["AGENTBUS_DEPTH"] = str(depth)
    env["AGENTBUS_HOME"] = str(s.ROOT)
    env["AGENTBUS_CONFIG_HOME"] = str(s.CONFIG)
    return env


def command(meta: dict) -> list[str]:
    jd = s.JOBS / meta["job_id"]
    if meta["agent"] == "codex":
        effort = "xhigh" if meta["effort"] == "max" else meta["effort"]
        return ["codex", "exec", "--ignore-user-config", "--ignore-rules", "--ephemeral",
                "--model", meta["model"], "-c", f"model_reasoning_effort={effort}",
                "-c", "mcp_servers={}", "-c", "features.apps=false", "-c", "features.multi_agent=false",
                "--sandbox", "read-only" if meta["mode"] == "read" else "workspace-write",
                "-C", meta["run_dir"], "--skip-git-repo-check", "--json",
                "-o", str(jd / "answer.md"), "-"]
    empty = s.ROOT / "empty_mcp.json"
    if not empty.exists():
        s.save(empty, {"mcpServers": {}})
    cmd = ["claude", "-p", "--model", meta["model"], "--effort", meta["effort"],
           "--strict-mcp-config", "--mcp-config", str(empty), "--setting-sources", "",
           "--disable-slash-commands", "--no-chrome", "--no-session-persistence",
           "--output-format", "json", "--max-turns", "80", "--add-dir", meta["run_dir"]]
    if meta["mode"] == "read":
        cmd += ["--tools", "Read,Glob,Grep", "--disallowedTools", "Bash,Edit,Write,NotebookEdit,Agent"]
    else:
        cmd += ["--tools", "Bash,Read,Glob,Grep,Edit,Write", "--permission-mode", "bypassPermissions"]
    return cmd


def reported(meta: dict) -> dict:
    jd = s.JOBS / meta["job_id"]
    answer = (jd / "answer.md").read_text(errors="replace") if (jd / "answer.md").exists() else ""
    result = {"answer": answer, "usage": None, "cost_usd_equiv": None}
    log = jd / "output.log"
    if not log.exists():
        return result
    with log.open(errors="replace") as handle:
        for line in handle:
            try:
                obj = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if not isinstance(obj, dict):
                continue
            if meta["agent"] == "claude" and "result" in obj:
                result["answer"] = str(obj.get("result") or "")
                result["usage"] = obj.get("usage") if isinstance(obj.get("usage"), dict) else None
                cost = obj.get("total_cost_usd")
                if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                    result["cost_usd_equiv"] = cost
                result["reported_error"] = bool(obj.get("is_error"))
            elif meta["agent"] == "codex" and obj.get("type") == "turn.completed":
                # A turn.completed event reports that turn's counts. Sum only reported keys.
                if isinstance(obj.get("usage"), dict):
                    totals = result["usage"] or {}
                    for key, value in obj["usage"].items():
                        if isinstance(value, (int, float)) and not isinstance(value, bool):
                            totals[key] = totals.get(key, 0) + value
                    result["usage"] = totals or None
            elif obj.get("type") in {"turn.failed", "error"}:
                result["reported_error"] = True
    return result
