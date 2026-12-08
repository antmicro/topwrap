# Copyright (c) 2025-2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import json
import re
from datetime import date
from itertools import product
from pathlib import Path
from typing import Callable, Optional, Union
from uuid import uuid4

import marshmallow
import pytest
import yaml
from simpleeval import simple_eval

from examples.ir_examples.modules import ALL_MODULES, lfsr_gen
from topwrap.backend.kpm.backend import KpmBackend
from topwrap.backend.kpm.common import Positions
from topwrap.backend.sv.backend import SystemVerilogBackend
from topwrap.backend.yaml.backend import ModuleDescriptionBackend
from topwrap.backend.yaml.common.interface_schema import InterfaceDefinitionDescription
from topwrap.backend.yaml.common.module_schema import (
    param_to_ir_param,
)
from topwrap.backend.yaml.common.types import ComplexParameter
from topwrap.frontend.kpm.frontend import KpmFrontend
from topwrap.frontend.yaml.frontend import YamlFrontend
from topwrap.frontend.yaml.interface import InterfaceDefinitionDescriptionFrontend
from topwrap.frontend.yaml.module import (
    ModuleDescriptionFrontend,
    ModuleDescriptionFrontendException,
)
from topwrap.frontend.yaml.positions import ModulePositionsFrontend
from topwrap.interconnects.wishbone_rr import WishboneRRParams
from topwrap.model.connections import PortDirection, ReferencedPort
from topwrap.model.hdl_types import Bit, Bits, BitStruct, Dimensions, LogicArray
from topwrap.model.interface import InterfaceDefinition, InterfaceMode, InterfaceSignalConfiguration
from topwrap.model.misc import ElaboratableValue, FileReference, Identifier, Parameter
from topwrap.model.module import Implementation, Module
from topwrap.plugin.base import IPGeneratorNotFoundException, IPGeneratorOptionsException
from topwrap.repo.user_repo import InterfaceDefinitionResource
from topwrap.resource_field import (
    FileReferenceHandler,
    GitReferenceHandler,
    RepoReferenceHandler,
    ResourceReferenceHandler,
    UriReferenceHandler,
    YamlCommonSchemes,
)
from topwrap.util import get_config

from .test_ir_examples import TestIrExamples


def _mkconn(
    des: Module,
    i1n: Optional[str],
    p1n: str,
    i2n: Optional[Union[str, ElaboratableValue]],
    p2n: str,
):
    const = isinstance(i2n, ElaboratableValue)
    i1 = None if i1n is None else des.components.find_by_name(i1n)
    i2 = None if i2n is None else des.components.find_by_name(i2n) if not const else i2n
    p1 = des.ports.find_by_name(p1n) if i1 is None else i1.module.ports.find_by_name(p1n)
    p2 = des.ports.find_by_name(p2n) if i2 is None or const else i2.module.ports.find_by_name(p2n)
    return (
        ReferencedPort(instance=i1, io=p1),
        ReferencedPort(instance=i2, io=p2) if not const else i2,
    )


