# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Optional, Set, Union

import yaml
from typing_extensions import Any, override

from topwrap.backend.backend import Backend, BackendOutputInfo, BackendParseException
from topwrap.backend.kpm.common import Positions
from topwrap.backend.yaml.common.ip_core_schema import (
    IPCoreClock,
    IPCoreComplexSignal,
    IPCoreDescription,
    IPCoreInterface,
    IPCoreIntfPorts,
    IPCoreParameter,
    IPCorePorts,
    IPCoreReset,
    IPCoreStruct,
    IPCoreStructField,
    IPCoreType,
    Signal,
)
from topwrap.backend.yaml.common.types import ComplexParameter
from topwrap.frontend.yaml.design_schema import (
    ConnectionsSection,
    DesignDescription,
    DesignExternalIntfs,
    DesignExternalPortDefinition,
    DesignExternalPorts,
    DesignExternalSection,
    DesignInverterPosition,
    DesignIP,
    DesignNodePosition,
    DesignPositionDefinition,
    DesignPositions,
    DesignSectionClockDomain,
    DesignSectionInterconnect,
    DesignSectionResetDomain,
    DS_InterfacesT,
    DS_PortsT,
    MemoryMapEntry,
    MemoryMapSubordinate,
)
from topwrap.interconnects.types import INTERCONNECT_NAMES
from topwrap.library import library_core_of
from topwrap.model.config import ConfigDescription
from topwrap.model.connections import (
    Clock,
    ConstantConnection,
    InterfaceConnection,
    Port,
    PortConnection,
    PortDirection,
    ReferencedIO,
    Reset,
)
from topwrap.model.design import ClockDomain, Design, ModuleInstance, ResetDomain
from topwrap.model.hdl_types import Bit, Bits, BitStruct, Logic, LogicArray, LogicBitSelect
from topwrap.model.inference.port import PortSelector
from topwrap.model.interconnect import Interconnect
from topwrap.model.interface import (
    Interface,
    InterfaceMode,
)
from topwrap.model.memory_map import MemoryMap
from topwrap.model.misc import ElaboratableValue, ExtensionData, Identifier, Parameter
from topwrap.model.module import Module
from topwrap.resource_field import FileReferenceHandler, RepoReferenceHandler
from topwrap.util import get_config

logger = logging.getLogger(__name__)


@dataclass
class IpCoreDescriptionOutput:
    base_name: str
    description: IPCoreDescription


@dataclass
class DesignDescriptionOutput:
    base_name: str
    description: DesignDescription


@dataclass
class DesignPositionsOutput:
    base_name: str
    positions: DesignPositions


class DesignDescriptionBackendException(BackendParseException):
    pass


