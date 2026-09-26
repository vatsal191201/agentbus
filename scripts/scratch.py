"""Guard shared by demo.py and smoke.py: they only ever create a fresh scratch home.

The scratch root is $AGENTBUS_SCRATCH. Without it, homes must sit in a directory named
agentbus-* directly under ${TMPDIR:-/tmp}.
"""
import os
from pathlib import Path


def scratch_root() -> Path:
    return Path(os.environ.get('AGENTBUS_SCRATCH') or os.environ.get('TMPDIR') or '/tmp').expanduser().resolve()


def inside(path: Path) -> bool:
    root = scratch_root()
    path = path.expanduser().resolve()
    if path == root or not path.is_relative_to(root):
        return False
    return 'AGENTBUS_SCRATCH' in os.environ or path.relative_to(root).parts[0].startswith('agentbus-')


def fresh_home() -> Path:
    if 'AGENTBUS_HOME' not in os.environ:
        raise SystemExit('Set AGENTBUS_HOME to a new directory inside the scratch root.')
    home = Path(os.environ['AGENTBUS_HOME']).expanduser().resolve()
    if not inside(home):
        raise SystemExit(f'AGENTBUS_HOME must be inside the scratch root {scratch_root()} '
                         '(a directory named agentbus-*, or set AGENTBUS_SCRATCH).')
    if home.exists():
        raise SystemExit('Use a fresh scratch AGENTBUS_HOME.')
    return home
