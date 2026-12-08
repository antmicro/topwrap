# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import json
from pathlib import Path

import marshmallow
import pytest
import yaml

from topwrap.backend.ipxact.backend import IPXACTBackend
from topwrap.backend.kpm.backend import KpmBackend
from topwrap.backend.sv.backend import SystemVerilogBackend
from topwrap.backend.yaml.backend import (
    ModuleDescriptionBackend,
    ModuleDescriptionBackendException,
)
from topwrap.backend.yaml.common.module_schema import ModuleDescriptionFrontendException
from topwrap.frontend.kpm.common import KpmFrontendParseException
from topwrap.frontend.kpm.frontend import KpmFrontend
from topwrap.frontend.yaml.frontend import YamlFrontend
from topwrap.frontend.yaml.module import ModuleDescriptionFrontend
from topwrap.model.connections import ConstantConnection, PortConnection, ReferencedPort
from topwrap.model.misc import ElaboratableValue, Identifier
from topwrap.model.module import Implementation, Module, ModuleDomainException, ModuleInstance
from topwrap.plugin.base import OutputDir
from topwrap.plugin.pipeline import BuildPipeline
from topwrap.resource_field import FileReferenceHandler
from topwrap.util import get_config


def roundtrip(module):
    output = ModuleDescriptionBackend().represent(module).description.to_yaml()
    return ModuleDescriptionFrontend().parse_str(output)


@pytest.mark.parametrize("structure", ["omitted", None, {}])
@pytest.mark.parametrize("implementation", [None, "generated", "external"])
def test_implementation_defaults_from_structure(structure, implementation):
    document = {"id": {"name": "empty"}}
    if structure != "omitted":
        document["structure"] = structure
    if implementation is not None:
        document["implementation"] = implementation
    module = YamlFrontend().parse_str([yaml.safe_dump(document)]).modules[0]
    expected = Implementation(implementation or ("generated" if structure == {} else "external"))
    assert module.implementation is expected
    saved = yaml.safe_load(ModuleDescriptionBackend().represent(module).description.to_yaml())
    assert ("implementation" in saved) == (expected is Implementation.EXTERNAL)
    assert roundtrip(module).implementation is expected


def test_inline_module_with_spelled_out_default_is_the_same_module(tmp_path: Path):
    worker = "{module: {id: {name: worker}%s}}"
    for name, extra in (("a", ""), ("b", ", implementation: external")):
        (tmp_path / f"{name}.yaml").write_text(
            f"id: {{name: {name}}}\nstructure:\n  ips: {{w: {worker % extra}}}\n"
        )
    (tmp_path / "top.yaml").write_text(
        "id: {name: top}\nstructure:\n  ips: {a: {file: a.yaml}, b: {file: b.yaml}}\n"
    )
    top = YamlFrontend().parse_files([tmp_path / "top.yaml"]).modules[0]
    a, b = (c.module.components[0].module for c in top.components)
    assert a is b


def test_module_requires_id():
    with pytest.raises(marshmallow.ValidationError, match="id"):
        YamlFrontend().parse_str(["signals: {in: [clk]}"])


@pytest.mark.parametrize("external_root", [False, True])
def test_external_structure_survives_exports_without_generating_hdl(external_root):
    available = yaml.safe_load("""
id: example.org:demo:available:1.0
implementation: external
signals: {in: [clk]}
structure:
  ips:
    leaf:
      module:
        id: example.org:demo:leaf:1.0
        implementation: external
        signals: {in: [clk]}
  connections:
    ports:
      leaf: {clk: clk}
""")
    document = (
        available
        if external_root
        else {
            "id": "example.org:demo:wrapper:1.0",
            "signals": {"in": ["clk"]},
            "structure": {
                "ips": {"u": {"module": available}},
                "connections": {"ports": {"u": {"clk": "clk"}}},
            },
        }
    )
    module = ModuleDescriptionFrontend().parse_str(yaml.safe_dump(document))
    kpm = KpmBackend(depth=-1).represent(module)
    gui_module = (
        KpmFrontend()
        .parse_str([json.dumps(kpm.specification), json.dumps(kpm.dataflow)])
        .modules[-1]
    )
    for restored in (roundtrip(module), gui_module, roundtrip(gui_module)):
        child = restored if external_root else restored.components[0].module
        assert child.implementation is Implementation.EXTERNAL
        assert child.components[0].module.implementation is Implementation.EXTERNAL
        assert len(child.connections) == 1
        assert len(restored.hierarchy()) == (2 if external_root else 3)
        output = SystemVerilogBackend().represent(restored)
        assert [item.name for item in output.modules] == ([] if external_root else ["wrapper"])
    xact = IPXACTBackend().represent(module)
    assert len(xact.design) == (1 if external_root else 2)
    component = next(item for item in xact.components if item.name == "available")
    assert component.model.instantiations.componentInstantiation
    assert component.model.instantiations.designConfigurationInstantiation