class IpCoreDescriptionBackend(Backend[IpCoreDescriptionOutput]):
    def __init__(
        self,
        existing_interfaces: Optional[Set[Identifier]] = None,
    ) -> None:
        super().__init__(existing_interfaces)

    @override
    def represent(self, module: Module) -> IpCoreDescriptionOutput:
        """
        :param module: Top module to represent.
        """

        non_intf_ports = {port._id for port in module.non_intf_ports()}
        needed_ports = [
            port
            for port in module.ports
            if not self._is_trivial_type(port.type) or port._id in non_intf_ports
        ]

        ports = self._represent_ports(needed_ports)
        intfs = {intf.name: self._represent_intf(intf) for intf in module.interfaces}
        params = self._represent_params(module.parameters)
        clocks = self._represent_clocks(module.clocks)
        resets = self._represent_resets(module.resets)
        types = self._represent_nontrivial_types(module.ports)
        extensions = self._represent_extensions(module.extensions)

        desc = IPCoreDescription(
            id=module.id,
            signals=ports,
            parameters=params,
            interfaces=intfs,
            clocks=clocks,
            resets=resets,
            types=types,
            extensions=extensions,
            existing_iface_definitions=sorted(
                self.existing_interfaces, key=lambda id: id.combined()
            ),
        )

        return IpCoreDescriptionOutput(base_name=module.id.combined(), description=desc)

    def _represent_signal(
        self,
        name: str,
        type: Logic,
        slice: Optional[tuple[str, str]] = None,
        default: Optional[ElaboratableValue] = None,
    ) -> Signal:
        bound = None

        if isinstance(type, BitStruct):
            if slice:
                raise ValueError("Trying to slice a bit struct")

            type_name = self._type_name(name, type)
            return IPCoreComplexSignal(
                name=name,
                type=type_name,
            )
        if isinstance(type, Bit):
            if slice:
                raise ValueError("Trying to slice a single bit")
        elif isinstance(type, Bits):
            bound = (type.dimensions[0].upper.value, type.dimensions[0].lower.value)
            if len(type.dimensions) > 1:
                return IPCoreComplexSignal(
                    name=name,
                    bound=tuple((d.upper.value, d.lower.value) for d in type.dimensions),
                    default=default.value if default else None,
                )
        else:
            logger.warning(f"Got unexpected type {type} for signal in IP core YAML backend")

        return IPCoreComplexSignal(
            name=name,
            bound=bound,
            slice=slice,
            default=default.value if default else None,
        )

    def _represent_ports(self, ports: Iterable[Port]) -> IPCorePorts:
        input, output, inout = list[Signal](), list[Signal](), list[Signal]()
        for port in ports:
            represented_sig = self._represent_signal(port.name, port.type, None, port.default_value)
            if port.direction == PortDirection.IN:
                input.append(represented_sig)
            elif port.direction == PortDirection.OUT:
                output.append(represented_sig)
            else:
                assert port.direction == PortDirection.INOUT
                inout.append(represented_sig)

        return IPCorePorts(input, output, inout)

    def _represent_intf(self, intf: Interface) -> IPCoreInterface:
        input, output, inout = (
            dict[str, Optional[Signal]](),
            dict[str, Optional[Signal]](),
            dict[str, Optional[Signal]](),
        )
        for sig, port in intf.signals.items():
            dir = sig.resolve().modes[intf.mode].direction
            io = port.io if port else None
            select = port.select if port else None

            slice = None
            use_path = False
            if select and len(select.ops) > 0:
                if not isinstance(select.ops[0], LogicBitSelect):
                    use_path = True

                if len(select.ops) > 1:
                    use_path = True

                if not io:
                    raise ValueError("Trying to slice an independent signal")

                if not use_path:
                    assert isinstance(select.ops[0], LogicBitSelect)
                    slice = (select.ops[0].slice.upper.value, select.ops[0].slice.lower.value)

            if use_path:
                assert port is not None
                represented_sig = IPCoreComplexSignal(path=PortSelector.from_referenced_port(port))
            else:
                represented_sig = None
                if io:
                    represented_sig = self._represent_signal(io.name, io.type, slice)

            if dir == PortDirection.IN:
                input[sig.resolve().name] = represented_sig
            elif dir == PortDirection.OUT:
                output[sig.resolve().name] = represented_sig
            else:
                assert dir == PortDirection.INOUT
                inout[sig.resolve().name] = represented_sig

        # parameters
        params = {}
        for p, v in intf.parameters.items():
            params[p.resolve().name] = v.value
            if isinstance(v.raw, ComplexParameter):
                params[p.resolve().name] = v.raw

        return IPCoreInterface(
            type=intf.definition.id,
            mode=intf.mode,
            signals=IPCoreIntfPorts(input, output, inout),
            parameters=params,
        )

    def _represent_params(self, params: Iterable[Parameter]) -> dict[str, IPCoreParameter]:
        out = {}

        for param in params:
            if param.default_value:
                out[param.name] = param.default_value.value
            else:
                out[param.name] = None

        return out

    def _represent_type(self, type: Logic) -> IPCoreType:
        if isinstance(type, Bit):
            return (0, 0)
        elif isinstance(type, LogicArray):
            dim = type.dimensions[0]

            if not isinstance(type.item, Bit):
                logger.warning(f"Logic array of non-bits {type.item} {type.item.name}")

            return (dim.upper.value, dim.lower.value)
        elif isinstance(type, BitStruct):
            return IPCoreStruct(
                members=[
                    IPCoreStructField(field.field_name, self._represent_type(field.type))
                    for field in type.fields
                ],
            )
        else:
            raise ValueError(f"Unexpected type {type} {type.name}")

    @staticmethod
    def _type_name(port_name: str, type: Logic) -> str:
        return type.name if type.name is not None else f"tw_anon_type_{port_name}"

    def _is_trivial_type(self, type: Logic) -> bool:
        if isinstance(type, Bit):
            return True
        elif isinstance(type, LogicArray):
            return True
        elif isinstance(type, BitStruct):
            return False
        else:
            raise ValueError(f"Unexpected type {type} {type.name}")

    def _represent_nontrivial_types(self, ports: Iterable[Port]) -> dict[str, IPCoreType]:
        out = {}
        for port in ports:
            if self._is_trivial_type(port.type):
                continue

            out[self._type_name(port.name, port.type)] = self._represent_type(port.type)

        return out

    def _represent_extensions(self, extensions: Iterable[ExtensionData]) -> dict[str, Any]:
        extensions_dict: dict[str, Any] = {}

        for ext_data in extensions:
            extensions_dict[ext_data.name] = ext_data.data

        return extensions_dict

    @staticmethod
    def _represent_clocks(clocks: Iterable[Clock]) -> dict[str, IPCoreClock]:
        clock_data: dict[str, IPCoreClock] = {}

        for clk in clocks:
            clock_data[clk.name] = IPCoreClock(signal=clk.clock.name)

        return clock_data

    @staticmethod
    def _represent_resets(resets: Iterable[Reset]) -> dict[str, IPCoreReset]:
        reset_data: dict[str, IPCoreReset] = {}

        for rst in resets:
            syn_clk = None
            if rst.synchronous_to:
                syn_clk = rst.synchronous_to.name
            reset_data[rst.name] = IPCoreReset(
                signal=rst.reset.name, polarity=rst.polarity.value, synchronous_to=syn_clk
            )

        return reset_data

    @override
    def serialize(self, repr: IpCoreDescriptionOutput) -> Iterator[BackendOutputInfo]:
        out = repr.description.to_yaml()
        yield BackendOutputInfo(content=out, filename=f"{repr.base_name}.yaml")


