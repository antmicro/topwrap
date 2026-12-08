# Copyright (c) 2024-2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator, Mapping, Optional, Union

from topwrap.model.config import ConfigDescription
from topwrap.model.connections import (
    Clock,
    Connection,
    InterfaceConnection,
    Port,
    PortConnection,
    ReferencedInterface,
    ReferencedIO,
    ReferencedPort,
    Reset,
    ResetPolarity,
)
from topwrap.model.interconnect import Interconnect, InterconnectSubordinateParams
from topwrap.model.interface import Interface
from topwrap.model.memory_map import MemoryMap
from topwrap.model.misc import (
    ElaboratableValue,
    ExtensionData,
    FileReference,
    Identifier,
    Implementation,
    ModelBase,
    ObjectId,
    Parameter,
    QuerableView,
    VariableName,
    set_parent,
)

logger = logging.getLogger(__name__)


@dataclass
class GeneratorInvocation:
    provider: str
    options: dict[str, Any] = field(default_factory=dict)


class ModuleInstance(ModelBase):
    """
    Represents an instantiated module with values supplied for
    its appropriate respective parameters. This class is necessary
    to differentiate multiple instances of the same module in a design.
    """

    #: The name of this instance. It corresponds to "instance_name" in
    #: this exemplary Verilog construct:
    #: ``MODULE #(.WIDTH(32)) instance_name (.clk(clk));``
    name: VariableName

    #: The module that this is an instance of. Corresponds to "MODULE" in
    #: the Verilog construct defined above.
    module: Module

    #: Concrete parameter values for the module that this is an instance of.
    #: Corresponds to "#(.WIDTH(32))" in the above Verilog construct.
    parameters: dict[ObjectId[Parameter], ElaboratableValue]

    #: Assignments between this instance's clock inputs and clock domains.
    clocks: dict[ObjectId[Clock], Optional[ClockDomain]]

    #: Assignments between this instance's reset inputs and reset domains.
    resets: dict[ObjectId[Reset], Optional[ResetDomain]]

    #: Generator recipe used to recreate this instance's module.
    generator: Optional[GeneratorInvocation]

    #: Reference to the module that contains this component.
    parent: Module

    def __init__(
        self,
        *,
        name: VariableName,
        module: Module,
        parameters: Mapping[ObjectId[Parameter], ElaboratableValue] = {},
        clocks: Mapping[ObjectId[Clock], ClockDomain] = {},
        resets: Mapping[ObjectId[Reset], ResetDomain] = {},
        generator: Optional[GeneratorInvocation] = None,
    ) -> None:
        super().__init__()
        self.name = name
        self.module = module
        self.parameters = {}
        self.clocks = {}
        self.resets = {}
        self.parameters.update(parameters)
        self.clocks.update(clocks)
        self.resets.update(resets)
        self.generator = generator


class ClockDomain(ModelBase):
    """This class represents a clock domain defined within a design."""

    name: VariableName

    #: Reference to a port acting as the source for this clock domain.
    # in a WIP the domain may be undriven
    clock: Optional[ReferencedPort] = None

    #: Reference to the module that contains this clock domain.
    parent: Module

    def __init__(self, *, name: str, clock: Optional[ReferencedPort] = None):
        super().__init__()
        self.name = name
        self.clock = clock


class ResetDomain(ModelBase):
    """This class represents a reset domain defined within a design."""

    name: VariableName

    #: Reference to a port acting as the source for this reset domain.
    # in a WIP the domain may be undriven
    reset: Optional[ReferencedPort] = None

    #: Polarity of the reset signal.
    polarity: ResetPolarity

    #: Clock domain to which this reset domain is synchronous to.
    #: ``None`` if the reset signal is asynchronous.
    synchronous_to: Optional[ClockDomain]

    #: Reference to the module that contains this reset domain.
    parent: Module

    def __init__(
        self,
        *,
        name: str,
        reset: Optional[ReferencedPort],
        polarity: ResetPolarity,
        synchronous_to: Optional[ClockDomain] = None,
    ):
        super().__init__()
        self.name = name
        self.reset = reset
        self.polarity = polarity
        self.synchronous_to = synchronous_to


class ModuleDomainException(Exception):
    """Error relating to clock and reset domains within a design."""

    pass


