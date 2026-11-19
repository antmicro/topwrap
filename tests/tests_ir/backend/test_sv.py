# Copyright (c) 2025-2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0


import copy
import re
from pathlib import Path

import pytest
from pyslang import DiagnosticEngine, SourceManager
from pyslang.ast import Compilation
from pyslang.syntax import SyntaxTree

from examples.ir_examples.axi_wb_uart.ir.design import top as axi_wb_uart_top
from examples.ir_examples.modules import (
    adv_top,
    hier_top,
    intf_top,
    intr_top,
    inv_top,
    simp_top,
)
from examples.ir_examples.SoC_AXI.ir.design import top as axi_soc_top
from examples.soc.ir.design import top as soc_top
from topwrap.backend.generator import InterconnectGenerationError
from topwrap.backend.sv.backend import GeneratorNotImplementedError, SystemVerilogBackend
from topwrap.backend.sv.common import serialize_select, serialize_type, sv_varname
from topwrap.backend.sv.module import _SystemVerilogModuleData
from topwrap.backend.yaml.common.module_schema import ComplexParameter
from topwrap.frontend.yaml.module import ModuleDescriptionFrontend
from topwrap.interconnects.wishbone_rr import WishboneInterconnect, WishboneRRParams
from topwrap.model.connections import (
    ConstantConnection,
    InterfaceConnection,
    Port,
    PortConnection,
    PortDirection,
    ReferencedPort,
)
from topwrap.model.hdl_types import (
    Bit,
    Bits,
    BitStruct,
    Dimensions,
    LogicArray,
    LogicBitSelect,
    LogicFieldSelect,
    LogicSelect,
    StructField,
    has_symbolic_dimensions,
)
from topwrap.model.interconnect import Interconnect, InterconnectParams
from topwrap.model.misc import ElaboratableValue, Identifier, Parameter
from topwrap.model.module import Implementation, Module, ModuleInstance


class SlangDiagnosticErrors(BaseException):
    def __init__(self, pretty_diags: str, *args: object) -> None:
        super().__init__(*args, f"The generated SV design contains errors:\n{pretty_diags}")


class TestSystemVerilogCommon:
    def test_varname(self):
        assert sv_varname("regular123") == "regular123"
        assert sv_varname("s  p a\nc e") == "s__p_a_c_e"
        assert sv_varname("123backme") == r"\123backme "
        assert sv_varname("123 s 'n b") == r"\123_s_'n_b "
        assert sv_varname(r"\already_done ") == r"\already_done "

    def test_serialize_type(self):
        assert serialize_type(Bit()) == "logic"
        assert (
            serialize_type(Bits(dimensions=[Dimensions(ElaboratableValue(34))])) == "logic [34:0]"
        )
        assert (
            serialize_type(Bits(dimensions=[Dimensions(ElaboratableValue(34))] * 3))
            == "logic [34:0][34:0][34:0]"
        )
        assert (
            serialize_type(
                BitStruct(
                    fields=[
                        StructField(name="a", type=Bit()),
                        StructField(
                            name="b", type=Bits(dimensions=[Dimensions(ElaboratableValue(15))])
                        ),
                        StructField(
                            name="122", type=BitStruct(fields=[StructField(name="i", type=Bit())])
                        ),
                    ]
                )
            )
            == """\
struct packed {
    logic a;
    logic [15:0] b;
    struct packed {
        logic i;
    } \\122 ;
}"""
        )

        assert serialize_type(BitStruct(name="axi_struct", fields=[])) == "axi_struct"
        assert (
            serialize_type(BitStruct(fields=[]))
            == "struct packed {\n\n}"
            == serialize_type(BitStruct(name="axi_struct", fields=[]), tld=True)
        )


