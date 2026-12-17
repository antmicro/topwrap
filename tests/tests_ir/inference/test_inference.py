# Copyright (c) 2025-2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0


import copy
import itertools
import logging
from pathlib import Path

import pytest
import yaml
from simpleeval import simple_eval

from tests.data.data_ir.inference.ahb_if import ahblite_intf
from tests.data.data_ir.inference.axi_if import axi4_intf
from tests.data.data_ir.inference.axi_wb_root import axi_wb_root
from tests.data.data_ir.inference.axilite_if import axi4lite_intf
from tests.data.data_ir.inference.bbox_if import bbox_full_intf, bbox_in_only_intf, bbox_intf
from tests.data.data_ir.inference.dupl_prefix import dupl_prefix
from tests.data.data_ir.inference.subprefix import subprefix
from tests.data.data_ir.inference.wb_if import wb_intf
from tests.tests_ir.backend.test_yaml import get_intf_def_by_id_or_error
from topwrap.backend.yaml.backend import ModuleDescriptionBackend
from topwrap.backend.yaml.common.interface_schema import InterfaceDefinitionDescription
from topwrap.frontend.frontend import FrontendApproach
from topwrap.frontend.sv.frontend import SystemVerilogFrontend
from topwrap.frontend.yaml.interface import InterfaceDefinitionDescriptionFrontend
from topwrap.frontend.yaml.module import ModuleDescriptionFrontend
from topwrap.library import resolve_interface_definition
from topwrap.model.connections import Port, PortDirection, ReferencedPort
from topwrap.model.hdl_types import Bit, Bits, BitStruct, StructField
from topwrap.model.inference.inference import infer_interfaces_from_module
from topwrap.model.interface import (
    Interface,
    InterfaceDefinition,
    InterfaceMode,
)
from topwrap.model.misc import Identifier
from topwrap.model.module import Implementation, Module

all_intf_defs = [
    axi4lite_intf,
    axi4_intf,
    bbox_intf,
    bbox_full_intf,
    bbox_in_only_intf,
    ahblite_intf,
    wb_intf,
]


def _all_interfaces(module: Module) -> tuple[dict[str, str], dict[str, str]]:
    manager_intfs = {
        intf.name: intf.definition.id.name
        for intf in module.interfaces
        if intf.mode == InterfaceMode.MANAGER
    }
    subordinate_intfs = {
        intf.name: intf.definition.id.name
        for intf in module.interfaces
        if intf.mode == InterfaceMode.SUBORDINATE
    }
    return (manager_intfs, subordinate_intfs)


