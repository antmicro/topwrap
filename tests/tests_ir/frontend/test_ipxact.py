# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import glob
import re
from pathlib import Path
from typing import Optional

import pytest
import topwrap_ipxact_parser as ipxact

from tests.tests_ir.frontend.test_ir_examples import TestIrExamples
from topwrap.backend.ipxact.backend import IPXACTBackend
from topwrap.backend.yaml.backend import ModuleDescriptionBackend
from topwrap.backend.yaml.common.types import ComplexParameter
from topwrap.frontend.frontend import FrontendParseException
from topwrap.frontend.ipxact.frontend import IpXactFrontend
from topwrap.model.connections import Port, PortDirection
from topwrap.model.hdl_types import Bit, Bits, Dimensions, LogicBitSelect
from topwrap.model.interface import (
    InterfaceDefinition,
    InterfaceMode,
    InterfaceSignal,
    InterfaceSignalConfiguration,
)
from topwrap.model.misc import ElaboratableValue, Identifier, Parameter
from topwrap.model.module import Implementation, Module, ModuleInstance


@pytest.mark.parametrize("implementation", list(Implementation))
def test_hierarchy_preserves_hdl_implementation(implementation):
    leaf = Module(id=Identifier(name="leaf"))
    top = Module(
        id=Identifier(name="top"),
        implementation=implementation,
        components=[ModuleInstance(name="u", module=leaf)],
    )
    backend = IPXACTBackend()
    sources = [item.content for item in backend.serialize(backend.represent(top))]
    modules = {m.id.name: m for m in IpXactFrontend().parse_str(sources).modules}

    assert modules["top"].implementation is implementation
    assert modules["top"].components[0].module is modules["leaf"]
    assert modules["leaf"].implementation is Implementation.EXTERNAL


@pytest.mark.parametrize("internal", [False, True])
def test_selected_ad_hoc_references_are_rejected(internal):
    select = ipxact.partSelect()
    reference = (
        ipxact.internalPortReferenceType(partSelect=select)
        if internal
        else ipxact.externalPortReference(partSelect=select)
    )
    references = ipxact.portReferencesType(
        internalPortReference=[reference] if internal else [],
        externalPortReference=[] if internal else [reference],
    )
    design = ipxact.design(
        adHocConnections=ipxact.adHocConnections(
            adHocConnection=[ipxact.adHocConnection(portReferences=references)]
        )
    )
    module = Module(id=Identifier("top"))
    with pytest.raises(FrontendParseException, match="Selected port references"):
        IpXactFrontend()._parse_design_adHocConnections(design, module, module)


@pytest.mark.parametrize("implementation", list(Implementation))
def test_parameters_survive_shared_hierarchy(implementation):
    width = Parameter(name="WIDTH", default_value=ElaboratableValue(8))
    leaf = Module(
        id=Identifier(name="leaf"),
        implementation=implementation,
        parameters=[width],
        ports=[
            Port(
                name="data",
                direction=PortDirection.IN,
                type=Bits(dimensions=[Dimensions(upper=ElaboratableValue("WIDTH-1"))]),
            )
        ],
    )
    wrapper = Module(
        id=Identifier(name="wrapper"),
        implementation=Implementation.GENERATED,
        components=[
            ModuleInstance(
                name="nested", module=leaf, parameters={width._id: ElaboratableValue(32)}
            )
        ],
    )
    top = Module(
        id=Identifier(name="top"),
        implementation=Implementation.GENERATED,
        parameters=[Parameter(name="COUNT", default_value=ElaboratableValue(2))],
        components=[
            ModuleInstance(
                name="direct", module=leaf, parameters={width._id: ElaboratableValue(16)}
            ),
            ModuleInstance(name="wrapped", module=wrapper),
        ],
    )
    backend = IPXACTBackend()
    sources = [item.content for item in backend.serialize(backend.represent(top))]
    modules = {m.id.name: m for m in IpXactFrontend().parse_str(sources).modules}
    restored_width = modules["leaf"].parameters.find_by_name_or_error("WIDTH")

    assert modules["top"].parameters[0].default_value.elaborate() == 2
    assert restored_width.default_value.elaborate() == 8
    assert modules["leaf"].ports[0].type.dimensions[0].upper.value == "WIDTH-1"
    for parent, expected in (("top", 16), ("wrapper", 32)):
        instance = modules[parent].components[0]
        assert instance.module is modules["leaf"]
        assert instance.parameters[restored_width._id].elaborate() == expected