class DesignDescriptionBackend(Backend[DesignDescriptionOutput]):
    _positions_file: Optional[Path]

    def __init__(
        self,
        existing_interfaces: Optional[Set[Identifier]] = None,
        *,
        positions_file: Optional[Path] = None,
    ):
        super().__init__(existing_interfaces)
        self._positions_file = positions_file

    @override
    def represent(self, module: Module) -> DesignDescriptionOutput:
        """
        :param module: Top module to represent.
        """

        if module.design is None:
            raise DesignDescriptionBackendException(
                f"Module '{module.id.name}' with no design given to DesignDescriptionBackend"
            )

        return DesignDescriptionOutput(
            base_name=module.id.name,
            description=self._represent_hier(module.design, self._positions_file),
        )

    def _represent_hier(
        self, design: Design, positions_file: Optional[Path] = None
    ) -> DesignDescription:
        ips = {}
        hierarchies = {}

        for comp in design.components:
            if comp.module.design is not None:
                hierarchies[comp.name] = self._represent_hier(comp.module.design)
            else:
                ips[comp.name] = self._represent_ip(comp)

        connections = self._represent_connections(design)
        interconnects = {
            intr.name: self._represent_interconnect(intr, design) for intr in design.interconnects
        }
        external = self._represent_externals(design.parent)
        clock_domains = {
            dom.name: self._represent_clock_domain(dom) for dom in design.clock_domains
        }
        reset_domains = {
            dom.name: self._represent_reset_domain(dom) for dom in design.reset_domains
        }
        memory_maps = {
            name: self._represent_memory_map(mmap) for name, mmap in design.memory_maps.items()
        }

        extensions = self._represent_extensions(design.extensions)

        config = self._represent_config(design.config) if design.config is not None else None

        pos = None
        if positions_file:
            pos = str(positions_file)

        id = design.parent.id
        return DesignDescription(
            name=id.name,
            library=id.library,
            vendor=id.vendor,
            hierarchies=hierarchies,
            ips=ips,
            connections=connections,
            interconnects=interconnects,
            external=external,
            clock_domains=clock_domains,
            reset_domains=reset_domains,
            memory_maps=memory_maps,
            extensions=extensions,
            config=config,
            positions=pos,
        )

    def _represent_ip(self, comp: ModuleInstance) -> DesignIP:
        source = None
        core = None

        # Check repos for the module
        # Imported here due to circular import
        from topwrap.repo.user_repo import Core

        for name, repo in get_config().loaded_repos.items():
            for core_res in repo.get_resources(Core):
                if core_res.top is comp.module:
                    source = RepoReferenceHandler(core_res.name, [name])
                    break

        if source is None:
            if not comp.module.refs:
                raise DesignDescriptionBackendException(
                    f"Cannot determine source for module {comp.module.id.name}: "
                    "It does not belong to any repository, and has no file references."
                )

            file = comp.module.refs[0].file
            # Name it by VLNV if a library provides it, not by where it's checked out.
            core = library_core_of(file)
            if core is None:
                source = FileReferenceHandler(file)

        params = {}
        for p, v in comp.parameters.items():
            params[p.resolve().name] = v.value
            if isinstance(v.raw, ComplexParameter):
                params[p.resolve().name] = v.raw

        return DesignIP(
            file=source,
            core=core,  # pyright: ignore[reportCallIssue]
            parameters=params,
            clocks={c.resolve().name: d.name if d else None for c, d in comp.clocks.items()},
            resets={r.resolve().name: d.name if d else None for r, d in comp.resets.items()},
        )

    def _represent_connections(self, des: Design) -> ConnectionsSection:
        return ConnectionsSection(
            ports=self._represent_port_conns(des),
            interfaces=self._represent_intf_conns(des),
        )

    def _represent_port_conns(self, des: Design) -> DS_PortsT:
        out = {}

        for conn in des.connections:
            if isinstance(conn, PortConnection):
                if conn.infered_from_domain:
                    continue

                lhs, rhs = conn.target, conn.source
                if lhs.instance is None:
                    lhs, rhs = rhs, lhs

                if lhs.instance is None:
                    raise DesignDescriptionBackendException(
                        f"Connection between external ports '{lhs.io.name}' and "
                        f"'{rhs.io.name}' is not representable in design YAML"
                    )

                if lhs.instance.name not in out:
                    out[lhs.instance.name] = {}

                # The inout port of a module has to be exposed as an external port
                # of the design/hierarchy in which it is placed. These two ports
                # are treated as connected in the IR, but the YAML format doesn't need
                # these connections written out explicitly
                if (
                    lhs.io.direction.value == "inout"
                    and rhs.io.direction.value == "inout"
                    and lhs.io.name == rhs.io.name
                ):
                    logger.debug("Skipping inout IO representation")
                    continue

                if not conn.invert:
                    out[lhs.instance.name][lhs.io.name] = self._represent_ref_io(rhs)
                else:
                    io = self._represent_ref_io(rhs)
                    if isinstance(io, str):
                        rep = io
                    else:
                        rep = yaml.safe_dump(io, default_flow_style=True).strip()
                    out[lhs.instance.name][lhs.io.name] = f"~{rep}"
            elif isinstance(conn, ConstantConnection):
                lhs = conn.target
                if lhs.instance is None:
                    raise DesignDescriptionBackendException(
                        f"Constant connection to external port '{lhs.io.name}' "
                        "is not representable in design YAML"
                    )

                if lhs.instance.name not in out:
                    out[lhs.instance.name] = {}

                out[lhs.instance.name][lhs.io.name] = conn.source.value

        return out

    def _represent_intf_conns(self, des: Design) -> DS_InterfacesT:
        out = {}

        for conn in des.connections:
            if isinstance(conn, InterfaceConnection):
                lhs, rhs = conn.target, conn.source
                if lhs.instance is None:
                    lhs, rhs = rhs, lhs

                if lhs.instance is None:
                    raise DesignDescriptionBackendException(
                        f"Connection between external interfaces '{lhs.io.name}' "
                        f"and '{rhs.io.name}' is not representable in design YAML"
                    )

                if lhs.instance.name not in out:
                    out[lhs.instance.name] = {}

                out[lhs.instance.name][lhs.io.name] = self._represent_ref_io(rhs)

        return out

    def _represent_interconnect(self, intr: Interconnect, des: Design) -> DesignSectionInterconnect:
        managers = {}

        for i_mgr, par in intr.managers.items():
            i_mgr = i_mgr.resolve()

            # if mgr is external, set its name to toplevel's name
            instance_name = des.parent.id.name if i_mgr.instance is None else i_mgr.instance.name

            if instance_name not in managers:
                managers[instance_name] = {}

            managers[instance_name][i_mgr.io.name] = par.to_dict()

        subordinates = {}

        for i_sub, par in intr.subordinates.items():
            i_sub = i_sub.resolve()

            # if sub is external, set its name to toplevel's name
            instance_name = des.parent.id.name if i_sub.instance is None else i_sub.instance.name

            # Skip subordinates covered by a memory map
            if intr.memory_map:
                for m_sub in intr.memory_map.map.values():
                    if i_sub == m_sub.ref_iface:
                        continue

            if instance_name not in subordinates:
                subordinates[instance_name] = {}

            subordinates[instance_name][i_sub.io.name] = par.to_dict()

        return DesignSectionInterconnect(
            type=INTERCONNECT_NAMES[type(intr)],
            clock=self._represent_ref_io(intr.clock) if intr.clock else None,
            reset=self._represent_ref_io(intr.reset) if intr.reset else None,
            params=intr.params.to_dict(),
            managers=managers,
            subordinates=subordinates,
            memory_map=intr.memory_map and intr.memory_map.name,
        )

    def _represent_externals(self, mod: Module) -> DesignExternalSection:
        return DesignExternalSection(
            ports=self._represent_external_ports(mod),
            interfaces=self._represent_external_intfs(mod),
        )

    def _represent_external_ports(self, mod: Module) -> DesignExternalPorts:
        inputs = []
        outputs = []
        inouts = []

        def represent_port(port: Port):
            if isinstance(port.type, LogicArray) and isinstance(port.type.item, Bit):
                return DesignExternalPortDefinition(
                    name=port.name,
                    bound=[(dim.upper.value, dim.lower.value) for dim in port.type.dimensions],
                )
            return port.name

        for port in mod.non_intf_ports():
            if port.direction is PortDirection.IN:
                inputs.append(represent_port(port))
            elif port.direction is PortDirection.OUT:
                outputs.append(represent_port(port))
            elif port.direction is PortDirection.INOUT:
                # Look for connection that this port is a part of, then from that
                # find the module port it's connected to.
                des = mod.design
                assert des is not None
                found = False

                for conn in des.connections:
                    if isinstance(conn, PortConnection):
                        other = None
                        if conn.source.io is port:
                            other = conn.target
                        elif conn.target.io is port:
                            other = conn.source
                        if other is not None:
                            if found:
                                raise DesignDescriptionBackendException(
                                    f"Inout port {port.name} is connected to multiple modules"
                                )

                            if other.instance is None:
                                raise DesignDescriptionBackendException(
                                    f"Inout port {port.name} is connected to another external port"
                                )

                            inouts.append((other.instance.name, other.io.name))
                            found = True

                if not found:
                    raise DesignDescriptionBackendException(
                        f"Inout port {port.name} is not connected to any module port"
                    )

        return DesignExternalPorts(input=inputs, output=outputs, inout=inouts)

    def _represent_external_intfs(self, mod: Module) -> DesignExternalIntfs:
        inputs = []
        outputs = []

        for intf in mod.interfaces:
            if intf.mode is InterfaceMode.SUBORDINATE:
                inputs.append(intf.name)
            elif intf.mode is InterfaceMode.MANAGER:
                outputs.append(intf.name)
            else:
                assert intf.mode is InterfaceMode.UNSPECIFIED
                raise DesignDescriptionBackendException(
                    f"Interface '{intf.name}' with mode UNSPECIFIED is not representable "
                    "in design YAML"
                )

        return DesignExternalIntfs(input=inputs, output=outputs)

    def _represent_clock_domain(self, clock_dom: ClockDomain) -> DesignSectionClockDomain:
        ref_port = self._represent_ref_io(clock_dom.clock) if clock_dom.clock else None
        return DesignSectionClockDomain(signal=ref_port)

    def _represent_reset_domain(self, reset_dom: ResetDomain) -> DesignSectionResetDomain:
        ref_port = self._represent_ref_io(reset_dom.reset) if reset_dom.reset else None
        return DesignSectionResetDomain(
            signal=ref_port,
            polarity=reset_dom.polarity.value,
            synchronous_to=reset_dom.synchronous_to and reset_dom.synchronous_to.name,
        )

    def _represent_memory_map(self, mmap: MemoryMap) -> dict[str, MemoryMapSubordinate]:
        out = {}

        for addr, sub in mmap.map.items():
            ref = sub.ref_iface

            if ref.instance is None:
                raise DesignDescriptionBackendException(
                    f"Subordinate {ref.io.name} of memory map {mmap.name} does not "
                    "connect to a module"
                )

            if ref.instance.name not in out:
                out[ref.instance.name] = {}

            params = MemoryMapEntry(
                address=addr, params={name: str(value) for name, value in sub.parameters.items()}
            )
            out[ref.instance.name][ref.io.name] = params

        return out

    def _represent_extensions(self, extensions: Iterable[ExtensionData]) -> dict[str, Any]:
        extensions_dict: dict[str, Any] = {}

        for ext_data in extensions:
            extensions_dict[ext_data.name] = ext_data.data

        return extensions_dict

    def _represent_ref_io(self, ref: ReferencedIO) -> Union[str, tuple[str, str]]:
        if ref.is_external:
            return ref.io.name
        assert ref.instance is not None
        return (ref.instance.name, ref.io.name)

    def _represent_config(self, config: ConfigDescription) -> ConfigDescription:
        return config

    @override
    def serialize(self, repr: DesignDescriptionOutput) -> Iterator[BackendOutputInfo]:
        out = repr.description.to_yaml(pretty_format=True)
        yield BackendOutputInfo(content=out, filename=f"{repr.base_name}.yaml")


