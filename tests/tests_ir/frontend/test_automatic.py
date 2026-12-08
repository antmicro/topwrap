# Copyright (c) 2025 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from examples.ir_examples.modules import adv_top
from topwrap.backend.sv.backend import SystemVerilogBackend
from topwrap.backend.yaml.common.module_schema import ModuleDescription
from topwrap.frontend.automatic import AutomaticFrontend
from topwrap.frontend.kpm.frontend import KpmFrontend
from topwrap.frontend.sv.frontend import SystemVerilogFrontend
from topwrap.frontend.yaml.frontend import YamlFrontend


@pytest.fixture
def sv_sources():
    back = SystemVerilogBackend(mod_stubs=True)
    files = back.serialize(back.represent(adv_top))
    with TemporaryDirectory() as tmpdir:
        for file in files:
            file.save(Path(tmpdir))
        yield [*Path(tmpdir).iterdir()]


@pytest.fixture
def kpm_sources():
    files = []
    with TemporaryDirectory() as tmpdir:
        for path in Path("tests/data/data_kpm/conversions/complex").glob("*.json"):
            target = (Path(tmpdir) / path).with_name(path.name + ".kpm.json")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(path, target)
            files.append(target)
        yield files


@pytest.fixture
def yaml_sources() -> list[Path]:
    des_path = Path("tests/data/data_build/project.yaml")
    desc = ModuleDescription.load(des_path)
    return [des_path] + [p.path for p in desc.all_ips if p.file is not None]


class TestAutomaticFrontend:
    @pytest.mark.parametrize("frontend_type", [SystemVerilogFrontend, AutomaticFrontend])
    @pytest.mark.parametrize("parse_structure", [False, True])
    def test_hierarchy_recovery_is_opt_in(self, tmp_path: Path, frontend_type, parse_structure):
        source = tmp_path / "existing.sv"
        source.write_text("""
module leaf(input logic a);
endmodule
module top(input logic a);
    leaf u(.a(a));
endmodule
""")
        options = {"parse_structure": True} if parse_structure else {}
        parsed = frontend_type(**options).parse_files([source])
        assert {module.id.name for module in parsed.modules} == {"top", "leaf"}
        top = next(module for module in parsed.modules if module.id.name == "top")

        assert bool(top.components) == parse_structure
        assert bool(top.connections) == parse_structure
        if not parse_structure:
            assert all(not module.has_structure for module in parsed.modules)
        assert all(module.implementation.value == "external" for module in top.hierarchy())

    def test_yaml_structure_and_positions_are_preserved(self, tmp_path: Path):
        source = tmp_path / "module.yaml"
        source.write_text("""
id: example.org:demo:top:1.0
implementation: external
positions: positions.yaml
structure:
  ips:
    u:
      module:
        id: example.org:demo:leaf:1.0
        implementation: external
""")
        (tmp_path / "positions.yaml").write_text("""
modules:
  - id: example.org:demo:top:1.0
    components: [{name: u, position: [12, 34]}]
""")
        direct = YamlFrontend().parse_files([source])
        automatic = AutomaticFrontend().parse_files([source])
        top = automatic.modules[0]

        assert automatic.positions == direct.positions
        assert automatic.positions[top.id].components["u"] == (12, 34)
        assert top.implementation == direct.modules[0].implementation
        assert top.components[0].module.id.name == "leaf"

    def test_automatic_frontend(
        self,
        kpm_sources: list[Path],
        sv_sources: list[Path],
        yaml_sources: list[Path],
    ):
        kpm_cnt = len(KpmFrontend().parse_files(kpm_sources).modules)
        yaml_cnt = len(YamlFrontend().parse_files(yaml_sources).modules)
        sv_cnt = len(SystemVerilogFrontend().parse_files(sv_sources).modules)

        assert kpm_cnt > 0 and yaml_cnt > 0 and sv_cnt > 0

        all_sources = sv_sources + kpm_sources + yaml_sources
        front = AutomaticFrontend()
        modules = front.parse_files(all_sources).modules
        assert len(modules) == kpm_cnt + yaml_cnt + sv_cnt

    def test_unknown(self, sv_sources: list[Path]):
        unknown_source = Path("/tmp/foo.bar")
        all_sources = [*sv_sources, unknown_source]

        front = AutomaticFrontend()
        info = front.parse_files_with_unknown_info(all_sources)
        assert info.unknown_sources == [unknown_source]