@pytest.fixture
def ir_examples_path():
    return Path("examples/ir_examples/")


@pytest.fixture
def data_ir_ipxact_path():
    return Path("tests/data/data_ir/frontend/ipxact")


class TestIpxactIrExamples:
    def test_ir_example(self, ir_examples_path: Path):
        sources = [
            Path(name)
            for name in glob.glob(f"{ir_examples_path}/interface/ipxact/**/*.xml", recursive=True)
        ]
        frontend = IpXactFrontend()
        ir = frontend.parse_files(sources)
        top = None
        for module in ir.modules:
            if module.id.name == "top":
                top = module
                break
        assert top is not None
        assert top.id == Identifier(
            name="top", vendor="antmicro.com", library="interface", version="1.0"
        )
        TestIrExamples.ir_interface(top)

    def test_ir_hierarchical(self, ir_examples_path: Path):
        sources = [
            Path(name)
            for name in glob.glob(
                f"{ir_examples_path}/hierarchical/ipxact/**/*.xml", recursive=True
            )
        ]
        frontend = IpXactFrontend()
        ir = frontend.parse_files(sources)
        top = None
        for module in ir.modules:
            if module.id.name == "top":
                top = module
                break
        assert top is not None
        TestIrExamples.ir_hierarchy(top)

    def test_ir_interconnect(self, ir_examples_path: Path):
        sources = [
            Path(name)
            for name in glob.glob(
                f"{ir_examples_path}/interconnect/ipxact/**/*.xml", recursive=True
            )
        ]
        frontend = IpXactFrontend()
        ir = frontend.parse_files(sources)
        top: Optional[Module] = None
        for module in ir.modules:
            if module.id.name == "top":
                top = module
                break
        assert top is not None
        ext_manager_iface = top.interfaces.find_by_name("ext_manager")
        assert ext_manager_iface is not None
        des = top
        assert des is not None
        connection = des.connections.find_by(
            lambda iface: iface.source.io == ext_manager_iface
            or iface.target.io == ext_manager_iface
        )
        assert connection is not None
        if connection.target.io == ext_manager_iface:
            wb_manager_iface = connection.source
        else:
            wb_manager_iface = connection.target
        assert wb_manager_iface is not None
        assert wb_manager_iface.instance.name == "wishbone_bus"
        assert wb_manager_iface.io.name == "ext_manager_intr_top"
        assert len(des.components) == 4

        wb_iface = ext_manager_iface.definition
        assert len(wb_iface.signals) == 16
        tga_signal = wb_iface.signals.find_by_name("tga")
        assert tga_signal is not None
        assert tga_signal.modes[InterfaceMode.MANAGER].direction == PortDirection.OUT
        assert tga_signal.modes[InterfaceMode.SUBORDINATE].direction == PortDirection.OUT

        clk_signal = wb_iface.signals.find_by_name("clk")
        assert clk_signal is not None
        assert clk_signal.modes[InterfaceMode.UNSPECIFIED].direction == PortDirection.INOUT
        assert clk_signal.modes[InterfaceMode.MANAGER].direction == PortDirection.INOUT
        assert clk_signal.modes[InterfaceMode.SUBORDINATE].direction == PortDirection.INOUT

    def test_ir_simple(self, ir_examples_path: Path):
        sources = [
            Path(name)
            for name in glob.glob(f"{ir_examples_path}/simple/ipxact/**/*.xml", recursive=True)
        ]
        frontend = IpXactFrontend()
        ir = frontend.parse_files(sources)
        top: Optional[Module] = None
        for module in ir.modules:
            if module.id.name == "simp_top":
                top = module
                break
        assert top is not None
        assert top.implementation is Implementation.GENERATED
        gen1 = top.components.find_by_name("gen1")
        assert gen1 is not None
        WIDTH = gen1.module.parameters.find_by_name("WIDTH")
        assert WIDTH is not None
        WIDTH_value = gen1.parameters[WIDTH._id]
        assert WIDTH_value == ElaboratableValue(ComplexParameter(width=32, value=128))
        gen_out_port = gen1.module.ports.find_by_name("gen_out")
        assert gen_out_port is not None
        assert gen_out_port.direction is PortDirection.OUT
        assert gen_out_port.type.dimensions[0].upper.value == "WIDTH-1"
        assert gen_out_port.type.dimensions[0].lower.value == "0"

    def test_portmap_select_generation(self, data_ir_ipxact_path: Path):
        sources = [
            data_ir_ipxact_path / "portmap_cases.absDef.xml",
            data_ir_ipxact_path / "portmap_cases.xml",
        ]
        frontend = IpXactFrontend()
        ir = frontend.parse_files(sources)

        module = next(m for m in ir.modules if m.id.name == "portmap_comp")
        iface = module.interfaces.find_by_name_or_error("test_iface")
        idef = iface.definition

        def _ref(logical_name: str):
            sig_id = idef.signals.find_by_name_or_error(logical_name)._id
            return iface.signals[sig_id]

        hwrite = _ref("HWRITE")
        assert hwrite.select.ops == []

        tdata = _ref("TDATA")
        assert tdata.select.ops == []

        hburst = _ref("HBURST")
        assert hburst.select.ops == []

        myrange = _ref("MYRANGE")
        assert len(myrange.select.ops) == 1
        op = myrange.select.ops[0]
        assert isinstance(op, LogicBitSelect)
        assert op.slice == Dimensions(upper=ElaboratableValue(7), lower=ElaboratableValue(4))

        backend = ModuleDescriptionBackend()
        out = backend.represent(module)
        [serialized] = backend.serialize(out)
        assert serialized.content

    def test_abstraction_definition_width_is_wrapped_as_elaboratable_value(
        self, data_ir_ipxact_path: Path
    ):
        sources = [data_ir_ipxact_path / "portmap_cases.absDef.xml"]
        frontend = IpXactFrontend()
        [idef] = frontend.parse_files(sources).interfaces

        tdata = idef.signals.find_by_name_or_error("TDATA")
        assert isinstance(tdata.type, Bits)
        upper = tdata.type.dimensions[0].upper
        assert isinstance(upper, ElaboratableValue)
        assert upper.elaborate() == 31

        # HWRITE has no <width> at all ("unconstrained"): stays a Bit().
        hwrite = idef.signals.find_by_name_or_error("HWRITE")
        assert isinstance(hwrite.type, Bit)

    def test_ir_interface_from_repo(self, ir_examples_path: Path):
        iface_path = ir_examples_path / "interface/ipxact/amba.com/AMBA4/axi4stream.xml"
        component_path = (
            ir_examples_path
            / "interface/ipxact/antmicro.com/interface/receiver/1.0/receiver.1.0.xml"
        )

        [iface_def] = IpXactFrontend().parse_files([iface_path]).interfaces

        frontend = IpXactFrontend(interfaces=[iface_def])
        ir = frontend.parse_files([component_path])

        receiver = next(m for m in ir.modules if m.id.name == "receiver")
        io_iface = receiver.interfaces.find_by_name("io")
        assert io_iface is not None
        assert io_iface.definition is iface_def
        assert io_iface.definition.id == Identifier(
            name="AXI 4 Stream", vendor="amba.com", library="AMBA4", version="0.1"
        )

    def test_ir_interface_only_from_repo(self, ir_examples_path: Path):
        component_path = (
            ir_examples_path
            / "interface/ipxact/antmicro.com/interface/receiver/1.0/receiver.1.0.xml"
        )

        def _signal(name: str) -> InterfaceSignal:
            return InterfaceSignal(
                name=name,
                regexp=re.compile(name),
                type=Bit(),
                modes={
                    mode: InterfaceSignalConfiguration(PortDirection.INOUT, True)
                    for mode in InterfaceMode
                },
            )

        iface_def = InterfaceDefinition(
            id=Identifier(name="AXI 4 Stream", vendor="amba.com", library="AMBA4", version="0.1"),
            signals=[_signal(n) for n in ("TDATA", "TVALID", "TKEEP")],
        )

        frontend = IpXactFrontend(interfaces=[iface_def])
        ir = frontend.parse_files([component_path])

        receiver = next(m for m in ir.modules if m.id.name == "receiver")
        io_iface = receiver.interfaces.find_by_name("io")
        assert io_iface is not None
        assert io_iface.definition is iface_def
        assert io_iface.definition.signals.find_by_name("TDATA") is not None

    def test_same_vlnv_different_versions_stay_distinct(self, tmp_path: Path):
        def absdef_xml(version: str, signal: str) -> str:
            return f"""<?xml version="1.0" encoding="UTF-8"?>
<ipxact:abstractionDefinition xmlns:ipxact="http://www.accellera.org/XMLSchema/IPXACT/1685-2014">
  <ipxact:vendor>test.com</ipxact:vendor>
  <ipxact:library>test</ipxact:library>
  <ipxact:name>SameBus_rtl</ipxact:name>
  <ipxact:version>{version}</ipxact:version>
  <ipxact:busType vendor="test.com" library="test" name="SameBus" version="{version}"/>
  <ipxact:ports>
    <ipxact:port>
      <ipxact:logicalName>{signal}</ipxact:logicalName>
      <ipxact:wire>
        <ipxact:onInitiator>
          <ipxact:presence>required</ipxact:presence>
          <ipxact:direction>out</ipxact:direction>
        </ipxact:onInitiator>
        <ipxact:onTarget>
          <ipxact:presence>required</ipxact:presence>
          <ipxact:direction>in</ipxact:direction>
        </ipxact:onTarget>
      </ipxact:wire>
    </ipxact:port>
  </ipxact:ports>
</ipxact:abstractionDefinition>
"""

        v1 = tmp_path / "v1.absDef.xml"
        v1.write_text(absdef_xml("1.0", "SIG_A"))
        v2 = tmp_path / "v2.absDef.xml"
        v2.write_text(absdef_xml("2.0", "SIG_B"))

        ir = IpXactFrontend().parse_files([v1, v2])

        assert len(ir.interfaces) == 2
        by_version = {i.id.version: [s.name for s in i.signals] for i in ir.interfaces}
        assert by_version == {"1.0": ["SIG_A"], "2.0": ["SIG_B"]}

    def test_portmap_select_overlap_uses_physical_port_type(self, tmp_path: Path):
        # select.logic must be the shared physical port's type, not each signal's own.
        absdef = tmp_path / "OverlapBus.absDef.xml"
        absdef.write_text("""<?xml version="1.0" encoding="UTF-8"?>
<ipxact:abstractionDefinition xmlns:ipxact="http://www.accellera.org/XMLSchema/IPXACT/1685-2014">
  <ipxact:vendor>test.com</ipxact:vendor>
  <ipxact:library>test</ipxact:library>
  <ipxact:name>OverlapBus_rtl</ipxact:name>
  <ipxact:version>1.0</ipxact:version>
  <ipxact:busType vendor="test.com" library="test" name="OverlapBus" version="1.0"/>
  <ipxact:ports>
    <ipxact:port>
      <ipxact:logicalName>SIG_A</ipxact:logicalName>
      <ipxact:wire>
        <ipxact:onInitiator>
          <ipxact:presence>required</ipxact:presence>
          <ipxact:direction>out</ipxact:direction>
        </ipxact:onInitiator>
        <ipxact:onTarget>
          <ipxact:presence>required</ipxact:presence>
          <ipxact:direction>in</ipxact:direction>
        </ipxact:onTarget>
      </ipxact:wire>
    </ipxact:port>
    <ipxact:port>
      <ipxact:logicalName>SIG_B</ipxact:logicalName>
      <ipxact:wire>
        <ipxact:onInitiator>
          <ipxact:presence>required</ipxact:presence>
          <ipxact:direction>out</ipxact:direction>
          <ipxact:width>4</ipxact:width>
        </ipxact:onInitiator>
        <ipxact:onTarget>
          <ipxact:presence>required</ipxact:presence>
          <ipxact:direction>in</ipxact:direction>
        </ipxact:onTarget>
      </ipxact:wire>
    </ipxact:port>
  </ipxact:ports>
</ipxact:abstractionDefinition>
""")
        component = tmp_path / "overlap_comp.xml"
        component.write_text("""<?xml version="1.0" encoding="UTF-8"?>
<ipxact:component xmlns:ipxact="http://www.accellera.org/XMLSchema/IPXACT/1685-2014">
  <ipxact:vendor>test.com</ipxact:vendor>
  <ipxact:library>test</ipxact:library>
  <ipxact:name>overlap_comp</ipxact:name>
  <ipxact:version>1.0</ipxact:version>

  <ipxact:busInterfaces>
    <ipxact:busInterface>
      <ipxact:name>test_iface</ipxact:name>
      <ipxact:busType vendor="test.com" library="test" name="OverlapBus" version="1.0"/>
      <ipxact:abstractionTypes>
        <ipxact:abstractionType>
          <ipxact:abstractionRef
              vendor="test.com" library="test" name="OverlapBus_rtl" version="1.0"/>
          <ipxact:portMaps>
            <ipxact:portMap>
              <ipxact:logicalPort><ipxact:name>SIG_A</ipxact:name></ipxact:logicalPort>
              <ipxact:physicalPort>
                <ipxact:name>shared_port</ipxact:name>
                <ipxact:partSelect>
                  <ipxact:range><ipxact:left>7</ipxact:left><ipxact:right>4</ipxact:right></ipxact:range>
                </ipxact:partSelect>
              </ipxact:physicalPort>
            </ipxact:portMap>
            <ipxact:portMap>
              <ipxact:logicalPort><ipxact:name>SIG_B</ipxact:name></ipxact:logicalPort>
              <ipxact:physicalPort>
                <ipxact:name>shared_port</ipxact:name>
                <ipxact:partSelect>
                  <ipxact:range><ipxact:left>5</ipxact:left><ipxact:right>2</ipxact:right></ipxact:range>
                </ipxact:partSelect>
              </ipxact:physicalPort>
            </ipxact:portMap>
          </ipxact:portMaps>
        </ipxact:abstractionType>
      </ipxact:abstractionTypes>
      <ipxact:target/>
    </ipxact:busInterface>
  </ipxact:busInterfaces>

  <ipxact:model>
    <ipxact:ports>
      <ipxact:port>
        <ipxact:name>shared_port</ipxact:name>
        <ipxact:wire>
          <ipxact:direction>in</ipxact:direction>
          <ipxact:vectors>
            <ipxact:vector><ipxact:left>7</ipxact:left><ipxact:right>0</ipxact:right></ipxact:vector>
          </ipxact:vectors>
        </ipxact:wire>
      </ipxact:port>
    </ipxact:ports>
  </ipxact:model>
</ipxact:component>
""")

        ir = IpXactFrontend().parse_files([absdef, component])
        module = next(m for m in ir.modules if m.id.name == "overlap_comp")
        iface = module.interfaces.find_by_name_or_error("test_iface")
        idef = iface.definition

        def _ref(logical_name: str):
            sig_id = idef.signals.find_by_name_or_error(logical_name)._id
            return iface.signals[sig_id]

        sig_a, sig_b = _ref("SIG_A"), _ref("SIG_B")
        assert sig_a.io is sig_b.io
        assert sig_a.overlaps(sig_b)

    def test_transactional_port_raises_parse_exception(self, tmp_path: Path):
        component = tmp_path / "transactional_comp.xml"
        component.write_text("""<?xml version="1.0" encoding="UTF-8"?>
<ipxact:component xmlns:ipxact="http://www.accellera.org/XMLSchema/IPXACT/1685-2014">
  <ipxact:vendor>test.com</ipxact:vendor>
  <ipxact:library>test</ipxact:library>
  <ipxact:name>transactional_comp</ipxact:name>
  <ipxact:version>1.0</ipxact:version>

  <ipxact:model>
    <ipxact:ports>
      <ipxact:port>
        <ipxact:name>tlm_port</ipxact:name>
        <ipxact:transactional/>
      </ipxact:port>
    </ipxact:ports>
  </ipxact:model>
</ipxact:component>
""")
        with pytest.raises(FrontendParseException):
            IpXactFrontend().parse_files([component])

    def test_bus_interface_without_abstraction_types_raises_parse_exception(self, tmp_path: Path):
        absdef = tmp_path / "NoAbsType.absDef.xml"
        absdef.write_text("""<?xml version="1.0" encoding="UTF-8"?>
<ipxact:abstractionDefinition xmlns:ipxact="http://www.accellera.org/XMLSchema/IPXACT/1685-2014">
  <ipxact:vendor>test.com</ipxact:vendor>
  <ipxact:library>test</ipxact:library>
  <ipxact:name>NoAbsType_rtl</ipxact:name>
  <ipxact:version>1.0</ipxact:version>
  <ipxact:busType vendor="test.com" library="test" name="NoAbsType" version="1.0"/>
  <ipxact:ports/>
</ipxact:abstractionDefinition>
""")
        component = tmp_path / "no_abstype_comp.xml"
        component.write_text("""<?xml version="1.0" encoding="UTF-8"?>
<ipxact:component xmlns:ipxact="http://www.accellera.org/XMLSchema/IPXACT/1685-2014">
  <ipxact:vendor>test.com</ipxact:vendor>
  <ipxact:library>test</ipxact:library>
  <ipxact:name>no_abstype_comp</ipxact:name>
  <ipxact:version>1.0</ipxact:version>

  <ipxact:busInterfaces>
    <ipxact:busInterface>
      <ipxact:name>bare_iface</ipxact:name>
      <ipxact:busType vendor="test.com" library="test" name="NoAbsType" version="1.0"/>
      <ipxact:target/>
    </ipxact:busInterface>
  </ipxact:busInterfaces>

  <ipxact:model>
    <ipxact:ports/>
  </ipxact:model>
</ipxact:component>
""")
        with pytest.raises(FrontendParseException):
            IpXactFrontend().parse_files([absdef, component])

    def test_port_with_multiple_vectors_keeps_all_dimensions(self, tmp_path: Path):
        component = tmp_path / "multivec_comp.xml"
        component.write_text("""<?xml version="1.0" encoding="UTF-8"?>
<ipxact:component xmlns:ipxact="http://www.accellera.org/XMLSchema/IPXACT/1685-2014">
  <ipxact:vendor>test.com</ipxact:vendor>
  <ipxact:library>test</ipxact:library>
  <ipxact:name>multivec_comp</ipxact:name>
  <ipxact:version>1.0</ipxact:version>

  <ipxact:model>
    <ipxact:ports>
      <ipxact:port>
        <ipxact:name>arr_port</ipxact:name>
        <ipxact:wire>
          <ipxact:direction>in</ipxact:direction>
          <ipxact:vectors>
            <ipxact:vector><ipxact:left>7</ipxact:left><ipxact:right>0</ipxact:right></ipxact:vector>
            <ipxact:vector><ipxact:left>3</ipxact:left><ipxact:right>0</ipxact:right></ipxact:vector>
          </ipxact:vectors>
        </ipxact:wire>
      </ipxact:port>
    </ipxact:ports>
  </ipxact:model>
</ipxact:component>
""")
        ir = IpXactFrontend().parse_files([component])
        module = next(m for m in ir.modules if m.id.name == "multivec_comp")
        port = module.ports.find_by_name_or_error("arr_port")

        assert isinstance(port.type, Bits)
        assert [(d.upper.value, d.lower.value) for d in port.type.dimensions] == [
            ("7", "0"),
            ("3", "0"),
        ]

    def test_bus_type_missing_version_raises_parse_exception(self, tmp_path: Path):
        absdef = tmp_path / "BadBus.absDef.xml"
        absdef.write_text("""<?xml version="1.0" encoding="UTF-8"?>
<ipxact:abstractionDefinition xmlns:ipxact="http://www.accellera.org/XMLSchema/IPXACT/1685-2014">
  <ipxact:vendor>test.com</ipxact:vendor>
  <ipxact:library>test</ipxact:library>
  <ipxact:name>BadBus_rtl</ipxact:name>
  <ipxact:version>1.0</ipxact:version>
  <ipxact:busType vendor="test.com" library="test" name="BadBus" version="1.0"/>
  <ipxact:ports/>
</ipxact:abstractionDefinition>
""")
        component = tmp_path / "badbus_comp.xml"
        component.write_text("""<?xml version="1.0" encoding="UTF-8"?>
<ipxact:component xmlns:ipxact="http://www.accellera.org/XMLSchema/IPXACT/1685-2014">
  <ipxact:vendor>test.com</ipxact:vendor>
  <ipxact:library>test</ipxact:library>
  <ipxact:name>badbus_comp</ipxact:name>
  <ipxact:version>1.0</ipxact:version>

  <ipxact:busInterfaces>
    <ipxact:busInterface>
      <ipxact:name>bad_iface</ipxact:name>
      <ipxact:busType vendor="test.com" library="test" name="BadBus"/>
      <ipxact:target/>
    </ipxact:busInterface>
  </ipxact:busInterfaces>

  <ipxact:model>
    <ipxact:ports/>
  </ipxact:model>
</ipxact:component>
""")
        with pytest.raises(FrontendParseException) as exc_info:
            IpXactFrontend().parse_files([absdef, component])
        assert "missing in a VLNV reference" in str(exc_info.value.__cause__)

    def test_existing_name_conflict(self, ir_examples_path: Path):
        existing_mod = Module(id=Identifier(name="lfsr_gen"))
        front = IpXactFrontend(modules=[existing_mod])

        p = Path(
            f"{ir_examples_path}/simple/ipxact/antmicro.com/simple/lfsr_gen/1.2/lfsr_gen.1.2.xml"
        )
        out = front.parse_files([p])
        assert len(out.modules) == 1
        assert out.modules[0].id.name == "lfsr_gen"