class DesignPositionsBackend:
    def represent(self, name: str, positions: dict[Identifier, Positions]) -> DesignPositionsOutput:
        out = DesignPositions(modules=[self._represent(id, pos) for id, pos in positions.items()])

        return DesignPositionsOutput(
            base_name=name,
            positions=out,
        )

    def _represent(self, id: Identifier, pos: Positions) -> DesignPositionDefinition:
        inverters = []

        for (src, tgt), inv_pos in pos.inverters.items():
            inverters.append(
                DesignInverterPosition(
                    source=self._represent_io(src),
                    target=self._represent_io(tgt),
                    position=inv_pos,
                )
            )

        def _repr_nodes(nodes: dict[str, tuple[float, float]]) -> list[DesignNodePosition]:
            return [
                DesignNodePosition(
                    name=name,
                    position=position,
                )
                for name, position in nodes.items()
            ]

        return DesignPositionDefinition(
            id=id,
            components=_repr_nodes(pos.components),
            externals=_repr_nodes(pos.externals),
            constants=_repr_nodes(pos.constants),
            clock_domains=_repr_nodes(pos.clock_domains),
            reset_domains=_repr_nodes(pos.reset_domains),
            interconnects=_repr_nodes(pos.interconnects),
            inverters=inverters,
            identifier=pos.identifier,
        )

    def _represent_io(self, io: tuple[Optional[str], str]) -> Union[str, tuple[str, str]]:
        inst, port = io[0], io[1]
        if inst is None:
            return port
        else:
            return (inst, port)

    def serialize(self, repr: DesignPositionsOutput) -> Iterator[BackendOutputInfo]:
        out = repr.positions.to_yaml()
        yield BackendOutputInfo(content=out, filename=f"{repr.base_name}.kpm_positions.yaml")
