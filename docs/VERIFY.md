# Verification: agentbus v0.2

Run on 26 September 2026. Nothing was published or pushed.

## Offline suite

`.venv/bin/python -m pytest -q`: **107 passed** after the cockpit Origin fix (95 after the
red-team review, 58 at the end of the build). `tests/test_redteam.py`,
`tests/test_cockpit_labels.py` and `tests/test_hygiene.py` pin each review finding;
they fail against the pre-review code. `tests/test_mcp.py` also pins the
parameters, defaults and required fields of all seven v0.1 tools over real MCP stdio.
Fake `codex` and `claude` executables are first on PATH. No model calls occur in pytest.

Coverage includes fan-out, cross-process FIFO/caps, cancellation, timeouts, test failures,
snapshot and untracked-file handling, pick/discard, continuation chains, org injection,
scrubbing, escaping, token auth, CSRF, loopback refusal, traversal, CLI and the real MCP
stdio protocol. A detached fake job completes after its MCP client disconnects.
Regression tests cover a moving source HEAD, failed creation rollback, personal-context
fallback, and active v0.1 wrapper cancellation/cap accounting.

`node --check ui/app.js` and `git diff --check` also passed.

## Real subscription smoke

Scratch home: `$AGENTBUS_SCRATCH/agentbus-smoke-v02/` (build pass). The red-team re-run is below.
All real jobs used low effort, with global and per-harness concurrency set to **1**.
The baseline deliberately failed (exit 1) before either candidate ran.

| Run | Agent / model | Exit | Seconds | Tests | USD equivalent reported |
| --- | --- | ---: | ---: | --- | ---: |
| Read | codex / gpt-5.6-luna | 0 | 3.414 | not run | not reported |
| Read | claude / haiku | 0 | 3.017 | not run | 0.0107053 |
| Fan-out 1 | codex / gpt-5.6-luna | 0 | 13.980 | pass | not reported |
| Fan-out 2 | claude / haiku | 0 | 7.662 | pass | 0.0199677 |

Exact final answers:

**codex / gpt-5.6-luna** (`bb6b6d3e4b6a`):

> CODEX_SMOKE_OK

**claude / haiku** (`b55798cee32d`):

> CLAUDE_SMOKE_OK

**codex / gpt-5.6-luna** (`115034f428f8`):

> Fixed `calc.py` so `add(a, b)` returns `a + b`; changes remain uncommitted.

**claude / haiku** (`0ad85d2dcc26`):

> Changed the return statement in `add(a, b)` from `a - b` to `a + b`.

Both candidates changed only `calc.py`, with **one file, +1 / -1**.
Each post-job test exited 0 and captured exactly:

```text
2 assertions passed
```

Reported top-level token fields, copied without estimates:

`bb6b6d3e4b6a` (codex):

```json
{
  "input_tokens": 11038,
  "cached_input_tokens": 8960,
  "cache_write_input_tokens": 0,
  "output_tokens": 9,
  "reasoning_output_tokens": 0
}
```

`b55798cee32d` (claude):

```json
{
  "input_tokens": 9,
  "cache_creation_input_tokens": 4885,
  "cache_read_input_tokens": 4563,
  "output_tokens": 94
}
```

`115034f428f8` (codex):

```json
{
  "input_tokens": 46318,
  "cached_input_tokens": 33024,
  "cache_write_input_tokens": 0,
  "output_tokens": 339,
  "reasoning_output_tokens": 54
}
```

`0ad85d2dcc26` (claude):

```json
{
  "input_tokens": 33,
  "cache_creation_input_tokens": 6017,
  "cache_read_input_tokens": 49457,
  "output_tokens": 591
}
```

Claude also reported nested thinking/cache/iteration details; these are retained in the
private local job record and are not counted again in aggregate totals.
Codex reported tokens but no cost. Dollar values above are CLI API-equivalent values,
not additional charges or a subscription balance.

Candidate 1 was picked onto `agentbus/pick-8dbbaa7f8c48`.
The other candidate was discarded (removed: [2]).
The scratch source branch remained on its original planted-bug commit; no merge ran.

## Red-team re-run (after the review fixes)

The same `scripts/smoke.py` ran again after the red-team commits, with the stricter
credential-environment stripping in place. Its home was a fresh
`${TMPDIR}/agentbus-smoke.XXXXXX/state`, and global and per-harness caps were set to **1**.
The baseline again failed (exit 1) before any candidate ran.

| Run | Agent / model | Exit | Seconds | Tests | Diff | USD equivalent reported |
| --- | --- | ---: | ---: | --- | --- | ---: |
| Read | codex / gpt-5.6-luna | 0 | 4.141 | not run | none | not reported |
| Read | claude / haiku | 0 | 4.870 | not run | none | 0.0108283 |
| Fan-out 1 | codex / gpt-5.6-luna | 0 | 15.226 | pass | 1 file, +1 / -1 | not reported |
| Fan-out 2 | claude / haiku | 0 | 9.658 | pass | 1 file, +1 / -1 | 0.0200137 |

