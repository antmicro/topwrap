# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
OUTPUTS = ["--verilog", "--fusesoc", "--ipxact", "--diagram", "--specification"]

# The output directory is appended to each command.
COMMANDS = {
    "demo": ["generate", "examples/getting_started_demo/project.yaml", *OUTPUTS, "-t"],
    "wishbone": ["generate", "examples/ir_examples/interconnect/project.yaml", *OUTPUTS, "-t"],
    "package": [
        "package",
        "examples/getting_started_demo/cores/simple_core_1.v",
        "--lib",
        "--copy",
        "-o",
    ],
}


def _run(args: list[str], out: Path, seed: str) -> dict[str, str]:
    result = subprocess.run(
        [sys.executable, "-c", "from topwrap.cli.main import main; main()", *args, str(out)],
        env={**os.environ, "PYTHONHASHSEED": seed},
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return {str(f.relative_to(out)): f.read_text() for f in out.rglob("*.*")}


@pytest.mark.parametrize("args", COMMANDS.values(), ids=COMMANDS.keys())
def test_output_independent_of_hash_seed(args: list[str], tmp_path: Path):
    """Hash seeds only differ between processes"""

    first = _run(args, tmp_path / "a", "1")
    second = _run(args, tmp_path / "b", "2")
    assert first
    assert first.keys() == second.keys()
    for name in first:
        assert first[name] == second[name], name
