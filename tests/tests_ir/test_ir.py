# Copyright (c) 2025-2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import logging
import re
from pathlib import Path

import pytest

from examples.ir_examples.modules import axis_streamer, intf_top
from topwrap.frontend.yaml.frontend import YamlFrontend
from topwrap.frontend.yaml.module import ModuleDescriptionFrontend
from topwrap.model.connections import Port, PortDirection, ReferencedPort
from topwrap.model.hdl_types import Bit
from topwrap.model.interface import (
    Interface,
    InterfaceDefinition,
    InterfaceMode,
    InterfaceSignal,
    InterfaceSignalConfiguration,
)
from topwrap.model.misc import ElaboratableValue, Identifier, QuerableView
from topwrap.model.module import Implementation, Module, ModuleInstance


def test_hierarchy_includes_internals_of_external_modules():
    leaf = Module(id=Identifier(name="leaf"))
    available = Module(
        id=Identifier(name="available"),
        components=[ModuleInstance(name="a", module=leaf), ModuleInstance(name="b", module=leaf)],
    )
    top = Module(
        id=Identifier(name="top"),
        implementation=Implementation.GENERATED,
        components=[ModuleInstance(name="u", module=available)],
    )

    assert list(top.hierarchy()) == [top, available, leaf]
    assert available.has_structure and not leaf.has_structure
    assert available.implementation is Implementation.EXTERNAL


class TestQuerableView:
    def test_regular_index(self):
        clk = intf_top._ports[0]
        assert intf_top.ports[0] is clk
        assert intf_top.ports[1] is not clk
        with pytest.raises(IndexError):
            intf_top.ports[3]

    def test_negative_index(self):
        clk, rst, ext = intf_top._ports
        assert intf_top.ports[-1] is ext
        assert intf_top.ports[-2] is rst
        assert intf_top.ports[-3] is clk
        with pytest.raises(IndexError):
            intf_top.ports[-4]

    def test_find(self):
        _, rst, ext = intf_top._ports
        assert intf_top.ports.find_by_name("rst") is rst
        assert intf_top.ports.find_by(lambda p: p.direction is PortDirection.INOUT) is ext
        assert intf_top.ports.find_by_name("gugugaga") is None

    def test_combined(self):
        assert len(axis_streamer.ios) == len(axis_streamer.ports) + len(axis_streamer.interfaces)
        assert axis_streamer.ios[4] is axis_streamer._interfaces[0] is axis_streamer.ios[-1]
        assert axis_streamer.ios[2] is axis_streamer._ports[2] is axis_streamer.ios[-3]


class TestAddressMaps:
    @pytest.mark.parametrize("elaboratable_size", [False, True])
    def test_address_map(self, elaboratable_size: bool):
        frontend = YamlFrontend()
        frontend_output = frontend.parse_files(
            [Path("tests/data/data_parse/address_maps/design_one_map.yaml")]
        )
        assert frontend_output.modules[0].implementation is Implementation.GENERATED
        if elaboratable_size:
            entry = frontend_output.modules[0].memory_maps["map1"].map[0]
            entry.parameters["size"] = ElaboratableValue(0xA000)
        frontend_output.modules[0].update_interconnects_from_memory_maps()
        interconnect = frontend_output.modules[0]._interconnects[0]
        subordinates = list(interconnect.subordinates.values())
        assert subordinates[0].address.elaborate() == 0x0
        assert subordinates[0].size.elaborate() == 0xA000
        assert subordinates[1].address.elaborate() == 0x10000000
        assert subordinates[1].size.elaborate() == 0x1000
        assert subordinates[2].address.elaborate() == 0xF0000000
        assert subordinates[2].size.elaborate() == 0x1000
        assert subordinates[3].address.elaborate() == 0xA0000000
        assert subordinates[3].size.elaborate() == 0x2F
        assert subordinates[4].address.elaborate() == 0xA1000000
        assert subordinates[4].size.elaborate() == 0x10

    def test_invalid_missing_iface(self, caplog: pytest.LogCaptureFixture):
        frontend = YamlFrontend()
        with caplog.at_level(logging.WARNING):
            frontend_output = frontend.parse_files(
                [Path("tests/data/data_parse/address_maps/design_invalid_missing_iface.yaml")]
            )
        assert frontend_output.modules[0].implementation is Implementation.GENERATED
        frontend_output.modules[0].update_interconnects_from_memory_maps()
        interconnect = frontend_output.modules[0]._interconnects[0]
        subordinates = list(interconnect.subordinates.values())
        assert len(subordinates) == 3
        assert subordinates[0].address.elaborate() == 0x0
        assert subordinates[0].size.elaborate() == 0xA000
        assert subordinates[1].address.elaborate() == 0x10000000
        assert subordinates[1].size.elaborate() == 0x1000
        assert subordinates[2].address.elaborate() == 0xF0000000
        assert subordinates[2].size.elaborate() == 0x1000
        assert (
            "Skipping subordinate 'complex_subordinate' in address map 'map1' because subordinate "
            "has more that one interface, it is needed to specify which one needs to be connected"
            in caplog.text
        )

    def test_invalid_invalid_map(self, caplog: pytest.LogCaptureFixture):
        frontend = YamlFrontend()
        with caplog.at_level(logging.WARNING):
            frontend_output = frontend.parse_files(
                [Path("tests/data/data_parse/address_maps/design_invalid_invalid_map.yaml")]
            )
        assert frontend_output.modules[0].implementation is Implementation.GENERATED
        frontend_output.modules[0].update_interconnects_from_memory_maps()
        assert len(frontend_output.modules[0]._interconnects) == 1
        interconnect = frontend_output.modules[0]._interconnects[0]
        assert len(interconnect.subordinates) == 0

        assert (
            "Skipping memory map in 'interconnect0' interconnect, because of: Memory map: "
            "'non_existiend_map' is not defined" in caplog.text
        )