class TestStructuredModuleFrontend:
    @pytest.mark.parametrize("from_file", [False, True])
    def test_supplied_interfaces_resolve_in_nested_modules(self, tmp_path, from_file):
        definition = InterfaceDefinition(id=Identifier.parse_vlnv("example.org:review:bus:1.0"))
        source = """
id: example.org:review:top:1.0
structure:
  ips:
    child:
      module:
        id: example.org:review:child:1.0
        interfaces:
          bus: {type: example.org:review:bus:1.0, mode: subordinate}
"""
        frontend = YamlFrontend(interfaces=[definition])
        if from_file:
            path = tmp_path / "top.yaml"
            path.write_text(source)
            [module] = frontend.parse_files([path]).modules
        else:
            [module] = frontend.parse_str([source]).modules
        assert module.components[0].module.interfaces[0].definition is definition

    def test_interface_parameters_on_interconnect_external(self, interface_parameter_data: Path):
        design = ModuleDescriptionFrontend().parse_file(
            interface_parameter_data / "interconnect.yaml"
        )
        external = design.interfaces.find_by_name_or_error("bus")
        external.flatten()

        assert design.ports.find_by_name_or_error("bus_data").type.size.elaborate() == 32

    @pytest.mark.parametrize(
        ["design", "validator"],
        [
            (Path("examples/ir_examples/simple/project.yaml"), TestIrExamples.ir_simple),
            (Path("examples/ir_examples/interface/project.yaml"), TestIrExamples.ir_interface),
            (Path("examples/ir_examples/hierarchical/project.yaml"), TestIrExamples.ir_hierarchy),
            (
                Path("examples/ir_examples/interconnect/project.yaml"),
                TestIrExamples.ir_interconnect,
            ),
            (Path("examples/ir_examples/inverted/project.yaml"), TestIrExamples.ir_inverted),
            (Path("examples/ir_examples/clocks/project.yaml"), TestIrExamples.ir_clocks),
        ],
    )
    def test_ir(self, design: Path, validator: Callable[[Module], None]):
        design_ir = ModuleDescriptionFrontend(ALL_MODULES).parse_file(design)
        design_ir.update_interconnects_from_memory_maps()
        validator(design_ir)

    def test_complex_yaml(self):
        front = ModuleDescriptionFrontend()
        des = front.parse_file(Path("tests/data/data_kpm/conversions/complex/project_complex.yaml"))
        des.update_interconnects_from_memory_maps()

        comps = ("s1_mod_3", "s1_mod_3_2", "s1_mod_3_3", "s2_mod_1", "s2_mod_2", "SUB")
        assert len(des.components) == len(comps)
        for comp in comps:
            assert des.components.find_by_name(comp) is not None

        assert des.id.name == "top"
        assert len(des.interfaces) == 0
        assert len(des.parameters) == 0
        assert len(des.ports) == 5

        ports = [
            (PortDirection.IN, "c_unt_in"),
            (PortDirection.IN, "cin"),
            (PortDirection.OUT, "cout"),
            (PortDirection.OUT, "cs_s1_f_int_out_2"),
            (PortDirection.INOUT, "legacy_external_type"),
        ]

        for dir, name in ports:
            p = des.ports.find_by_name(name)
            assert p is not None and p.direction == dir

        params = [("s1_mod_3", 12), ("s1_mod_3_2", 11), ("s1_mod_3_3", 13)]

        for name, value in params:
            c = des.components.find_by_name(name)
            assert c is not None
            p = c.module.parameters.find_by_name("SUB_VALUE")
            assert p is not None and c.parameters[p._id].value == str(value)

        conns = [
            _mkconn(des, None, "c_unt_in", "SUB", "customized_ext_name_port"),
            _mkconn(des, None, "legacy_external_type", "SUB", "legacy_external_type"),
            _mkconn(des, None, "cs_s1_f_int_out_2", "s1_mod_3_3", "cs_s1_f_int_out_2"),
            _mkconn(des, "s1_mod_3", "cs_s1_mint_in_2", "s2_mod_1", "cs_s2_mint_out_2"),
            _mkconn(des, "s1_mod_3_2", "cs_s1_mint_in_2", "s1_mod_3", "cs_s1_f_int_out_2"),
            _mkconn(des, "s2_mod_1", "cs_s2_f_int_in_2", "s1_mod_3_2", "cs_s1_f_int_out_2"),
        ]

        for src, trg in conns:
            assert [*des.connections_with(src)] == [trg]

        hier = des.components.find_by_name("SUB").module
        assert hier is not None

        comps = ("SUB", "BETWEEN", "SUBEMPTY", "s1_mod_2", "s1_mod_2_2")
        assert len(hier.components) == len(comps)
        for comp in comps:
            assert hier.components.find_by_name(comp) is not None

        conns = [
            _mkconn(hier, None, "customized_ext_name_port", "SUB", "cs_s2_f_int_in_2"),
            _mkconn(hier, None, "legacy_external_type", "s1_mod_2", "cs_s1_mint_in_1"),
            _mkconn(hier, "SUB", "cs_s1_mint_in_2", "BETWEEN", "exposed"),
            _mkconn(hier, "s1_mod_2_2", "cs_s1_mint_in_1", "s1_mod_2", "cs_s1_f_int_out_1"),
        ]

        for src, trg in conns:
            assert [*hier.connections_with(src)] == [trg]

        betw = hier.components.find_by_name("BETWEEN").module

        assert betw is not None
        assert len(betw.components) == 1
        assert betw.components[0].name == "c_mod_2"

        conns = [
            _mkconn(betw, "c_mod_2", "c_int_out_2", None, "exposed"),
            _mkconn(betw, "c_mod_2", "c_mod_in_2", ElaboratableValue(666), ""),
        ]

        for src, trg in conns:
            assert [*betw.connections_with(src)] == [trg]

        e = hier.components.find_by_name("SUBEMPTY").module
        assert e.implementation is Implementation.GENERATED
        assert e.components.find_by_name("SUBEMPTY") is not None

        sub2 = hier.components.find_by_name("SUB").module
        assert sub2.implementation is Implementation.GENERATED

        conns = [
            _mkconn(sub2, "s1_mod_3_2", "cs_s1_mint_in_2", None, "cs_s1_mint_in_2"),
        ]

        assert [*sub2.connections_with(conns[0][0])] == [conns[0][1]]

    def test_prefers_preloaded(self):
        des = Path("examples/ir_examples/simple/project.yaml")
        preloaded = ModuleDescriptionFrontend([lfsr_gen]).parse_file(des)
        fresh = ModuleDescriptionFrontend().parse_file(des)

        assert preloaded.components.find_by_name("gen1").module is lfsr_gen
        assert fresh.components.find_by_name("gen1").module is not lfsr_gen

    def test_generate(self):
        design = """
id: {name: top}
structure:
  ips:
    gen1:
      generate:
        provider: lfsr
        options: {seed: 1}
"""
        calls = []
        gens = {"lfsr": lambda name, opts, base: calls.append((name, opts, base)) or lfsr_gen}

        des = ModuleDescriptionFrontend(ip_generators=gens).parse_str(design)

        assert des.components.find_by_name_or_error("gen1").module is lfsr_gen
        assert calls == [("gen1", {"seed": 1}, Path())]

        saved = ModuleDescriptionBackend().represent(des).description
        assert saved.structure.ips["gen1"].generate.provider == "lfsr"
        assert saved.structure.ips["gen1"].generate.options == {"seed": 1}
        calls.clear()
        ModuleDescriptionFrontend(ip_generators=gens).parse_str(saved.to_yaml())
        assert calls == [("gen1", {"seed": 1}, Path())]

        with pytest.raises(IPGeneratorNotFoundException, match="generator 'lfsr'"):
            ModuleDescriptionFrontend().parse_str(design)

        def bad_options(name, opts, base):
            raise IPGeneratorOptionsException("bad seed")

        with pytest.raises(
            IPGeneratorOptionsException, match="IP 'gen1' .provider 'lfsr'.: bad seed"
        ):
            ModuleDescriptionFrontend(ip_generators={"lfsr": bad_options}).parse_str(design)

    @pytest.mark.parametrize("external", [False, True])
    def test_generator_recipes_survive_yaml_and_gui(self, tmp_path: Path, external: bool):
        worker = Module(
            id=Identifier(name="worker"),
            refs=[FileReference(tmp_path / "worker.yaml")],
            parameters=[Parameter(name="WIDTH", default_value=ElaboratableValue(8))],
        )
        calls = []

        def generate(name, options, base):
            calls.append((name, dict(options)))
            options.clear()
            return worker

        document = yaml.safe_load("""
id: {name: top}
structure:
  ips:
    a:
      generate: {provider: worker, options: {seed: 1, build_date: 2026-11-18}}
      parameters: {WIDTH: 16}
    b:
      generate: {provider: worker, options: {seed: 2}}
      parameters: {WIDTH: 32}
""")
        if external:
            document["implementation"] = "external"
        generators = {"worker": generate}
        module = ModuleDescriptionFrontend(ip_generators=generators).parse_str(
            yaml.safe_dump(document)
        )
        assert module.components[0].module is module.components[1].module

        kpm = KpmBackend(depth=-1).represent(module)
        for graph in kpm.dataflow["graphs"]:
            for node in graph["nodes"]:
                # Instantiating a graph template gives its nodes new IDs.
                node["id"] = str(uuid4())
                if node.get("instanceName") == "a":
                    node["instanceName"] = "renamed"
        gui = (
            KpmFrontend()
            .parse_str([json.dumps(kpm.specification), json.dumps(kpm.dataflow)])
            .modules[-1]
        )

        for restored, first_name in ((module, "a"), (gui, "renamed")):
            saved = ModuleDescriptionBackend().represent(restored).description
            first_options = {"seed": 1, "build_date": date(2026, 11, 18)}
            assert saved.structure.ips[first_name].generate.options == first_options
            assert saved.structure.ips["b"].generate.options == {"seed": 2}
            calls.clear()
            reparsed = ModuleDescriptionFrontend(ip_generators=generators).parse_str(
                saved.to_yaml()
            )
            assert reparsed.implementation is module.implementation
            assert len(calls) == 2
            assert dict(calls) == {first_name: first_options, "b": {"seed": 2}}
            assert {
                component.name: component.parameters[worker.parameters[0]._id].elaborate()
                for component in reparsed.components
            } == {first_name: 16, "b": 32}

    @pytest.mark.parametrize("inline", [False, True])
    def test_generator_in_nested_module(self, tmp_path: Path, inline: bool):
        child = {
            "id": {"name": "child"},
            "structure": {"ips": {"gen1": {"generate": {"provider": "lfsr"}}}},
        }
        if inline:
            instance = {"module": child}
            base = tmp_path
        else:
            base = tmp_path / "nested"
            base.mkdir()
            (base / "child.yaml").write_text(yaml.safe_dump(child))
            instance = {"file": "nested/child.yaml"}
        source = tmp_path / "top.yaml"
        source.write_text(
            yaml.safe_dump({"id": {"name": "top"}, "structure": {"ips": {"u": instance}}})
        )
        calls = []
        generators = {"lfsr": lambda name, opts, base: calls.append((name, opts, base)) or lfsr_gen}
        top = YamlFrontend(ip_generators=generators).parse_files([source]).modules[0]
        nested = top.components.find_by_name_or_error("u").module
        assert nested.components.find_by_name_or_error("gen1").module is lfsr_gen
        assert calls == [("gen1", {}, base)]

    def test_design_file_as_ip(self, tmp_path: Path):
        sub = Path("examples/ir_examples/simple/project.yaml").resolve()
        top_path = tmp_path / "top.yaml"
        top_path.write_text(f"""
id:
  name: top
structure:
  ips:
    a:
      file: {sub}
    b:
      file: {sub}
""")

        top = ModuleDescriptionFrontend().parse_file(top_path)

        a = top.components.find_by_name_or_error("a").module
        b = top.components.find_by_name_or_error("b").module
        assert a is b
        assert a.implementation is Implementation.GENERATED
        assert {c.name for c in a.components} == {"2mux", "gen1", "gen2"}

        [sv] = SystemVerilogBackend(desc_comms=False).serialize(
            SystemVerilogBackend(desc_comms=False).represent(top), combine=True
        )
        assert sv.content.count("module simp_top") == 1
        assert len(re.findall(r"^\s*simp_top\b", sv.content, re.M)) == 2

        out = ModuleDescriptionBackend().represent(top).description
        assert all(ip.module is None for ip in out.structure.ips.values())
        assert {
            n: ip.path.resolve() for n, ip in out.structure.ips.items() if ip.file is not None
        } == {"a": sub, "b": sub}

    def test_design_file_instantiates_itself(self, tmp_path: Path):
        top_path = tmp_path / "top.yaml"
        top_path.write_text(f"""
id:
  name: top
structure:
  ips:
    me:
      file: {top_path}
""")

        with pytest.raises(ModuleDescriptionFrontendException, match="instantiated recursively"):
            ModuleDescriptionFrontend().parse_file(top_path)

    def test_design_file_cycle_names_the_repeated_design(self, tmp_path: Path):
        c1, c2 = tmp_path / "c1.yaml", tmp_path / "c2.yaml"
        c1.write_text(f"""
id:
  name: c1
structure:
  ips:
    x:
      file: {c2}
""")
        c2.write_text(f"""
id:
  name: c2
structure:
  ips:
    x:
      file: {c1}
""")

        with pytest.raises(ModuleDescriptionFrontendException, match=r"c1\.yaml' is instantiated"):
            ModuleDescriptionFrontend().parse_file(c1)

    def test_design_file_named_like_top(self, tmp_path: Path):
        lfsr = Path("examples/ir_examples/simple/ips/lfsr_gen.yaml").resolve()
        sub = tmp_path / "sub.yaml"
        sub.write_text(f"""
id:
  name: top
structure:
  ips:
    g:
      file: {lfsr}
""")
        top_path = tmp_path / "top.yaml"
        top_path.write_text(f"""
id:
  name: top
structure:
  ips:
    s:
      file: {sub}
""")

        with pytest.raises(ModuleDescriptionFrontendException, match="named 'top'"):
            ModuleDescriptionFrontend().parse_file(top_path)

    def test_design_file_survives_kpm(self, tmp_path: Path):
        sub = Path("examples/ir_examples/simple/project.yaml").resolve()
        lfsr = Path("examples/ir_examples/simple/ips/lfsr_gen.yaml").resolve()
        top_path = tmp_path / "top.yaml"
        top_path.write_text(
            f"""
id:
  name: top
structure:
  ips:
    a:
      file: {sub}
    b:
      file: {sub}
    glue:
      module:
        id:
          name: glue
        structure:
          ips:
            gen:
              file: {lfsr}
"""
        )
        top = ModuleDescriptionFrontend().parse_file(top_path)

        kpm = KpmBackend(depth=-1).represent(top)
        [*_, back] = (
            KpmFrontend()
            .parse_str([json.dumps(kpm.specification), json.dumps(kpm.dataflow)])
            .modules
        )
        out = ModuleDescriptionBackend().represent(back).description

        assert {
            n: ip.path.resolve() for n, ip in out.structure.ips.items() if ip.file is not None
        } == {"a": sub, "b": sub}
        assert out.structure.ips["glue"].module is not None

    def test_design_files_with_same_name(self, tmp_path: Path):
        lfsr = Path("examples/ir_examples/simple/ips/lfsr_gen.yaml").resolve()
        for sub in ("x", "y"):
            (tmp_path / f"{sub}.yaml").write_text(f"""
id:
  name: dup
structure:
  ips:
    g:
      file: {lfsr}
""")
        top_path = tmp_path / "top.yaml"
        top_path.write_text(
            f"""
id:
  name: top
structure:
  ips:
    x:
      file: {tmp_path / "x.yaml"}
    y:
      file: {tmp_path / "y.yaml"}
"""
        )
        with pytest.raises(ModuleDescriptionFrontendException, match="named 'dup'"):
            ModuleDescriptionFrontend().parse_file(top_path)

    def test_external_files_with_same_id_are_rejected(self, tmp_path: Path):
        for name in ("a", "b"):
            (tmp_path / f"{name}.yaml").write_text(
                f"id: example.org:test:shared:1.0\nimplementation: external\n"
                f"signals: {{in: [{name}]}}\n"
            )
        (tmp_path / "top.yaml").write_text("""
id: example.org:test:top:1.0
structure:
  ips:
    a: {file: a.yaml}
    b: {file: b.yaml}
""")
        with pytest.raises(ModuleDescriptionFrontendException, match="named 'shared'"):
            ModuleDescriptionFrontend().parse_file(tmp_path / "top.yaml")

    def test_design_file_positions(self, tmp_path: Path):
        lfsr = Path("examples/ir_examples/simple/ips/lfsr_gen.yaml").resolve()
        (tmp_path / "sub_pos.yaml").write_text(
            "modules:\n  - id: {name: sub}\n    components:\n      - {name: g, position: [1, 2]}\n"
        )
        (tmp_path / "sub.yaml").write_text(
            f"""
id:
  name: sub
positions: sub_pos.yaml
structure:
  ips:
    g:
      file: {lfsr}
"""
        )
        top_path = tmp_path / "top.yaml"
        top_path.write_text(f"""
id:
  name: top
structure:
  ips:
    s:
      file: {tmp_path / "sub.yaml"}
""")

        frontend = ModuleDescriptionFrontend()
        frontend.parse_file(top_path)
        positions = frontend.positions

        assert positions[Identifier(name="sub")].components == {"g": (1, 2)}

    def test_extensions(self):
        des = """
id:
  name: design
extensions:
  key0: 123
  key1: text
  key2:
  - 1
  - 2
  - 3
  key3:
    subkey1: 123
structure: {}
"""

        mod = ModuleDescriptionFrontend().parse_str(des)
        exts = list(mod.extensions)

        assert len(exts) == 4
        assert exts[0].name == "key0"
        assert exts[0].data == 123

        assert exts[1].name == "key1"
        assert exts[1].data == "text"

        assert exts[2].name == "key2"
        assert exts[2].data == [1, 2, 3]

        assert exts[3].name == "key3"
        assert exts[3].data == {"subkey1": 123}

    def test_config_field(self):
        no_config = """
id:
  name: top
structure: {}
"""
        sep = "\n                    "
        config_repo_template = """
            id: {{name: top}}
            structure: {{}}
            config:
                {rep}
                {fic}
        """
        force_interface_compliance = [None, True, False]

        repositories: list[dict[str, ResourceReferenceHandler]] = [
            {},
            {"a": RepoReferenceHandler("abc", ["def"])},
            {"a": UriReferenceHandler("abc", ["def"])},
            {"a": GitReferenceHandler("abc", ["def"])},
            {"a": FileReferenceHandler("abc", ["def"])},
        ]
        required_handlers = YamlCommonSchemes.handlers
        assert all(
            any(isinstance(h, req_h) for r in repositories for h in r.values())
            for req_h in required_handlers
        ), "test_config_output does not cover all reference handlers"

        for fic, rep in product(force_interface_compliance, repositories):
            front = ModuleDescriptionFrontend()
            if fic is None and not rep:
                source_yaml = no_config
                out = front.parse_str(source_yaml)
                assert out.config is None
            else:
                repo_source = ""
                if rep:
                    repo_source = (
                        "repositories:"
                        + sep
                        + "   "
                        + (sep + "    ").join(f"{name}: {h.to_str()}" for name, h in rep.items())
                    )

                fic_source = ""
                if fic is not None:
                    fic_source = f"force_interface_compliance: {fic}"

                source_yaml = config_repo_template.format(fic=fic_source, rep=repo_source)
                print(source_yaml)
                out = front.parse_str(source_yaml)

                assert out.config is not None
                assert out.config.force_interface_compliance == (False if fic is None else fic)

                assert set(out.config.repositories) == set(rep.keys())
                keys = rep.keys()
                assert all(type(out.config.repositories[k]) is type(rep[k]) for k in keys)
                assert all(out.config.repositories[k].to_str() == rep[k].to_str() for k in keys)

    def test_multidimensional_top_level_ports(self):
        des = """
id:
  name: top
  vendor: vendor
  library: libdefault
  version: '0.1'
signals:
  in:
  - name: in_arr
    bound:
    - - '1'
      - '0'
    - - '7'
      - '0'
    - - '3'
      - '0'
  out:
  - name: out_vec
    bound:
    - '15'
    - '0'
structure:
  ips: {}
  connections:
    ports: {}
    interfaces: {}
"""

        mod = ModuleDescriptionFrontend().parse_str(des)

        in_arr = mod.ports.find_by_name_or_error("in_arr")
        out_vec = mod.ports.find_by_name_or_error("out_vec")

        assert isinstance(in_arr.type, LogicArray)
        assert in_arr.type.dimensions == [
            Dimensions(upper=ElaboratableValue(1), lower=ElaboratableValue(0)),
            Dimensions(upper=ElaboratableValue(7), lower=ElaboratableValue(0)),
            Dimensions(upper=ElaboratableValue(3), lower=ElaboratableValue(0)),
        ]
        assert isinstance(out_vec.type, LogicArray)
        assert out_vec.type.dimensions == [
            Dimensions(upper=ElaboratableValue(15), lower=ElaboratableValue(0))
        ]

    def test_memory_map_params(self):
        des = """
id:
  name: top
  vendor: vendor
  library: libdefault
  version: '0.1'
structure:
  ips:
    mem:
      file: file:examples/ir_examples/interconnect/ips/mem.yaml
  connections:
    ports: {}
    interfaces: {}
  memory_maps:
    mm:
      mem:
        address: 4096
        params:
          size: 4096
"""

        design = ModuleDescriptionFrontend().parse_str(des)
        sub = design.memory_maps["mm"].map[0x1000]

        assert sub.ref_iface.instance.name == "mem"
        assert sub.ref_iface.io.name == "bus"
        assert sub.parameters == {"size": 4096}

    def test_memory_map_explicit_params(self):
        des = """
id:
  name: top
  vendor: vendor
  library: libdefault
  version: '0.1'
structure:
  ips:
    mem:
      file: file:examples/ir_examples/interconnect/ips/mem.yaml
  connections:
    ports: {}
    interfaces: {}
  memory_maps:
    mm:
      mem:
        address: 4096
        params:
          foo: bar
          size: 4096
"""

        design = ModuleDescriptionFrontend().parse_str(des)
        sub = design.memory_maps["mm"].map[0x1000]

        assert sub.parameters == {"foo": "bar", "size": 4096}

    def test_bad_memory_map_unknown_field(self):
        des = """
id:
  name: top
structure:
  ips:
    mem:
      file: file:examples/ir_examples/interconnect/ips/mem.yaml
  memory_maps:
    mm:
      mem:
        address: 4096
        params:
          size: 1
        size: 4096
"""

        with pytest.raises(marshmallow.ValidationError, match="Unknown field"):
            ModuleDescriptionFrontend().parse_str(des)

    def test_duplicate_wishbone_features(self):
        params = {"data_width": 32, "addr_width": 32, "granularity": 8, "features": ["ERR", "ERR"]}
        with pytest.raises(marshmallow.ValidationError, match="Duplicate Wishbone features"):
            WishboneRRParams.Schema().load(params)

    def test_multiple_inout_same_name(self):
        des = """
id:
  name: top
  vendor: vendor
  library: libdefault
  version: '0.1'
signals:
  inout:
  - name: gpio$4
    bound:
    - '7'
    - '0'
  - name: gpio$1
    bound:
    - '7'
    - '0'
  - name: gpio
    bound:
    - '7'
    - '0'
  - name: gpio$2
    bound:
    - '7'
    - '0'
  - name: gpio$3
    bound:
    - '7'
    - '0'
structure:
  ips:
    gpio0:
      file: file:tests/data/data_yaml/ipcore/inout.yaml
    gpio1:
      file: file:tests/data/data_yaml/ipcore/inout.yaml
    gpio2:
      file: file:tests/data/data_yaml/ipcore/inout.yaml
    gpio3:
      file: file:tests/data/data_yaml/ipcore/inout.yaml
    gpio4:
      file: file:tests/data/data_yaml/ipcore/inout.yaml
  connections:
    ports:
      gpio0:
        gpio: gpio
      gpio1:
        gpio: gpio$1
      gpio2:
        gpio: gpio$2
      gpio3:
        gpio: gpio$3
      gpio4:
        gpio: gpio$4
    interfaces: {}
"""
        des = ModuleDescriptionFrontend().parse_str(des)
        mod = des
        assert len(mod.ports) == 5

        assert {port.name for port in mod.ports} == {"gpio", "gpio$1", "gpio$2", "gpio$3", "gpio$4"}