def test_invalid_implementation_is_rejected():
    with pytest.raises(marshmallow.ValidationError, match="implementation"):
        ModuleDescriptionFrontend().parse_str("id: {name: top}\nimplementation: unknown")


def test_nested_parameters_and_shared_file_references(tmp_path: Path):
    child = tmp_path / "child.yaml"
    child.write_text("""
id: {name: child}
parameters: {WIDTH: 8}
signals:
  out: [{name: result, bound: [WIDTH-1, 0]}]
structure: {}
""")
    top = tmp_path / "top.yaml"
    top.write_text("""
id: {name: top}
parameters: {TOP_WIDTH: 16}
signals:
  out: [{name: result, bound: [TOP_WIDTH-1, 0]}]
structure:
  ips:
    a: {file: child.yaml, parameters: {WIDTH: TOP_WIDTH}}
    b: {file: child.yaml, parameters: {WIDTH: 4}}
  connections:
    ports:
      a: {result: result}
""")
    module = ModuleDescriptionFrontend().parse_file(top)
    a, b = module.components
    assert a.module is b.module
    assert a.parameters[a.module.parameters[0]._id].value == "TOP_WIDTH"
    assert b.parameters[b.module.parameters[0]._id].value == "4"
    restored = roundtrip(module)
    assert restored.components[0].module is restored.components[1].module
    backend = SystemVerilogBackend(desc_comms=False)
    [output] = backend.serialize(backend.represent(module), combine=True)
    assert output.content.count("module child") == 1


def test_inline_definitions_and_selected_connections_survive_roundtrip():
    module = ModuleDescriptionFrontend().parse_str("""
id: {name: top}
signals:
  in: [{name: data, bound: [7, 0]}]
structure:
  ips:
    u:
      module:
        id: {name: leaf}
        implementation: external
        signals:
          in: [{name: part, bound: [3, 0]}, enable]
  connections:
    ports:
      u:
        part: "data[3:0]"
        enable: {value: "1'b1"}
""")
    restored = roundtrip(module)
    selected = next(
        connection for connection in restored.connections if isinstance(connection, PortConnection)
    )
    constant = next(
        connection
        for connection in restored.connections
        if isinstance(connection, ConstantConnection)
    )
    assert selected.source.select.ops[0].slice.upper.value == "3"
    assert selected.source.select.ops[0].slice.lower.value == "0"
    assert constant.source.value == "1'b1"
    assert restored.components[0].module.implementation is Implementation.EXTERNAL
    specification = KpmBackend(depth=-1).represent(module)
    with pytest.raises(KpmFrontendParseException, match="selected port connections"):
        KpmFrontend().parse_str(
            [json.dumps(specification.specification), json.dumps(specification.dataflow)]
        )


@pytest.mark.parametrize("error", ["unknown_port", "unknown_parameter", "missing_value"])
def test_invalid_edits_fail_with_context(error):
    document = {
        "id": {"name": "top"},
        "structure": {
            "ips": {
                "u": {
                    "module": {
                        "id": {"name": "leaf"},
                        "parameters": {"WIDTH": 8},
                        "signals": {"in": ["data"]},
                    }
                }
            }
        },
    }
    if error == "unknown_port":
        document["structure"]["connections"] = {"ports": {"u": {"typo": 0}}}
    else:
        name, value = ("MISSING", 1) if error == "unknown_parameter" else ("WIDTH", None)
        document["structure"]["ips"]["u"]["parameters"] = {name: value}
    with pytest.raises((ModuleDescriptionFrontendException, marshmallow.ValidationError)):
        ModuleDescriptionFrontend().parse_str(yaml.safe_dump(document))


def test_recursive_yaml_aliases_are_rejected():
    with pytest.raises(ModuleDescriptionFrontendException, match="Recursive YAML aliases"):
        ModuleDescriptionFrontend().parse_str(
            "&module\nid: {name: recursive}\nstructure: {ips: {u: {module: *module}}}"
        )


def test_public_port_order_is_preserved():
    module = ModuleDescriptionFrontend().parse_str("""
id: {name: ordered}
signals: {in: [z, a, m]}
structure: {}
""")
    assert [port.name for port in roundtrip(module).ports] == ["z", "a", "m"]


