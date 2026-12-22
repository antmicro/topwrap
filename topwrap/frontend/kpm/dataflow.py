# Copyright (c) 2025-2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import logging
import re
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import Iterable, Iterator, Optional, Union, cast

import yaml
from pipeline_manager.dataflow_builder.dataflow_builder import (
    DataflowGraph,
    GraphBuilder,
)
from pipeline_manager.dataflow_builder.dataflow_graph import AttributeType
from pipeline_manager.dataflow_builder.entities import Direction as KpmDirection
from pipeline_manager.dataflow_builder.entities import Interface as KpmInterface
from pipeline_manager.dataflow_builder.entities import Node, NodeAttributeType, Property

from topwrap.backend.kpm.common import (
    ClockDomainMetanode,
    ConstMetanode,
    DomainMetanodeStrings,
    IdentifierMetanode,
    InterconnectMetanode,
    InverterMetanode,
    IoMetanodes,
    Positions,
    ResetDomainMetanode,
    id_to_kpm_name,
)
from topwrap.backend.kpm.common import InterconnectMetanodeStrings as IMS
from topwrap.backend.kpm.specification import KpmSpecificationBackend
from topwrap.backend.yaml.backend import ModuleDescriptionBackend
from topwrap.backend.yaml.common.module_schema import ModuleStructure
from topwrap.frontend.kpm.common import (
    KpmFrontendParseException,
    is_metanode,
    kpm_dir_to_ir_intf,
    kpm_dir_to_ir_port,
    kpm_val_to_elab_val,
)
from topwrap.frontend.yaml.module import ModuleDescriptionFrontend
from topwrap.interconnects.types import INTERCONNECT_TYPES
from topwrap.kpm_common import SPECIFICATION_VERSION
from topwrap.model.config import ConfigDescription
from topwrap.model.connections import (
    Clock,
    Connection,
    ConstantConnection,
    InterfaceConnection,
    Port,
    PortConnection,
    ReferencedInterface,
    ReferencedIO,
    ReferencedPort,
    Reset,
    ResetPolarity,
)
from topwrap.model.hdl_types import Bit, ElabvalueEvaluator, Logic
from topwrap.model.interconnect import Interconnect
from topwrap.model.interface import Interface
from topwrap.model.misc import (
    ElaboratableValue,
    FileReference,
    Identifier,
    ObjectId,
    QuerableView,
)
from topwrap.model.module import (
    ClockDomain,
    GeneratorInvocation,
    Implementation,
    Module,
    ModuleInstance,
    ResetDomain,
)
from topwrap.util import JsonType, UnreachableError

KpmIntfId = str
ConIface = ReferencedIO | ElaboratableValue | None
ConType = tuple[ConIface, ConIface, bool]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class KpmUniqueInterface:
    """
    This class represents a unique instance of a KPM interface
    discriminated by both the graph and the interface itself.
    This is done because in KPM there can be multiple interfaces on
    different subgraph levels with the same ID.
    """

    graph: DataflowGraph
    interface: KpmInterface

    def __hash__(self) -> int:
        return hash((self.graph.id, self.interface.id))

    def __eq__(self, value: object) -> bool:
        if isinstance(value, KpmUniqueInterface):
            return self.graph.id == value.graph.id and self.interface.id == value.interface.id
        return NotImplemented


