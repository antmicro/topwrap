# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0
import copy
import json
import re
import subprocess
from itertools import product
from pathlib import Path

import pytest
import yaml
from deepdiff import DeepDiff
from typing_extensions import Optional

from examples.ir_examples.modules import (
    adv_top,
    hier_top,
    intf_top,
    intr_top,
    simp_top,
)
from tests.data.data_ir.inference.ahb_if import ahblite_intf
from tests.tests_ir.kpm_helpers import _compare_designs, _compare_modules
from topwrap import util
from topwrap.backend.kpm.common import Positions
from topwrap.backend.kpm.dataflow import KpmDataflowBackend
from topwrap.backend.kpm.specification import KpmSpecificationBackend
from topwrap.backend.yaml.backend import (
    ModuleDescriptionBackend,
    ModulePositionsBackend,
)
from topwrap.backend.yaml.common.interface_schema import InterfaceDefinitionDescription
from topwrap.backend.yaml.common.module_schema import ModuleDescription, ModulePorts
from topwrap.backend.yaml.interface import InterfaceDefinitionDescriptionBackend
from topwrap.config import ConfigManager
from topwrap.frontend.kpm.frontend import KpmFrontend
from topwrap.frontend.sv.frontend import SystemVerilogFrontend
from topwrap.frontend.yaml.interface import InterfaceDefinitionDescriptionFrontend
from topwrap.frontend.yaml.module import ModuleDescriptionFrontend
from topwrap.interconnects.wishbone_rr import (
    WishboneInterconnect,
    WishboneRRManagerParams,
    WishboneRRParams,
    WishboneRRSubordinateParams,
)
from topwrap.model.config import ConfigDescription
from topwrap.model.connections import (
    Clock,
    Port,
    PortDirection,
    ReferencedInterface,
    ReferencedPort,
    Reset,
    ResetPolarity,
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
)
from topwrap.model.interface import (
    Interface,
    InterfaceDefinition,
    InterfaceMode,
    InterfaceSignal,
    InterfaceSignalConfiguration,
)
from topwrap.model.memory_map import MemoryMap, MemoryMapSubordinate
from topwrap.model.misc import (
    ElaboratableValue,
    ExtensionData,
    FileReference,
    Identifier,
    Parameter,
)
from topwrap.model.module import Implementation, Module, ModuleInstance
from topwrap.plugin.pipeline import BuildPipeline
from topwrap.resource_field import (
    FileReferenceHandler,
    GitReferenceHandler,
    RepoReferenceHandler,
    ResourceReferenceHandler,
    UriReferenceHandler,
    YamlCommonSchemes,
)


def get_intf_def_by_id_or_error(id: Identifier) -> InterfaceDefinition:
    rsc = util.get_interface_by_id(id)
    if rsc is None:
        raise ValueError(f"No such interface: {id}")
    return rsc.definition