class TestModuleDescriptionFrontend:
    @pytest.mark.parametrize("signal", ["matrix", "{name: matrix}"])
    def test_interface_parameters_in_multidimensional_signal(
        self, interface_parameter_data: Path, signal
    ):
        module = ModuleDescriptionFrontend().parse_str(f"""
            id: {{name: child}}
            parameters: {{DATA_WIDTH: 8, ROWS: 2}}
            interfaces:
              bus:
                type: {{name: matrix_bus}}
                mode: subordinate
                parameters: {{WIDTH: DATA_WIDTH, LANES: ROWS}}
                signals:
                  in:
                    matrix: {signal}
        """)

        port = module.ports.find_by_name_or_error("matrix")
        names = {"DATA_WIDTH": 8, "ROWS": 2}
        assert [
            (simple_eval(d.upper.value, names=names), simple_eval(d.lower.value, names=names))
            for d in port.type.dimensions
        ] == [(1, 0), (7, 0)]
        assert simple_eval(port.type.size.value, names={"DATA_WIDTH": 16, "ROWS": 3}) == 48

    @pytest.mark.parametrize("signal", ["data", "{name: data}"])
    def test_interface_parameters_in_signal_mappings(self, interface_parameter_data: Path, signal):
        module = ModuleDescriptionFrontend().parse_str(f"""
            id: {{name: child}}
            interfaces:
              bus:
                type: {{name: test_bus}}
                mode: subordinate
                parameters: {{WIDTH: 32}}
                signals:
                  in:
                    data: {signal}
        """)

        assert simple_eval(module.ports.find_by_name_or_error("data").type.size.value) == 32

    def test_multidimensional_signal(self):
        ip = """
        id:
          name: top
          vendor: vendor
          library: libdefault
        signals:
          in:
            - name: in_arr
              bound:
                - [1, 0]
                - [7, 0]
                - [3, 0]
              default: 4
        """

        mod = ModuleDescriptionFrontend().parse_str(ip)
        in_arr = mod.ports.find_by_name_or_error("in_arr")

        assert isinstance(in_arr.type, LogicArray)
        assert in_arr.type.dimensions == [
            Dimensions(upper=ElaboratableValue(1), lower=ElaboratableValue(0)),
            Dimensions(upper=ElaboratableValue(7), lower=ElaboratableValue(0)),
            Dimensions(upper=ElaboratableValue(3), lower=ElaboratableValue(0)),
        ]
        assert in_arr.default_value == ElaboratableValue("4")

    def test_parse_on_mem_yaml(self):
        ip = Path("examples/ir_examples/interconnect/ips/mem.yaml")
        mod = ModuleDescriptionFrontend().parse_file(ip)

        assert mod.id.name == "memory_block"

        assert len(mod.parameters) == 2
        assert (width := mod.parameters.find_by_name("WIDTH")) is not None
        assert (depth := mod.parameters.find_by_name("DEPTH")) is not None
        assert width.default_value == ElaboratableValue(32)
        assert depth.default_value == ElaboratableValue(0)

        assert len(mod.ports) == 11
        clk, rst = mod.non_intf_ports()
        assert isinstance(clk.type, Bit) and isinstance(rst.type, Bit)
        assert isinstance(idat := mod.ports.find_by_name("i_dat").type, Bits)
        assert idat.dimensions[0].upper == ElaboratableValue("(WIDTH)-1")

        [intf] = mod.interfaces
        assert intf.mode is InterfaceMode.SUBORDINATE
        assert intf.name == "bus"
        assert len(intf.signals) == 9
        assert all(s is not None for s in intf.signals.values())

    def test_extensions(self):
        des = """
        id:
          name: top
          vendor: vendor
          library: libdefault
        extensions:
            key0: 123
            key1: text
            key2: [1, 2, 3]
            key3:
                subkey1: 123
        """

        mod = ModuleDescriptionFrontend().parse_str(des)
        exts = list(mod.extensions)

        assert len(exts) == 4
        assert exts[0].name == "key0"
        assert exts[0].data == 123

        assert exts[1].name == "key1"
        assert exts[1].data == "text"

        assert exts[2].name == "key2"
        assert exts[2].data == [1, 2, 3]

        assert exts[3].name == "key3"
        assert exts[3].data == {"subkey1": 123}

    def test_complex_param(self):
        param = ComplexParameter(32, 563)
        assert param_to_ir_param(param) == ElaboratableValue(ComplexParameter(32, 563))

    def test_complex_signal(self):
        ip = """
        id:
          name: top
          vendor: vendor
          library: libdefault
        signals:
          in:
            - name: foo
              bound: [7, 0]
              default: 4
            - ["bar", 7, 0]
        """

        mod = ModuleDescriptionFrontend().parse_str(ip)

        assert mod.id.name == "top"

        assert len(mod.ports) == 2
        foo = mod.ports.find_by_name_or_error("foo")
        bar = mod.ports.find_by_name_or_error("bar")

        assert foo.direction == PortDirection.IN
        assert bar.direction == PortDirection.IN

        ty = Bits(dimensions=[Dimensions(upper=ElaboratableValue(7))])

        assert foo.type == ty
        assert bar.type == ty

        assert foo.default_value == ElaboratableValue("4")
        assert bar.default_value is None

    def test_bad_intf_clock(self):
        ip = """
        id:
          library: libdefault
          vendor: vendor
          name: top
        interfaces:
          foo:
            type:
                name: wishbone
            mode: manager
            clock: asdf
        """

        with pytest.raises(ModuleDescriptionFrontendException, match="use non-existent clock"):
            ModuleDescriptionFrontend().parse_str(ip)

    def test_bad_intf_reset(self):
        ip = """
        id:
          library: libdefault
          vendor: vendor
          name: top
        interfaces:
          foo:
            type:
                name: wishbone
                vendor: vendor
                library: libdefault
            mode: manager
            reset: asdf
        """

        with pytest.raises(ModuleDescriptionFrontendException, match="use non-existent reset"):
            ModuleDescriptionFrontend().parse_str(ip)

    def test_typed_port(self):
        ip = """
        id:
          library: libdefault
          vendor: vendor
          name: top
        types:
          some_type:
            members:
              - name: some_bits
                type: [1, 0]
        signals:
          in:
            - {name: foo, type: some_type}
        """

        mod = ModuleDescriptionFrontend().parse_str(ip)
        foo = mod.ports.find_by_name_or_error("foo")
        some_type = foo.type

        assert isinstance(some_type, BitStruct)
        assert some_type.name == "some_type"
        assert len(some_type.fields) == 1

        fld = some_type.fields[0]
        assert fld.field_name == "some_bits"
        assert isinstance(fld.type, LogicArray)
        assert isinstance(fld.type.item, Bit)
        assert fld.type.dimensions == [
            Dimensions(upper=ElaboratableValue(1), lower=ElaboratableValue(0))
        ]

    def test_bad_port_type(self):
        ip = """
        id:
          library: libdefault
          vendor: vendor
          name: top
        signals:
          in:
            - {name: foo, type: some_type}
        """

        with pytest.raises(ModuleDescriptionFrontendException, match="references unknown type"):
            ModuleDescriptionFrontend().parse_str(ip)

    def test_intf_signal_path(self):
        ip = """
        id:
          library: libdefault
          vendor: vendor
          name: top
        interfaces:
          foo:
            type:
              name: wishbone
            mode: manager
            signals:
              in:
                ack: {path: wb_resp_port.foo.ack}
        types:
          wb_resp_t:
            members:
              - name: foo
                type:
                  members:
                    - name: ack
                      type: [0, 0]
        signals:
          in:
            - {name: wb_resp_port, type: wb_resp_t}
        """

        mod = ModuleDescriptionFrontend().parse_str(ip)

        wb_resp_port = mod.ports.find_by_name_or_error("wb_resp_port")
        type_outer = wb_resp_port.type

        assert isinstance(type_outer, BitStruct)
        assert type_outer.name == "wb_resp_t"
        assert len(type_outer.fields) == 1

        fld_outer = type_outer.fields[0]
        assert fld_outer.field_name == "foo"
        type_inner = fld_outer.type

        assert isinstance(type_inner, BitStruct)
        assert type_inner.name is None
        assert len(type_inner.fields) == 1

        fld_inner = type_inner.fields[0]
        assert fld_inner.field_name == "ack"

    def test_bad_intf_signal_path(self):
        ip = """
        id:
          library: libdefault
          vendor: vendor
          name: top
        interfaces:
          foo:
            type:
              name: wishbone
            mode: manager
            signals:
              in:
                ack: {path: wb_resp_port.foo.missing}
        types:
          wb_resp_t:
            members:
              - name: foo
                type:
                  members:
                    - name: ack
                      type: [0, 0]
        signals:
          in:
            - {name: wb_resp_port, type: wb_resp_t}
        """

        with pytest.raises(ModuleDescriptionFrontendException, match="is not a member of struct"):
            ModuleDescriptionFrontend().parse_str(ip)

    def test_parse_vendor_field(self):
        vendor_name = "antmicro"
        YAML = f"""
id:
  name: test_design
  vendor: {vendor_name}
structure: {{}}
signals:
  out:
  - PORT_OUT
"""

        frontend = YamlFrontend()
        res = frontend.parse_str([YAML]).modules[0]
        assert res.id.vendor == vendor_name

    def test_parse_library_field(self):
        library_name = "default"
        YAML = f"""
id:
  name: test_design
  library: {library_name}
structure: {{}}
signals:
  out:
  - PORT_OUT
"""

        frontend = YamlFrontend()
        res = frontend.parse_str([YAML]).modules[0]
        assert res.id.library == library_name

    def test_parse_vendor_and_library_field(self):
        vendor_name = "antmicro"
        library_name = "default"
        YAML = f"""
id:
  name: foo
  vendor: {vendor_name}
  library: {library_name}
structure: {{}}
signals:
  out:
  - PORT_OUT
"""

        frontend = YamlFrontend()
        res = frontend.parse_str([YAML]).modules[0]
        assert res.id.vendor == vendor_name
        assert res.id.library == library_name