class TestSystemVerilogModuleBackend:
    @pytest.fixture
    def svdb(self) -> _SystemVerilogModuleData:
        return _SystemVerilogModuleData()

    @pytest.fixture
    def adv_des(self) -> Module:
        assert adv_top.implementation is Implementation.GENERATED
        return adv_top

    @pytest.fixture
    def inv_des(self) -> Module:
        assert inv_top.implementation is Implementation.GENERATED
        return inv_top

    def test_ser_select(self):
        logic = LogicArray(
            item=BitStruct(
                fields=[
                    StructField(
                        name="uhuhu",
                        type=Bits(
                            dimensions=[
                                Dimensions(ElaboratableValue(7)),
                                Dimensions(ElaboratableValue(31)),
                            ]
                        ),
                    )
                ]
            ),
            dimensions=[Dimensions(ElaboratableValue(3))],
        )

        out = serialize_select(
            LogicSelect(
                logic=logic,
                ops=[
                    LogicBitSelect(Dimensions.single(ElaboratableValue(2))),
                    LogicFieldSelect(logic.item.fields[0]),
                    LogicBitSelect(Dimensions(ElaboratableValue(30), ElaboratableValue(20))),
                ],
            )
        )

        assert out == "[2:2].uhuhu[30:20]"

    @pytest.mark.parametrize(
        ("upper", "lower", "expected"),
        [
            ("7", "0", False),
            ("WIDTH-1", "0", True),
            ("$123", "0", True),
            ("7", "$123", True),
        ],
    )
    def test_has_symbolic_dimensions(self, upper: str, lower: str, expected: bool):
        net_type = Bits(
            dimensions=[Dimensions(upper=ElaboratableValue(upper), lower=ElaboratableValue(lower))]
        )

        assert has_symbolic_dimensions(net_type) is expected
        assert _SystemVerilogModuleData._type_has_symbolic_dims(net_type) is expected

    def test_plain_const_conn(self, svdb: _SystemVerilogModuleData):
        assert intf_top.implementation is Implementation.GENERATED

        const_con = intf_top.connections.find_by(lambda c: isinstance(c, ConstantConnection))
        assert isinstance(const_con, ConstantConnection)
        svdb.parse_connection(const_con)
        svdb.parse_partial_conns()

        assert const_con.target.instance is not None
        assert svdb.port_maps == {
            const_con.target.instance._id: {const_con.target.io.name: const_con.source.value}
        }

    def test_plain_port_conn(self, svdb: _SystemVerilogModuleData, adv_des: Module):
        conn = adv_des.connections.find_by(
            lambda c: isinstance(c, PortConnection) and c.source.io.name == "byte"
        )
        assert isinstance(conn, PortConnection)

        svdb.parse_connection(conn)
        svdb.parse_partial_conns()

        assert conn.target.instance is not None
        assert svdb.port_maps == {conn.target.instance._id: {"byte": f"sseq.{sv_varname('byte')}"}}

    def test_external_const_conn(self, svdb: _SystemVerilogModuleData, adv_des: Module):
        conn = adv_des.connections[0]
        assert isinstance(conn, ConstantConnection)

        svdb.parse_connection(conn)
        svdb.parse_partial_conns()

        assert svdb.assign_map[conn.target.io.name] == conn.source.value

    def test_external_port_conn(self, svdb: _SystemVerilogModuleData, adv_des: Module):
        ext_in = adv_des.connections.find_by(lambda c: c.target.io.name == "clk")
        assert isinstance(ext_in, PortConnection)
        assert intf_top.implementation is Implementation.GENERATED
        ext_inout = intf_top.connections.find_by(lambda c: c.target.io.name == "ext")
        assert isinstance(ext_inout, PortConnection)
        ext_out = adv_des.connections.find_by(
            lambda c: isinstance(c, PortConnection)
            and c.target == ReferencedPort.external(adv_des.ports.find_by_name_or_error("cow_out"))
        )
        assert isinstance(ext_out, PortConnection)

        svdb.parse_connection(ext_in)
        svdb.parse_connection(ext_out)
        svdb.parse_connection(ext_inout)
        svdb.parse_partial_conns()

        assert ext_inout.source.instance is not None
        assert ext_in.target.instance is not None
        assert svdb.port_maps == {
            ext_in.target.instance._id: {ext_in.target.io.name: ext_in.source.io.name},
            ext_inout.source.instance._id: {ext_inout.source.io.name: ext_inout.target.io.name},
        }
        assert ext_out.source.instance is not None
        assert svdb.assign_map == {
            ext_out.target.io.name: f"{ext_out.source.instance.name}.{ext_out.source.io.name}"
            f"{serialize_select(ext_out.source.select)}"
        }

    def test_net_creation(self, svdb: _SystemVerilogModuleData, adv_des: Module):
        half1 = adv_des.connections[1]
        assert isinstance(half1, PortConnection)
        half2 = adv_des.connections[2]
        assert isinstance(half2, PortConnection)

        svdb.parse_connection(half1)
        svdb.parse_connection(half2)
        svdb.parse_partial_conns()

        assert half1.target.instance is not None
        assert half1.target.instance is half2.target.instance
        assert half1.target.io is half2.target.io
        net_name = f"{half1.target.instance.name}__{half1.target.io.name}"

        assert svdb.nets == {net_name: half1.target.io.type}
        assert svdb.port_maps == {half1.target.instance._id: {half1.target.io.name: net_name}}
        assert svdb.assign_map == {
            f"{net_name}{serialize_select(half1.target.select)}": f"{half1.source.io.name}"
            f"{serialize_select(half1.source.select)}",
            f"{net_name}{serialize_select(half2.target.select)}": f"{half2.source.io.name}"
            f"{serialize_select(half2.source.select)}",
        }

    @pytest.fixture
    def svdb_and_cons(
        self, svdb: _SystemVerilogModuleData, adv_des: Module
    ) -> tuple[_SystemVerilogModuleData, InterfaceConnection, InterfaceConnection]:
        int_con = adv_des.connections.find_by(lambda c: c.target.io.name == "SCI")
        assert isinstance(int_con, InterfaceConnection)
        ext_con = adv_des.connections.find_by(
            lambda c: c.target.io.name == "externally_controlled_SCI"
        )
        assert isinstance(ext_con, InterfaceConnection)

        svdb.parse_connection(int_con)
        svdb.parse_connection(ext_con)
        svdb.parse_partial_conns()

        return svdb, int_con, ext_con

    def test_intf_independent_signals(
        self,
        svdb_and_cons: tuple[_SystemVerilogModuleData, InterfaceConnection, InterfaceConnection],
    ):
        svdb, int_con, ext_con = svdb_and_cons

        # internal part
        cs, ct = int_con.source, int_con.target
        assert cs.instance is not None and ct.instance is not None
        intf_name = f"{cs.instance.name}__{cs.io.name}__{ct.instance.name}__{ct.io.name}"
        assert svdb.intf_decls == {intf_name: int_con.source}
        assert svdb.port_maps[cs.instance._id][cs.io.name] == intf_name
        assert svdb.port_maps[ct.instance._id][ct.io.name] == intf_name

        # external part
        assert ext_con.target.instance is not None
        assert (
            svdb.port_maps[ext_con.target.instance._id][ext_con.target.io.name]
            == ext_con.source.io.name
        )

    def test_intf_sliced_signals(
        self,
        svdb_and_cons: tuple[_SystemVerilogModuleData, InterfaceConnection, InterfaceConnection],
    ):
        svdb, int_con, ext_con = svdb_and_cons

        # internal part
        cs, ct = int_con.source, int_con.target
        assert cs.instance is not None and ct.instance is not None
        intf_name = f"{cs.instance.name}__{cs.io.name}__{ct.instance.name}__{ct.io.name}"
        net_name = f"{ct.instance.name}__sci_control"
        assert svdb.intf_decls == {intf_name: int_con.source}
        assert svdb.nets == {net_name: ct.io.parent.ports.find_by_name_or_error("sci_control").type}
        assert svdb.port_maps[ct.instance._id]["sci_control"] == net_name
        for sig in ("addr", "write", "strb", "ack"):
            assert svdb.assign_map[f"{intf_name}.{sig}"] == f"{net_name}.{sig}"
        assert len(svdb.assign_map) == 6

        # external part
        cs, ct = ext_con.source, ext_con.target
        assert ct.instance is not None and cs.instance is None
        assert svdb.port_maps[ct.instance._id][ct.io.name] == cs.io.name
        assert svdb.port_maps[ct.instance._id]["plain_ack"] == f"{cs.io.name}.ack"
        assert svdb.port_maps[ct.instance._id]["plain_sack"] == f"{cs.io.name}.sack"

    def test_intf_default_value(
        self,
        svdb_and_cons: tuple[_SystemVerilogModuleData, InterfaceConnection, InterfaceConnection],
    ):
        svdb, _, ext_con = svdb_and_cons

        assert ext_con.target.instance is not None
        proc_mod = ext_con.target.instance.module
        esci = proc_mod.interfaces.find_by_name_or_error("externally_controlled_SCI")
        sig = esci.definition.signals.find_by_name_or_error("wdata")
        assert sig.default is not None
        slice = ReferencedPort.external(proc_mod.ports.find_by_name_or_error("plain_wdata"))
        assert esci.signals[sig._id] == slice
        assert svdb.port_maps[ext_con.target.instance._id][slice.io.name] == sig.default.value

    def test_intf_both_external(self, svdb: _SystemVerilogModuleData, adv_des: Module):
        conn = adv_des.connections.find_by(
            lambda c: isinstance(c, InterfaceConnection)
            and c.target.is_external
            and c.source.is_external
        )
        assert isinstance(conn, InterfaceConnection)

        svdb.handle_intf_con(conn)

        for sig in conn.source.io.definition.signals:
            src = f"{sv_varname(conn.source.io.name)}.{sv_varname(sig.name)}"
            trg = f"{sv_varname(conn.target.io.name)}.{sv_varname(sig.name)}"
            if sig.modes[conn.source.io.mode].direction is PortDirection.IN:
                assert svdb.assign_map[trg] == src
            else:
                assert svdb.assign_map[src] == trg

    def test_intf_sliced_external_to_independent_signal_conn(
        self, svdb: _SystemVerilogModuleData, adv_des: Module
    ):
        """Verify that interface signals realized by external ports connected
        to independent interface signals get serialized into the assign map correctly"""

        IN_PORT = "sci_ctrl_dbg_in"
        OUT_PORT = "sci_ctrl_dbg_out"
        IN_SIG = "dbg_in"
        OUT_SIG = "dbg_out"

        conn = adv_des.connections.find_by(
            lambda c: isinstance(c, InterfaceConnection) and c.source.io.name == "SCI_ctrl"
        )
        assert isinstance(conn, InterfaceConnection)

        # make sure these signals are actually sliced in the source
        # and independent in the target
        for side, should_be_sliced in [(conn.source, True), (conn.target, False)]:
            for sig in [IN_SIG, OUT_SIG]:
                realization = side.io.signals[
                    side.io.definition.signals.find_by_name_or_error(sig)._id
                ]
                if should_be_sliced:
                    assert isinstance(realization, ReferencedPort)
                else:
                    assert realization is None

        svdb.parse_connection(conn)
        svdb.parse_partial_conns()

        # verify that the generated assignments are:
        # assign intf.IN_SIG = IN_PORT;
        # assign OUT_PORT = intf.OUT_SIG;
        assert svdb.assign_map == {
            f"{conn.source.io.name}.{IN_SIG}": IN_PORT,
            OUT_PORT: f"{conn.source.io.name}.{OUT_SIG}",
        }

    def test_plain_inv_port_conn(self, svdb: _SystemVerilogModuleData, inv_des: Module):
        conn = inv_des.connections.find_by(
            lambda c: isinstance(c, PortConnection) and c.source.io.name == "rstout"
        )
        assert isinstance(conn, PortConnection)

        svdb.parse_connection(conn)
        svdb.parse_partial_conns()

        assert conn.target.instance is not None
        assert svdb.port_maps == {
            conn.target.instance._id: {"enable": f"~crg.{sv_varname('rstout')}"}
        }

    def test_external_inv_port_conn(self, svdb: _SystemVerilogModuleData, inv_des: Module):
        ext_conn = inv_des.connections.find_by(
            lambda c: isinstance(c, PortConnection) and c.source.io.name == "val"
        )
        assert isinstance(ext_conn, PortConnection)

        svdb.parse_connection(ext_conn)
        svdb.parse_partial_conns()

        assert ext_conn.target.instance is not None
        assert svdb.port_maps == {ext_conn.target.instance._id: {"b": f"~{sv_varname('val')}"}}


