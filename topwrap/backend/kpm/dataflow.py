# Copyright (c) 2024-2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import uuid
from itertools import chain
from typing import Any, Optional, Union, cast

import marshmallow_dataclass
import yaml
from pipeline_manager.dataflow_builder.data_structures import ConnectionExistsError
from pipeline_manager.dataflow_builder.dataflow_builder import (
    DataflowGraph,
    GraphBuilder,
)
from pipeline_manager.dataflow_builder.entities import Direction, Node, Property, Side, Vector2
from pipeline_manager.dataflow_builder.entities import Interface as KpmInterface

from topwrap.backend.kpm.common import (
    ClockDomainMetanode,
    ConstMetanode,
    DomainMetanodeStrings,
    IdentifierMetanode,
    InMetanode,
    InoutMetanode,
    InterconnectMetanode,
    InterconnectMetanodeStrings,
    InverterMetanode,
    KpmNodeAdditionalData,
    OutMetanode,
    Positions,
    ResetDomainMetanode,
    elab_val_to_kpm_val,
    kpm_dir_from,
)
from topwrap.common_serdes import MarshmallowDataclassExtensions, ext_field
from topwrap.interconnects.types import INTERCONNECT_NAMES
from topwrap.kpm_common import SPECIFICATION_VERSION
from topwrap.model.connections import (
    Connection,
    ConstantConnection,
    InterfaceConnection,
    Port,
    PortConnection,
    ResetPolarity,
)
from topwrap.model.design import ClockDomain, ModuleInstance, ResetDomain
from topwrap.model.interconnect import Interconnect, InterconnectParams
from topwrap.model.interface import Interface
from topwrap.model.misc import Identifier, TranslationError
from topwrap.model.module import Design, Module
from topwrap.util import JsonType


@marshmallow_dataclass.dataclass
class _Cleaner(MarshmallowDataclassExtensions):
    inner: dict[Any, Any] = ext_field(deep_cleanup=True)


class KpmDataflowBackendException(TranslationError):
    pass


class KpmNodeNotFound(KpmDataflowBackendException):
    pass


_REFTYPE = dict[tuple[Optional[ModuleInstance], int], KpmInterface]


# Keys whose values pipeline-manager fills with random UUIDs.
_ID_KEYS = {"id", "from", "to"}


def _graph_sort_key(graph: JsonType) -> str:
    name = graph.get("name")
    if isinstance(name, str) and name:
        return name
    graph_id = graph.get("id")
    return graph_id if isinstance(graph_id, str) else ""