class TestInterfaceInference:
    """
    Tests for the infer_interfaces_from_module function. Tests performing inference on various
    simple modules with a made-up interfaces.
    """

    def test_interface_parameters_from_different_expressions(
        self, interface_parameter_data: Path, parameterized_bus_definition: InterfaceDefinition
    ):
        module = ModuleDescriptionFrontend().parse_file(
            interface_parameter_data / "inference_child.yaml"
        )
        infer_interfaces_from_module(module, [parameterized_bus_definition])

        [interface] = module.interfaces
        width = interface.parameters.get(parameterized_bus_definition.parameters[0]._id)
        if width is not None:
            assert simple_eval(width.value, names={"MW": 16}) == 32

    @pytest.mark.parametrize("bound", ["WIDTH-1", " WIDTH-1", "          WIDTH -   1"])
    def test_interface_inference_with_packed_dimension_whitespace(self, bound: str):
        source = f"""
        module example #(parameter WIDTH = 8) (
            input logic [{bound}:0] data
        );
        endmodule
        """
        definition = InterfaceDefinitionDescriptionFrontend().parse(
            InterfaceDefinitionDescription.from_yaml("""
                id: {vendor: example, library: example, name: example}
                parameters: {WIDTH: 8}
                signals:
                  data:
                    pattern: data
                    modes: {manager: [out, required], subordinate: [in, required]}
                    bound: [WIDTH-1, 0]
            """)
        )
        [module] = (
            SystemVerilogFrontend(approach=FrontendApproach.BEST_EFFORT).parse_str([source]).modules
        )

        port_type = module.ports[0].type
        assert isinstance(port_type, Bits)
        assert port_type.dimensions[0].upper.value == "WIDTH - 1"

        infer_interfaces_from_module(module, [definition])

        [interface] = module.interfaces
        assert interface.definition == definition
        assert interface.mode == InterfaceMode.SUBORDINATE
        data = interface.signals[definition.signals[0]._id]
        assert data is not None
        assert data.io.name == "data"
        width = interface.parameters[definition.parameters[0]._id]
        assert simple_eval(str(width.value), names={"WIDTH": 16}) == 16

    def test_rejected_candidate_is_not_a_warning(self, caplog: pytest.LogCaptureFixture):
        source = """
        module example (output logic bus_a, output logic bus_b, output logic bus_c);
        endmodule
        """
        definition = InterfaceDefinitionDescriptionFrontend().parse(
            InterfaceDefinitionDescription.from_yaml("""
                id: {vendor: example, library: example, name: example}
                signals:
                  a: {pattern: a, modes: {manager: [out, required], subordinate: [in, required]}}
                  b: {pattern: b, modes: {manager: [out, required], subordinate: [in, required]}}
                  c: {pattern: c, modes: {manager: [in, required], subordinate: [out, required]}}
            """)
        )
        [module] = SystemVerilogFrontend().parse_str([source]).modules

        with caplog.at_level(logging.INFO):
            infer_interfaces_from_module(module, [definition])

        assert not module.interfaces
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert [r for r in caplog.records if "wrong direction" in r.message]

    def test_basic(self):
        bbox_exts = [
            Port(name="i_bbox1_foo", direction=PortDirection.IN),
            Port(name="o_bbox1_bar", direction=PortDirection.OUT),
            Port(name="i_bbox2_foo", direction=PortDirection.IN),
            Port(name="o_bbox2_bar", direction=PortDirection.OUT),
        ]
        bbox = Module(
            id=Identifier(name="bbox"),
            ports=bbox_exts,
            implementation=Implementation.GENERATED,
        )

        infer_interfaces_from_module(bbox, all_intf_defs)

        m_intfs, s_intfs = _all_interfaces(bbox)

        assert m_intfs == {
            "bbox1": "Blackbox",
            "bbox2": "Blackbox",
        }
        assert s_intfs == {}

    def test_basic_camel_case(self):
        bbox_exts = [
            Port(name="i_bboxCamelCase1Foo", direction=PortDirection.IN),
            Port(name="o_bboxCamelCase1Bar", direction=PortDirection.OUT),
            Port(name="i_bboxCamelCase2Foo", direction=PortDirection.IN),
            Port(name="o_bboxCamelCase2Bar", direction=PortDirection.OUT),
        ]
        bbox = Module(
            id=Identifier(name="bbox"),
            ports=bbox_exts,
            implementation=Implementation.GENERATED,
        )

        infer_interfaces_from_module(bbox, all_intf_defs)

        m_intfs, s_intfs = _all_interfaces(bbox)

        assert m_intfs == {
            "bboxCamelCase1": "Blackbox",
            "bboxCamelCase2": "Blackbox",
        }
        assert s_intfs == {}

    def test_port_name_collision(self):
        bbox_exts = [
            Port(name="i_foo", direction=PortDirection.IN),
            Port(name="foo_i", direction=PortDirection.IN),
            Port(name="foo_i_1", direction=PortDirection.IN),
            Port(name="bar_o", direction=PortDirection.OUT),
        ]
        bbox = Module(
            id=Identifier(name="bbox"),
            ports=bbox_exts,
            implementation=Implementation.GENERATED,
        )

        infer_interfaces_from_module(bbox, all_intf_defs)

        m_intfs, s_intfs = _all_interfaces(bbox)

        assert m_intfs == {
            "Blackbox": "Blackbox",
        }
        assert s_intfs == {}

        foo_ref = bbox.interfaces[0].signals[bbox_intf.signals[0]._id]
        assert foo_ref
        assert foo_ref.io.name == "foo_i"

        bar_ref = bbox.interfaces[0].signals[bbox_intf.signals[1]._id]
        assert bar_ref
        assert bar_ref.io.name == "bar_o"

    def test_intf_name_collision(self):
        bbox_exts = [
            Port(name="i_foo", direction=PortDirection.IN),
            Port(name="o_bar", direction=PortDirection.OUT),
            Port(name="i_bbox2_foo", direction=PortDirection.IN),
            Port(name="o_bbox2_bar", direction=PortDirection.OUT),
        ]
        bbox = Module(
            id=Identifier(name="bbox"),
            ports=bbox_exts,
            interfaces=[
                Interface(
                    definition=bbox_intf,
                    mode=InterfaceMode.MANAGER,
                    name="Blackbox",
                    signals={
                        bbox_intf.signals[0]._id: ReferencedPort.external(bbox_exts[2]),
                        bbox_intf.signals[1]._id: ReferencedPort.external(bbox_exts[3]),
                    },
                ),
            ],
            implementation=Implementation.GENERATED,
        )

        infer_interfaces_from_module(bbox, all_intf_defs)

        m_intfs, s_intfs = _all_interfaces(bbox)

        assert m_intfs == {
            "Blackbox": "Blackbox",
            "Blackbox_1": "Blackbox",
        }
        assert s_intfs == {}

    def test_no_mode_match(self):
        bbox_exts = [
            Port(name="i_foo", direction=PortDirection.INOUT),
            Port(name="o_bar", direction=PortDirection.OUT),
        ]
        bbox = Module(
            id=Identifier(name="bbox"),
            ports=bbox_exts,
            implementation=Implementation.GENERATED,
        )

        infer_interfaces_from_module(bbox, all_intf_defs)

        assert len(bbox.interfaces) == 0

    def test_mode_no_consensus(self):
        bbox_exts = [
            Port(name="foo", direction=PortDirection.IN),
            Port(name="bar", direction=PortDirection.IN),
        ]
        bbox = Module(
            id=Identifier(name="bbox"),
            ports=bbox_exts,
            implementation=Implementation.GENERATED,
        )

        infer_interfaces_from_module(bbox, all_intf_defs)

        assert len(bbox.interfaces) == 0

    def test_mode_mismatch_directions(self):
        # Deduced manager.
        bbox_exts = [
            Port(name="foo", direction=PortDirection.IN),
            Port(name="bar", direction=PortDirection.IN),
            Port(name="baz", direction=PortDirection.OUT),
        ]
        bbox = Module(
            id=Identifier(name="bbox"),
            ports=bbox_exts,
            implementation=Implementation.GENERATED,
        )

        infer_interfaces_from_module(bbox, all_intf_defs)
        assert len(bbox.interfaces) == 0

        # Deduced subordinate.
        bbox_exts = [
            Port(name="foo", direction=PortDirection.OUT),
            Port(name="bar", direction=PortDirection.OUT),
            Port(name="baz", direction=PortDirection.IN),
        ]
        bbox = Module(
            id=Identifier(name="bbox"),
            ports=bbox_exts,
            implementation=Implementation.GENERATED,
        )

        infer_interfaces_from_module(bbox, all_intf_defs)
        assert len(bbox.interfaces) == 0

    def test_struct_inference(self):
        inbox_struct = BitStruct(
            name="inbox_struct",
            fields=[
                StructField(name="in1", type=Bit()),
                StructField(name="IN2", type=Bit()),
            ],
        )

        bbox_exts = [
            Port(name="inbox1", direction=PortDirection.IN, type=inbox_struct),
            Port(name="inbox2", direction=PortDirection.OUT, type=inbox_struct),
        ]
        bbox = Module(
            id=Identifier(name="bbox"),
            ports=bbox_exts,
            implementation=Implementation.GENERATED,
        )

        infer_interfaces_from_module(bbox, all_intf_defs)

        assert len(bbox.interfaces) == 2

        inbox1 = bbox.interfaces.find_by_name_or_error("inbox1")
        inbox2 = bbox.interfaces.find_by_name_or_error("inbox2")

        assert inbox1.definition == bbox_in_only_intf
        assert inbox1.mode == InterfaceMode.MANAGER

        assert inbox2.definition == bbox_in_only_intf
        assert inbox2.mode == InterfaceMode.SUBORDINATE

        inbox1_used_ports = {x.io.name if x else "?" for _, x in inbox1.signals.items()}
        assert inbox1_used_ports == {"inbox1"}

        inbox2_used_ports = {x.io.name if x else "?" for _, x in inbox2.signals.items()}
        assert inbox2_used_ports == {"inbox2"}

    def test_hint_struct_inference(self):
        bbox_in = BitStruct(
            name="bbox_in",
            fields=[
                StructField(name="foo", type=Bit()),
            ],
        )

        bbox_out = BitStruct(
            name="bbox_out",
            fields=[
                StructField(name="bar", type=Bit()),
                StructField(name="baz", type=Bit()),
            ],
        )

        bbox_exts = [
            Port(name="bbox_in", direction=PortDirection.IN, type=bbox_in),
            Port(name="bbox_out", direction=PortDirection.OUT, type=bbox_out),
        ]
        bbox = Module(
            id=Identifier(name="bbox"),
            ports=bbox_exts,
            implementation=Implementation.GENERATED,
        )

        infer_interfaces_from_module(
            bbox,
            all_intf_defs,
            grouping_hints={
                "bbox_in": "bbox",
                "bbox_out": "bbox",
            },
        )

        assert len(bbox.interfaces) == 1

        bbox = bbox.interfaces.find_by_name_or_error("bbox")

        assert bbox.definition == bbox_full_intf
        assert bbox.mode == InterfaceMode.MANAGER

        bbox_used_ports = {x.io.name if x else "?" for _, x in bbox.signals.items()}
        assert bbox_used_ports == {"bbox_in", "bbox_out"}

    def test_sv_struct_port_inference(self):
        sv = SystemVerilogFrontend()
        sv_mod = sv.parse_files(
            [Path("tests/data/data_ir/inference/structs/sram_wrapper.sv")]
        ).modules[0]

        intf = get_intf_def_by_id_or_error(Identifier("AXI4"))

        infer_interfaces_from_module(
            sv_mod,
            [intf],
            grouping_hints={
                "axi_req": "axi",
                "axi_resp": "axi",
            },
        )

        backend = ModuleDescriptionBackend()

        out = backend.represent(sv_mod)
        [out] = backend.serialize(out)
        tree = yaml.safe_load(out.content)

        # Parsing SV does not yield ports in a fixed order due to dict randomness
        tree["signals"]["in"].sort(key=lambda x: x["name"])

        assert tree == {
            "implementation": "external",
            "id": {
                "library": "libdefault",
                "name": "sram_wrapper",
                "vendor": "vendor",
                "version": "0.1",
            },
            "interfaces": {
                "axi": {
                    "mode": "subordinate",
                    "signals": {
                        "in": {
                            "araddr": {"path": "axi_req.ar.addr"},
                            "arburst": {"path": "axi_req.ar.burst"},
                            "arcache": {"path": "axi_req.ar.cache"},
                            "arid": {"path": "axi_req.ar.id"},
                            "arlen": {"path": "axi_req.ar.len"},
                            "arlock": {"path": "axi_req.ar.lock"},
                            "arprot": {"path": "axi_req.ar.prot"},
                            "arqos": {"path": "axi_req.ar.qos"},
                            "arregion": {"path": "axi_req.ar.region"},
                            "arsize": {"path": "axi_req.ar.size"},
                            "aruser": {"path": "axi_req.ar.user"},
                            "arvalid": {"path": "axi_req.ar_valid"},
                            "awaddr": {"path": "axi_req.aw.addr"},
                            "awburst": {"path": "axi_req.aw.burst"},
                            "awcache": {"path": "axi_req.aw.cache"},
                            "awid": {"path": "axi_req.aw.id"},
                            "awlen": {"path": "axi_req.aw.len"},
                            "awlock": {"path": "axi_req.aw.lock"},
                            "awprot": {"path": "axi_req.aw.prot"},
                            "awqos": {"path": "axi_req.aw.qos"},
                            "awregion": {"path": "axi_req.aw.region"},
                            "awsize": {"path": "axi_req.aw.size"},
                            "awuser": {"path": "axi_req.aw.user"},
                            "awvalid": {"path": "axi_req.aw_valid"},
                            "bready": {"path": "axi_req.b_ready"},
                            "rready": {"path": "axi_req.r_ready"},
                            "wdata": {"path": "axi_req.w.data"},
                            "wlast": {"path": "axi_req.w.last"},
                            "wstrb": {"path": "axi_req.w.strb"},
                            "wuser": {"path": "axi_req.w.user"},
                            "wvalid": {"path": "axi_req.w_valid"},
                        },
                        "out": {
                            "arready": {"path": "axi_resp.ar_ready"},
                            "awready": {"path": "axi_resp.aw_ready"},
                            "bid": {"path": "axi_resp.b.id"},
                            "bresp": {"path": "axi_resp.b.resp"},
                            "buser": {"path": "axi_resp.b.user"},
                            "bvalid": {"path": "axi_resp.b_valid"},
                            "rdata": {"path": "axi_resp.r.data"},
                            "rid": {"path": "axi_resp.r.id"},
                            "rlast": {"path": "axi_resp.r.last"},
                            "rresp": {"path": "axi_resp.r.resp"},
                            "ruser": {"path": "axi_resp.r.user"},
                            "rvalid": {"path": "axi_resp.r_valid"},
                            "wready": {"path": "axi_resp.w_ready"},
                        },
                    },
                    "type": {
                        "vendor": "antmicro.com",
                        "library": "topwrap-interfaces",
                        "name": "axi4",
                        "version": "0.1",
                    },
                }
            },
            "signals": {
                "in": [
                    {"name": "axi_req", "type": "axi_req_t"},
                    {"name": "clk_i"},
                    {"name": "rst_ni"},
                ],
                "out": [{"name": "axi_resp", "type": "axi_resp_t"}],
            },
            "types": {
                "axi_req_t": {
                    "members": [
                        {
                            "name": "aw",
                            "type": {
                                "members": [
                                    {"name": "id", "type": ["5", "0"]},
                                    {"name": "addr", "type": ["31", "0"]},
                                    {"name": "len", "type": ["7", "0"]},
                                    {"name": "size", "type": ["2", "0"]},
                                    {"name": "burst", "type": ["1", "0"]},
                                    {"name": "lock", "type": [0, 0]},
                                    {"name": "cache", "type": ["3", "0"]},
                                    {"name": "prot", "type": ["2", "0"]},
                                    {"name": "qos", "type": ["3", "0"]},
                                    {"name": "region", "type": ["3", "0"]},
                                    {"name": "atop", "type": ["5", "0"]},
                                    {"name": "user", "type": [0, 0]},
                                ]
                            },
                        },
                        {"name": "aw_valid", "type": [0, 0]},
                        {
                            "name": "w",
                            "type": {
                                "members": [
                                    {"name": "data", "type": ["63", "0"]},
                                    {"name": "strb", "type": ["7", "0"]},
                                    {"name": "last", "type": [0, 0]},
                                    {"name": "user", "type": [0, 0]},
                                ]
                            },
                        },
                        {"name": "w_valid", "type": [0, 0]},
                        {"name": "b_ready", "type": [0, 0]},
                        {
                            "name": "ar",
                            "type": {
                                "members": [
                                    {"name": "id", "type": ["5", "0"]},
                                    {"name": "addr", "type": ["31", "0"]},
                                    {"name": "len", "type": ["7", "0"]},
                                    {"name": "size", "type": ["2", "0"]},
                                    {"name": "burst", "type": ["1", "0"]},
                                    {"name": "lock", "type": [0, 0]},
                                    {"name": "cache", "type": ["3", "0"]},
                                    {"name": "prot", "type": ["2", "0"]},
                                    {"name": "qos", "type": ["3", "0"]},
                                    {"name": "region", "type": ["3", "0"]},
                                    {"name": "user", "type": [0, 0]},
                                ]
                            },
                        },
                        {"name": "ar_valid", "type": [0, 0]},
                        {"name": "r_ready", "type": [0, 0]},
                    ]
                },
                "axi_resp_t": {
                    "members": [
                        {"name": "aw_ready", "type": [0, 0]},
                        {"name": "ar_ready", "type": [0, 0]},
                        {"name": "w_ready", "type": [0, 0]},
                        {"name": "b_valid", "type": [0, 0]},
                        {
                            "name": "b",
                            "type": {
                                "members": [
                                    {"name": "id", "type": ["5", "0"]},
                                    {"name": "resp", "type": ["1", "0"]},
                                    {"name": "user", "type": [0, 0]},
                                ]
                            },
                        },
                        {"name": "r_valid", "type": [0, 0]},
                        {
                            "name": "r",
                            "type": {
                                "members": [
                                    {"name": "id", "type": ["5", "0"]},
                                    {"name": "data", "type": ["63", "0"]},
                                    {"name": "resp", "type": ["1", "0"]},
                                    {"name": "last", "type": [0, 0]},
                                    {"name": "user", "type": [0, 0]},
                                ]
                            },
                        },
                    ]
                },
            },
        }