class TestModuleDescriptionBackend:
    def test_parameter_width_and_struct_default_survive_roundtrip(self):
        from topwrap.backend.yaml.common.types import ComplexParameter

        original = ModuleDescriptionFrontend().parse_str("""
id: example.org:test:values:1.0
implementation: external
parameters:
  MASK: {value: 3, width: 8}
types:
  request: {members: [{name: valid, type: [0, 0]}]}
signals:
  in: [{name: req, type: request, default: "'0"}]
""")
        output = ModuleDescriptionBackend().represent(original).description
        restored = ModuleDescriptionFrontend().parse_str(output.to_yaml())
        assert restored.parameters[0].default_value.raw == ComplexParameter(value=3, width=8)
        assert restored.ports[0].default_value.value == "'0"

    @pytest.mark.parametrize("top", [simp_top, intf_top, intr_top, hier_top, adv_top])
    def test_ir_examples(self, top: Module):
        backend = ModuleDescriptionBackend(include_structure=False)

        out = backend.represent(top)
        [out] = backend.serialize(out)

        # intr_top and adv_top output YAMLs cannot be parsed using the frontend:
        # intr_top uses a custom Wishbone definition, not the one coming from the repo
        # adv_top uses a custom fake interface with no definition in the repo
        if top not in [intr_top, adv_top]:
            frontend = ModuleDescriptionFrontend()
            mod = frontend.parse_str(out.content)

            golden = copy.deepcopy(top)
            golden.implementation = Implementation.EXTERNAL

            _compare_modules(golden, mod)

    def test_extensions(self):
        top = Module(
            id=Identifier("top"),
            extensions=[
                ExtensionData(name="key0", data=123),
                ExtensionData(name="key1", data="text"),
                ExtensionData(name="key2", data=[1, 2, 3]),
                ExtensionData(name="key3", data={"subkey1": 123}),
            ],
        )

        backend = ModuleDescriptionBackend()

        out = backend.represent(top)
        [out] = backend.serialize(out)

        frontend = ModuleDescriptionFrontend()
        mod = frontend.parse_str(out.content)

        _compare_modules(top, mod)

    def test_generated_extensions_are_preserved(self):
        top = Module(
            id=Identifier("top"),
            implementation=Implementation.GENERATED,
            extensions=[ExtensionData(name="plugin", data={"foo": 1})],
        )

        assert ModuleDescriptionBackend().represent(top).description.extensions == {
            "plugin": {"foo": 1}
        }

    def test_independent_signals(self):
        wishbone = get_intf_def_by_id_or_error(Identifier("wishbone"))

        extp = [
            Port(name="i_wb_stall", direction=PortDirection.IN),
            Port(name="i_wb_err", direction=PortDirection.IN),
        ]
        exti = [
            Interface(
                name="ext_manager",
                mode=InterfaceMode.MANAGER,
                definition=wishbone,
                signals={
                    wishbone.signals.find_by_name_or_error("stall")._id: ReferencedPort.external(
                        extp[0]
                    ),
                    wishbone.signals.find_by_name_or_error("err")._id: ReferencedPort.external(
                        extp[1]
                    ),
                    wishbone.signals.find_by_name_or_error("cyc")._id: None,
                    wishbone.signals.find_by_name_or_error("ack")._id: None,
                },
            )
        ]
        top = Module(
            id=Identifier(name="top"),
            ports=extp,
            interfaces=exti,
        )

        backend = ModuleDescriptionBackend()

        out = backend.represent(top)
        [out] = backend.serialize(out)

        frontend = ModuleDescriptionFrontend()
        mod = frontend.parse_str(out.content)

        _compare_modules(top, mod)

        intf = mod.interfaces.find_by_name_or_error("ext_manager")
        for sig in ("stall", "err"):
            assert wishbone.signals.find_by_name_or_error(sig) in intf.sliced_signals
        for sig in ("cyc", "ack"):
            assert wishbone.signals.find_by_name_or_error(sig) in intf.independent_signals

    def test_sv_intf(self):
        frontend = SystemVerilogFrontend()

        intf = """
        interface my_intf();
            logic foo;
            logic bar;

            modport manager(input foo, output bar);
            modport subordinate(output foo, input bar);
        endinterface
        """

        src1 = """
        module foo(my_intf.manager mgr);
        endmodule
        """

        src2 = """
        module bar(my_intf.subordinate sub);
        endmodule
        """

        [module1] = frontend.parse_str([intf, src1]).modules
        [module2] = frontend.parse_str([intf, src2]).modules

        backend = ModuleDescriptionBackend()

        out1 = backend.represent(module1)
        [out1] = backend.serialize(out1)
        tree1 = yaml.safe_load(out1.content)

        out2 = backend.represent(module2)
        [out2] = backend.serialize(out2)
        tree2 = yaml.safe_load(out2.content)

        assert tree1 == {
            "implementation": "external",
            "interfaces": {
                "mgr": {
                    "mode": "manager",
                    "signals": {"in": {"foo": None}, "out": {"bar": None}},
                    "type": {
                        "name": "my_intf",
                        "vendor": "vendor",
                        "library": "libdefault",
                        "version": "0.1",
                    },
                }
            },
            "id": {"name": "foo", "library": "libdefault", "vendor": "vendor", "version": "0.1"},
        }

        assert tree2 == {
            "implementation": "external",
            "interfaces": {
                "sub": {
                    "mode": "subordinate",
                    "signals": {"out": {"foo": None}, "in": {"bar": None}},
                    "type": {
                        "name": "my_intf",
                        "vendor": "vendor",
                        "library": "libdefault",
                        "version": "0.1",
                    },
                }
            },
            "id": {"name": "bar", "library": "libdefault", "vendor": "vendor", "version": "0.1"},
        }

    def test_complex_port(self):
        ty = Bits(dimensions=[Dimensions(upper=ElaboratableValue(7))])

        ports = [
            Port(
                name="foo", direction=PortDirection.IN, type=ty, default_value=ElaboratableValue(4)
            ),
        ]
        top = Module(
            id=Identifier(name="top"),
            ports=ports,
        )

        backend = ModuleDescriptionBackend()

        out = backend.represent(top)
        [out] = backend.serialize(out)
        tree = yaml.safe_load(out.content)

        assert tree == {
            "implementation": "external",
            "id": {"name": "top", "library": "libdefault", "vendor": "vendor", "version": "0.1"},
            "signals": {
                "in": [
                    {
                        "name": "foo",
                        "bound": ["7", "0"],
                        "default": "4",
                    },
                ],
            },
        }

    def test_multidimensional_port(self):
        ty = Bits(
            dimensions=[
                Dimensions(upper=ElaboratableValue(1), lower=ElaboratableValue(0)),
                Dimensions(upper=ElaboratableValue(7), lower=ElaboratableValue(0)),
            ]
        )

        top = Module(
            id=Identifier(name="top"),
            ports=[
                Port(
                    name="foo",
                    direction=PortDirection.IN,
                    type=ty,
                    default_value=ElaboratableValue(4),
                ),
            ],
        )

        backend = ModuleDescriptionBackend()

        out = backend.represent(top)
        [out] = backend.serialize(out)
        tree = yaml.safe_load(out.content)

        assert tree == {
            "implementation": "external",
            "id": {"name": "top", "library": "libdefault", "vendor": "vendor", "version": "0.1"},
            "signals": {
                "in": [
                    {
                        "name": "foo",
                        "bound": [["1", "0"], ["7", "0"]],
                        "default": "4",
                    },
                ],
            },
        }

        frontend = ModuleDescriptionFrontend()
        mod = frontend.parse_str(out.content)
        _compare_modules(top, mod)

    def test_parameters(self):
        mod = Module(
            id=Identifier(name="top"),
            parameters=[
                Parameter(name="foo", default_value=ElaboratableValue("32")),
                Parameter(name="bar"),
            ],
        )

        backend = ModuleDescriptionBackend()

        out = backend.represent(mod)
        [out] = backend.serialize(out)
        tree = yaml.safe_load(out.content)

        assert tree == {
            "implementation": "external",
            "id": {"name": "top", "library": "libdefault", "vendor": "vendor", "version": "0.1"},
            "parameters": {
                "foo": "32",
                "bar": None,
            },
        }

    def test_clocks(self):
        port1 = Port(name="clk_in_1", direction=PortDirection.IN)
        port2 = Port(name="clk_2", direction=PortDirection.IN)
        mod = Module(
            id=Identifier(name="clock_test"),
            clocks=[Clock(name="clk_1", clock=port1), Clock(name="second_clk", clock=port2)],
        )

        backend = ModuleDescriptionBackend()
        out = backend.represent(mod)
        [out] = backend.serialize(out)
        tree = yaml.safe_load(out.content)

        assert tree == {
            "implementation": "external",
            "id": {
                "name": "clock_test",
                "library": "libdefault",
                "vendor": "vendor",
                "version": "0.1",
            },
            "clocks": {"clk_1": {"signal": "clk_in_1"}, "second_clk": {"signal": "clk_2"}},
        }

    def test_resets(self):
        port1 = Port(name="clk_in_1", direction=PortDirection.IN)
        port2 = Port(name="clk_2", direction=PortDirection.IN)
        port3 = Port(name="my_rst_in", direction=PortDirection.IN)
        port4 = Port(name="act_high", direction=PortDirection.IN)
        mod = Module(
            id=Identifier(name="clock_test"),
            clocks=[Clock(name="clk_1", clock=port1), Clock(name="second_clk", clock=port2)],
        )

        rst1 = Reset(name="low_rst", reset=port3, polarity=ResetPolarity.ACTIVE_LOW)
        rst2 = Reset(
            name="high_rst",
            reset=port4,
            polarity=ResetPolarity.ACTIVE_HIGH,
            synchronous_to=mod.clocks[0],
        )
        mod.add_reset(rst1)
        mod.add_reset(rst2)

        backend = ModuleDescriptionBackend()
        out = backend.represent(mod)
        [out] = backend.serialize(out)
        tree = yaml.safe_load(out.content)

        assert tree == {
            "implementation": "external",
            "id": {
                "name": "clock_test",
                "library": "libdefault",
                "vendor": "vendor",
                "version": "0.1",
            },
            "clocks": {"clk_1": {"signal": "clk_in_1"}, "second_clk": {"signal": "clk_2"}},
            "resets": {
                "low_rst": {
                    "signal": "my_rst_in",
                    "polarity": "active low",
                },
                "high_rst": {
                    "signal": "act_high",
                    "polarity": "active high",
                    "synchronous_to": "clk_1",
                },
            },
        }

    def test_struct_port(self):
        ty = BitStruct(
            name="some_type",
            fields=[
                StructField(
                    name="some_field",
                    type=Bit(),
                ),
            ],
        )

        ports = [
            Port(name="foo", direction=PortDirection.IN, type=ty),
        ]
        top = Module(
            id=Identifier(name="top"),
            ports=ports,
        )

        backend = ModuleDescriptionBackend()

        out = backend.represent(top)
        [out] = backend.serialize(out)
        tree = yaml.safe_load(out.content)

        assert tree == {
            "implementation": "external",
            "id": {"name": "top", "library": "libdefault", "vendor": "vendor", "version": "0.1"},
            "signals": {
                "in": [
                    {
                        "name": "foo",
                        "type": "some_type",
                    },
                ],
            },
            "types": {
                "some_type": {
                    "members": [
                        {
                            "name": "some_field",
                            "type": [0, 0],
                        },
                    ],
                },
            },
        }

    def test_anonymous_struct_port(self):
        ty = BitStruct(fields=[StructField(name="some_field", type=Bit())])
        top = Module(
            id=Identifier(name="top"),
            ports=[Port(name="foo", direction=PortDirection.IN, type=ty)],
        )

        backend = ModuleDescriptionBackend()
        [out] = backend.serialize(backend.represent(top))
        tree = yaml.safe_load(out.content)

        assert tree["signals"]["in"] == [{"name": "foo", "type": "tw_anon_type_foo"}]
        assert list(tree["types"]) == ["tw_anon_type_foo"]

    def test_intf_signal_path(self):
        wishbone = get_intf_def_by_id_or_error(Identifier("wishbone"))

        field_ty = Bits(dimensions=[Dimensions(upper=ElaboratableValue(7))])
        ty = BitStruct(
            name="some_type",
            fields=[
                StructField(
                    name="some_field",
                    type=field_ty,
                ),
            ],
        )

        ports = [
            Port(name="foo", direction=PortDirection.IN, type=ty),
        ]
        intfs = [
            Interface(
                name="ext_manager",
                mode=InterfaceMode.MANAGER,
                definition=wishbone,
                signals={
                    wishbone.signals.find_by_name_or_error("stall")._id: ReferencedPort.external(
                        ports[0],
                        select=LogicSelect(
                            logic=Bit(),
                            ops=[
                                LogicFieldSelect(
                                    field=ty.fields[0],
                                ),
                                LogicBitSelect(
                                    slice=Dimensions(),
                                ),
                            ],
                        ),
                    ),
                },
            ),
        ]
        top = Module(
            id=Identifier(name="top"),
            ports=ports,
            interfaces=intfs,
        )

        backend = ModuleDescriptionBackend()

        out = backend.represent(top)
        [out] = backend.serialize(out)
        tree = yaml.safe_load(out.content)

        assert tree == {
            "implementation": "external",
            "id": {"name": "top", "library": "libdefault", "vendor": "vendor", "version": "0.1"},
            "signals": {
                "in": [
                    {
                        "name": "foo",
                        "type": "some_type",
                    },
                ],
            },
            "types": {
                "some_type": {
                    "members": [
                        {
                            "name": "some_field",
                            "type": ["7", "0"],
                        },
                    ],
                },
            },
            "interfaces": {
                "ext_manager": {
                    "type": {
                        "vendor": "antmicro.com",
                        "library": "topwrap-interfaces",
                        "name": "wishbone",
                        "version": "0.1",
                    },
                    "mode": "manager",
                    "signals": {
                        "in": {
                            "stall": {
                                "path": "foo.some_field[0]",
                            },
                        },
                    },
                },
            },
        }


