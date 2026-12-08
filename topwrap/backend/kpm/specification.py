# Copyright (c) 2025-2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import logging
from dataclasses import asdict
from itertools import chain
from typing import Iterable, cast

from pipeline_manager.dataflow_builder.entities import Side
from pipeline_manager.specification_builder import (
    Direction,
    SpecificationBuilder,
    SpecificationBuilderException,
)

from topwrap.backend.kpm.common import (
    CLOCK_INTF_TYPE,
    EXP_INTF_TYPE,
    EXT_COLOR,
    EXT_INTF_TYPE,
    INTF_COLOR,
    INTF_CONN_STYLE,
    PORT_COLOR,
    PORT_INTF_TYPE,
    ClockDomainMetanode,
    ConstMetanode,
    IdentifierMetanode,
    InMetanode,
    InoutMetanode,
    InterconnectMetanode,
    InverterMetanode,
    IoMetanodes,
    KpmNodeAdditionalData,
    KpmNodeId,
    KpmPropertyType,
    LayerType,
    Metanode,
    OutMetanode,
    ResetDomainMetanode,
    elab_val_to_kpm_val,
    kpm_dir_from,
)
from topwrap.kpm_common import SPECIFICATION_VERSION
from topwrap.library import library_core_of
from topwrap.model.connections import PortDirection
from topwrap.model.interface import InterfaceMode
from topwrap.model.module import Implementation, Module
from topwrap.resource_field import RepoReferenceHandler
from topwrap.util import JsonType, get_config

logger = logging.getLogger(__name__)