class _KpmDataflowInstanceData:
    """
    This class initially parses and holds various mappings between
    KPM and Topwrap entities that are crucial to correctly and efficiently
    parse the entire dataflow into an IR Module in ``KpmDataflowFrontend``.
    """

    #: Uses KPM dataflow builder API to parse raw dataflow
    flow: GraphBuilder

    #: Stores a mapping between a KPM interface and the IR endpoint
    #: (a port, an interface or a constant) that this KPM interface represents
    refmap: dict[KpmUniqueInterface, Union[ReferencedIO, ElaboratableValue]]

    #: Remembers which KPM interfaces were already handled by `_create_interconnect()`
    skip_iface_conns: list[KpmInterface]

    #: Holds a mapping between (KPM graph + KPM interface) and the KPM node owning that intf.
    intfnodemap: dict[KpmUniqueInterface, Node]

    #: Maps a KPM interface to every other interface connected to it
    intfconnmap: dict[KpmIntfId, list[KpmUniqueInterface]]

    #: List of all inverter nodes.
    inverters: list[Node]

    #: Maps inverter interfaces to their nodes of origin.
    inverter_intfs: dict[KpmUniqueInterface, Node]

    #: Maps between inverter nodes and interfaces connected to their inputs.
    to_inverter_conns: dict[str, KpmUniqueInterface]

    #: Maps between inverter nodes and interfaces connected to their outputs.
    from_inverter_conns: dict[str, KpmUniqueInterface]

    #: List of clock domain nodes.
    clock_doms: list[Node]

    #: Maps between clock domain interfaces and their nodes of origin.
    clock_dom_intfs: dict[KpmUniqueInterface, Node]

    #: Maps between clock domain nodes and interfaces connected to their inputs.
    to_clock_dom_conns: dict[str, KpmUniqueInterface]

    #: List of reset domain nodes.
    reset_doms: list[Node]

    #: Maps between reset domain interfaces and their nodes of origin.
    reset_dom_intfs: dict[KpmUniqueInterface, Node]

    #: Maps between reset domain nodes and interfaces connected to their inputs.
    to_reset_dom_conns: dict[str, KpmUniqueInterface]

    #: Maps clock inputs of a particular instance to the domain names they're assigned to.
    pending_clk_assignments: dict[tuple[ObjectId[ModuleInstance], ObjectId[Clock]], str]

    #: Maps reset inputs of a particular instance to the domain names they're assigned to.
    pending_rst_assignments: dict[tuple[ObjectId[ModuleInstance], ObjectId[Reset]], str]

    #: Map of modules to their node positions
    _positions: dict[ObjectId[Module], Positions]

    #: List of pending connections:
    pending_connections: dict[ObjectId[Module], list[ConType]]

    #: List of connections that were inferred from domains and shall be skipped
    inferred_cons: dict[ObjectId[Module], list[ConType]]

    def __init__(self, spec: JsonType, flow: JsonType):
        self.refmap = {}
        self.skip_iface_conns = []
        self.intfnodemap = {}
        self.intfconnmap = {}

        self.inverters = []
        self.inverter_intfs = {}
        self.to_inverter_conns = {}
        self.from_inverter_conns = {}

        self.clock_doms = []
        self.clock_dom_intfs = {}
        self.to_clock_dom_conns = {}

        self.reset_doms = []
        self.reset_dom_intfs = {}
        self.to_reset_dom_conns = {}

        self.pending_clk_assignments = {}
        self.pending_rst_assignments = {}

        self._positions = {}

        self.pending_connections = {}
        self.inferred_cons = {}

        self.flow = GraphBuilder(spec, SPECIFICATION_VERSION)

        self.flow.load_graphs(flow, skip_validation=True)
        for graph in self.flow.graphs:
            for node in graph._nodes.values():
                for intf in node.interfaces:
                    self.intfnodemap[KpmUniqueInterface(graph, intf)] = node
            for conn in graph._connections.values():
                src, trg = conn.from_interface, conn.to_interface
                self.intfconnmap.setdefault(src.id, []).append(KpmUniqueInterface(graph, trg))
                self.intfconnmap.setdefault(trg.id, []).append(KpmUniqueInterface(graph, src))

    def positions_of(self, mod: Module) -> Positions:
        if mod._id not in self._positions:
            self._positions[mod._id] = Positions()

        return self._positions[mod._id]