Exact answers: `CODEX_SMOKE_OK`; `CLAUDE_SMOKE_OK`;
"Changed `calc.py` so `add(a, b)` returns `a + b`; changes remain uncommitted." (codex);
"Fixed: the `add` function now returns `a + b` instead of `a - b`." (claude).
Both test runs captured `2 assertions passed`. Reported top-level tokens, copied as given:
codex read 11047 input (8960 cached) / 9 output; claude read 9 input, 4899 cache
creation, 4563 cache read / 113 output; codex candidate 46420 input (41984 cached) /
324 output; claude candidate 33 input, 6054 cache creation, 49527 cache read / 584 output.
Candidate 1 was picked onto `agentbus/pick-60b70fc1d2ee`, candidate 2 was discarded
(removed: [2]), and no merge ran.

## Browser and design verification

Forms reject cross-site requests and foreign Origins, accept `Origin: null` only with
`Sec-Fetch-Site: same-origin`, and use `Referrer-Policy: same-origin` to suppress cross-origin
Referer headers. Board notes, Pick, Confirm, Discard, Cancel and new read-only jobs passed
in real headless Chrome using scratch state and fake harnesses, including a Board POST
with `Origin: null` and same-origin metadata.

The cockpit ran against a **separate fictional demo** home, created by `scripts/demo.py`
under `$AGENTBUS_SCRATCH` with a scratch `HOME`, so every path in the screenshots is
`~/projects/demo` or `~/agentbus/...`.
The screenshots contain its fake-CLI jobs and demo board only.
No real job data, real org map, private standing rules, or bootstrap tokens are in them.

Red-team pass: all nine views (jobs, running job, finished job, fan-outs, compare, board,
org map, usage, new job) were re-audited in dark and light at 1440x900 and 390x844 (36
combinations) through the existing Chrome CDP endpoint. Scripted checks found no
horizontal overflow, no em or en dashes in page text, no requests to any other origin,
no tap target under 44px, no text below WCAG AA contrast against its effective
background, and one corner radius (6px). The screenshots were also inspected by eye;
that caught a blank exit code on running jobs, now fixed and covered by a test.
The final screenshots below were retaken after the fixes.

Build pass: inspected at **1440x900** and **390x844** using the existing Chrome CDP endpoint.
All seven views were checked in dark and light themes at both sizes (28 combinations):
no horizontal overflow, no theme mismatches, no em dashes in authored UI copy.
Code and log data retain their original Unicode characters except explicit secret redactions.
Interactive targets were checked against a 44px minimum in both dimensions.
The manual theme control changed the background. System light/dark preferences also
changed the palette, and emulated reduced motion produced 0s transitions. Screenshots were visually inspected;
double spacing in diffs was fixed before the final captures. The elapsed tick scale
uses actual minute thresholds instead of a percentage of unknown work.

Screenshots:

- [Jobs, desktop](cockpit-desktop.png)
- [Jobs, phone](cockpit-mobile.png)
- [Comparison, desktop](compare-desktop.png)
- [Comparison, phone](compare-mobile.png)
- [Jobs, light mode](cockpit-light.png)
- [Job detail](job-desktop.png)

Lighthouse 13.5.0 on the existing browser profile: **accessibility 100**,
**best practices 100**, **performance 77**. FCP/LCP 0.5s, CLS 0.004, total blocking
time 560ms. Browser extensions contributed work in this shared profile, so this is
not an isolated performance benchmark. Real-user INP was not measured. The sanitized
[audit summary](browser-audit.json) records those limits. No browser extensions or
unrelated processes were changed.

## Remaining limits

- Loopback only; a phone cannot connect to this VPS directly through this release.
- Claude write execution is not OS-sandboxed. Worktrees are not a security sandbox.
- Heuristic scrubbing does not detect every possible credential.
- Handoff packets are capped; they do not transport proprietary harness session state.
- v0.1 historical jobs remain readable, but cannot continue without original task/base metadata.
- Org context is a private YAML map, not an automatically maintained dependency graph.
- No account rate-limit polling, cost estimation, automatic routing, or remote workers.
- Snapshot/job retention is manual.
- Private context (`PERSONAL.md`, `orgmap.yaml`) lives in private config outside the
  repository and is Git-ignored; agentbus never commits it.
- The session cookie is sent to every service on `127.0.0.1`, whatever the port
  (browsers do not scope cookies by port).
- A Claude write delegate is unsandboxed. It can escape the recursion guard by
  daemonizing out of its process tree, and can edit agentbus state files directly.