@pytest.mark.parametrize("conflict", [False, True])
@pytest.mark.parametrize("generated", [False, True])
def test_inline_module_identity_is_shared_by_definition(conflict, generated):
    first = {"id": {"name": "shared"}, "signals": {"in": ["a"]}}
    if generated:
        first["structure"] = {}
    second = dict(first)
    if conflict:
        second["signals"] = {"in": ["different"]}
    data = {
        "id": {"name": "top"},
        "structure": {"ips": {"a": {"module": first}, "b": {"module": second}}},
    }
    if conflict:
        with pytest.raises(ModuleDescriptionFrontendException, match="named 'shared'"):
            ModuleDescriptionFrontend().parse_str(yaml.safe_dump(data))
        return
    module = ModuleDescriptionFrontend().parse_str(yaml.safe_dump(data))
    assert module.components[0].module is module.components[1].module
    restored = roundtrip(module)
    assert restored.components[0].module is restored.components[1].module
    backend = SystemVerilogBackend(desc_comms=False, mod_stubs=True)
    [output] = backend.serialize(backend.represent(restored), combine=True)
    assert output.content.count("module shared (") == 1


@pytest.mark.parametrize("indirect", [False, True])
def test_recursive_core_reference_is_rejected(indirect):
    instance = {"core": "vendor:libdefault:top:0.1"}
    if indirect:
        instance = {"module": {"id": {"name": "child"}, "structure": {"ips": {"u": instance}}}}
    document = {"id": {"name": "top"}, "structure": {"ips": {"u": instance}}}
    parser = ModuleDescriptionFrontend()
    with pytest.raises(ModuleDescriptionFrontendException, match="instantiated recursively"):
        parser.parse_str(yaml.safe_dump(document))
    # Failed parses must leave the parser reusable.
    assert parser.parse_str("id: {name: top}\nstructure: {}").id.name == "top"


@pytest.mark.parametrize("different_clock", [False, True])
def test_clocked_external_interface_connection(different_clock):
    interface = {
        "type": {"name": "wishbone", "vendor": "antmicro.com", "library": "topwrap-interfaces"},
        "mode": "subordinate",
        "clock": "clk",
    }
    document = {
        "id": {"name": "top"},
        "signals": {"in": ["clk", "other_clk"]},
        "clocks": {"clk": {"signal": "clk"}},
        "interfaces": {"bus": interface},
        "structure": {
            "clock_domains": {"default": {"signal": "other_clk" if different_clock else "clk"}},
            "ips": {
                "u": {
                    "module": {
                        "id": {"name": "child"},
                        "signals": {"in": ["clk"]},
                        "clocks": {"clk": {"signal": "clk"}},
                        "interfaces": {"bus": interface},
                    }
                }
            },
            "connections": {"interfaces": {"u": {"bus": "bus"}}},
        },
    }
    if different_clock:
        with pytest.raises(ModuleDomainException, match="crosses clock domains"):
            ModuleDescriptionFrontend().parse_str(yaml.safe_dump(document))
    else:
        module = ModuleDescriptionFrontend().parse_str(yaml.safe_dump(document))
        backend = SystemVerilogBackend(desc_comms=False)
        [output] = backend.serialize(backend.represent(module), combine=True)
        assert "module top" in output.content


def test_enclosing_module_interconnect_references_survive_roundtrip():
    module = ModuleDescriptionFrontend().parse_str("""
id: {name: top}
signals:
  in: [clk, rst]
interfaces:
  input_bus:
    type: {name: wishbone, vendor: antmicro.com, library: topwrap-interfaces}
    mode: subordinate
  output_bus:
    type: {name: wishbone, vendor: antmicro.com, library: topwrap-interfaces}
    mode: manager
structure:
  interconnects:
    bus:
      type: Wishbone Round-Robin
      clock: clk
      reset: rst
      params: {data_width: 32, addr_width: 32, granularity: 8, features: []}
      managers:
        top: [input_bus]
      subordinates:
        top:
          output_bus: {address: 0, size: 4096}
""")
    saved = yaml.safe_load(ModuleDescriptionBackend().represent(module).description.to_yaml())
    interconnect = saved["structure"]["interconnects"]["bus"]
    assert set(interconnect["managers"]) == {"top"}
    assert set(interconnect["subordinates"]) == {"top"}
    restored = roundtrip(module).interconnects[0]
    assert len(restored.managers) == len(restored.subordinates) == 1
    assert all(ref.resolve().instance is None for ref in restored.managers)
    assert all(ref.resolve().instance is None for ref in restored.subordinates)