class TestInferenceRegression:
    """
    Regression tests for issues found with interface inference.
    """

    def test_duplicated_prefixes(self):
        mod = copy.deepcopy(dupl_prefix)

        assert len(mod.interfaces) == 0

        infer_interfaces_from_module(mod, all_intf_defs)

        m_intfs, s_intfs = _all_interfaces(mod)

        assert m_intfs == {}
        assert s_intfs == {
            "memory_axi": "AXI4",
        }

    def test_subprefix(self):
        mod = copy.deepcopy(subprefix)

        assert len(mod.interfaces) == 0

        infer_interfaces_from_module(mod, all_intf_defs)

        m_intfs, s_intfs = _all_interfaces(mod)

        assert m_intfs == {
            "main_dest": "AXI4",
        }
        assert s_intfs == {
            "main_prefix": "AXI4",
            "main_prefixlonger": "AXI4",
        }

    def test_axi_wb_root(self):
        mod = copy.deepcopy(axi_wb_root)

        assert len(mod.interfaces) == 0

        infer_interfaces_from_module(mod, all_intf_defs)

        m_intfs, s_intfs = _all_interfaces(mod)

        assert m_intfs == {
            "Wishbone": "Wishbone",
        }
        assert s_intfs == {
            "AXI4Lite": "AXI4Lite",
        }