class TestStructuredModuleBackend:
    @pytest.mark.parametrize(
        "src",
        [
            Path("examples/constant/project.yaml"),
            Path("examples/hierarchy/project.yaml"),
            Path("examples/hdmi/project.yaml"),
            Path("examples/pwm/project.yaml"),
            Path("examples/ir_examples/inverted/project.yaml"),
            Path("examples/ir_examples/clocks/project.yaml"),
            Path("examples/ir_examples/interconnect/project.yaml"),
            Path("examples/ir_examples/interface/project.yaml"),
            Path("examples/ir_examples/simple/project.yaml"),
        ],
    )
    def test_examples(self, src: Path):
        front = ModuleDescriptionFrontend()
        back = ModuleDescriptionBackend()

        orig_des = front.parse_file(src)

        out = back.represent(orig_des)
        [out] = back.serialize(out)

        new_des = front.parse_str(out.content)

        _compare_modules(orig_des, new_des)

    def test_extensions(self):
        top = Module(
            id=Identifier("top"),
            implementation=Implementation.GENERATED,
            extensions=[
                ExtensionData(name="key0", data=123),
                ExtensionData(name="key1", data="text"),
                ExtensionData(name="key2", data=[1, 2, 3]),
                ExtensionData(name="key3", data={"subkey1": 123}),
            ],
        )

        backend = ModuleDescriptionBackend()

        out = backend.represent(top)
        [out] = backend.serialize(out)

        frontend = ModuleDescriptionFrontend()
        design_parsed = frontend.parse_str(out.content)

        _compare_designs(top, design_parsed)

    def test_intr_comp_intfs(self):
        wishbone = get_intf_def_by_id_or_error(Identifier("wishbone"))

        topp = [
            Port(name="clk", direction=PortDirection.IN),
            Port(name="rst", direction=PortDirection.IN),
        ]
        subi = [
            Interface(
                name="ext_mgr",
                mode=InterfaceMode.MANAGER,
                definition=wishbone,
                signals={},
            ),
            Interface(
                name="ext_sub",
                mode=InterfaceMode.SUBORDINATE,
                definition=wishbone,
                signals={},
            ),
        ]
        sub = Module(
            id=Identifier(name="sub"),
            ports=[],
            interfaces=subi,
            refs=[FileReference(Path("/this/does/not/exist"))],
        )
        comp = ModuleInstance(name="sub", module=sub)

        top = Module(
            id=Identifier(name="top"),
            ports=topp,
            implementation=Implementation.GENERATED,
            components=[comp],
            interconnects=[
                WishboneInterconnect(
                    name="",
                    clock=ReferencedPort.external(topp[0]),
                    reset=ReferencedPort.external(topp[1]),
                    params=WishboneRRParams(
                        data_width=ElaboratableValue(32),
                        addr_width=ElaboratableValue(32),
                        granularity=8,
                        features=[],
                    ),
                    managers={
                        ReferencedInterface(
                            io=subi[0], instance=comp
                        )._id: WishboneRRManagerParams(),
                    },
                    subordinates={
                        ReferencedInterface(
                            io=subi[1], instance=comp
                        )._id: WishboneRRSubordinateParams(),
                    },
                )
            ],
        )

        back = ModuleDescriptionBackend()

        out = back.represent(top)
        [out] = back.serialize(out)

    def test_generated_module_from_hdl_stays_inline(self, tmp_path: Path):
        hdl = tmp_path / "sub.sv"
        hdl.write_text("module sub; endmodule\n")
        sub = Module(
            id=Identifier("sub"),
            implementation=Implementation.GENERATED,
            refs=[FileReference(hdl)],
        )
        top = Module(
            id=Identifier("top"),
            implementation=Implementation.GENERATED,
            components=[ModuleInstance(name="u", module=sub)],
        )

        out = ModuleDescriptionBackend().represent(top).description

        assert set(out.structure.ips) == {"u"}
        assert out.structure.ips["u"].module is not None

    def test_config_output(self):
        # Combinations of configuration options
        missing = [True, False]
        force_interface_compliance: list[Optional[bool]] = [None, False, True]
        repositories: list[dict[str, ResourceReferenceHandler]] = [
            {},
            {"a": RepoReferenceHandler("abc", ["def"])},
            {"a": UriReferenceHandler("abc", ["def"])},
            {"a": GitReferenceHandler("abc", ["def"])},
            {"a": FileReferenceHandler("abc", ["def"])},
        ]

        # Check for full coverage
        required_handlers = YamlCommonSchemes.handlers
        assert all(
            any(isinstance(h, req_h) for r in repositories for h in r.values())
            for req_h in required_handlers
        ), "test_config_output does not cover all reference handlers"

        for is_missing, fic, rep in product(missing, force_interface_compliance, repositories):
            cnf = ConfigDescription(fic, rep)

            mod = Module(
                id=Identifier("top"),
                implementation=Implementation.GENERATED,
                config=cnf if not is_missing else None,
            )

            back = ModuleDescriptionBackend()
            out = back.represent(mod)

            out_cnf = out.description.config

            if is_missing:
                assert out_cnf is None

                [out] = back.serialize(out)

                design_yaml = yaml.safe_load(out.content)
                assert isinstance(design_yaml, dict)
                assert "config" not in design_yaml
            else:
                assert out_cnf is not None
                assert out_cnf.force_interface_compliance == fic
                assert out_cnf.repositories == rep

                [out] = back.serialize(out)

                design_yaml = yaml.safe_load(out.content)
                assert isinstance(design_yaml, dict)

                if fic is None and not rep:
                    assert "config" not in design_yaml
                else:
                    assert "config" in design_yaml
                    config_dict = design_yaml["config"]
                    assert isinstance(config_dict, dict)

                    if fic is None:
                        assert "force_interface_compliance" not in config_dict
                    else:
                        assert "force_interface_compliance" in config_dict
                        assert config_dict["force_interface_compliance"] == fic

                    if not rep:
                        assert "repositories" not in config_dict
                    else:
                        assert "repositories" in config_dict
                        repo_dict = config_dict["repositories"]
                        assert isinstance(repo_dict, dict)

                        expected_obj: dict[str, str] = {name: h.to_str() for name, h in rep.items()}
                        assert repo_dict == expected_obj

    def test_multidimensional_top_level_ports_roundtrip(self):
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

        front = ModuleDescriptionFrontend()
        orig_des = front.parse_str(design_yaml)

        back = ModuleDescriptionBackend()
        out = back.represent(orig_des)
        [out] = back.serialize(out)

        new_des = front.parse_str(out.content)

        in_arr = new_des.ports.find_by_name_or_error("in_arr")
        out_vec = new_des.ports.find_by_name_or_error("out_vec")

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

    def test_domains_roundtrip(self):
        modules_paths = [
            Path("examples/ir_examples/domains/cores/sink/reset_sink.yaml"),
            Path("examples/ir_examples/domains/cores/src/src.yaml"),
        ]
        modules = list[Module]()

        # we have to work around like this due to bug #105975
        for mod in modules_paths:
            modules.append(ModuleDescriptionFrontend().parse_file(mod))

        des = ModuleDescriptionFrontend(modules).parse_file(
            Path("examples/ir_examples/domains/top.yaml")
        )

        spec_back = KpmSpecificationBackend.default()
        for mod in modules:
            spec_back.add_module(mod)

        spec = spec_back.build()
        flow_back = KpmDataflowBackend(spec)
        flow_back.represent_module(des)
        spec = flow_back.apply_subgraphs_to_spec(spec)
        dataflow = flow_back.build()

        kpm_front = KpmFrontend(modules)
        out = kpm_front.parse_str([json.dumps(dataflow)])
        top = kpm_front.get_top_module(out.modules)

        back_yaml = ModuleDescriptionBackend()

        out = back_yaml.represent(top)
        [out] = back_yaml.serialize(out)
        des_yaml = out.content

        sections_to_check = ["ips", "connections", "reset_domains", "clock_domains"]
        failed = False
        with open("examples/ir_examples/domains/top.yaml") as file:
            org = yaml.safe_load(file)
            gen = yaml.safe_load(des_yaml)
            for section in sections_to_check:
                frag1 = org.get(section, {})
                frag2 = gen.get(section, {})

                diff = DeepDiff(
                    frag1, frag2, ignore_order=True, exclude_regex_paths=r"root\[.*?\]\['file'\]"
                )
                if diff:
                    print(diff, f"for section {section}")
                    failed = True

        assert not failed

    def test_memory_map_output(self):
        wishbone = get_intf_def_by_id_or_error(Identifier("wishbone"))
        interface = Interface(
            name="interface",
            mode=InterfaceMode.MANAGER,
            definition=wishbone,
            signals={},
        )
        sub = Module(
            id=Identifier(name="sub"),
            ports=[],
            interfaces=[interface],
            refs=[FileReference(Path("/this/does/not/exist"))],
        )
        comp = ModuleInstance(name="sub", module=sub)
        rif = ReferencedInterface(io=interface, instance=comp)
        mm = MemoryMap(
            name="mm",
            map={0x1000000: MemoryMapSubordinate(rif, {"size": ElaboratableValue(0x1000)})},
        )
        top = Module(
            id=Identifier("top"),
            implementation=Implementation.GENERATED,
            components=[comp],
            memory_maps={"mm": mm},
        )

        back = ModuleDescriptionBackend()
        out = back.represent(top)
        [out] = back.serialize(out)
        tree = yaml.safe_load(out.content)

        assert tree["structure"]["memory_maps"] == {
            "mm": {
                "sub": {
                    "interface": {
                        "address": 0x1000000,
                        "params": {"size": "4096"},
                    },
                },
            },
        }