class KpmSpecificationBackend:
    _spec: SpecificationBuilder
    _ios: Iterable[Metanode]
    _intr: InterconnectMetanode
    _interfaces: set[str]
    _modules: dict[str, Module]
    _merge_ports_into_intfs: bool

    def __init__(self, merge_ports_into_intfs: bool = False) -> None:
        self._spec = SpecificationBuilder(spec_version=SPECIFICATION_VERSION)
        self._interfaces = set()
        self._modules = dict()
        self._ios = [mnode.value for mnode in IoMetanodes]
        self._intr = InterconnectMetanode()
        self._merge_ports_into_intfs = merge_ports_into_intfs

    @classmethod
    def default(cls, merge_ports_into_intfs: bool = False):
        """Instantiate an empty specification with all Topwrap-specific
        metadata and metanodes included."""

        self = cls(merge_ports_into_intfs)
        self._add_metadata()
        self._add_metanode(ConstMetanode())
        self._add_metanode(IdentifierMetanode())
        self._add_metanode(InverterMetanode())
        self._add_metanode(ClockDomainMetanode())
        self._add_metanode(ResetDomainMetanode())
        self._update_metanodes()
        self._register_hierarchy_export_action()
        return self

    def add_module(self, mod: Module, *, recursive: bool = False):
        """Add an IP `Module` to this specification as a node

        :param mod: the Module to add
        :param recursive: whether to recursively add nested submodules from inner designs as well
        """

        # Adding a duplicate module can happen when a module is both added explicitly, and is
        # brought in via recursive=True, e.g. when the design references a module that is
        # also loaded from a library.
        key = mod.id.combined()
        if key in self._modules:
            return

        nid = KpmNodeId.from_ir_id(mod.id)
        nid = self._add_node(nid)
        self._modules[key] = mod

        # Importing here to avoid circular import
        from topwrap.repo.user_repo import Core

        source = None
        for name, repo in get_config().loaded_repos.items():
            for core in repo.get_resources(Core):
                if core.top is mod:
                    source = RepoReferenceHandler(core.name, [name]).to_str()
        if source is None and len(mod.refs) > 0:
            vlnv = library_core_of(mod.refs[0].file)
            source = f"core:{vlnv}" if vlnv is not None else str(mod.refs[0].file)

        config = mod.config if mod.has_structure else None
        if config is not None:
            sch = config.Schema()
            config = cast(JsonType, sch.dump(config))

        self._spec.add_node_type_additional_data(
            nid.name,
            KpmNodeAdditionalData(full_module_id=asdict(mod.id), source=source, config=config),
        )

        generated = mod.implementation is Implementation.GENERATED
        self._spec.add_node_type_pill(
            nid.name,
            "Generated" if generated else "External",
            "#a3d9a5" if generated else "#cccccc",
        )
        if not generated:
            self._spec.add_node_type_context_menu_action(
                nid.name, "Export IP", "custom_download_ip", "Save", True
            )

        for param in mod.parameters:
            self._spec.add_node_type_property(
                nid.name,
                param.name,
                KpmPropertyType.TEXT.value,
                elab_val_to_kpm_val(param.default_value),
            )

        for intf in mod.interfaces:
            self._add_interface(itype := intf.definition.id.combined())
            self._spec.add_node_type_interface(
                nid.name,
                intf.name,
                itype,
                Direction.INOUT.value
                if self._merge_ports_into_intfs
                else kpm_dir_from(intf.mode).value,
                maxcount=-1 if self._merge_ports_into_intfs else 1,
                side=Side.RIGHT.value if intf.mode == InterfaceMode.UNSPECIFIED else None,
            )

            for param, val in intf.parameters.items():
                param = param.resolve()
                self._spec.add_node_type_property(
                    nid.name,
                    f"Interface Param {intf.name} {param.name}",
                    KpmPropertyType.TEXT.value,
                    elab_val_to_kpm_val(val),
                    hidden=True,
                )

        clock_reset_ports = set(clock.clock._id for clock in mod.clocks) | set(
            reset.reset._id for reset in mod.resets
        )

        for port in mod.non_intf_ports():
            self._spec.add_node_type_interface(
                nid.name,
                port.name,
                [PORT_INTF_TYPE, CLOCK_INTF_TYPE]
                if port._id in clock_reset_ports
                else PORT_INTF_TYPE,
                kpm_dir_from(port.direction).value,
                maxcount=0,
                side=Side.RIGHT.value if port.direction == PortDirection.INOUT else None,
            )

        if recursive:
            for comp in mod.components:
                self.add_module(comp.module, recursive=True)

    def build(self) -> JsonType:
        return self._spec.create_and_validate_spec(skip_validation=True, sort_spec=True)

    def _add_node(self, nid: KpmNodeId) -> KpmNodeId:
        try:
            self._spec.add_node_type(nid.name, nid.category, LayerType.MODULE.value)
            return nid
        except SpecificationBuilderException as e:
            if "Redefined" in str(e) and not any(
                n["category"] == nid.category for n in self._spec._nodes.values()
            ):
                nid.name += " "
                return self._add_node(nid)
            raise

    def _update_metanodes(self):
        for n in chain(self._ios, [self._intr]):
            if n.name in self._spec._nodes:
                del self._spec._nodes[n.name]
        intfs = [*sorted(self._interfaces)]
        for io_mnode in self._ios:
            for intf in io_mnode.interfaces:
                if intf.interfacename == "external":
                    intf.interfacetype = [EXP_INTF_TYPE, PORT_INTF_TYPE] + intfs
                else:
                    intf.interfacetype = [EXT_INTF_TYPE, PORT_INTF_TYPE] + intfs
        for intf in self._intr.interfaces:
            if intf.dynamic:
                intf.interfacetype = intfs[:]
        for mnode in self._ios:
            self._add_metanode(mnode)
        self._add_metanode(self._intr)

    def _add_metanode(self, meta: Metanode):
        layer = None if meta.layer is None else meta.layer.value
        self._spec.add_node_type(meta.name, meta.category, layer)
        if meta.style:
            self._spec.add_node_type_style(meta.name, meta.style)
        for intf in meta.interfaces:
            self._spec.add_node_type_interface(meta.name, **asdict(intf))
        for prop in meta.properties:
            args = asdict(prop)
            del args["group"]
            self._spec.add_node_type_property(meta.name, **args)
            for p in prop.group or ():
                args = asdict(p)
                del args["group"]
                del args["propname"]
                self._spec.add_node_type_property_group(
                    meta.name, prop.propname, p.propname, **args
                )
        if meta.name in [e.value.name for e in IoMetanodes]:
            self._spec.add_node_type_size(meta.name, width=40, height=60)

    def _add_interface(self, intf: str):
        if intf not in self._interfaces:
            self._interfaces.add(intf)
            self._update_metanodes()
            self._spec.metadata_add_interface_styling(intf, INTF_COLOR, INTF_CONN_STYLE.value)

    def _make_external_io_style(self, shape_path: str) -> JsonType:
        # right for input/inout, left for output
        if shape_path == "input.svg":
            title_x = 2
        elif shape_path == "output.svg":
            title_x = 20
        else:  # inout
            title_x = 15
        internal_x = 90 if shape_path.startswith("in") else 0
        return {
            "shape": f"assets/{shape_path}",
            "minimal": True,
            "title": {
                "hideSubTitle": True,
                "position": {
                    "x": title_x,
                    "y": 0,
                },
            },
            "positions": {
                "internal": {
                    "x": internal_x,
                    "y": 50,
                },
            },
        }

    def _add_metadata(self):
        metadata = {
            "allowLoopbacks": True,
            "connectionStyle": "orthogonal",
            "movementStep": 15,
            "backgroundSize": 15,
            "layout": "CytoscapeEngine - grid",
            "twoColumn": True,
            "notifyWhenChanged": True,
            "welcome": False,
            "disableInterfaceExpose": True,
            "logLevel": "INFO",
            "navbarItems": [
                {
                    "name": "Validate",
                    "stopName": "Stop",
                    "iconName": "Validate",
                    "procedureName": "dataflow_validate",
                    "allowToRunInParallelWith": ["dataflow_run", "custom_lint_files"],
                    "requireResponse": True,
                },
                {
                    "name": "Run",
                    "stopName": "Stop",
                    "iconName": "Run",
                    "procedureName": "dataflow_run",
                    "allowToRunInParallelWith": ["dataflow_validate", "custom_lint_files"],
                    "requireResponse": True,
                },
                {
                    "name": "Save changes to design file",
                    "stopName": "Stop",
                    "iconName": "Save",
                    "procedureName": "custom_save_design_changes",
                    "requireResponse": True,
                },
                {
                    "name": "Save design as...",
                    "stopName": "Stop",
                    "iconName": "Import",
                    "procedureName": "custom_save_as_design_changes",
                    "requireResponse": True,
                },
            ],
            "styles": {
                "inverter": {
                    "minimal": True,
                    "pill": {
                        "text": "Inverter",
                        "color": "#cccccc",
                    },
                },
                InMetanode().style: self._make_external_io_style("input.svg"),
                OutMetanode().style: self._make_external_io_style("output.svg"),
                InoutMetanode().style: self._make_external_io_style("inout.svg"),
            },
        }

        for meta_name, meta_value in metadata.items():
            self._spec.metadata_add_param(meta_name, meta_value)

        for layer in LayerType:
            self._spec.metadata_add_layer(layer.value, [layer.value])

        self._spec.metadata_add_layer("Clock and reset ports", [], [CLOCK_INTF_TYPE])
        self._spec.metadata_add_layer("Exposed ports", [], [EXP_INTF_TYPE])

        self._spec.metadata_add_interface_styling(PORT_INTF_TYPE, PORT_COLOR)
        self._spec.metadata_add_interface_styling(CLOCK_INTF_TYPE, PORT_COLOR)
        self._spec.metadata_add_interface_styling(EXT_INTF_TYPE, EXT_COLOR)

    def _register_hierarchy_export_action(self):
        self._spec.metadata_add_subgraph_context_menu_action(
            "Export IP", "custom_download_hierarchy", "Save", True
        )