class KpmDataflowFrontend:
    #: Internal specification created from loaded IR modules
    _spec: JsonType

    #: Holds a mapping between KPM node names and IR modules
    _modmap: dict[str, Module]

    #: Holds a mapping between KPM node names and config data
    _confmap: dict[str, ConfigDescription]
    _subgraph_cache: dict[str, Module]

    def __init__(self, modules: Iterable[Module], top: Optional[Module] = None) -> None:
        """
        :param modules: A collection of modules which can potentially
            be used in subsequent dataflows.
        """

        super().__init__()
        self._modmap = {}
        self._confmap = {}
        self._subgraph_cache = {}
        self._modids = modids = {m.id: m for m in modules}
        self._top = top

        spec = KpmSpecificationBackend.default()
        for mod in modules:
            spec.add_module(mod)
        for node in spec._spec._get_nodes(False):
            if (add := node.get("additionalData", None)) is not None:
                self._modmap[node["name"]] = modids[Identifier(**add["full_module_id"])]
                if (conf := add.get("config", None)) is not None:
                    self._confmap[node["name"]] = ConfigDescription.from_dict(conf)
        self._spec = spec.build()

    def parse(
        self,
        dataflow: JsonType,
        source: Optional[Path] = None,
        target_subgraph_id: Optional[str] = None,
    ) -> tuple[Module, dict[Identifier, Positions]]:
        """
        Parses a structure representing a KPM dataflow
        into a top-level `Module` with a design.

        :param dataflow: The dataflow in the parsed JSON format
        :param target_subgraph: The id of the subgraph to be parsed instead of the toplevel graph
        """

        data = _KpmDataflowInstanceData(self._spec, dataflow)
        self._subgraph_cache.clear()

        tgt = None
        if target_subgraph_id is None:
            assert data.flow.entry_graph is not None
            tgt = data.flow.entry_graph
        else:
            for graph in data.flow.graphs:
                if graph.id == target_subgraph_id:
                    tgt = graph
        assert tgt is not None
        original = self._top if target_subgraph_id is None else None
        module = self._parse(source, tgt, data, original)
        self._add_module_file_ref(module, original)
        return module, {mid.resolve().id: pos for mid, pos in data._positions.items()}

    @property
    def subgraph_modules(self) -> dict[str, Module]:
        """Modules parsed from subgraphs by the last `parse`, keyed on graph ID."""
        return dict(self._subgraph_cache)

    def _validate_domain_names(self, graph: DataflowGraph) -> None:
        domain_names = set[tuple[str, str]]()
        for node in graph._nodes.values():
            if node.name in (ClockDomainMetanode.name, ResetDomainMetanode.name):
                name = node.get_property("Domain")
                key = (node.name, name)
                if key in domain_names:
                    raise KpmFrontendParseException(f"Duplicate {node.name.lower()} name '{name}'")
                domain_names.add(key)

    def _parse(
        self,
        source: Optional[Path],
        graph: DataflowGraph,
        data: _KpmDataflowInstanceData,
        original: Optional[Module] = None,
    ) -> Module:
        """
        :param original: The module the graph was created from, whose declaration
            is kept even if the graph renames it.
        """
        if (graph.additional_data or {}).get("has_selected_connections"):
            raise KpmFrontendParseException(
                "This graph contains selected port connections, which cannot be restored "
                "from the GUI. Use the module YAML to preserve the selections."
            )
        self._validate_domain_names(graph)
        mod = self._create_graph_module(source, graph, original)

        unrealised_intrs = list[Node]()

        for node in graph._nodes.values():
            if not is_metanode(node.name):
                mod.add_component(self._create_mod_instance(source, graph, node, data))
                if node.position:
                    name = node.instance_name or node.name
                    data.positions_of(mod).components[name] = (node.position.x, node.position.y)
            else:
                if node.name == InterconnectMetanode.name:
                    unrealised_intrs.append(node)
                elif node.name == ConstMetanode.name:
                    data.refmap[KpmUniqueInterface(graph, node.interfaces[0])] = ElaboratableValue(
                        node.properties[0].value
                    )
                    if node.position:
                        data.positions_of(mod).constants[node.properties[0].value] = (
                            node.position.x,
                            node.position.y,
                        )
                elif node.name == IdentifierMetanode.name:
                    name = self._parse_property(node, "Name").value
                    vendor = self._parse_property(node, "Vendor").value
                    library = self._parse_property(node, "Library").value
                    version = self._parse_property(node, "Version").value

                    mod.id = Identifier(name=name, vendor=vendor, library=library, version=version)
                    if node.position:
                        data.positions_of(mod).identifier = (node.position.x, node.position.y)
                elif node.name in [mnode.value.name for mnode in IoMetanodes]:
                    self._check_io_metanode(node)
                elif node.name == InverterMetanode.name:
                    data.inverters.append(node)
                    data.inverter_intfs[KpmUniqueInterface(graph, node.interfaces[0])] = node
                    data.inverter_intfs[KpmUniqueInterface(graph, node.interfaces[1])] = node
                elif node.name == ClockDomainMetanode.name:
                    data.clock_doms.append(node)
                    data.clock_dom_intfs[KpmUniqueInterface(graph, node.interfaces[0])] = node
                elif node.name == ResetDomainMetanode.name:
                    data.reset_doms.append(node)
                    data.reset_dom_intfs[KpmUniqueInterface(graph, node.interfaces[0])] = node

            for intf in node.interfaces:
                if intf.external_name is not None:
                    self._add_external(mod, KpmUniqueInterface(graph, intf), node, data)

        for node in unrealised_intrs:
            mod.add_interconnect(self._create_interconnect(graph, node, data))
            if node.position:
                name = node.instance_name or node.name
                data.positions_of(mod).interconnects[name] = (node.position.x, node.position.y)

        self._retain_graph_io(mod, graph)
        self._process_connections(mod, data, graph)

        self._create_inverter_conns(mod, data, graph)
        self.update_ip_domains(mod, data)

        self._realize_connections(mod, data)

        self._create_clock_domains(mod, data, graph)
        self._create_reset_domains(mod, data, graph)
        self._realize_clock_reset_assignments(mod, data)
        self._restore_memory_maps(mod, graph)

        self._add_config(mod.id, mod)
        mod.implementation = Implementation(
            (graph.additional_data or {}).get("implementation", "generated")
        )
        return mod

    def _restore_memory_maps(self, mod: Module, graph: DataflowGraph):
        metadata = graph.additional_data or {}
        if "memory_maps" not in metadata:
            return
        maps = {name: {} for name in metadata["memory_maps"]}
        for node in graph._nodes.values():
            for name, entries in (node.additional_data or {}).get("memory_maps", {}).items():
                maps.setdefault(name, {})[node.instance_name or node.name] = entries
        description = ModuleStructure.from_dict({"memory_maps": maps})
        ModuleDescriptionFrontend()._parse_memory_maps(mod, description.memory_maps)
        associations = {
            node.id: node.additional_data["memory_map"]
            for node in graph._nodes.values()
            if (node.additional_data or {}).get("memory_map") is not None
        }
        for node_id, name in associations.items():
            if (node := graph._nodes.get(node_id)) is None:
                continue
            interconnect = mod.interconnects.find_by_name_or_error(node.instance_name or node.name)
            interconnect.memory_map = mod.memory_maps[name]
            updated = {}
            for address, entry in interconnect.memory_map.map.items():
                for reference, params in interconnect.subordinates.items():
                    if reference.resolve() == entry.ref_iface:
                        entry.ref_iface = reference.resolve()
                        address = params.address.elaborate()
                        entry.parameters["size"] = params.size
                        break
                else:
                    # A subordinate disconnected in the GUI leaves the memory map.
                    continue
                if address in updated:
                    raise KpmFrontendParseException(
                        f"Duplicate address {address} in memory map '{name}'"
                    )
                updated[address] = entry
            interconnect.memory_map.map = updated

    def _create_graph_module(
        self, source: Optional[Path], graph: DataflowGraph, original: Optional[Module]
    ) -> Module:
        mod = Module(
            id=Identifier(f"anon_{graph.id}"),
            refs=[FileReference(source)] if source else (),
        )
        for node in graph._nodes.values():
            if node.name == IdentifierMetanode.name:
                identifier = Identifier(
                    name=self._parse_property(node, "Name").value,
                    vendor=self._parse_property(node, "Vendor").value,
                    library=self._parse_property(node, "Library").value,
                    version=self._parse_property(node, "Version").value,
                )
                if (known := original or self._modids.get(identifier)) is not None:
                    declaration = ModuleDescriptionBackend(include_structure=False).represent(known)
                    mod = ModuleDescriptionFrontend(
                        interfaces=[interface.definition for interface in known.interfaces]
                    ).parse(None, declaration.description)
                    if source is not None:
                        mod.add_reference(FileReference(source))
                break
        mod.implementation = Implementation.GENERATED
        return mod

    def _retain_graph_io(self, mod: Module, graph: DataflowGraph):
        exposed = {
            interface.external_name
            for node in graph._nodes.values()
            for interface in node.interfaces
            if interface.external_name is not None
        }
        mod._interfaces = [interface for interface in mod.interfaces if interface.name in exposed]
        signals = {
            reference.io._id
            for interface in mod.interfaces
            for reference in interface.signals.values()
            if reference is not None
        }
        mod._ports = [port for port in mod.ports if port.name in exposed or port._id in signals]
        mod._clocks = [clock for clock in mod.clocks if clock.clock in mod.ports]
        mod._resets = [reset for reset in mod.resets if reset.reset in mod.ports]

    def _check_io_metanode(self, node: Node):
        exposed = next((itf for itf in node.interfaces if itf.external_name is not None), None)
        if not exposed:
            raise KpmFrontendParseException(
                f"External IO metanode '{node.instance_name}'"
                f"({node.id}) doesn't have an exposed interface"
            )
        if not exposed.name == "external":
            raise KpmFrontendParseException(
                f"External IO metanode '{node.instance_name}'"
                f"({node.id}) exposes the wrong interface"
            )

    @staticmethod
    def _add_module_file_ref(mod: Module, original: Optional[Module]):
        """Keep the YAML file of the module the graph was created from, even if renamed."""
        if original is not None:
            for ref in original.refs:
                if ref.file.suffix in (".yaml", ".yml"):
                    mod.add_reference(ref)

    def _add_config(self, id: Identifier, des: Module):
        if (config := self._confmap.get(id_to_kpm_name(id), None)) is not None:
            des.add_config(config)

    def _process_connections(
        self,
        mod: Module,
        data: _KpmDataflowInstanceData,
        graph: DataflowGraph,
    ):
        for conn in graph._connections.values():
            if not isinstance(conn.from_interface, KpmInterface) or not isinstance(
                conn.to_interface, KpmInterface
            ):
                raise KpmFrontendParseException("Connections to KPM bus stubs are not supported")
            from_uniq = KpmUniqueInterface(graph, conn.from_interface)
            to_uniq = KpmUniqueInterface(graph, conn.to_interface)
            special_conn = False

            if from_uniq in data.inverter_intfs:
                data.from_inverter_conns[data.inverter_intfs[from_uniq].id] = to_uniq
                special_conn = True

            if to_uniq in data.inverter_intfs:
                data.to_inverter_conns[data.inverter_intfs[to_uniq].id] = from_uniq
                special_conn = True

            if to_uniq in data.clock_dom_intfs:
                data.to_clock_dom_conns[data.clock_dom_intfs[to_uniq].id] = from_uniq
                special_conn = True

            if to_uniq in data.reset_dom_intfs:
                data.to_reset_dom_conns[data.reset_dom_intfs[to_uniq].id] = from_uniq
                special_conn = True

            if special_conn:
                continue

            if (
                conn.from_interface not in data.skip_iface_conns
                and conn.to_interface not in data.skip_iface_conns
            ):
                data.pending_connections.setdefault(mod._id, []).append(
                    (data.refmap.get(from_uniq), data.refmap.get(to_uniq), False)
                )

    def _create_inverter_conns(
        self,
        mod: Module,
        data: _KpmDataflowInstanceData,
        graph: DataflowGraph,
    ):
        for node in data.inverters:
            if node.id not in graph._nodes:
                continue
            if node.id not in data.to_inverter_conns:
                raise KpmFrontendParseException(
                    f"Inverter node ({node.id}) does not have anything connected to it's input"
                )

            if node.id not in data.from_inverter_conns:
                raise KpmFrontendParseException(
                    f"Inverter node ({node.id}) does not have anything connected to it's output"
                )

            from_intf = data.to_inverter_conns[node.id]
            to_intf = data.from_inverter_conns[node.id]

            if from_intf not in data.refmap:
                raise KpmFrontendParseException(
                    f"Inverter node ({node.id}) input is not connected to a module or external port"
                )

            if to_intf not in data.refmap:
                raise KpmFrontendParseException(
                    f"Inverter node ({node.id}) output is not connected to a "
                    "module or external port"
                )

            data.pending_connections.setdefault(mod._id, []).append(
                (
                    data.refmap.get(from_intf),
                    data.refmap.get(to_intf),
                    True,
                )
            )

            if node.position:
                from_refio = data.refmap.get(from_intf)
                to_refio = data.refmap.get(to_intf)

                assert isinstance(from_refio, ReferencedPort)
                assert isinstance(to_refio, ReferencedPort)

                sinst = from_refio.instance and from_refio.instance.name
                sio = from_refio.io.name
                tinst = to_refio.instance and to_refio.instance.name
                tio = to_refio.io.name

                key = ((sinst, sio), (tinst, tio))
                data.positions_of(mod).inverters[key] = (node.position.x, node.position.y)

    def _realize_connections(self, mod: Module, data: _KpmDataflowInstanceData):
        p_cons = data.pending_connections.get(mod._id, [])
        i_cons = data.inferred_cons.get(mod._id, [])

        for con in p_cons:
            inferred = con in i_cons
            mod.add_connection(self._create_connection(con[0], con[1], con[2], inferred))

    def _create_clock_domains(
        self,
        mod: Module,
        data: _KpmDataflowInstanceData,
        graph: DataflowGraph,
    ):
        for dom in data.clock_doms:
            if dom.id not in graph._nodes:
                continue
            props = QuerableView(dom.properties)

            name = props.find_by_name_or_error(DomainMetanodeStrings.DOMAIN_PROP.value).value
            if intf := data.to_clock_dom_conns.get(dom.id, None):
                port = data.refmap.get(intf)
                assert isinstance(port, ReferencedPort)
            else:
                port = None

            mod.add_clock_domain(
                ClockDomain(
                    name=name,
                    clock=port,
                )
            )
            if dom.position:
                data.positions_of(mod).clock_domains[name] = (dom.position.x, dom.position.y)

    def _create_reset_domains(
        self,
        mod: Module,
        data: _KpmDataflowInstanceData,
        graph: DataflowGraph,
    ):
        for dom in data.reset_doms:
            if dom.id not in graph._nodes:
                continue
            props = QuerableView(dom.properties)

            name = props.find_by_name_or_error(DomainMetanodeStrings.DOMAIN_PROP.value).value
            if intf := data.to_reset_dom_conns.get(dom.id, None):
                port = data.refmap.get(intf)
                assert isinstance(port, ReferencedPort)
            else:
                port = None

            polarity = ResetPolarity(
                props.find_by_name_or_error(DomainMetanodeStrings.POLARITY_PROP.value).value
            )
            clock_name = props.find_by_name_or_error(DomainMetanodeStrings.SYNCHR_PROP.value).value

            synchronous_to = None
            if clock_name and clock_name != "none":
                synchronous_to = mod.clock_domains.find_by_name(clock_name)
                if not synchronous_to:
                    raise KpmFrontendParseException(
                        f"Reset domain '{name}' synchronous to non-existent clock '{clock_name}'"
                    )

            mod.add_reset_domain(
                ResetDomain(
                    name=name,
                    reset=port,
                    polarity=polarity,
                    synchronous_to=synchronous_to,
                )
            )
            if dom.position:
                data.positions_of(mod).reset_domains[name] = (dom.position.x, dom.position.y)

    def _realize_clock_reset_assignments(
        self,
        mod: Module,
        data: _KpmDataflowInstanceData,
    ):
        for (inst_id, clk_id), dom_name in data.pending_clk_assignments.items():
            inst = inst_id.resolve()
            if inst.parent is not mod:
                continue
            dom = mod.clock_domains.find_by_name(dom_name)
            if dom is None:
                logger.warning(
                    f"Clock '{clk_id.resolve().name}' of instance '{inst.name}' of "
                    f"module '{mod.id.name}' references non-existent clock domain '{dom_name}'"
                )

            inst.clocks[clk_id] = dom

        for (inst_id, rst_id), dom_name in data.pending_rst_assignments.items():
            inst = inst_id.resolve()
            if inst.parent is not mod:
                continue
            dom = mod.reset_domains.find_by_name(dom_name)
            if dom is None:
                logger.warning(
                    f"Reset '{rst_id.resolve().name}' of instance '{inst.name}' of "
                    f"module '{mod.id.name}' references non-existent reset domain '{dom_name}'"
                )

            inst.resets[rst_id] = dom

    def _create_mod_instance(
        self,
        source: Optional[Path],
        graph: DataflowGraph,
        node: Node,
        data: _KpmDataflowInstanceData,
    ) -> ModuleInstance:
        if node.subgraph is not None:
            subg = data.flow.get_graph_by_id(node.subgraph)
            module = self._subgraph_cache.get(subg.id)
            if module is None:
                # Inline subgraphs have no source file of their own.
                original = self._modmap.get(node.name)
                module = self._parse(None, subg, data, original)
                self._add_module_file_ref(module, original)
                self._subgraph_cache[subg.id] = module
        else:
            module = self._modmap.get(node.name)
            if module is None:
                raise KpmFrontendParseException(
                    f"Definition of module '{node.name}' not found in loaded modules"
                )

        inst = ModuleInstance(name=node.instance_name or node.name, module=module)
        generator = (node.additional_data or {}).get("generator")
        if generator is not None:
            inst.generator = GeneratorInvocation(**yaml.safe_load(generator))

        for prop in node.properties:
            if (param := module.parameters.find_by_name(prop.name)) is not None:
                if prop.value == "" and param.default_value is None:
                    continue
                inst.parameters[param._id] = kpm_val_to_elab_val(prop.value)

        twints = {itf.name: itf for itf in module.interfaces}
        twports = {p.name: p for p in module.non_intf_ports()}
        for intf in node.interfaces:
            uintf = KpmUniqueInterface(graph, intf)
            if intf.name in twints:
                data.refmap[uintf] = ReferencedInterface(instance=inst, io=twints[intf.name])
            elif intf.name in twports:
                data.refmap[uintf] = ReferencedPort(instance=inst, io=twports[intf.name])

        return inst

    def update_ip_domains(self, mod: Module, data: _KpmDataflowInstanceData):
        for inst in mod.components:
            for clk in inst.module.clocks:
                self._resolve_domain(mod, clk, inst, data)
            for rst in inst.module.resets:
                self._resolve_domain(mod, rst, inst, data)

    def _resolve_domain(
        self,
        mod: Module,
        clk_or_rst: Clock | Reset,
        inst: ModuleInstance,
        data: _KpmDataflowInstanceData,
    ) -> None:
        port = clk_or_rst.clock if isinstance(clk_or_rst, Clock) else clk_or_rst.reset

        # find KPMiface to which our sink is connected
        # find domain node to which the same KPMiface is connected
        # take its name from there and assign

        port_iface = None
        for k_intf, ir_intf in data.refmap.items():
            if (
                isinstance(ir_intf, ReferencedPort)
                and ir_intf.instance
                and ir_intf.instance._id == inst._id
                and ir_intf.io == port
            ):
                port_iface = k_intf
                break

        description = f"Port '{inst.name}.{port.name}'"
        if port_iface is None:
            raise KpmFrontendParseException(f"{description} is missing from the dataflow")
        drivers = data.intfconnmap.get(port_iface.interface.id, [])
        if len(drivers) != 1:
            reason = "is not connected" if not drivers else "has multiple drivers"
            raise KpmFrontendParseException(f"{description} {reason}")
        driver = drivers[0]

        inverted = False
        while driver:
            driver_other_cons = data.intfconnmap[driver.interface.id]
            domain_intfs = (
                data.clock_dom_intfs if isinstance(clk_or_rst, Clock) else data.reset_dom_intfs
            )
            domains = [domain_intfs[con] for con in driver_other_cons if con in domain_intfs]
            if len(domains) > 1:
                names = ", ".join(sorted(domain.get_property("Domain") for domain in domains))
                raise KpmFrontendParseException(
                    f"Port '{inst.name}.{port.name}' is connected to multiple domains: {names}"
                )
            unconnected = True

            for con in driver_other_cons:
                if isinstance(clk_or_rst, Clock) and con in data.clock_dom_intfs:
                    if inverted:
                        raise KpmFrontendParseException(
                            f"Clock port '{inst.name}.{port.name}' is inverted, "
                            "which cannot be represented by a clock domain"
                        )
                    data.pending_clk_assignments[(inst._id, clk_or_rst._id)] = data.clock_dom_intfs[
                        con
                    ].get_property("Domain")
                    data.inferred_cons.setdefault(mod._id, []).append(
                        (data.refmap.get(driver), data.refmap.get(port_iface), inverted)
                    )

                    driver = None
                    unconnected = False
                    break
                elif isinstance(clk_or_rst, Reset) and con in data.reset_dom_intfs:
                    domain = data.reset_dom_intfs[con]
                    polarity = ResetPolarity(domain.get_property("Polarity"))
                    if inverted != (polarity != clk_or_rst.polarity):
                        raise KpmFrontendParseException(
                            f"Reset port '{inst.name}.{port.name}' has inversion inconsistent "
                            f"with domain '{domain.get_property('Domain')}' polarity"
                        )
                    data.pending_rst_assignments[(inst._id, clk_or_rst._id)] = data.reset_dom_intfs[
                        con
                    ].get_property("Domain")
                    data.inferred_cons.setdefault(mod._id, []).append(
                        (data.refmap.get(driver), data.refmap.get(port_iface), inverted)
                    )

                    driver = None
                    unconnected = False
                    break
                elif driver in data.inverter_intfs:
                    inv_input = data.to_inverter_conns[data.inverter_intfs[driver].id]
                    driver = inv_input
                    unconnected = False
                    inverted = not inverted
                    break

            if unconnected:
                raise KpmFrontendParseException(f"{description} is not connected to any domain")

    def _create_interconnect(
        self, graph: DataflowGraph, node: Node, data: _KpmDataflowInstanceData
    ) -> Interconnect:
        name = node.instance_name or InterconnectMetanode.name
        itype = INTERCONNECT_TYPES[self._parse_property(node, IMS.TYPE_PROP.value).value]
        params = self._parse_property(node, IMS.INTR_CONF_PROP.value).value
        params = itype.params.from_yaml("{" + params + "}")
        manparams = self._parse_property(node, IMS.INTR_MAN_CONF_PROP.value).value
        manparams = yaml.safe_load("{" + manparams + "}")
        subparams = self._parse_property(node, IMS.INTR_SUB_CONF_PROP.value).value
        subparams = yaml.safe_load("{" + subparams + "}")
        managers = dict[ObjectId[ReferencedInterface], itype.man_params]()
        subordinates = dict[ObjectId[ReferencedInterface], itype.sub_params]()
        clock = reset = None

        for intf in node.interfaces:
            data.skip_iface_conns.append(intf)
            for endpoint in data.intfconnmap.get(intf.id, ()):
                if endpoint.graph.id == graph.id:
                    other = data.refmap.get(KpmUniqueInterface(graph, endpoint.interface))
                    break
            else:
                other = data.refmap.get(KpmUniqueInterface(graph, intf))
            if intf.name == IMS.CLK_PORT.value:
                clock = other
            elif intf.name == IMS.RST_PORT.value:
                reset = other
            elif other is not None:
                if not isinstance(other, ReferencedInterface):
                    raise KpmFrontendParseException(
                        f"Interconnect '{node.instance_name}' interface '{intf.name}' is connected"
                        f" to '{type(other)}' instead of another interface."
                    )
                if (
                    match := re.match(
                        rf"((?:{IMS.MAN_INTF.value})|(?:{IMS.SUB_INTF.value}))\[(\d+)\]", intf.name
                    )
                ) is None:
                    raise UnreachableError
                mode, i = match.groups()
                i = int(i)
                if mode == IMS.MAN_INTF.value:
                    managers[other._id] = (
                        itype.man_params.from_dict(manparams[i])
                        if i in manparams
                        else itype.man_params()
                    )
                else:
                    subordinates[other._id] = (
                        itype.sub_params.from_dict(subparams[i])
                        if i in subparams
                        else itype.sub_params()
                    )

        if not isinstance(clock, ReferencedPort) or not isinstance(reset, ReferencedPort):
            raise KpmFrontendParseException(
                f"Interconnect '{name}' has invalid clock or reset connections"
            )

        return itype.intercon(
            name=name,
            params=params,
            clock=clock,
            reset=reset,
            managers=managers,
            subordinates=subordinates,
        )

    def _add_external(
        self, des: Module, kpm_intf: KpmUniqueInterface, node: Node, data: _KpmDataflowInstanceData
    ):
        assert kpm_intf.interface.external_name is not None

        name = kpm_intf.interface.external_name
        original_name = (
            (kpm_intf.graph.additional_data or {}).get("externals", {}).get(node.id, name)
        )
        if (known_interface := des.interfaces.find_by_name(original_name)) is not None:
            known_interface.name = name
            known_interface.mode = kpm_dir_to_ir_intf(kpm_intf.interface.direction)
            ref = ReferencedInterface.external(known_interface)
        elif (known_port := des.ports.find_by_name(original_name)) is not None:
            known_port.name = name
            known_port.direction = kpm_dir_to_ir_port(kpm_intf.interface.direction)
            ref = ReferencedPort.external(known_port)
        elif isinstance(
            twtype := next(self._infer_io_type(data, kpm_intf.graph, kpm_intf.interface), Bit()),
            tuple,
        ):
            inst_intf = twtype[0]
            inst = twtype[1]

            name = kpm_intf.interface.external_name

            inst_params = {}
            for prop in inst.properties:
                if (param := inst_intf.parent.parameters.find_by_name(prop.name)) is not None:
                    inst_params[param._id] = kpm_val_to_elab_val(prop.value)

            params, _ = ElabvalueEvaluator.resolve_intf_values(inst_intf, inst_params)
            intf = Interface(
                name=name,
                mode=kpm_dir_to_ir_intf(kpm_intf.interface.direction),
                definition=inst_intf.definition,
                signals={s._id: None for s in inst_intf.definition.signals},
                parameters=params,
            )
            ref = ReferencedInterface.external(intf)
            des.add_interface(intf)
        else:
            port = Port(
                name=kpm_intf.interface.external_name,
                direction=kpm_dir_to_ir_port(kpm_intf.interface.direction),
                type=twtype,
            )
            ref = ReferencedPort.external(port)
            des.add_port(port)

        if node.position:
            data.positions_of(des).externals[kpm_intf.interface.external_name] = (
                node.position.x,
                node.position.y,
            )

        if node.name in [mnode.value.name for mnode in IoMetanodes]:
            ext_intf = next(s for s in node.interfaces if s.external_name is not None)
            if ext_intf.direction == KpmDirection.INPUT:
                cont = node.get(NodeAttributeType.INTERFACE, direction=KpmDirection.OUTPUT)
            elif ext_intf.direction == KpmDirection.OUTPUT:
                cont = node.get(NodeAttributeType.INTERFACE, direction=KpmDirection.INPUT)
            else:
                cont = node.get(NodeAttributeType.INTERFACE, name="internal")
            data.refmap[KpmUniqueInterface(kpm_intf.graph, cast(KpmInterface, cont[0]))] = ref
        else:
            if (src := data.refmap.get(kpm_intf)) is not None:
                des.add_connection(self._create_connection(src, ref))
            data.refmap[kpm_intf] = ref

    def _create_connection(
        self,
        source: Optional[Union[ElaboratableValue, ReferencedIO]],
        target: Optional[Union[ElaboratableValue, ReferencedIO]],
        invert: bool = False,
        inferred: bool = False,
    ) -> Connection:
        if isinstance(source, ElaboratableValue) and isinstance(target, ReferencedPort):
            if invert:
                raise KpmFrontendParseException(
                    f"Attempted to invert connection between port '{target.io.name}' "
                    f"and constant '{source.value}'"
                )
            return ConstantConnection(source, target)
        elif isinstance(source, ReferencedPort) and isinstance(target, ReferencedPort):
            return PortConnection(source, target, invert=invert, infered_from_domain=inferred)
        elif isinstance(source, ReferencedInterface) and isinstance(target, ReferencedInterface):
            if invert:
                raise KpmFrontendParseException(
                    f"Attempted to invert connection between interface '{source.io.name}' "
                    f"and interface '{target.io.name}'"
                )
            return InterfaceConnection(source, target)
        else:
            raise KpmFrontendParseException(
                "Invalid connection combination. Source is "
                f"'{type(source)}', target is '{type(target)}'."
            )

    def _parse_property(self, node: Node, propname: str) -> Property:
        return cast(Property, node.get(NodeAttributeType.PROPERTY, name=propname)[0])

    def _infer_io_type(
        self,
        data: _KpmDataflowInstanceData,
        graph: DataflowGraph,
        intf: KpmInterface,
        visited: Optional[set[KpmUniqueInterface]] = None,
    ) -> Iterator[Union[tuple[Interface, Node], Logic]]:
        """
        Tries to infer if a KPM Interface represents an IR interface and gets
        its `InterfaceDefinition` or a `Logic` if it represents an IR port.
        It does that by recursively exploring every node connected to the respective
        KPM interface in search of a node that represents a known IR `Module`
        from which the information can be extracted.

        This method walks through the entire connection net of a port (crosses
        through external ports and different subgraph levels) in order to find a place
        where this net terminates on port with a known type (which always means an
        instance of a node from specification, whose definition is loaded in the IR).

        If this iterator does not return a result an assumption is made that this IO is a `Bit`
        """

        # avoid infinite loops
        if visited is None:
            visited = set()
        if (key := KpmUniqueInterface(graph, intf)) in visited:
            return
        visited.add(key)

        node = data.intfnodemap[key]
        intf = cast(KpmInterface, graph.get_by_id(AttributeType.INTERFACE, intf.id))

        if node.name in [mnode.value.name for mnode in IoMetanodes]:
            for intf in node.interfaces:
                for uintf in data.intfconnmap.get(intf.id, ()):
                    yield from self._infer_io_type(data, uintf.graph, uintf.interface, visited)
        elif node.name == InterconnectMetanode.name:
            ports = [IMS.CLK_PORT.value, IMS.RST_PORT.value]
            for nintf in node.interfaces:
                if (
                    nintf.name in ports
                    and intf.name in ports
                    or nintf.name not in ports
                    and intf.name not in ports
                ):
                    for uintf in data.intfconnmap.get(nintf.id, ()):
                        yield from self._infer_io_type(data, uintf.graph, uintf.interface, visited)
        elif not is_metanode(node.name) and node.subgraph is not None:
            for uintf in data.intfconnmap.get(intf.id, ()):
                yield from self._infer_io_type(data, uintf.graph, uintf.interface, visited)
            subg = data.flow.get_graph_by_id(node.subgraph)
            # Find the corresponding interface inside the subgraph by matching external_name
            for subg_node in subg._nodes.values():
                for subg_intf in subg_node.interfaces:
                    if subg_intf.external_name == intf.name:
                        yield from self._infer_io_type(data, subg, subg_intf, visited)
                        break
        elif not is_metanode(node.name) and (mod := self._modmap.get(node.name)) is not None:
            for t in chain(mod.interfaces, mod.non_intf_ports()):
                if t.name == intf.name:
                    yield t.type if isinstance(t, Port) else (t, node)