class TestInterfaceDescriptionFrontend:
    def test_infer_other_from_manager(self):
        frontend = InterfaceDefinitionDescriptionFrontend()
        m_only = """
        id:
          name: foo
        signals:
          test:
            pattern: test
            modes: {manager: [out, required]}
        """
        m_only = frontend.parse(InterfaceDefinitionDescription.from_yaml(m_only))

        sig = m_only.signals.find_by_name_or_error("test")
        assert InterfaceMode.MANAGER in sig.modes
        assert InterfaceMode.SUBORDINATE in sig.modes
        assert InterfaceMode.UNSPECIFIED in sig.modes
        assert sig.modes[InterfaceMode.MANAGER] == InterfaceSignalConfiguration(
            PortDirection.OUT, True
        )
        assert sig.modes[InterfaceMode.SUBORDINATE] == InterfaceSignalConfiguration(
            PortDirection.IN, True
        )
        assert sig.modes[InterfaceMode.UNSPECIFIED] == InterfaceSignalConfiguration(
            PortDirection.OUT, True
        )

    def test_infer_other_from_subordinate(self):
        frontend = InterfaceDefinitionDescriptionFrontend()
        s_only = """
        id:
          name: foo
        signals:
          test:
            pattern: test
            modes: {subordinate: [in, optional]}
        """
        s_only = frontend.parse(InterfaceDefinitionDescription.from_yaml(s_only))

        sig = s_only.signals.find_by_name_or_error("test")
        assert InterfaceMode.MANAGER in sig.modes
        assert InterfaceMode.SUBORDINATE in sig.modes
        assert InterfaceMode.UNSPECIFIED in sig.modes
        assert sig.modes[InterfaceMode.MANAGER] == InterfaceSignalConfiguration(
            PortDirection.OUT, False
        )
        assert sig.modes[InterfaceMode.SUBORDINATE] == InterfaceSignalConfiguration(
            PortDirection.IN, False
        )
        assert sig.modes[InterfaceMode.UNSPECIFIED] == InterfaceSignalConfiguration(
            PortDirection.OUT, False
        )

    def test_dont_infer_other_from_unspecified(self):
        frontend = InterfaceDefinitionDescriptionFrontend()
        u_only = """
        id:
          name: foo
        signals:
          test:
            pattern: test
            modes: {unspecified: [in, optional]}
        """
        u_only = frontend.parse(InterfaceDefinitionDescription.from_yaml(u_only))

        sig = u_only.signals.find_by_name_or_error("test")
        assert InterfaceMode.MANAGER not in sig.modes
        assert InterfaceMode.SUBORDINATE not in sig.modes
        assert InterfaceMode.UNSPECIFIED in sig.modes
        assert sig.modes[InterfaceMode.UNSPECIFIED] == InterfaceSignalConfiguration(
            PortDirection.IN, False
        )

    def test_parse_wishbone(self):
        old = None
        for resource in get_config().builtin_repo.get_resources(InterfaceDefinitionResource):
            if resource.name == "antmicro.com_topwrap-interfaces_wishbone_0.1":
                old = resource
        assert old is not None
        idef = old.definition

        assert idef.id.name == "wishbone"
        assert len(idef.signals) == 18
        cyc = idef.signals.find_by_name("cyc")
        assert cyc is not None
        ack = idef.signals.find_by_name("ack")
        sel = idef.signals.find_by_name("sel")
        err = idef.signals.find_by_name("err")
        assert cyc.parent is idef
        assert cyc.regexp.search("wb_cyc")

        combs = [
            (cyc, True, PortDirection.OUT),
            (ack, True, PortDirection.IN),
            (sel, True, PortDirection.OUT),
            (err, False, PortDirection.IN),
        ]

        for sig, req, mstdir in combs:
            conf = sig.modes[InterfaceMode.MANAGER]
            assert conf.required == req and conf.direction == mstdir
            conf = sig.modes[InterfaceMode.SUBORDINATE]
            assert conf.required == req and conf.direction == mstdir.reverse()