@pytest.mark.parametrize("constant", [False, True])
def test_public_output_assignments_remain_unsupported_in_yaml(constant):
    module = ModuleDescriptionFrontend().parse_str("""
id: {name: top}
signals: {in: [a], out: [y]}
""")
    source, target = module.ports
    target = ReferencedPort.external(target)
    connection = (
        ConstantConnection(ElaboratableValue(1), target)
        if constant
        else PortConnection(ReferencedPort.external(source), target)
    )
    module.add_connection(connection)

    with pytest.raises(ModuleDescriptionBackendException, match="not representable"):
        ModuleDescriptionBackend().represent(module)


def test_interface_metadata_survives_yaml_roundtrip():
    module = ModuleDescriptionFrontend().parse_str("""
id: {name: top}
signals: {in: [clk, rst]}
clocks: {clk: {signal: clk}}
resets: {rst: {signal: rst, polarity: active high, synchronous_to: clk}}
interfaces:
  bus:
    type: {name: wishbone, vendor: antmicro.com, library: topwrap-interfaces}
    mode: subordinate
    clock: clk
    reset: rst
    size: 4096
structure: {}
""")
    restored = roundtrip(module)
    interface = restored.interfaces[0]
    assert interface.clock is restored.clocks[0]
    assert interface.reset is restored.resets[0]
    assert interface.reset.synchronous_to is interface.clock
    assert interface.size == 4096


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize("from_file", [False, True])
@pytest.mark.parametrize("gui_save", [False, True])
def test_nested_memory_maps_match_top_level(tmp_path, inline, from_file, gui_save):
    child = """
id: {name: bus_module}
signals: {in: [clk, rst]}
structure:
  ips:
    memory:
      module:
        id: {name: memory}
        interfaces:
          bus:
            type: {name: wishbone, vendor: antmicro.com, library: topwrap-interfaces}
            mode: subordinate
            size: 4096
  memory_maps:
    map: {memory: {address: 4096}}
  interconnects:
    bus:
      type: Wishbone Round-Robin
      clock: clk
      reset: rst
      memory_map: map
      params: {data_width: 32, addr_width: 32, granularity: 8, features: []}
"""
    child_path = tmp_path / "child.yaml"
    child_path.write_text(child)
    standalone = YamlFrontend().parse_files([child_path]).modules[0]
    instance = {"module": yaml.safe_load(child)} if inline else {"file": str(child_path)}
    wrapper = yaml.safe_dump({"id": {"name": "wrapper"}, "structure": {"ips": {"u": instance}}})
    if from_file:
        top_path = tmp_path / "top.yaml"
        top_path.write_text(wrapper)
        top = YamlFrontend().parse_files([top_path]).modules[0]
    else:
        top = YamlFrontend().parse_str([wrapper]).modules[0]
    backend = KpmBackend(depth=-1)
    dataflow = backend.represent(top)
    # KPM treats matching template IDs as fresh instances and discards supplied graph contents.
    template_ids = {graph["id"] for graph in dataflow.specification["graphs"]}
    assert template_ids.isdisjoint(graph["id"] for graph in dataflow.dataflow["graphs"])
    for graph in dataflow.dataflow["graphs"]:
        for node in graph["nodes"]:
            if node.get("instanceName") == "memory":
                node["instanceName"] = "renamed_memory"
    if gui_save:
        pipeline = BuildPipeline.kpm_yaml_pipeline()
        pipeline.prepare_str([json.dumps(dataflow.specification)], json.dumps(dataflow.dataflow))
        pipeline.process()
        pipeline.build(OutputDir(tmp_path, tmp_path))
        built = tmp_path / "vendor_libdefault_wrapper_0.1.yaml"
        saved = yaml.safe_load(built.read_text())
        saved_child = saved["structure"]["ips"]["u"]["module"]
        assert "renamed_memory" in saved_child["structure"]["ips"]
        assert "map" in saved_child["structure"]["memory_maps"]
        assert saved_child["structure"]["interconnects"]["bus"]["memory_map"] == "map"
        assert "subordinates" not in saved_child["structure"]["interconnects"]["bus"]
        reloaded = YamlFrontend().parse_files([built]).modules[0]
        saved_map = reloaded.components[0].module.memory_maps["map"]
        assert saved_map.map[4096].ref_iface.instance.name == "renamed_memory"
        assert child_path.read_text() == child

    interfaces = [i.definition for module in top.hierarchy() for i in module.interfaces]
    restored = (
        KpmFrontend(modules=top.hierarchy(), interfaces=interfaces)
        .parse_str([item.content for item in backend.serialize(dataflow)])
        .modules[-1]
        .components[0]
        .module
    )
    memory_map = restored.memory_maps["map"]
    assert restored.interconnects[0].memory_map is memory_map
    assert memory_map.map[4096].ref_iface.instance.name == "renamed_memory"
    restored.update_interconnects_from_memory_maps()
    assert len(restored.interconnects[0].subordinates) == 1
    nested = top.components[0].module
    for module in (standalone, nested, restored):
        subordinates = list(module.interconnects[0].subordinates.values())
        assert len(subordinates) == 1
        assert subordinates[0].address.elaborate() == 4096
        assert subordinates[0].size.elaborate() == 4096
        for _ in range(2):
            saved = ModuleDescriptionBackend().represent(module).description
            assert saved.structure.interconnects["bus"].subordinates == {}
            module = YamlFrontend().parse_str([saved.to_yaml()]).modules[0]
            assert len(module.interconnects[0].subordinates) == 1