class KpmDataflowBackend:
    flow: GraphBuilder
    _spec: JsonType

    # Maps between specification `Identifier`s and specification node names
    _nodeids: dict[str, str]

    # Constant node cache: (graph ID, value) -> node
    _consts: dict[tuple[str, str], Node]
    # Keyed by module, not identifier: two hierarchies sharing a name would
    # otherwise collapse into one subgraph.
    _subgraphs: dict[Module, DataflowGraph]
    # First subgraph id seen for a given module identifier, for spec nodes.
    _subgraph_ids: dict[str, str]
    # How many distinct modules share an identifier, for deterministic UUIDs.
    _subgraph_counts: dict[str, int]

    def __init__(
        self,
        specification: JsonType,
        *,
        disabled_layers: Optional[list[str]] = None,
        positions: Optional[dict[Identifier, Positions]] = None,
        merge_ports_into_intfs: bool = False,
    ) -> None:
        """
        :param specification: The specification to base this dataflow on
        """

        super().__init__()
        self._spec = specification
        self._nodeids = {}
        self._refx = {}
        self._consts = {}
        self._subgraphs = {}
        self._subgraph_ids = {}
        self._subgraph_counts = {}
        self._disabled_layers = disabled_layers or []
        self._positions = positions or {}
        self._merge_ports_into_intfs = merge_ports_into_intfs

        for node in self._spec["nodes"]:
            add: Optional[KpmNodeAdditionalData] = node.get("additionalData")
            if add is not None:
                self._nodeids[Identifier(**add["full_module_id"]).combined()] = node["name"]

        self.flow = GraphBuilder(specification, SPECIFICATION_VERSION)

    def _subgraph_uuid(self, module_key: str) -> str:
        namespace = uuid.uuid5(uuid.NAMESPACE_URL, "topwrap-kpm-subgraph")
        return str(uuid.uuid5(namespace, module_key))

    def _stable_ids(self, graph: JsonType) -> JsonType:
        """Replace random IDs in ``graph`` with ones derived from its ID"""

        graph_ids = {g.id for g in chain(self.flow.graphs, self._subgraphs.values())}
        namespace = uuid.UUID(graph["id"])
        ids: dict[str, str] = {}

        def walk(obj: Any, key: Optional[str] = None) -> Any:
            if isinstance(obj, dict):
                return {k: walk(v, k) for k, v in obj.items()}
            if isinstance(obj, list):
                return [walk(v, key) for v in obj]
            if key in _ID_KEYS and obj not in graph_ids:
                return ids.setdefault(obj, str(uuid.uuid5(namespace, str(len(ids)))))
            return obj

        return walk(graph)

    def build(self) -> JsonType:
        self.flow.disable_layers(self._disabled_layers)
        dataflow = cast(JsonType, self.flow.to_json(False))
        dataflow["graphs"] = [self._stable_ids(g) for g in dataflow.get("graphs", [])]
        for graph in dataflow.get("graphs", []):
            for node in graph.get("nodes", []):
                if node.get("graphState") is None:
                    node.pop("graphState", None)

        return dataflow

    def subgraph_templates(self) -> list[JsonType]:
        templates: list[JsonType] = []
        for graph in self._subgraphs.values():
            graph_json = graph.to_json(as_str=False)
            if isinstance(graph_json, dict):
                templates.append(self._stable_ids(cast(JsonType, graph_json)))
        return sorted(templates, key=_graph_sort_key)

    def apply_subgraphs_to_spec(self, spec: JsonType) -> JsonType:
        subgraphs = self.subgraph_templates()
        if subgraphs:
            spec["graphs"] = subgraphs

        subgraph_ids = self._subgraph_ids
        for node in spec.get("nodes", []):
            add: Optional[KpmNodeAdditionalData] = node.get("additionalData")
            if add is None:
                continue
            node_key = Identifier(**add["full_module_id"]).combined()
            if node_key in subgraph_ids:
                node["subgraphId"] = subgraph_ids[node_key]
        return spec

    def represent_design(self, design: Design, *, depth: int = 0) -> DataflowGraph:
        """
        Make this dataflow represent the given `Design`

        :param design: The design
        :param depth: How many nested levels of subgraphs to generate to represent hierarchies.
            Instances of modules that have an associated `Design` will be realised as subgraphs,
            instead of regular instances of nodes from the specification. This has its own
            limitations, such as not being able to set properties on subgraphs.

            Setting this to any negative value is equivalent to a depth of infinity.
        """
        self.flow.graphs.clear()
        self._subgraphs.clear()
        self._subgraph_ids.clear()
        self._subgraph_counts.clear()

        graph = self.flow.create_graph()
        graph._id = str(
            uuid.uuid5(uuid.NAMESPACE_URL, f"topwrap-kpm:{design.parent.id.combined()}")
        )
        return self._represent_design(design, graph, depth=depth)

    def _represent_design(
        self, design: Design, graph: DataflowGraph, depth: int = 0
    ) -> DataflowGraph:
        if design.parent.id in self._positions:
            positions = self._positions[design.parent.id]
        else:
            positions = Positions()

        ref: _REFTYPE = {}
        self.add_id_node(graph, design.parent.id, positions)

        for comp in design.components:
            self.add_component(graph, comp, depth, ref, positions)

        for ext_intf in design.parent.interfaces:
            self.add_external(graph, ext_intf, ref, positions)

        for ext_port in design.parent.non_intf_ports():
            self.add_external(graph, ext_port, ref, positions)

        for conn in design.connections:
            self.add_connection(graph, conn, ref, positions)

        for intr in design.interconnects:
            self.add_interconnect(graph, intr, ref, positions)

        for domain in design.clock_domains:
            self.add_clock_domain(graph, domain, ref, positions)

        for domain in design.reset_domains:
            self.add_reset_domain(graph, domain, ref, positions)

        return graph

    def add_id_node(self, graph: DataflowGraph, id: Identifier, pos: Positions):
        node = graph.create_node(
            name=IdentifierMetanode.name,
            instance_name=IdentifierMetanode.name,
        )
        node.set_property(IdentifierMetanode().properties[0].propname, id.name)
        node.set_property(IdentifierMetanode().properties[1].propname, id.vendor)
        node.set_property(IdentifierMetanode().properties[2].propname, id.library)
        node.set_property(IdentifierMetanode().properties[3].propname, id.version)

        if pos.identifier:
            node.move(Vector2(pos.identifier[0], pos.identifier[1]))

    def add_component(
        self, graph: DataflowGraph, comp: ModuleInstance, depth: int, refs: _REFTYPE, pos: Positions
    ):
        node_name = self._nodeids.get(comp.module.id.combined())
        module_key = comp.module.id.combined()

        use_subgraph = (depth != 0 and comp.module.design is not None) or node_name is None

        if use_subgraph:
            subg = self._subgraphs.get(comp.module)
            if subg is None:
                seen = self._subgraph_counts.get(module_key, 0)
                self._subgraph_counts[module_key] = seen + 1
                unique_key = module_key if seen == 0 else f"{module_key}#{seen}"

                subg = self.flow.create_graph()
                subg._id = self._subgraph_uuid(unique_key)
                subg.name = comp.module.id.name
                self._subgraphs[comp.module] = subg
                self._subgraph_ids.setdefault(module_key, subg.id)
                des = Design()
                des.parent = comp.module
                self._represent_design(comp.module.design or des, subg, depth - 1)

            node = graph.create_node(
                name=node_name or comp.module.id.name,
                subgraph_id=subg.id,
            )
            node.instance_name = comp.name
            node.properties = [
                Property(p.name, value=p.default_value.value if p.default_value is not None else "")
                for p in comp.module.parameters
            ]
            node.interfaces = []
        else:
            node = graph.create_node(
                name=node_name if node_name is not None else comp.module.id.name,
                instance_name=comp.name,
                interfaces=[],
            )

        node_pos = pos.components.get(comp.name)
        if node_pos:
            node.move(Vector2(node_pos[0], node_pos[1]))

        for param, val in comp.parameters.items():
            node.set_property(param.resolve().name, elab_val_to_kpm_val(val))

        ir_io = {
            io.name: io
            for io in cast(
                list[Union[Port, Interface]], [*comp.module.ports, *comp.module.interfaces]
            )
        }
        for intf in chain(comp.module.interfaces, comp.module.non_intf_ports()):
            dir = self._kpm_dir(intf)
            kpm_intf = KpmInterface(
                name=intf.name,
                direction=dir,
                side=Side.LEFT if dir == Direction.INPUT else Side.RIGHT,
            )
            node.interfaces.append(kpm_intf)
            refs[(comp, id(ir_io[intf.name]))] = kpm_intf

    def _kpm_dir(self, io: Union[Port, Interface]) -> Direction:
        if isinstance(io, Port):
            return kpm_dir_from(io.direction)
        # A merged interface carries signals of both directions.
        return Direction.INOUT if self._merge_ports_into_intfs else kpm_dir_from(io.mode)

    def _resolve_io(
        self, inst: Optional[ModuleInstance], port: Port
    ) -> tuple[Union[Port, Interface], tuple[Optional[ModuleInstance], int]]:
        """Return the IO a connection end is drawn on, and its key in the refs."""
        if self._merge_ports_into_intfs:
            for intf in port.parent.interfaces:
                if any(sig and sig.io == port for sig in intf.signals.values()):
                    return intf, (inst, id(intf))
        return port, (inst, id(port))

    def add_external(
        self, graph: DataflowGraph, io: Union[Port, Interface], refs: _REFTYPE, pos: Positions
    ) -> Node:
        dir = self._kpm_dir(io)
        if dir == Direction.INPUT:
            node = InMetanode()
        elif dir == Direction.OUTPUT:
            node = OutMetanode()
        else:
            node = InoutMetanode()

        ifaces = [
            KpmInterface(name=intf.interfacename, direction=kpm_dir_from(intf.direction))
            for intf in node.interfaces
        ]
        target, exposed = ifaces
        exposed.external_name = io.name

        node = graph.create_node(name=node.name, instance_name=io.name, interfaces=ifaces)

        node_pos = pos.externals.get(io.name)
        if node_pos:
            node.move(Vector2(node_pos[0], node_pos[1]))

        refs[(None, id(io))] = target
        return node

    def _add_constant_connection(
        self, graph: DataflowGraph, conn: ConstantConnection, ref: _REFTYPE, pos: Positions
    ):
        if (graph.id, conn.source.value) in self._consts:
            node = self._consts[(graph.id, conn.source.value)]
        else:
            node = graph.create_node(
                name=ConstMetanode.name,
                instance_name=ConstMetanode.name,
            )
            node.set_property(ConstMetanode().properties[0].propname, conn.source.value)
            self._consts[(graph.id, conn.source.value)] = node

            node_pos = pos.constants.get(conn.source.value)
            if node_pos:
                node.move(Vector2(node_pos[0], node_pos[1]))
        port = conn.target.io
        if port is None:
            raise TranslationError("Connection to Logic with an unreferenced port")
        port, tgt_key = self._resolve_io(conn.target.instance, port)
        if tgt_key not in ref and conn.target.instance is None:
            self.add_external(graph, port, ref, pos)
        self._connect(graph, node.interfaces[0], ref[tgt_key])

    def _add_port_connection(
        self, graph: DataflowGraph, conn: PortConnection, ref: _REFTYPE, pos: Positions
    ):
        port1 = conn.source.io
        port2 = conn.target.io
        if port1 is None or port2 is None:
            raise TranslationError("Connection to Logic with an unreferenced port")

        io1, src_key = self._resolve_io(conn.source.instance, port1)
        io2, tgt_key = self._resolve_io(conn.target.instance, port2)
        # An interface edge can bundle several signals, so it has no single polarity.
        skip_inverter = isinstance(io1, Interface) and isinstance(io2, Interface)

        if src_key not in ref and conn.source.instance is None:
            self.add_external(graph, io1, ref, pos)
        if tgt_key not in ref and conn.target.instance is None:
            self.add_external(graph, io2, ref, pos)

        if conn.invert and not skip_inverter:
            node = graph.create_node(
                name=InverterMetanode.name,
                instance_name=InverterMetanode.name,
            )

            sinst = conn.source.instance and conn.source.instance.name
            sio = conn.source.io.name
            tinst = conn.target.instance and conn.target.instance.name
            tio = conn.target.io.name

            node_pos = pos.inverters.get(((sinst, sio), (tinst, tio)))
            if not node_pos:
                node_pos = pos.inverters.get(((tinst, tio), (sinst, sio)))

            if node_pos:
                node.move(Vector2(node_pos[0], node_pos[1]))

            ref1 = ref[src_key]
            ref2 = ref[tgt_key]

            if ref1.direction is Direction.INPUT or ref2.direction is Direction.OUTPUT:
                ref1, ref2 = ref2, ref1

            self._connect(
                graph,
                ref1,
                node.interfaces[0],
            )

            self._connect(
                graph,
                node.interfaces[1],
                ref2,
            )
        else:
            self._connect(
                graph,
                ref[src_key],
                ref[tgt_key],
            )

    def _add_interface_connection(
        self, graph: DataflowGraph, conn: InterfaceConnection, ref: _REFTYPE, pos: Positions
    ):
        src_key = (conn.source.instance, id(conn.source.io))
        tgt_key = (conn.target.instance, id(conn.target.io))
        if src_key not in ref and conn.source.instance is None:
            self.add_external(graph, conn.source.io, ref, pos)
        if tgt_key not in ref and conn.target.instance is None:
            self.add_external(graph, conn.target.io, ref, pos)
        self._connect(graph, ref[src_key], ref[tgt_key])

    def add_connection(self, graph: DataflowGraph, conn: Connection, ref: _REFTYPE, pos: Positions):
        if isinstance(conn, ConstantConnection):
            self._add_constant_connection(graph, conn, ref, pos)
        elif isinstance(conn, PortConnection):
            self._add_port_connection(graph, conn, ref, pos)
        elif isinstance(conn, InterfaceConnection):
            self._add_interface_connection(graph, conn, ref, pos)

    def add_interconnect(
        self, graph: DataflowGraph, intr: Interconnect, ref: _REFTYPE, pos: Positions
    ):
        node = graph.create_node(name=InterconnectMetanode.name, instance_name=intr.name)
        mprop, sprop = InterconnectMetanode().interfaces[2:]

        node.set_property(
            InterconnectMetanodeStrings.TYPE_PROP.value, INTERCONNECT_NAMES[type(intr)]
        )

        node_pos = pos.interconnects.get(intr.name)
        if node_pos:
            node.move(Vector2(node_pos[0], node_pos[1]))

        for i, pin in enumerate((intr.clock, intr.reset)):
            if pin:
                self._connect(graph, node.interfaces[i], ref[(pin.instance, id(pin.io))])

        for prop, cons in ((mprop, intr.managers), (sprop, intr.subordinates)):
            if len(cons) > 0:
                node.set_number_of_dynamic_interfaces(prop.interfacename, len(cons))
            for i, intf in enumerate(cons):
                refi = intf.resolve()
                intf = node.get_interfaces_by_regex(rf"{prop.interfacename}\[{i}\]")[0]
                self._connect(graph, intf, ref[(refi.instance, id(refi.io))])

        for pname, params in (
            (InterconnectMetanodeStrings.INTR_CONF_PROP, intr.params),
            (InterconnectMetanodeStrings.INTR_MAN_CONF_PROP, intr.managers.values()),
            (InterconnectMetanodeStrings.INTR_SUB_CONF_PROP, intr.subordinates.values()),
        ):
            if not isinstance(params, InterconnectParams):
                params = _Cleaner({i: x.to_dict() for i, x in enumerate(params)}).to_dict()["inner"]
            else:
                params = params.to_dict()
            set = yaml.safe_dump(params, default_flow_style=True).strip()[1:-1]
            node.properties.append(Property(name=pname.value, value=set))

    def add_clock_domain(
        self, graph: DataflowGraph, domain: ClockDomain, ref: _REFTYPE, pos: Positions
    ):
        node = graph.create_node(
            name=ClockDomainMetanode.name,
            instance_name=ClockDomainMetanode.name,
        )

        node_pos = pos.clock_domains.get(domain.name)
        if node_pos:
            node.move(Vector2(node_pos[0], node_pos[1]))

        node.set_property(DomainMetanodeStrings.DOMAIN_PROP.value, domain.name)

        if domain.clock is not None:
            self._connect(
                graph,
                ref[(domain.clock.instance, id(domain.clock.io))],
                node.interfaces[0],
            )

    def add_reset_domain(
        self, graph: DataflowGraph, domain: ResetDomain, ref: _REFTYPE, pos: Positions
    ):
        node = graph.create_node(
            name=ResetDomainMetanode.name,
            instance_name=ResetDomainMetanode.name,
        )

        node_pos = pos.reset_domains.get(domain.name)
        if node_pos:
            node.move(Vector2(node_pos[0], node_pos[1]))

        node.set_property(DomainMetanodeStrings.DOMAIN_PROP.value, domain.name)

        polarity = None
        if domain.polarity == ResetPolarity.ACTIVE_LOW:
            polarity = "active low"
        elif domain.polarity == ResetPolarity.ACTIVE_HIGH:
            polarity = "active high"
        else:
            raise ValueError(f"Illegal value {domain.polarity} for reset polarity")
        node.set_property(DomainMetanodeStrings.POLARITY_PROP.value, polarity)

        node.set_property(
            DomainMetanodeStrings.SYNCHR_PROP.value,
            domain.synchronous_to.name if domain.synchronous_to is not None else "",
        )

        if domain.reset is not None:
            self._connect(
                graph,
                ref[(domain.reset.instance, id(domain.reset.io))],
                node.interfaces[0],
            )

    def _connect(self, graph: DataflowGraph, i1: KpmInterface, i2: KpmInterface):
        if i1.direction == Direction.INOUT and i2.direction == Direction.OUTPUT:
            i1, i2 = i2, i1
        elif i1.direction == Direction.INPUT:
            i1, i2 = i2, i1
        elif i1.direction == i2.direction == Direction.INOUT:
            # Use creation order to deduplicate reversed connections deterministically.
            interfaces = [i.id for node in graph._nodes.values() for i in node.interfaces]
            if interfaces.index(i1.id) > interfaces.index(i2.id):
                i1, i2 = i2, i1

        try:
            graph.create_connection(i1, i2)
        except ConnectionExistsError:
            """
            That's okay. Since KPM cannot represent sliced connections,
            all connected slices will be represented by the same connection
            """