class TestModulePositionsBackend:
    def test_positions(self):
        pos = {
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

        backend = ModulePositionsBackend()
        out = backend.represent("name", pos)
        [out] = backend.serialize(out)

        assert out.filename == "name.kpm_positions.yaml"

        tree = yaml.safe_load(out.content)
        assert tree == {
            "modules": [
                {
                    "id": {
                        "library": "libdefault",
                        "vendor": "vendor",
                        "version": "0.1",
                        "name": "foo",
                    },
                    "components": [
                        {"name": "comp1", "position": [123.0, 456.0]},
                        {"name": "comp2", "position": [21.0, 54.0]},
                    ],
                    "inverters": [
                        {
                            "source": "inp",
                            "target": ["comp1", "outp"],
                            "position": [22.0, 33.0],
                        },
                    ],
                },
                {
                    "id": {
                        "library": "libdefault",
                        "vendor": "vendor",
                        "version": "0.1",
                        "name": "bar",
                    },
                    "externals": [
                        {"name": "a", "position": [1.0, 2.0]},
                    ],
                    "constants": [
                        {"name": "0", "position": [5.0, 4.0]},
                    ],
                    "clock_domains": [
                        {"name": "default", "position": [9.0, 3.0]},
                    ],
                    "reset_domains": [
                        {"name": "default", "position": [9.0, 5.0]},
                    ],
                    "interconnects": [
                        {"name": "intercon1", "position": [10.0, 7.0]},
                    ],
                    "identifier": [-1.0, -1.0],
                },
            ],
        }

    def test_position_field_correct_formatting(self):
        ports = ModulePorts(input={"first_port"}, output={"second_port"}, inout=set())
        des = ModuleDescription(
            id=Identifier("top"), positions="my_position_file.yaml", signals=ports
        )

        data = ModuleDescription.Schema().dump(des)
        str_out = yaml.safe_dump(data)
        assert "..." not in str_out


class TestInterfaceDescriptionBackend:
    def test_interface_parameters_roundtrip(
        self, parameterized_bus_definition: InterfaceDefinition, tmp_path: Path
    ):
        path = tmp_path / "bus.yaml"
        InterfaceDefinitionDescriptionBackend().represent(parameterized_bus_definition).save(path)
        restored = InterfaceDefinitionDescriptionFrontend().parse(
            InterfaceDefinitionDescription.load(path)
        )

        assert {p.name: p.default_value for p in restored.parameters} == {
            "WIDTH": ElaboratableValue(8)
        }
        assert restored.signals[0].type == parameterized_bus_definition.signals[0].type

    @pytest.mark.parametrize("implementation", list(Implementation))
    def test_implementation_roundtrip(
        self, parameterized_bus_definition: InterfaceDefinition, implementation: Implementation
    ):
        definition = copy.deepcopy(parameterized_bus_definition)
        definition.implementation = implementation

        desc = InterfaceDefinitionDescriptionBackend().represent(definition)
        assert ("implementation" in desc.to_dict()) == (implementation is Implementation.EXTERNAL)

        restored = InterfaceDefinitionDescriptionFrontend().parse(desc)
        assert restored.implementation is implementation

    def test_skip_redundant(self):
        intf = InterfaceDefinition(
            id=Identifier(name="basic"),
            signals=[
                InterfaceSignal(
                    name="msu_ok",
                    regexp=re.compile("a"),
                    type=Bit(),
                    modes={
                        InterfaceMode.MANAGER: InterfaceSignalConfiguration(
                            direction=PortDirection.IN, required=False
                        ),
                        InterfaceMode.SUBORDINATE: InterfaceSignalConfiguration(
                            direction=PortDirection.OUT, required=False
                        ),
                        InterfaceMode.UNSPECIFIED: InterfaceSignalConfiguration(
                            direction=PortDirection.IN, required=False
                        ),
                    },
                ),
                InterfaceSignal(
                    name="ms_same_dir",
                    regexp=re.compile("a"),
                    type=Bit(),
                    modes={
                        InterfaceMode.MANAGER: InterfaceSignalConfiguration(
                            direction=PortDirection.IN, required=False
                        ),
                        InterfaceMode.SUBORDINATE: InterfaceSignalConfiguration(
                            direction=PortDirection.IN, required=False
                        ),
                    },
                ),
                InterfaceSignal(
                    name="ms_diff_req",
                    regexp=re.compile("a"),
                    type=Bit(),
                    modes={
                        InterfaceMode.MANAGER: InterfaceSignalConfiguration(
                            direction=PortDirection.IN, required=True
                        ),
                        InterfaceMode.SUBORDINATE: InterfaceSignalConfiguration(
                            direction=PortDirection.OUT, required=False
                        ),
                    },
                ),
                InterfaceSignal(
                    name="mu_diff_dir",
                    regexp=re.compile("a"),
                    type=Bit(),
                    modes={
                        InterfaceMode.MANAGER: InterfaceSignalConfiguration(
                            direction=PortDirection.IN, required=False
                        ),
                        InterfaceMode.SUBORDINATE: InterfaceSignalConfiguration(
                            direction=PortDirection.OUT, required=False
                        ),
                        InterfaceMode.UNSPECIFIED: InterfaceSignalConfiguration(
                            direction=PortDirection.OUT, required=False
                        ),
                    },
                ),
                InterfaceSignal(
                    name="mu_diff_req",
                    regexp=re.compile("a"),
                    type=Bit(),
                    modes={
                        InterfaceMode.MANAGER: InterfaceSignalConfiguration(
                            direction=PortDirection.IN, required=True
                        ),
                        InterfaceMode.SUBORDINATE: InterfaceSignalConfiguration(
                            direction=PortDirection.OUT, required=True
                        ),
                        InterfaceMode.UNSPECIFIED: InterfaceSignalConfiguration(
                            direction=PortDirection.IN, required=False
                        ),
                    },
                ),
                InterfaceSignal(
                    name="msu_dirs",
                    regexp=re.compile("a"),
                    type=Bit(),
                    modes={
                        InterfaceMode.MANAGER: InterfaceSignalConfiguration(
                            direction=PortDirection.IN, required=False
                        ),
                        InterfaceMode.SUBORDINATE: InterfaceSignalConfiguration(
                            direction=PortDirection.IN, required=False
                        ),
                        InterfaceMode.UNSPECIFIED: InterfaceSignalConfiguration(
                            direction=PortDirection.OUT, required=False
                        ),
                    },
                ),
            ],
        )

        backend = InterfaceDefinitionDescriptionBackend()

        repr = backend.represent(intf).to_dict()

        assert repr == {
            "id": {
                "library": "libdefault",
                "name": "basic",
                "vendor": "vendor",
                "version": "0.1",
            },
            "signals": {
                "msu_ok": {
                    "pattern": "a",
                    "modes": {
                        "manager": ("in", "optional"),
                    },
                },
                "ms_same_dir": {
                    "pattern": "a",
                    "modes": {
                        "manager": ("in", "optional"),
                        "subordinate": ("in", "optional"),
                    },
                },
                "ms_diff_req": {
                    "pattern": "a",
                    "modes": {
                        "manager": ("in", "required"),
                        "subordinate": ("out", "optional"),
                    },
                },
                "mu_diff_dir": {
                    "pattern": "a",
                    "modes": {
                        "manager": ("in", "optional"),
                        "unspecified": ("out", "optional"),
                    },
                },
                "mu_diff_req": {
                    "pattern": "a",
                    "modes": {
                        "manager": ("in", "required"),
                        "unspecified": ("in", "optional"),
                    },
                },
                "msu_dirs": {
                    "pattern": "a",
                    "modes": {
                        "manager": ("in", "optional"),
                        "subordinate": ("in", "optional"),
                        "unspecified": ("out", "optional"),
                    },
                },
            },
        }

    def test_ahblite(self):
        backend = InterfaceDefinitionDescriptionBackend()

        repr = backend.represent(ahblite_intf).to_dict()

        assert repr == {
            "id": {
                "name": "AHBLite",
                "library": "libdefault",
                "vendor": "vendor",
                "version": "0.1",
            },
            "signals": {
                "haddr": {
                    "pattern": "haddr",
                    "bound": [("63", "0")],
                    "modes": {
                        "manager": ("out", "required"),
                    },
                },
                "hwdata": {
                    "pattern": "hwdata",
                    "bound": [("31", "0")],
                    "modes": {
                        "manager": ("out", "required"),
                    },
                },
                "hrdata": {
                    "pattern": "hrdata",
                    "bound": [("31", "0")],
                    "modes": {
                        "manager": ("in", "required"),
                    },
                },
                "hsel": {
                    "pattern": "hsel",
                    "modes": {
                        "manager": ("out", "optional"),
                    },
                    "default": "1",
                },
                "hwrite": {
                    "pattern": "hwrite",
                    "modes": {
                        "manager": ("out", "required"),
                    },
                },
                "htrans": {
                    "pattern": "htrans",
                    "modes": {
                        "manager": ("out", "required"),
                    },
                },
                "hsize": {
                    "pattern": "hsize",
                    "bound": [("2", "0")],
                    "modes": {
                        "manager": ("out", "required"),
                    },
                },
                "hresp": {
                    "pattern": "hresp",
                    "modes": {
                        "manager": ("in", "required"),
                    },
                },
                "hready": {
                    "pattern": "hready",
                    "modes": {
                        "manager": ("in", "optional"),
                        "subordinate": ("in", "optional"),
                    },
                },
                "hreadyout": {
                    "pattern": "hreadyout",
                    "modes": {
                        "manager": ("in", "optional"),
                        "subordinate": ("out", "required"),
                    },
                },
            },
        }


class TestYamlDeclarationPipeline:
    @pytest.mark.parametrize(
        ["src", "run_make"],
        [
            (Path("examples/axi_interconnect/project.yaml"), True),
            (Path("examples/constant/project.yaml"), False),
            (Path("examples/design_config/project.yaml"), False),
            (Path("examples/existing_iface/project.yaml"), True),
            (Path("examples/getting_started_demo/project.yaml"), True),
            (Path("examples/hdmi/project.yaml"), False),
            (Path("examples/hierarchy/project.yaml"), False),
            (Path("examples/inout/project.yaml"), True),
            (Path("examples/ipxact/project.yaml"), True),
            (Path("examples/pwm/project.yaml"), False),
            (Path("examples/user_repository/project.yaml"), False),
        ],
    )
    def test_module_declaration_equivalence(
        self, src: Path, run_make: bool, monkeypatch: pytest.MonkeyPatch, example_copy
    ):
        assert src.exists()
        monkeypatch.chdir(example_copy(src.parent))

        if run_make:
            subprocess.run("make", check=True)

        # Reload config for the duration of this test
        monkeypatch.setattr("topwrap.config.config", ConfigManager().load())

        # Need to use pipeline to load config from design file for examples/design_config
        pipeline = BuildPipeline.yaml_declaration_pipeline()
        pipeline.prepare_files([], design_source=Path(src.name))
        pipeline.process()
        ctx = pipeline.ctx

        ip_front = ModuleDescriptionFrontend()
        back = ModuleDescriptionBackend()

        assert ctx.top_module is not None
        orig_mod = ctx.top_module

        out = back.represent(orig_mod)
        [out] = back.serialize(out)

        new_mod = ip_front.parse_str(out.content)
        assert new_mod is not None

        _compare_modules(orig_mod, new_mod, compare_designs=False)