class TestCombinedYamlFrontend:
    def test_combined(self):
        unrelated_ip = Path("examples/ir_examples/simple/ips/lfsr_gen.yaml")
        related_ip = Path("examples/ir_examples/interconnect/ips/mem.yaml")
        des = Path("examples/ir_examples/interconnect/project.yaml")

        mods = YamlFrontend().parse_files([unrelated_ip, des, related_ip]).modules
        assert len(mods) == 3

    def test_existing_name_conflict(self):
        existing_mod = Module(id=Identifier(name="memory_block"))
        front = YamlFrontend(modules=[existing_mod])

        path_to_yaml = Path("examples/ir_examples/interconnect/ips/mem.yaml")

        out = front.parse_files([path_to_yaml])
        assert len(out.modules) == 1
        assert out.modules[0].id.name == "memory_block"


class TestModulePositionsFrontend:
    def test_positions(self):
        src = """
modules:
- id:
    library: libdefault
    name: foo
    vendor: vendor
    version: '0.1'
  components:
  - name: comp1
    position: [123.0, 456.0]
  - name: comp2
    position: [21.0, 54.0]
  inverters:
  - position: [22.0, 33.0]
    source: inp
    target: [comp1, outp]
- id:
    library: libdefault
    name: bar
    vendor: vendor
    version: '0.1'
  clock_domains:
  - name: default
    position: [9.0, 3.0]
  constants:
  - name: '0'
    position: [5.0, 4.0]
  externals:
  - name: a
    position: [1.0, 2.0]
  identifier: [-1.0, -1.0]
  interconnects:
  - name: intercon1
    position: [10.0, 7.0]
  reset_domains:
  - name: default
    position: [9.0, 5.0]
"""

        frontend = ModulePositionsFrontend()
        pos = frontend.parse_str(src)

        assert pos == {
            Identifier("foo"): Positions(
                components={"comp1": (123, 456), "comp2": (21, 54)},
                inverters={((None, "inp"), ("comp1", "outp")): (22, 33)},
            ),
            Identifier("bar"): Positions(
                externals={"a": (1, 2)},
                constants={"0": (5, 4)},
                clock_domains={"default": (9, 3)},
                reset_domains={"default": (9, 5)},
                interconnects={"intercon1": (10, 7)},
                identifier=(-1, -1),
            ),
        }
