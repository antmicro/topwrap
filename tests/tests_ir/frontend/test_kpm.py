# Copyright (c) 2025-2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import json
from pathlib import Path
from typing import Callable, Iterable, Iterator

import pytest
from pipeline_manager.dataflow_builder.data_structures import OutOfSpecificationNodeError

from examples.ir_examples.modules import ALL_MODULES
from topwrap.backend.kpm.common import (
    ClockDomainMetanode,
    LayerType,
    ResetDomainMetanode,
    id_to_kpm_name,
)
from topwrap.backend.kpm.dataflow import KpmDataflowBackend
from topwrap.backend.kpm.specification import KpmSpecificationBackend
from topwrap.frontend.kpm.common import KpmFrontendParseException
from topwrap.frontend.kpm.dataflow import KpmDataflowFrontend
from topwrap.frontend.kpm.frontend import KpmFrontend
from topwrap.frontend.kpm.specification import KpmSpecificationFrontend
from topwrap.frontend.yaml.module import ModuleDescriptionFrontend
from topwrap.model.connections import PortDirection, ReferencedPort
from topwrap.model.hdl_types import Bits, Dimensions
from topwrap.model.interface import InterfaceDefinition
from topwrap.model.misc import ElaboratableValue, Identifier
from topwrap.model.module import Implementation, Module
from topwrap.util import JsonType

from .test_ir_examples import TestIrExamples


@pytest.fixture
def files() -> dict[str, JsonType]:
    files = {}
    for path in Path("tests/data/data_ir/frontend/kpm").glob("*.json"):
        with open(path) as f:
            files[path.stem] = json.load(f)
    return files


@pytest.fixture
def intf_defs() -> Iterable[InterfaceDefinition]:
    intfs: dict[str, InterfaceDefinition] = {}
    for mod in ALL_MODULES:
        for intf in mod.interfaces:
            intfs[intf.definition.id.combined()] = intf.definition
    return intfs.values()


class TestKpmSpecificationFrontend:
    @pytest.fixture
    def modules(self, files: dict[str, JsonType]) -> list[JsonType]:
        return list(
            n for n in files["front_spec"]["nodes"] if n.get("layer", "") == LayerType.MODULE.value
        )

    @pytest.mark.parametrize("module_layer", ["Modules", "IP Cores"])
    def test_known_interfaces(
        self,
        files: dict[str, JsonType],
        modules: list[JsonType],
        intf_defs: Iterator[InterfaceDefinition],
        module_layer: str,
    ):
        for node in modules:
            node["layer"] = module_layer
        front = KpmSpecificationFrontend([*intf_defs])
        mods = [*front.parse(files["front_spec"], allow_unknown_intfs=False)]
        assert len(mods) == len(modules)

    def test_unknown_interfaces(self, files: dict[str, JsonType], modules: list[JsonType]):
        front = KpmSpecificationFrontend()
        with pytest.raises(KpmFrontendParseException, match="no such interface"):
            mods = [*front.parse(files["front_spec"], allow_unknown_intfs=False)]
        mods = [*front.parse(files["front_spec"], allow_unknown_intfs=True)]
        assert len(mods) == len(modules)

    def test_with_graph(
        self,
        files: dict[str, JsonType],
        modules: list[JsonType],
        intf_defs: Iterator[InterfaceDefinition],
    ):
        spec, graph = files["front_spec"], files["interconnect_graph"]
        spec["graphs"] = [graph]

        front = KpmSpecificationFrontend([*intf_defs])
        mods: list[Module] = [m for m, _ in front.parse(spec, resolve_graphs=True)]
        assert len(mods) == len(modules) + 1
        graph_mod = next(m for m in mods if m.id.name == "intr_top")
        assert len(graph_mod.interconnects) == 1