class TestSystemVerilogBackend:
    def test_interface_parameters_with_flattened_external(self, interface_parameter_data: Path):
        design = ModuleDescriptionFrontend().parse_file(interface_parameter_data / "external.yaml")
        design.interfaces[0].flatten()

        backend = SystemVerilogBackend(mod_stubs=True)
        [output] = backend.serialize(backend.represent(design), combine=True)
        compilation = Compilation()
        compilation.addSyntaxTree(SyntaxTree.fromText(output.content))
        assert not [
            diagnostic for diagnostic in compilation.getAllDiagnostics() if diagnostic.isError()
        ]

    def test_external_structure_is_omitted_from_stubs(self):
        leaf = Module(id=Identifier(name="leaf"))
        available = Module(
            id=Identifier(name="available"),
            components=[ModuleInstance(name="u", module=leaf)],
        )

        output = SystemVerilogBackend(mod_stubs=True, desc_comms=False).represent(available)
        assert {item.name for item in output.modules} == {"available", "leaf"}
        stub = next(item for item in output.modules if item.name == "available")
        assert "leaf" not in stub.content
        assert len(available.components) == 1

    def test_multidimensional_port_from_yaml(self):
        design_yaml = """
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
structure:
  ips: {}
  connections:
    ports: {}
    interfaces: {}
"""

        design = ModuleDescriptionFrontend().parse_str(design_yaml)
        backend = SystemVerilogBackend(desc_comms=False)
        [output] = backend.serialize(backend.represent(design), combine=True)

        assert (
            "module top (\n    input logic [1:0][7:0][3:0] in_arr\n);\n\nendmodule\n"
            == output.content
        )

    def test_repr_empty_package(self):
        back = SystemVerilogBackend(desc_comms=False)

        assert back.represent_package("packpack", {}).content == "package packpack;\nendpackage\n"

    def test_repr_package(self):
        back = SystemVerilogBackend(desc_comms=False)

        assert adv_top.implementation is Implementation.GENERATED
        cow = (
            adv_top.components.find_by_name_or_error("proc")
            .module.ports.find_by_name_or_error("cows")
            .type
        )
        strs = adv_top.ports.find_by_name_or_error("char_streams").type
        assert isinstance(cow, BitStruct) and isinstance(strs, BitStruct)
        assert cow.name is not None and strs.name is not None

        out = back.represent_package(
            "advanced_top_pkg",
            {
                strs.name: strs,
                cow.name: cow,
            },
        ).content

        assert (
            out
            == """package advanced_top_pkg;
    typedef struct packed {
        logic [7:0] enc;
        logic [31:0] length;
    } cow_struct;

    typedef struct packed {
        logic [63:0][7:0] a_stream;
        logic [63:0][7:0] b_stream;
        enum {
            SIMPLE = 83,
            COMPLEX = 84,
            WHOLEHEARTED = 85
        } transfer_mode;
    } stream_struct;

endpackage
"""
        )

    def test_repr_intf(self):
        back = SystemVerilogBackend(desc_comms=False)

        assert intf_top.implementation is Implementation.GENERATED
        comp = intf_top.components.find_by_name_or_error("receiver").module.interfaces[0]
        out = back.represent_interface(comp.definition).content

        assert (
            out
            == """interface AXI_4_Stream;

  logic TVALID;
  logic TREADY;
  logic TDATA;
  logic TKEEP;

  modport manager(
    output TVALID, TDATA, TKEEP,
    input TREADY
  );

  modport subordinate(
    input TVALID, TDATA, TKEEP,
    output TREADY
  );

endinterface
"""
        )

    def test_combined_repr(self):
        back = SystemVerilogBackend(desc_comms=False)
        out = back.represent(adv_top)

        assert out.base_name == adv_top.id.name
        assert out.package is not None
        assert out.interfaces == [
            back.represent_interface(adv_top.interfaces[0].definition, out.package.name)
        ]
        assert len(out.modules) == 1
        assert len([*back.serialize(out, combine=True)]) == 1
        assert len([*back.serialize(out)]) == 3

    def test_external_interface_definition_not_emitted(self):
        top = copy.deepcopy(adv_top)
        top.interfaces[0].definition.implementation = Implementation.EXTERNAL

        out = SystemVerilogBackend(desc_comms=False).represent(top)

        assert out.interfaces == []

    @pytest.mark.parametrize(
        ["module", "expected_err_count"],
        (
            (simp_top, 0),
            (hier_top, 0),
            (intf_top, 0),
            (intr_top, 0),
            (adv_top, 0),
            (soc_top, 0),
            (axi_soc_top, 34),  # Dependencies needed by axi interconnect will create these errors
        ),
    )
    def test_generated_syntax(self, module: Module, expected_err_count: int):
        back = SystemVerilogBackend(all_pins=True, desc_comms=True, mod_stubs=True)
        [out] = back.serialize(back.represent(module), combine=True)

        srcman = SourceManager()
        tree = SyntaxTree.fromText(out.content, srcman, name=out.filename)
        deng = DiagnosticEngine(srcman)
        comp = Compilation()
        comp.addSyntaxTree(tree)
        ediags = [d for d in comp.getAllDiagnostics() if d.isError()]
        pretty_diags = deng.reportAll(srcman, ediags)

        if len(ediags) != expected_err_count:
            raise SlangDiagnosticErrors(pretty_diags)

    def test_unimplemented_generator(self):
        class UnImplementedGeneratorInterconnect(Interconnect):
            pass

        ports = [
            Port(name="clk", direction=PortDirection.IN),
            Port(name="rst", direction=PortDirection.IN),
        ]
        module = Module(
            id=Identifier(name=""),
            ports=ports,
            implementation=Implementation.GENERATED,
            interconnects=[
                UnImplementedGeneratorInterconnect(
                    name="UnImplementedGeneratorInterconnect",
                    clock=ReferencedPort(io=ports[0]),
                    reset=ReferencedPort(io=ports[1]),
                    params=InterconnectParams(),
                )
            ],
        )
        backend = SystemVerilogBackend()
        with pytest.raises(GeneratorNotImplementedError):
            backend.represent(module)

    def test_declarations_sorted(self):
        backend = SystemVerilogBackend(desc_comms=False)
        [out] = backend.serialize(backend.represent(adv_top), combine=True)
        # Top module only
        top = out.content.split("module advanced_top")[1].split("endmodule")[0]

        nets = re.findall(r"^(?:  logic .*|\} )(\w+);$", top, re.M)
        assigns = re.findall(r"^  assign (\S+) =", top, re.M)
        assert len(nets) > 1 and len(assigns) > 1
        assert nets == sorted(nets)
        assert assigns == sorted(assigns)

    def test_external_interconnect_names_stable(self):
        backend = SystemVerilogBackend(desc_comms=False)
        [out] = backend.serialize(backend.represent(intr_top), combine=True)

        assert "ext_manager__ack" in out.content
        assert not re.search(r"\bid_\d+_", out.content)
        assert "(* src =" not in out.content

    def test_interconnect_name_clash(self):
        top = copy.deepcopy(intr_top)
        assert top.implementation is Implementation.GENERATED
        [interconnect] = top.interconnects
        external = next(
            reference.resolve().io
            for reference in interconnect.managers
            if reference.resolve().instance is None
        )
        external.name = "dsp_bus"  # Conflicts with instance `dsp`, interface `bus`.

        with pytest.raises(InterconnectGenerationError, match="dsp_bus"):
            SystemVerilogBackend(desc_comms=False).represent(top)

    def test_default_port_value(self):
        bv = Bits(dimensions=[Dimensions(upper=ElaboratableValue(3))])
        inner_ports = [
            Port(
                name="foo",
                type=bv,
                direction=PortDirection.IN,
                default_value=ElaboratableValue("3"),
            ),
            Port(
                name="bar",
                type=bv,
                direction=PortDirection.IN,
                default_value=ElaboratableValue("4"),
            ),
            Port(
                name="baz",
                type=bv,
                direction=PortDirection.IN,
                default_value=ElaboratableValue("4"),
            ),
            Port(name="qux", type=bv, direction=PortDirection.IN),
        ]
        inner_module = Module(
            id=Identifier(name="inner"),
            ports=inner_ports,
            implementation=Implementation.GENERATED,
        )
        inner_inst = ModuleInstance(name="xinner", module=inner_module)

        outer_ports = [
            Port(
                name="foo",
                type=bv,
                direction=PortDirection.IN,
                default_value=ElaboratableValue("3"),
            ),
            Port(
                name="bar",
                type=bv,
                direction=PortDirection.IN,
                default_value=ElaboratableValue("4"),
            ),
        ]
        outer_module = Module(
            id=Identifier(name="outer"),
            ports=outer_ports,
            implementation=Implementation.GENERATED,
            components=[inner_inst],
            connections=[
                ConstantConnection(
                    ElaboratableValue("5"),
                    ReferencedPort(io=inner_ports[0], instance=inner_inst),
                ),
                ConstantConnection(
                    ElaboratableValue("6"),
                    ReferencedPort(io=inner_ports[3], instance=inner_inst),
                ),
                PortConnection(
                    ReferencedPort.external(outer_ports[0]),
                    ReferencedPort(io=inner_ports[2], instance=inner_inst),
                ),
            ],
        )

        backend = SystemVerilogBackend(desc_comms=False)
        out = backend.represent(outer_module)
        [out] = backend.serialize(out, combine=True)

        assert (
            out.content
            == """module outer (
    input logic [3:0] foo,
    input logic [3:0] bar
);

  inner xinner (
    .bar(4),
    .baz(foo),
    .foo(5),
    .qux(6)
  );

endmodule

module inner (
    input logic [3:0] foo,
    input logic [3:0] bar,
    input logic [3:0] baz,
    input logic [3:0] qux
);

endmodule
"""
        )

    def test_hierarchical_interconnect(self):
        inner_ports = [
            Port(name="clk", direction=PortDirection.IN),
            Port(name="rst", direction=PortDirection.IN),
        ]
        inner_module = Module(
            id=Identifier(name="inner"),
            ports=inner_ports,
            implementation=Implementation.GENERATED,
            interconnects=[
                WishboneInterconnect(
                    name="my_wb_interconnect_name",
                    clock=ReferencedPort(io=inner_ports[0]),
                    reset=ReferencedPort(io=inner_ports[1]),
                    params=WishboneRRParams(
                        data_width=ElaboratableValue(32),
                        addr_width=ElaboratableValue(30),
                        granularity=8,
                        features=[],
                    ),
                ),
            ],
        )
        inner_inst = ModuleInstance(name="inner", module=inner_module)
        outer_module = Module(
            id=Identifier(name="outer"),
            implementation=Implementation.GENERATED,
            components=[inner_inst],
        )

        backend = SystemVerilogBackend(desc_comms=False)
        out = backend.represent(outer_module)

        assert len(out.modules) == 3

        assert out.modules[0].name == "outer"
        assert out.modules[1].name == "inner"
        assert out.modules[2].name == "interconnect_my_wb_interconnect_name"

        assert (
            out.modules[1].content
            == """module inner (
    input logic clk,
    input logic rst
);

  interconnect_my_wb_interconnect_name my_wb_interconnect_name (
  );

endmodule
"""
        )

    def test_instance_parameter_name_order(self):
        zebra = Parameter(name="ZEBRA")
        alpha = Parameter(name="ALPHA")
        middle = Parameter(name="MIDDLE")
        device = Module(
            id=Identifier(name="parameter_order_device"),
            parameters=[zebra, alpha, middle],
        )
        instance = ModuleInstance(
            name="device",
            module=device,
            parameters={
                middle._id: ElaboratableValue(30),
                zebra._id: ElaboratableValue(10),
                alpha._id: ElaboratableValue(20),
            },
        )
        top = Module(
            id=Identifier(name="parameter_order_top"),
            implementation=Implementation.GENERATED,
            components=[instance],
        )

        output = SystemVerilogBackend(desc_comms=False).represent(top)
        content = next(mod.content for mod in output.modules if mod.name == "parameter_order_top")
        parameters = content.split("  parameter_order_device #(\n", 1)[1].split("  ) device (", 1)[
            0
        ]
        assert [line.strip() for line in parameters.splitlines() if line.strip()] == [
            ".ALPHA(20),",
            ".MIDDLE(30),",
            ".ZEBRA(10)",
        ]

    def test_port_order(self):
        expected_ports = [
            "first_r_port_had_funny_name",
            "clk",
            "first_awaddr",
            "first_awready",
            "first_awvalid",
            "first_wdata",
            "second_awaddr",
            "second_awready",
            "second_awvalid",
            "second_wdata",
        ]
        assert [port.name for port in axi_wb_uart_top.ports] != expected_ports

        backend = SystemVerilogBackend(desc_comms=False)
        output = backend.represent(axi_wb_uart_top)
        content = next(mod.content for mod in output.modules if mod.name == "port_order_top")

        declarations = content.split("\n);", 1)[0].splitlines()[1:]
        assert [line.rstrip(",").split()[-1] for line in declarations] == expected_ports

        connections = content.split("  port_order_device device (", 1)[1].split("\n  );", 1)[0]
        assert [
            line.strip().split("(")[0] for line in connections.splitlines() if line.strip()
        ] == [f".{name}" for name in ["clk", "first_r_port_had_funny_name", *expected_ports[2:]]]

    def test_module_complex_parameter(self):
        child_module = Module(
            id=Identifier(name="simply_complex_module"),
            parameters=[
                Parameter(name="Param1"),
                const_param := Parameter(name="ConstParameter"),
                arb_param := Parameter(name="ArbParameter"),
            ],
        )

        top = Module(id=Identifier(name="top"), implementation=Implementation.GENERATED)
        top.add_component(
            ModuleInstance(
                name="simply_complex_instance",
                module=child_module,
                parameters={
                    const_param._id: ElaboratableValue(ComplexParameter(value=34, width=230)),
                    arb_param._id: ElaboratableValue(ComplexParameter(width=67, value="Param1")),
                },
            )
        )

        backend = SystemVerilogBackend(desc_comms=False)
        [output] = backend.represent(top).modules
        assert ".ConstParameter(230'd34)" in output.content
        assert ".ArbParameter(67'(Param1))" in output.content
