"""Defence in depth for display and captured CLI output, not a secret detector."""
import base64
import binascii
import re

R = "[REDACTED]"
KEY = "[REDACTED PRIVATE KEY]"
PATTERNS = [
    # PEM private keys, with real or JSON-escaped newlines; an unterminated block
    # loses its base64 body but keeps any surrounding JSON quoting intact.
    (re.compile(r"-----BEGIN[A-Z ]*PRIVATE KEY-----[\s\S]{0,16000}?-----END[A-Z ]*PRIVATE KEY-----"), KEY),
    (re.compile(r"-----BEGIN[A-Z ]*PRIVATE KEY-----(?:\\[nr]|\s|[A-Za-z0-9+/=])*"), KEY),
    # Credentials embedded in URLs: scheme://user:password@host
    (re.compile(r"""(\b[A-Za-z][A-Za-z0-9+.-]*://[^/\s:@'"]+:)[^/\s@'"]+(@)"""), r"\g<1>" + R + r"\g<2>"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"), R),
    (re.compile(r"\b[rs]k_(?:live|test)_[A-Za-z0-9]{16,}"), R),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{8,}"), R),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{8,}"), R),
    (re.compile(r"\bxox[a-z]-[A-Za-z0-9-]{8,}"), R),
    (re.compile(r"\bxapp-\d-[A-Za-z0-9-]{8,}"), R),
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), R),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"), R),
    (re.compile(r"\b(?:hf|npm)_[A-Za-z0-9]{30,}"), R),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), R),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+"), R),
    (re.compile(r"""(?i)(authorization["']?\s*[:=]\s*["']?basic\s+)[A-Za-z0-9+/]{8,}={0,2}"""), r"\g<1>" + R),
    (re.compile(r'''(?i)((?:key|token|secret|password)[\w-]*["']?\s*(?:[:=]\s*|\s+)["']?)[A-Za-z0-9+/=_-]{32,}'''),
     r"\g<1>" + R),
]
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
BASE64_RUN = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{24,4096}={0,2}")
BEGIN_KEY = re.compile(r"-----BEGIN[A-Z ]*PRIVATE KEY-----")
END_KEY = re.compile(r"-----END[A-Z ]*PRIVATE KEY-----")


def _plain(value: str) -> str:
    for pattern, replacement in PATTERNS:
        value = pattern.sub(replacement, value)
    return value


def _encoded(match: re.Match) -> str:
    """Redact a base64 run when its decoded text contains a recognised credential."""
    run = match.group(0)
    try:
        altchars = b"-_" if ("-" in run or "_" in run) else None
        raw = base64.b64decode(run.rstrip("=") + "=" * (-len(run.rstrip("=")) % 4), altchars=altchars)
    except (binascii.Error, ValueError):
        return run
    text = raw.decode("utf-8", errors="ignore")
    return R if _plain(text) != text else run


def scrub(value: str) -> str:
    value = _plain(ANSI.sub("", str(value)))
    return BASE64_RUN.sub(_encoded, value)


class LineScrubber:
    """Stateful per-stream scrubbing, so a PEM key printed line by line is removed whole."""

    MAX_KEY_LINES = 200

    def __init__(self):
        self.in_key = 0

    def __call__(self, line: str) -> str:
        if self.in_key:
            end = END_KEY.search(line)
            if end:
                self.in_key = 0
                return scrub(line[end.end():])
            self.in_key += 1
            if self.in_key > self.MAX_KEY_LINES:
                self.in_key = 0
            return ""
        begin = BEGIN_KEY.search(line)
        if begin and not END_KEY.search(line, begin.end()):
            self.in_key = 1
            return scrub(line[:begin.start()]) + KEY + "\n"
        return scrub(line)
