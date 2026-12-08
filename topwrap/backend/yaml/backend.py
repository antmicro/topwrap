# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Mapping, Optional, Union

import yaml
from typing_extensions import Any, override

from topwrap.backend.backend import Backend, BackendOutputInfo, BackendParseException
from topwrap.backend.kpm.common import Positions
from topwrap.backend.yaml.common.module_schema import (
    ModuleClock,
    ModuleComplexSignal,
    ModuleDescription,
    ModuleGenerator,
    ModuleInstanceDescription,
    ModuleInterface,
    ModuleInterfacePorts,
    ModuleParameter,
    ModulePorts,
    ModuleReset,
    ModuleStruct,
    ModuleStructField,
    ModuleStructure,
    ModuleType,
    Signal,
)
from topwrap.backend.yaml.common.structure_schema import (
    ConnectionsSection,
    ConstantValue,
    DS_InterfacesT,
    DS_PortsT,
    InverterPosition,
    MemoryMapEntry,
    MemoryMapSubordinate,
    ModulePositionDefinition,
    ModulePositions,
    NodePosition,
    StructureClockDomain,
    StructureInterconnect,
    StructureResetDomain,
)
from topwrap.backend.yaml.common.types import ComplexParameter
from topwrap.interconnects.types import INTERCONNECT_NAMES
from topwrap.library import library_core_of
from topwrap.model.connections import (
    Clock,
    ConstantConnection,
    InterfaceConnection,
    Port,
    PortConnection,
    PortDirection,
    ReferencedIO,
    ReferencedPort,
    Reset,
)
from topwrap.model.hdl_types import Bit, Bits, BitStruct, Logic, LogicArray, LogicBitSelect
from topwrap.model.inference.port_selector import PortSelector
from topwrap.model.interconnect import Interconnect
from topwrap.model.interface import (
    Interface,
)
from topwrap.model.memory_map import MemoryMap
from topwrap.model.misc import ElaboratableValue, ExtensionData, Identifier, Parameter
from topwrap.model.module import ClockDomain, Implementation, Module, ModuleInstance, ResetDomain
from topwrap.resource_field import FileReferenceHandler, RepoReferenceHandler
from topwrap.util import get_config

logger = logging.getLogger(__name__)


@dataclass
class ModuleDescriptionOutput:
    base_name: str
    description: ModuleDescription


@dataclass
class ModulePositionsOutput:
    base_name: str
    positions: ModulePositions


class ModuleDescriptionBackendException(BackendParseException):
    pass