@pytest.mark.parametrize("use_template", [False, True])
def test_memory_map_example_survives_gui_save(tmp_path, use_template):
    get_config().update_repo(
        {"my_repo": FileReferenceHandler(Path("examples/memory_map/my_repo").resolve())}
    )
    original = YamlFrontend().parse_files([Path("examples/memory_map/project.yaml")]).modules[0]
    top = (
        Module(
            id=Identifier("wrapper"),
            implementation=Implementation.GENERATED,
            components=[ModuleInstance(name="soc", module=original)],
        )
        if use_template
        else original
    )
    output = KpmBackend(depth=-1).represent(top)
    if use_template:
        # The GUI relies on the specification for unchanged nested graphs.
        output.dataflow["graphs"] = output.dataflow["graphs"][:1]
        for node in output.dataflow["graphs"][0]["nodes"]:
            node.pop("subgraph", None)
    for graph in output.dataflow["graphs"]:
        for node in graph["nodes"]:
            if node.get("instanceName") == "wb_ram_data":
                node["instanceName"] = "renamed_ram"
    pipeline = BuildPipeline.kpm_yaml_pipeline()
    pipeline.prepare_str([json.dumps(output.specification)], json.dumps(output.dataflow))
    pipeline.process()
    pipeline.build(OutputDir(tmp_path, tmp_path))
    name = "wrapper" if use_template else "simple_soc"
    saved_path = tmp_path / f"vendor_libdefault_{name}_0.1.yaml"
    saved = yaml.safe_load(saved_path.read_text())["structure"]
    if use_template:
        # The unchanged nested module stays a reference to its source file.
        assert "module" not in saved["ips"]["soc"]
        assert Path(saved["ips"]["soc"]["file"]).name == "project.yaml"
    else:
        assert "test1" in saved["memory_maps"]
        interconnect = saved["interconnects"]["wishbone_interconnect"]
        assert interconnect["memory_map"] == "test1"
        assert "subordinates" not in interconnect
    restored = YamlFrontend().parse_files([saved_path]).modules[0]
    if use_template:
        restored = restored.components[0].module
    memory_map = restored.memory_maps["test1"]
    assert {
        address: entry.ref_iface.instance.name for address, entry in memory_map.map.items()
    } == {
        0: "wb_ram_instr",
        268435456: "wb_ram_data" if use_template else "renamed_ram",
        536870912: "wb_ram_data_additional",
        4026531840: "wb_uart",
    }
    assert {
        params.address.elaborate(): params.size.elaborate()
        for params in restored.interconnects[0].subordinates.values()
    } == {
        params.address.elaborate(): params.size.elaborate()
        for params in original.interconnects[0].subordinates.values()
    }


def test_inline_positions_resolve_against_containing_file(tmp_path):
    directory = tmp_path / "nested"
    directory.mkdir()
    (directory / "positions.yaml").write_text(
        "modules: [{id: {name: leaf}, components: [{name: u, position: [1, 2]}]}]"
    )
    (directory / "child.yaml").write_text("""
id: {name: child}
structure:
  ips:
    middle:
      module:
        id: {name: middle}
        structure:
          ips:
            leaf:
              module:
                id: {name: leaf}
                structure: {}
                positions: positions.yaml
""")
    top_path = tmp_path / "top.yaml"
    top_path.write_text("id: {name: top}\nstructure: {ips: {u: {file: nested/child.yaml}}}")
    parser = ModuleDescriptionFrontend()
    top = parser.parse_file(top_path)
    middle = top.components[0].module.components[0].module
    leaf = middle.components[0].module
    assert parser.positions[leaf.id].components["u"] == (1, 2)
    assert not middle.refs and not leaf.refs
    saved = ModuleDescriptionBackend().represent(middle).description
    assert saved.structure.ips["leaf"].module is not None
