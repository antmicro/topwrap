# Copyright (c) 2025 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from examples.ir_examples.SoC_AXI.ir.design import top as axi_soc_design
from examples.soc.ir.design import top as soc_design
from topwrap.backend.generator import CLK_PORT_NAME, RST_PORT_NAME, Generator
from topwrap.backend.ipxact.backend import IPXACTBackend
from topwrap.backend.sv.backend import SystemVerilogBackend
from topwrap.backend.sv.generators import verilog_generators_map
from topwrap.backend.yaml.backend import ModuleDescriptionBackend
from topwrap.frontend.yaml.module import ModuleDescriptionFrontend
from topwrap.model.connections import (
    PortDirection,
    ReferencedInterface,
    ReferencedPort,
)
from topwrap.model.hdl_types import (
    Bit,
)
from topwrap.model.interconnect import Interconnect
from topwrap.model.interface import InterfaceMode
from topwrap.model.module import Module


class TestInterconnectGeneration:
    @pytest.mark.parametrize("backend_type", [SystemVerilogBackend, IPXACTBackend])
    def test_nested_interconnects_have_distinct_module_names(self, backend_type):
        child = ModuleDescriptionFrontend().parse_file(
            Path("examples/ir_examples/interconnect/project.yaml")
        )
        child.update_interconnects_from_memory_maps()
        document = yaml.safe_load(ModuleDescriptionBackend().represent(child).description.to_yaml())
        children = {name: copy.deepcopy(document) for name in ("first", "second")}
        for name, definition in children.items():
            definition["id"]["name"] = name
        top = ModuleDescriptionFrontend().parse_str(
            yaml.safe_dump(
                {
                    "id": {"name": "outer"},
                    "structure": {
                        "ips": {name: {"module": value} for name, value in children.items()}
                    },
                }
            )
        )
        output = backend_type().represent(top)
        if backend_type is IPXACTBackend:
            names = [component.name for component in output.components]
            interconnect_names = [
                instance.componentRef.name
                for design, _ in output.design
                if design.name in ("first.design", "second.design")
                for instance in design.componentInstances.componentInstance
                if instance.instanceName == child.interconnects[0].name
            ]
        else:
            names = [module.name for module in output.modules]
            interconnect_names = [name for name in names if "interconnect_" in name]
        assert len(names) == len(set(names))
        assert len(set(interconnect_names)) == 2

    @pytest.mark.parametrize(
        ["design", "generators_map"],
        [
            (copy.deepcopy(axi_soc_design), verilog_generators_map),
        ],
    )
    def test_interconnect_clk_rst_sv_axi(
        self,
        design: Module,
        generators_map: dict[type[Interconnect], type[Generator[Any, Interconnect]]],
    ):
        for interconnect in design.interconnects:
            generator = generators_map[type(interconnect)]()
            module_instance = generator.add_module_instance(interconnect)

            for name in [
                "clk_i",
                "rst_ni",
            ]:
                port = module_instance.module.ports.find_by_name(name)
                assert port is not None
                assert port.direction == PortDirection.IN
                assert port.type == Bit()

    @pytest.mark.parametrize(
        ["design", "generators_map"],
        [
            (copy.deepcopy(soc_design), verilog_generators_map),
        ],
    )
    def test_interconnect_clk_rst_sv_wishbone(
        self,
        design: Module,
        generators_map: dict[type[Interconnect], type[Generator[Any, Interconnect]]],
    ):
        for interconnect in design.interconnects:
            generator = generators_map[type(interconnect)]()
            module_instance = generator.add_module_instance(interconnect)

            for name in [
                CLK_PORT_NAME,
                RST_PORT_NAME,
            ]:
                port = module_instance.module.ports.find_by_name(name)
                assert port is not None
                assert port.direction == PortDirection.IN
                assert port.type == Bit()

    @pytest.mark.parametrize(
        ["design", "generators_map"],
        [
            (copy.deepcopy(soc_design), verilog_generators_map),
            (copy.deepcopy(axi_soc_design), verilog_generators_map),
        ],
    )
    def test_interconnect_port_IR_generation(
        self,
        design: Module,
        generators_map: dict[type[Interconnect], type[Generator[Any, Interconnect]]],
    ):
        for interconnect in design.interconnects:
            generator = generators_map[type(interconnect)]()
            module_instance = generator.add_module_instance(interconnect)

            for man_or_subor, mode in [
                (interconnect.managers, InterfaceMode.SUBORDINATE),
                (interconnect.subordinates, InterfaceMode.MANAGER),
            ]:
                for man_or_subor_id in man_or_subor:
                    referenced_interface = man_or_subor_id.resolve()
                    interface = referenced_interface.io
                    for signal in interface.definition.signals:
                        port = module_instance.module.ports.find_by_name(
                            generator.get_name(referenced_interface, signal)
                        )
                        assert port is not None
                        assert port.direction == signal.modes[mode].direction
                        assert port.type == signal.type

    @pytest.mark.parametrize(
        ["design", "generators_map"],
        [
            (copy.deepcopy(soc_design), verilog_generators_map),
            (copy.deepcopy(axi_soc_design), verilog_generators_map),
        ],
    )
    def test_interconnect_connection_IR_generation(
        self,
        design: Module,
        generators_map: dict[type[Interconnect], type[Generator[Any, Interconnect]]],
    ):
        for interconnect in design.interconnects:
            generator = generators_map[type(interconnect)]()
            module_instance = generator.add_module_instance(interconnect)

            for port in [
                interconnect.clock,
                interconnect.reset,
            ]:
                found = False
                connections = design.connections_with(port)
                for connected_IO in connections:
                    if (
                        isinstance(connected_IO, ReferencedPort)
                        and connected_IO.io.parent == module_instance.module
                    ):
                        assert connected_IO.io.direction == PortDirection.IN
                        found = True
                assert found

            for man_or_subor, mode in [
                (interconnect.managers, InterfaceMode.SUBORDINATE),
                (interconnect.subordinates, InterfaceMode.MANAGER),
            ]:
                for man_or_subor_id in man_or_subor:
                    referenced_interface = man_or_subor_id.resolve()
                    interface = referenced_interface.io
                    [connected_IO] = design.connections_with(io=referenced_interface)
                    assert isinstance(connected_IO, ReferencedInterface)
                    connected_interface = connected_IO.io
                    assert connected_interface.mode == mode
                    assert (
                        connected_interface.name == f"{interface.name}_{interface.parent.id.name}"
                    )
                    assert connected_interface.definition == referenced_interface.io.definition