class ModuleDescriptionBackend(Backend[ModuleDescriptionOutput]):
    def __init__(
        self,
        *,
        include_structure: bool = True,
        positions_file: Optional[Path] = None,
        module_files: Mapping[Module, Path] = {},
        inline_modules: Iterable[Module] = (),
    ):
        """
        :param module_files: Files that nested modules are written to, overriding
            their source references.
        :param inline_modules: Nested modules to inline despite their source references.
        """
        super().__init__()
        self.include_structure = include_structure
        self._positions_file = positions_file
        self._module_files = dict(module_files)
        self._inline_modules = set(inline_modules)

    @override
    def represent(self, module: Module) -> ModuleDescriptionOutput:
        """
        :param module: Top module to represent.
        """

        return ModuleDescriptionOutput(
            base_name=module.id.combined(),
            description=self._represent_module(module, self._positions_file),
        )

    def _represent_module(
        self, module: Module, positions_file: Optional[Path] = None
    ) -> ModuleDescription:
        plain_ports = {port._id for port in module.non_intf_ports()}
        plain_ports.update(clock.clock._id for clock in module.clocks)
        plain_ports.update(reset.reset._id for reset in module.resets)
        needed_ports = [
            port
            for port in module.ports
            if port._id in plain_ports
            or port.default_value is not None
            or not self._is_trivial_type(port.type)
        ]

        ports = self._represent_ports(needed_ports)
        intfs = {intf.name: self._represent_intf(intf) for intf in module.interfaces}
        params = self._represent_params(module.parameters)
        clocks = self._represent_clocks(module.clocks)
        resets = self._represent_resets(module.resets)
        types = self._represent_nontrivial_types(module.ports)
        extensions = self._represent_extensions(module.extensions)

        desc = ModuleDescription(
            id=module.id,
            signals=ports,
            parameters=params,
            interfaces=intfs,
            clocks=clocks,
            resets=resets,
            types=types,
            extensions=extensions,
            structure=self._represent_structure(module)
            if self.include_structure and module.has_structure
            else None,
            implementation=Implementation.EXTERNAL
            if not self.include_structure or module.implementation is Implementation.EXTERNAL
            else None,
            config=module.config,
            positions=str(positions_file) if positions_file is not None else None,
        )

        return desc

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
            return ModuleComplexSignal(
                name=name,
                type=type_name,
                default=default.value if default is not None else None,
            )
        if isinstance(type, Bit):
            if slice:
                raise ValueError("Trying to slice a single bit")
        elif isinstance(type, Bits):
            bound = (type.dimensions[0].upper.value, type.dimensions[0].lower.value)
            if len(type.dimensions) > 1:
                return ModuleComplexSignal(
                    name=name,
                    bound=tuple((d.upper.value, d.lower.value) for d in type.dimensions),
                    default=default.value if default else None,
                )
        else:
            logger.warning(f"Got unexpected type {type} for signal in module YAML backend")

        return ModuleComplexSignal(
            name=name,
            bound=bound,
            slice=slice,
            default=default.value if default else None,
        )

    def _represent_ports(self, ports: Iterable[Port]) -> ModulePorts:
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

        return ModulePorts(input, output, inout)

    def _represent_intf(self, intf: Interface) -> ModuleInterface:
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
                represented_sig = ModuleComplexSignal(path=PortSelector.from_referenced_port(port))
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

        return ModuleInterface(
            type=intf.definition.id,
            mode=intf.mode,
            signals=ModuleInterfacePorts(input, output, inout),
            clock=intf.clock.name if intf.clock is not None else None,
            reset=intf.reset.name if intf.reset is not None else None,
            size=intf.size,
            parameters=params,
        )

    def _represent_params(self, params: Iterable[Parameter]) -> dict[str, ModuleParameter]:
        out = {}

        for param in params:
            if param.default_value:
                out[param.name] = param.default_value.raw
            else:
                out[param.name] = None

        return out

    def _represent_type(self, type: Logic) -> ModuleType:
        if isinstance(type, Bit):
            return (0, 0)
        elif isinstance(type, LogicArray):
            dim = type.dimensions[0]

            if not isinstance(type.item, Bit):
                logger.warning(f"Logic array of non-bits {type.item} {type.item.name}")

            return (dim.upper.value, dim.lower.value)
        elif isinstance(type, BitStruct):
            return ModuleStruct(
                members=[
                    ModuleStructField(field.field_name, self._represent_type(field.type))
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

    def _represent_nontrivial_types(self, ports: Iterable[Port]) -> dict[str, ModuleType]:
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
    def _represent_clocks(clocks: Iterable[Clock]) -> dict[str, ModuleClock]:
        clock_data: dict[str, ModuleClock] = {}

        for clk in clocks:
            clock_data[clk.name] = ModuleClock(signal=clk.clock.name)

        return clock_data

    @staticmethod
    def _represent_resets(resets: Iterable[Reset]) -> dict[str, ModuleReset]:
        reset_data: dict[str, ModuleReset] = {}

        for rst in resets:
            syn_clk = None
            if rst.synchronous_to:
                syn_clk = rst.synchronous_to.name
            reset_data[rst.name] = ModuleReset(
                signal=rst.reset.name, polarity=rst.polarity.value, synchronous_to=syn_clk
            )

        return reset_data

    @override
    def serialize(self, repr: ModuleDescriptionOutput) -> Iterator[BackendOutputInfo]:
        out = repr.description.to_yaml()
        yield BackendOutputInfo(content=out, filename=f"{repr.base_name}.yaml")

    def _represent_ip(self, comp: ModuleInstance) -> ModuleInstanceDescription:
        from topwrap.repo.user_repo import Core

        parameters: dict[str, ModuleParameter] = {
            parameter.resolve().name: value.raw for parameter, value in comp.parameters.items()
        }
        source = None
        core = None
        inline = None
        if comp.generator is None:
            if (path := self._module_files.get(comp.module)) is not None:
                source = FileReferenceHandler(path)
            elif comp.module in self._inline_modules:
                inline = self._represent_module(comp.module)
            else:
                for name, repo in get_config().loaded_repos.items():
                    for resource in repo.get_resources(Core):
                        if resource.top is comp.module:
                            source = RepoReferenceHandler(resource.name, [name])
                            break
                if source is None:
                    file = comp.module.refs[0].file if comp.module.refs else None
                    if file is not None and file.suffix in (".yaml", ".yml"):
                        core = library_core_of(file)
                        if core is None:
                            source = FileReferenceHandler(file)
                    else:
                        inline = self._represent_module(comp.module)
        return ModuleInstanceDescription(
            file=source,
            core=core,
            module=inline,
            generate=ModuleGenerator(comp.generator.provider, comp.generator.options)
            if comp.generator is not None
            else None,
            parameters=parameters,
            clocks={
                clock.resolve().name: domain.name if domain else None
                for clock, domain in comp.clocks.items()
            },
            resets={
                reset.resolve().name: domain.name if domain else None
                for reset, domain in comp.resets.items()
            },
        )

    def _represent_connections(self, des: Module) -> ConnectionsSection:
        return ConnectionsSection(
            ports=self._represent_port_conns(des),
            interfaces=self._represent_intf_conns(des),
        )

    def _represent_port_conns(self, des: Module) -> DS_PortsT:
        out = {}

        for conn in des.connections:
            if isinstance(conn, PortConnection):
                if conn.infered_from_domain:
                    continue

                lhs, rhs = conn.target, conn.source
                if lhs.instance is None:
                    lhs, rhs = rhs, lhs
                if lhs.instance is None:
                    raise ModuleDescriptionBackendException(
                        f"Connection between external ports '{lhs.io.name}' and "
                        f"'{rhs.io.name}' is not representable in module YAML"
                    )

                instance = lhs.instance.name
                if instance not in out:
                    out[instance] = {}
                key = self._reference_name(lhs)
                if key in out[instance]:
                    raise ModuleDescriptionBackendException(
                        f"Port '{instance}.{key}' has more than one connection, which is "
                        "not representable in module YAML"
                    )

                if not conn.invert:
                    out[instance][key] = self._represent_ref_io(rhs)
                else:
                    io = self._represent_ref_io(rhs)
                    if isinstance(io, str):
                        rep = io
                    else:
                        rep = yaml.safe_dump(io, default_flow_style=True).strip()
                    out[instance][key] = f"~{rep}"
            elif isinstance(conn, ConstantConnection):
                lhs = conn.target
                if lhs.instance is None:
                    raise ModuleDescriptionBackendException(
                        f"Constant connection to external port '{lhs.io.name}' "
                        "is not representable in module YAML"
                    )
                instance = lhs.instance.name
                out.setdefault(instance, {})[self._reference_name(lhs)] = ConstantValue(
                    value=conn.source.value
                )

        return out

    def _represent_intf_conns(self, des: Module) -> DS_InterfacesT:
        out = {}

        for conn in des.connections:
            if isinstance(conn, InterfaceConnection):
                lhs, rhs = conn.target, conn.source
                if lhs.instance is None:
                    lhs, rhs = rhs, lhs
                if lhs.instance is None:
                    raise ModuleDescriptionBackendException(
                        f"Connection between external interfaces '{lhs.io.name}' and "
                        f"'{rhs.io.name}' is not representable in module YAML"
                    )

                instance = lhs.instance.name
                out.setdefault(instance, {})[self._reference_name(lhs)] = self._represent_ref_io(
                    rhs
                )

        return out

    def _represent_interconnect(self, intr: Interconnect, module: Module) -> StructureInterconnect:
        managers = {}

        for i_mgr, par in intr.managers.items():
            i_mgr = i_mgr.resolve()

            instance_name = module.id.name if i_mgr.instance is None else i_mgr.instance.name

            if instance_name not in managers:
                managers[instance_name] = {}

            managers[instance_name][i_mgr.io.name] = par.to_dict()

        subordinates = {}

        for i_sub, par in intr.subordinates.items():
            i_sub = i_sub.resolve()

            instance_name = module.id.name if i_sub.instance is None else i_sub.instance.name

            if intr.memory_map and any(
                i_sub == entry.ref_iface for entry in intr.memory_map.map.values()
            ):
                continue

            if instance_name not in subordinates:
                subordinates[instance_name] = {}

            subordinates[instance_name][i_sub.io.name] = par.to_dict()

        return StructureInterconnect(
            type=INTERCONNECT_NAMES[type(intr)],
            clock=self._represent_ref_io(intr.clock) if intr.clock else None,
            reset=self._represent_ref_io(intr.reset) if intr.reset else None,
            params=intr.params.to_dict(),
            managers=managers,
            subordinates=subordinates,
            memory_map=intr.memory_map and intr.memory_map.name,
        )

    def _represent_clock_domain(self, clock_dom: ClockDomain) -> StructureClockDomain:
        ref_port = self._represent_ref_io(clock_dom.clock) if clock_dom.clock else None
        return StructureClockDomain(signal=ref_port)

    def _represent_reset_domain(self, reset_dom: ResetDomain) -> StructureResetDomain:
        ref_port = self._represent_ref_io(reset_dom.reset) if reset_dom.reset else None
        return StructureResetDomain(
            signal=ref_port,
            polarity=reset_dom.polarity.value,
            synchronous_to=reset_dom.synchronous_to and reset_dom.synchronous_to.name,
        )

    def _represent_memory_map(self, mmap: MemoryMap) -> dict[str, MemoryMapSubordinate]:
        out = {}

        for addr, sub in mmap.map.items():
            ref = sub.ref_iface

            if ref.instance is None:
                raise ModuleDescriptionBackendException(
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

    @staticmethod
    def _reference_name(ref: ReferencedIO) -> str:
        if isinstance(ref, ReferencedPort) and ref.select.ops:
            return str(PortSelector.from_referenced_port(ref))
        return ref.io.name

    def _represent_ref_io(self, ref: ReferencedIO) -> Union[str, tuple[str, str]]:
        name = self._reference_name(ref)
        if ref.is_external:
            return name
        assert ref.instance is not None
        return (ref.instance.name, name)

    def _represent_structure(self, module: Module) -> ModuleStructure:
        return ModuleStructure(
            ips={instance.name: self._represent_ip(instance) for instance in module.components},
            connections=self._represent_connections(module),
            interconnects={
                item.name: self._represent_interconnect(item, module)
                for item in module.interconnects
            },
            clock_domains={
                domain.name: self._represent_clock_domain(domain) for domain in module.clock_domains
            },
            reset_domains={
                domain.name: self._represent_reset_domain(domain) for domain in module.reset_domains
            },
            memory_maps={
                name: self._represent_memory_map(memory_map)
                for name, memory_map in module.memory_maps.items()
            },
        )


class ModulePositionsBackend:
    def represent(self, name: str, positions: dict[Identifier, Positions]) -> ModulePositionsOutput:
        out = ModulePositions(modules=[self._represent(id, pos) for id, pos in positions.items()])

        return ModulePositionsOutput(
            base_name=name,
            positions=out,
        )

    def _represent(self, id: Identifier, pos: Positions) -> ModulePositionDefinition:
        inverters = []

        for (src, tgt), inv_pos in pos.inverters.items():
            inverters.append(
                InverterPosition(
                    source=self._represent_io(src),
                    target=self._represent_io(tgt),
                    position=inv_pos,
                )
            )

        def _repr_nodes(nodes: dict[str, tuple[float, float]]) -> list[NodePosition]:
            return [
                NodePosition(
                    name=name,
                    position=position,
                )
                for name, position in nodes.items()
            ]

        return ModulePositionDefinition(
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

    def serialize(self, repr: ModulePositionsOutput) -> Iterator[BackendOutputInfo]:
        out = repr.positions.to_yaml()
        yield BackendOutputInfo(content=out, filename=f"{repr.base_name}.kpm_positions.yaml")