class TestKpmDataflowFrontend:
    @pytest.mark.parametrize(
        ["file", "validator"],
        [
            ("ir_simple_flow", TestIrExamples.ir_simple),
            ("ir_hier_flow", TestIrExamples.ir_hierarchy),
            ("ir_interface_flow", TestIrExamples.ir_interface),
            ("ir_interconn_flow", TestIrExamples.ir_interconnect),
            ("ir_inverted_flow", TestIrExamples.ir_inverted),
            ("ir_clocks_flow", TestIrExamples.ir_clocks),
        ],
    )
    def test_ir(self, files: dict[str, JsonType], file: str, validator: Callable[[Module], None]):
        front = KpmDataflowFrontend(ALL_MODULES)
        mod, _ = front.parse(files[file])
        validator(mod)

    def test_non_default_version(self):
        id = Identifier(name="versioned_mod", version="2.0")
        mod = Module(id=id, ports=[])
        front = KpmDataflowFrontend([mod])
        assert mod.id == Identifier(
            name="versioned_mod", version="2.0", library="libdefault", vendor="vendor"
        )
        assert front._modmap[id_to_kpm_name(mod.id)] == mod

    def test_io_inference(self, files: dict[str, JsonType]):
        front = KpmDataflowFrontend(ALL_MODULES)
        mod, _ = front.parse(files["io_inference_flow"])

        port = next(p for p in mod.ports if p.name == "test_port")
        intf = next(i for i in mod.interfaces if i.name == "test_intf")
        assert port.type == Bits(dimensions=[Dimensions(upper=ElaboratableValue("15"))])
        assert intf.definition.id.name == "wishbone"

    def test_complex(self, files: dict[str, JsonType]):
        front = KpmDataflowFrontend(ALL_MODULES)
        mod, _ = front.parse(files["complex_flow"])
        assert mod.implementation is Implementation.GENERATED

        cout = next(p for p in mod.ports if p.name == "cout")
        assert cout.direction == PortDirection.OUT
        cout = ReferencedPort.external(cout)
        assert len([*mod.connections_with(cout)]) == 0

        debs = [c for c in mod.components if c.name == "debouncer"]
        graces = [
            d.parameters[next(p for p in d.module.parameters if p.name == "GRACE")._id].value
            for d in debs
        ]
        assert len(debs) == 2
        assert "99" in graces and "66" in graces

        soc = next(c for c in mod.components if c.name == "SOC")
        sub = next(c for c in mod.components if c.name == "SUB")
        assert soc.module.implementation is Implementation.GENERATED
        assert sub.module.implementation is Implementation.GENERATED

        legport = next(p for p in mod.ports if p.name == "in")
        legport = ReferencedPort.external(legport)
        [leg] = [*mod.connections_with(legport)]
        assert isinstance(leg, ReferencedPort)
        assert leg.instance == sub
        assert leg.io.name == "legacy_external_type"

        unluck = next(p for p in sub.module.ports if p.name == "unlucky_number")
        unluck = ReferencedPort.external(unluck)
        [elab] = [*sub.module.connections_with(unluck)]
        assert isinstance(elab, ElaboratableValue) and elab.value == "386"

        empty = next(c for c in sub.module.components if c.name == "SUBEMPTY")
        assert empty.module.implementation is Implementation.GENERATED
        subempty = next(c for c in empty.module.components if c.name == "SUBEMPTY")
        assert subempty.module.implementation is Implementation.GENERATED

        [uart] = mod.interfaces
        assert uart.definition.id.name == "wishbone"


class TestKpmDomainAssignments:
    @pytest.fixture
    def domain_graph(self):
        directory = Path("examples/ir_examples/domains")
        modules = [
            ModuleDescriptionFrontend().parse_file(directory / path)
            for path in ["cores/sink/reset_sink.yaml", "cores/src/src.yaml"]
        ]
        design = ModuleDescriptionFrontend(modules).parse_file(directory / "top.yaml")
        spec = KpmSpecificationBackend.default()
        for module in modules:
            spec.add_module(module)
        backend = KpmDataflowBackend(spec.build())
        graph = backend.represent_module(design)
        return graph, lambda: KpmDataflowFrontend(modules).parse(backend.build())[0]

    def test_duplicate_domain_names(self, domain_graph):
        graph, parse = domain_graph
        for node in graph._nodes.values():
            if node.name == ClockDomainMetanode.name:
                node.set_property("Domain", "same_name")
        with pytest.raises(KpmFrontendParseException, match="Duplicate clock domain.*same_name"):
            parse()

    def test_reset_polarity_conflict(self, domain_graph):
        graph, parse = domain_graph
        domain = next(n for n in graph._nodes.values() if n.name == ResetDomainMetanode.name)
        domain.set_property("Polarity", "active low")
        with pytest.raises(KpmFrontendParseException, match=r"reset_sink\.rst_port_0.*polarity"):
            parse()

    def test_ambiguous_domains(self, domain_graph):
        graph, parse = domain_graph
        domain = next(n for n in graph._nodes.values() if n.name == ResetDomainMetanode.name)
        wire = next(
            c for c in graph._connections.values() if c.to_interface == domain.interfaces[0]
        )
        alias = graph.create_node(name=ResetDomainMetanode.name)
        alias.set_property("Domain", "alias")
        alias.set_property("Synchronous to", "")
        graph.create_connection(wire.from_interface, alias.interfaces[0])
        with pytest.raises(
            KpmFrontendParseException, match=r"reset_sink\.rst_port_0.*multiple domains"
        ):
            parse()

    def test_disconnected_clock(self, domain_graph):
        graph, parse = domain_graph
        wire = next(c for c in graph._connections.values() if c.to_interface.name == "clk_port_0")
        del graph._connections[wire.id]
        with pytest.raises(
            KpmFrontendParseException, match=r"reset_sink\.clk_port_0.*not connected"
        ):
            parse()


class TestCombinedFrontend:
    @staticmethod
    def make_paths(*names: str) -> list[Path]:
        return [Path(f"tests/data/data_ir/frontend/kpm/{name}.json") for name in names]

    def test_all_mods(self, intf_defs: Iterator[InterfaceDefinition]):
        front = KpmFrontend(ALL_MODULES, [*intf_defs])
        mods = front.parse_files(self.make_paths("complex_flow", "ir_simple_flow")).modules

        assert len(mods) == 2

    def test_no_mods_nor_spec(self, intf_defs: Iterator[InterfaceDefinition]):
        front = KpmFrontend(interfaces=[*intf_defs])

        with pytest.raises(OutOfSpecificationNodeError):
            front.parse_files(self.make_paths("complex_flow", "ir_simple_flow"))

    def test_no_mods_spec(self, intf_defs: Iterator[InterfaceDefinition]):
        front = KpmFrontend(interfaces=[*intf_defs])
        mods = front.parse_files(
            self.make_paths("complex_flow", "ir_simple_flow", "front_spec")
        ).modules

        # Why + 2? One design comes from the "complex_flow" dataflow. Second
        # one from the "ir_simple_flow" and "front_spec" contains `ALL_MODULES`
        assert len(mods) == len(ALL_MODULES) + 2