class TestInterface:
    def test_interface_parameters_during_flattening(self, interface_parameter_data: Path):
        module = ModuleDescriptionFrontend().parse_file(interface_parameter_data / "child.yaml")
        module.interfaces[0].flatten()

        assert module.ports.find_by_name_or_error("bus_data").type.size.elaborate() == 32

    def test_interface_flattening(self):
        intf = InterfaceDefinition(
            id=Identifier("definitely_an_interface"),
            signals=[
                InterfaceSignal(
                    name="psig1",
                    regexp=re.compile("sig1"),
                    type=Bit(),
                    modes={
                        InterfaceMode.MANAGER: InterfaceSignalConfiguration(PortDirection.IN, True),
                        InterfaceMode.SUBORDINATE: InterfaceSignalConfiguration(
                            PortDirection.OUT, True
                        ),
                    },
                ),
                InterfaceSignal(
                    name="psig2",
                    regexp=re.compile("sig2"),
                    type=Bit(),
                    modes={
                        InterfaceMode.MANAGER: InterfaceSignalConfiguration(
                            PortDirection.OUT, True
                        ),
                        InterfaceMode.SUBORDINATE: InterfaceSignalConfiguration(
                            PortDirection.IN, True
                        ),
                    },
                ),
                InterfaceSignal(
                    name="rsig1",
                    regexp=re.compile("rsig1"),
                    type=Bit(),
                    modes={
                        InterfaceMode.MANAGER: InterfaceSignalConfiguration(PortDirection.IN, True),
                        InterfaceMode.SUBORDINATE: InterfaceSignalConfiguration(
                            PortDirection.OUT, True
                        ),
                    },
                ),
                InterfaceSignal(
                    name="rsig2",
                    regexp=re.compile("rsig2"),
                    type=Bit(),
                    modes={
                        InterfaceMode.MANAGER: InterfaceSignalConfiguration(
                            PortDirection.OUT, True
                        ),
                        InterfaceMode.SUBORDINATE: InterfaceSignalConfiguration(
                            PortDirection.IN, True
                        ),
                    },
                ),
            ],
        )

        mod = Module(
            id=Identifier("test_module"),
            ports=(
                ports := QuerableView(
                    [
                        Port(name="clk_i", direction=PortDirection.IN, type=Bit()),
                        Port(name="intf_sig1_i", direction=PortDirection.IN, type=Bit()),
                        Port(name="intf_sig2_o", direction=PortDirection.OUT, type=Bit()),
                        # this will have a duplicated name in the "{intf.name}_{sig.name} scheme"
                        Port(name="intf_inst_rsig1", direction=PortDirection.IN, type=Bit()),
                    ]
                )
            ),
            interfaces=[
                Interface(
                    "intf_inst",
                    mode=InterfaceMode.MANAGER,
                    definition=intf,
                    signals={
                        intf.signals.find_by_name_or_error("psig1")._id: ReferencedPort.external(
                            ports.find_by_name_or_error("intf_sig1_i")
                        ),
                        intf.signals.find_by_name_or_error("psig2")._id: ReferencedPort.external(
                            ports.find_by_name_or_error("intf_sig2_o")
                        ),
                        intf.signals.find_by_name_or_error("rsig1")._id: None,
                        intf.signals.find_by_name_or_error("rsig2")._id: None,
                    },
                )
            ],
        )

        mod.interfaces[0].flatten()

        # check if all signals are still in the instance and none are independent
        assert len(mod.interfaces[0].signals) == len(intf.signals)
        assert not mod.interfaces[0].has_independent_signals

        # verify that all signals are sliced with an external port
        for sig, ref in mod.interfaces[0].signals.items():
            assert sig.resolve() in intf.signals
            assert ref is not None
            assert ref.io in mod.ports

        # check whether the name of a flattened port that would
        # otherwise be a duplicate was correctly suffixed
        assert mod.ports.find_by_name("intf_inst_rsig1") is not None
        assert mod.ports.find_by_name("intf_inst_rsig1__1") is not None