class TestInterfaceInferenceTies:
    """
    Ports of an AXI4Lite subordinate also fit AXI3 and AXI4, and the three rank equally on the
    number of matched signals, so the outcome must not depend on the order of the definitions.
    """

    @staticmethod
    def _lite_module() -> Module:
        lite = resolve_interface_definition("antmicro.com:topwrap-interfaces:axi4lite:0.1")
        assert lite is not None
        ports = [
            Port(
                name=f"s_{sig.name.lower()}",
                direction=sig.modes[InterfaceMode.SUBORDINATE].direction,
            )
            for sig in lite.signals
        ]
        return Module(
            id=Identifier(name="lite_dut"), ports=ports, implementation=Implementation.GENERATED
        )

    @pytest.mark.parametrize(
        "order",
        list(
            itertools.permutations(
                [
                    "antmicro.com:topwrap-interfaces:axi3:0.1",
                    "antmicro.com:topwrap-interfaces:axi4:0.1",
                    "antmicro.com:topwrap-interfaces:axi4lite:0.1",
                ]
            )
        ),
        ids="-".join,
    )
    def test_independent_of_definition_order(self, order):
        mod = self._lite_module()

        intf_defs = []
        for vlnv in order:
            definition = resolve_interface_definition(vlnv)
            assert definition is not None
            intf_defs.append(definition)

        infer_interfaces_from_module(mod, intf_defs)

        assert _all_interfaces(mod) == ({}, {"s": "axi4lite"})
