"""Run the browser-independent SQL completion contract in Node.js."""

import shutil
import subprocess
from pathlib import Path

import pytest


def test_sql_completion_javascript_contract() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed")
    test_file = Path(__file__).parent / "js" / "sql_completion.test.mjs"

    result = subprocess.run(
        [node, "--test", str(test_file)],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stdout + result.stderr
