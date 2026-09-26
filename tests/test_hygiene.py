"""Publication hygiene: helper scripts never create state outside a scratch tree."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

CODE = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('script', ['demo.py', 'smoke.py'])
def test_scripts_refuse_home_outside_scratch(tmp_path, script):
    target = tmp_path / 'not-scratch'
    envs = {k: v for k, v in os.environ.items() if k != 'AGENTBUS_SCRATCH'}
    out = subprocess.run([sys.executable, str(CODE / 'scripts' / script)],
                         env={**envs, 'AGENTBUS_HOME': str(target)}, capture_output=True, text=True)
    assert out.returncode != 0 and 'scratch' in (out.stderr + out.stdout)
    assert not target.exists()