class Module(ModelBase):
    """
    The top-level class of the IR. It fully represents
    the public interface of a HDL module, holding definitions of all of its
    structured ports and interfaces, parameters, and optionally its inner
    block design if available.

    A module with ``Implementation.GENERATED`` has an inner block design made of
    instances of other modules (components) and connections between them, each other,
    and external ports of this module. Other modules represent existing HDL.
    """

    id: Identifier

    _refs: list[FileReference]
    _ports: list[Port]
    _parameters: list[Parameter]
    _interfaces: list[Interface]
    _clocks: list[Clock]
    _resets: list[Reset]
    _extensions: list[ExtensionData]
    implementation: Implementation
    _components: list[ModuleInstance]
    _interconnects: list[Interconnect]
    _connections: list[Connection]
    _clock_domains: list[ClockDomain]
    _reset_domains: list[ResetDomain]
    memory_maps: dict[str, MemoryMap]
    config: Optional[ConfigDescription]

    def __init__(
        self,
        *,
        id: Identifier,
        refs: Iterable[FileReference] = (),
        ports: Iterable[Port] = (),
        parameters: Iterable[Parameter] = (),
        interfaces: Iterable[Interface] = (),
        clocks: Iterable[Clock] = (),
        resets: Iterable[Reset] = (),
        extensions: Iterable[ExtensionData] = (),
        implementation: Implementation = Implementation.EXTERNAL,
        components: Iterable[ModuleInstance] = (),
        interconnects: Iterable[Interconnect] = (),
        connections: Iterable[Connection] = (),
        clock_domains: Iterable[ClockDomain] = (),
        reset_domains: Iterable[ResetDomain] = (),
        memory_maps: Optional[dict[str, MemoryMap]] = None,
        config: Optional[ConfigDescription] = None,
    ) -> None:
        super().__init__()
        self.id = id
        self._refs = []
        self._ports = []
        self._parameters = []
        self._interfaces = []
        self._clocks = []
        self._resets = []
        self._extensions = []
        self.implementation = implementation
        self._components = []
        self._interconnects = []
        self._connections = []
        self._clock_domains = []
        self._reset_domains = []
        self.memory_maps = {}
        self.config = None

        for port in ports:
            self.add_port(port)
        for param in parameters:
            self.add_parameter(param)
        for intf in interfaces:
            self.add_interface(intf)
        for ref in refs:
            self.add_reference(ref)
        for clock in clocks:
            self.add_clock(clock)
        for reset in resets:
            self.add_reset(reset)
        for metadata in extensions:
            self.add_extensions(metadata)

        if memory_maps is not None:
            self.add_memory_maps(memory_maps)
        for component in components:
            self.add_component(component)
        for intercon in interconnects:
            self.add_interconnect(intercon)
        for conn in connections:
            self.add_connection(conn)
        for domain in clock_domains:
            self.add_clock_domain(domain)
        for domain in reset_domains:
            self.add_reset_domain(domain)
        if config is not None:
            self.add_config(config)

    @property
    def ports(self) -> QuerableView[Port]:
        return QuerableView(self._ports)

    @property
    def parameters(self) -> QuerableView[Parameter]:
        return QuerableView(self._parameters)

    @property
    def interfaces(self) -> QuerableView[Interface]:
        return QuerableView(self._interfaces)

    @property
    def ios(self) -> QuerableView[Union[Port, Interface]]:
        """Returns a combined view on both ports and interfaces"""

        return QuerableView(self._ports, self._interfaces)

    @property
    def refs(self) -> QuerableView[FileReference]:
        """
        Returns references to external files that define this module, if any.
        This information is generally added by the respective frontend used to parse this module.
        """

        return QuerableView(self._refs)

    @property
    def clocks(self) -> QuerableView[Clock]:
        return QuerableView(self._clocks)

    @property
    def resets(self) -> QuerableView[Reset]:
        return QuerableView(self._resets)

    @property
    def extensions(self) -> QuerableView[ExtensionData]:
        return QuerableView(self._extensions)

    def add_port(self, port: Port):
        set_parent(port, self)
        self._ports.append(port)

    def add_parameter(self, parameter: Parameter):
        set_parent(parameter, self)
        self._parameters.append(parameter)

    def add_interface(self, interface: Interface):
        set_parent(interface, self)
        self._interfaces.append(interface)

    def add_reference(self, ref: FileReference):
        self._refs.append(ref)

    def add_clock(self, clock: Clock):
        set_parent(clock, self)
        self._clocks.append(clock)

    def add_reset(self, reset: Reset):
        set_parent(reset, self)
        self._resets.append(reset)

    def add_extensions(self, extension_data: ExtensionData):
        set_parent(extension_data, self)
        self._extensions.append(extension_data)

    def non_intf_ports(self) -> Iterator[Port]:
        """Yield ports that don't realise signals of any interface"""

        used_ports = [
            sig.io
            for intf in self.interfaces
            for sig in intf.signals.values()
            if sig is not None and sig.io is not None
        ]

        return (port for port in self.ports if port not in used_ports)

    def hierarchy(self: Module) -> QuerableView[Module]:
        """
        Traverses the entire hierarchy tree of this module
        in order, using a BFS algorithm. Returns every unique
        module encountered on the way. The result also includes
        the current module.
        """

        hier = []
        visited = {self._id}
        queue = deque([self])
        while len(queue) > 0:
            target = queue.popleft()
            hier.append(target)
            for comp in target.components:
                if comp.module._id not in visited:
                    visited.add(comp.module._id)
                    queue.append(comp.module)

        return QuerableView(hier)

    @property
    def has_structure(self) -> bool:
        return self.implementation is Implementation.GENERATED or any(
            (
                self._components,
                self._connections,
                self._interconnects,
                self._clock_domains,
                self._reset_domains,
                self.memory_maps,
            )
        )

    @property
    def components(self) -> QuerableView[ModuleInstance]:
        return QuerableView(self._components)

    @property
    def interconnects(self) -> QuerableView[Interconnect]:
        return QuerableView(self._interconnects)

    @property
    def connections(self) -> QuerableView[Connection]:
        return QuerableView(self._connections)

    @property
    def clock_domains(self) -> QuerableView[ClockDomain]:
        return QuerableView(self._clock_domains)

    @property
    def reset_domains(self) -> QuerableView[ResetDomain]:
        return QuerableView(self._reset_domains)

    def add_component(self, component: ModuleInstance):
        set_parent(component, self)
        self._components.append(component)

    def add_interconnect(self, interconnect: Interconnect):
        set_parent(interconnect, self)
        self._interconnects.append(interconnect)

    def add_connection(self, connection: Connection):
        set_parent(connection, self)
        self._connections.append(connection)

    def add_clock_domain(self, domain: ClockDomain):
        set_parent(domain, self)
        self._clock_domains.append(domain)

    def add_reset_domain(self, domain: ResetDomain):
        set_parent(domain, self)
        self._reset_domains.append(domain)

    def add_memory_maps(self, mem_maps: dict[str, MemoryMap]):
        for memory_map in mem_maps.values():
            memory_map.parent = self
        self.memory_maps.update(mem_maps)

    def add_config(self, config: ConfigDescription):
        self.config = config

    def connections_with(
        self, io: ReferencedIO
    ) -> Iterator[Union[ElaboratableValue, ReferencedIO]]:
        """
        Yields everything that is connected to a given IO.

        :param io: The IO of which connections to yield.
        """

        for conn in self.connections:
            if isinstance(io, ReferencedPort):
                if isinstance(conn.source, ReferencedPort) and io.overlaps(conn.source):
                    yield conn.target
                elif isinstance(conn.target, ReferencedPort) and io.overlaps(conn.target):
                    yield conn.source
            elif conn.source == io:
                yield conn.target
            elif conn.target == io:
                yield conn.source

    def lower_domains(self):
        """
        Lower clock/reset domain assignments into regular port connections.
        """

        def _ref_port_str(ref: ReferencedPort) -> str:
            if ref.external:
                return f"external port {ref.io.name}"
            else:
                assert ref.instance is not None
                return f"port {ref.instance.name}.{ref.io.name}"

        for comp in self.components:
            # Create clock connections
            for clock in comp.module.clocks:
                clock_dom = comp.clocks[clock._id]
                if clock_dom is None:
                    logger.warning(
                        f"Clock {clock.name} of module {comp.name} has no assigned domain"
                    )
                    continue

                if clock_dom.clock is None:
                    logger.warning(
                        f"Clock {clock.name} of module {comp.name} is not driven\n"
                        "This will make the design unsynthesizable"
                    )
                    continue

                logger.debug(
                    f"Connecting clock '{clock.name}' of module '{comp.name}' to "
                    f"clock domain '{clock_dom.name}' "
                    f"({_ref_port_str(clock_dom.clock)} to "
                    f"port {comp.name}.{clock.clock.name})"
                )

                self.add_connection(
                    PortConnection(
                        source=clock_dom.clock,
                        target=ReferencedPort(io=clock.clock, instance=comp),
                        infered_from_domain=True,
                    )
                )

            # Create reset connections
            for reset in comp.module.resets:
                reset_dom = comp.resets[reset._id]
                if reset_dom is None:
                    logger.warning(
                        f"Clock {reset.name} of module {comp.name} has no assigned domain"
                    )
                    continue

                if reset_dom.reset is None:
                    logger.warning(
                        f"Reset {reset.name} of module {comp.name} is not driven\n"
                        "This will make the design unsynthesizable"
                    )
                    continue

                invert = reset_dom.polarity is not reset.polarity

                if reset.synchronous_to:
                    if comp.clocks[reset.synchronous_to._id] is None:
                        logger.warning(
                            f"Reset {reset.name} is synchronous to clock"
                            f"{reset.synchronous_to.name}, which has an unassigned clock domain"
                        )

                # TODO: Insert synchronizer
                if reset.synchronous_to is not None and reset_dom.synchronous_to is None:
                    raise ModuleDomainException(
                        f"Reset '{reset.name}', which is synchronous to clock "
                        f"'{reset.synchronous_to.clock}' is connected to "
                        f"asynchronous reset domain '{reset_dom.name}'"
                    )

                if (
                    reset.synchronous_to is not None
                    and reset_dom.synchronous_to is not None
                    and (comp.clocks[reset.synchronous_to._id] != reset_dom.synchronous_to)
                ):
                    assert reset_dom.synchronous_to

                    clock_dom = comp.clocks[reset.synchronous_to._id]
                    clock_name = clock_dom.name if clock_dom else "unassigned domain"

                    raise ModuleDomainException(
                        f"Reset '{reset.name}', which is synchronous to clock domain "
                        f"'{clock_name}' is connected to "
                        f"reset domain '{reset_dom.name}', which is synchronous to "
                        f"clock domain '{reset_dom.synchronous_to.name}'"
                    )

                invert_msg = "(inverted due to polarity)" if invert else ""
                logger.debug(
                    f"Connecting reset '{reset.name}' of module '{comp.name}' to "
                    f"reset domain '{reset_dom.name}' "
                    f"({_ref_port_str(reset_dom.reset)} to "
                    f"port {comp.name}.{reset.reset.name}) {invert_msg}"
                )

                self.add_connection(
                    PortConnection(
                        source=reset_dom.reset,
                        target=ReferencedPort(io=reset.reset, instance=comp),
                        invert=invert,
                        infered_from_domain=True,
                    )
                )

        self.check_intf_cdc()

    def check_intf_cdc(self):
        # Check if any interface connections need CDC
        for conn in self.connections:
            if not isinstance(conn, InterfaceConnection):
                continue

            def _inst(ref: ReferencedInterface) -> str:
                return (
                    f"from instance '{ref.instance.name}'"
                    if ref.instance is not None
                    else "external"
                )

            src_io, tgt_io = conn.source.io, conn.target.io
            src_clk, tgt_clk = src_io.clock, tgt_io.clock
            src_inst, tgt_inst = _inst(conn.source), _inst(conn.target)

            # If no clocks are known, ignore this connection.
            if src_clk is None and tgt_clk is None:
                continue

            # If one side has a clock and the other doesn't, issue a warning.
            if (src_clk is None) != (tgt_clk is None):
                logger.warning(
                    f"Connection between interface '{src_io.name}' ({src_inst}) "
                    f"and interface '{tgt_io.name}' ({tgt_inst}) cannot be checked for "
                    "CDC: one of the interfaces does not have clock information."
                )
                continue

            assert src_clk is not None and tgt_clk is not None

            src_domain = conn.source.instance.clocks[src_clk._id] if conn.source.instance else None
            tgt_domain = conn.target.instance.clocks[tgt_clk._id] if conn.target.instance else None
            # Unassigned instance domains are reported by lower_domains.
            if (conn.source.instance and src_domain is None) or (
                conn.target.instance and tgt_domain is None
            ):
                continue
            if src_domain is not None and tgt_domain is not None:
                same_clock = src_domain == tgt_domain
            else:
                # External interfaces use the enclosing module's clock port directly.
                src_signal = (
                    src_domain.clock if src_domain else ReferencedPort.external(src_clk.clock)
                )
                tgt_signal = (
                    tgt_domain.clock if tgt_domain else ReferencedPort.external(tgt_clk.clock)
                )
                same_clock = src_signal == tgt_signal

            if not same_clock:
                # TODO: Insert a CDC block between the two sides of the connection if possible
                raise ModuleDomainException(
                    f"Connection between interface '{src_io.name}' ({src_inst}) "
                    f"and interface '{tgt_io.name}' ({tgt_inst}) crosses clock domains: "
                    f"former is driven by domain "
                    f"'{src_domain.name if src_domain else src_clk.name}', "
                    f"while latter is driven by domain "
                    f"'{tgt_domain.name if tgt_domain else tgt_clk.name}'."
                )

    def update_interconnects_from_memory_maps(self):
        for interconnect in self._interconnects:
            if interconnect.memory_map:
                for addr, entry in interconnect.memory_map.map.items():
                    iface = entry.ref_iface
                    size = None
                    # Memory-map entries override the size declared on the interface.
                    if iface.io.size is not None:
                        size = iface.io.size
                    if "size" in entry.parameters:
                        size = entry.parameters["size"]
                    if size is None:
                        raise Exception(
                            f"interface '{iface.io.name}' in memory map "
                            f"'{interconnect.memory_map.name}' has no size"
                        )
                    subordinate = InterconnectSubordinateParams(
                        address=ElaboratableValue(addr),
                        size=size
                        if isinstance(size, ElaboratableValue)
                        else ElaboratableValue(size),
                    )
                    interconnect.subordinates[iface._id] = subordinate
