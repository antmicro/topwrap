# Copyright (c) 2025-2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import logging
from pathlib import Path
from typing import Iterable, Iterator, Optional, cast

from pipeline_manager.dataflow_builder.entities import Direction

from topwrap import library
from topwrap.backend.kpm.common import PORT_INTF_TYPE, LayerType, Positions
from topwrap.frontend.kpm.common import (
    KpmFrontendParseException,
    kpm_dir_to_ir_intf,
    kpm_dir_to_ir_port,
    kpm_val_to_elab_val,
)
from topwrap.frontend.kpm.dataflow import KpmDataflowFrontend
from topwrap.kpm_common import SPECIFICATION_VERSION
from topwrap.model.config import ConfigDescription
from topwrap.model.connections import Port
from topwrap.model.interface import Interface, InterfaceDefinition
from topwrap.model.misc import (
    ElaboratableValue,
    FileReference,
    Identifier,
    ObjectId,
    Parameter,
)
from topwrap.model.module import Implementation, Module
from topwrap.util import JsonType

logger = logging.getLogger(__name__)


def _source_refs(source: Optional[str]) -> list[FileReference]:
    """References of a module from its recorded source, resolving library cores to their file."""
    if source is None:
        return []
    if source.startswith("core:"):
        try:
            return [FileReference(library.resolve_module(source.removeprefix("core:")))]
        except library.LibraryError:
            pass
    return [FileReference(Path(source))]


class KpmSpecificationFrontend:
    _intfmap: dict[str, InterfaceDefinition]

    def __init__(self, intfs: Iterable[InterfaceDefinition] = ()) -> None:
        """
        :param intfs: A collection of interface definitions that
            can be used by subsequent KPM specification nodes
        """

        super().__init__()
        self._intfmap = {d.id.combined(): d for d in intfs}

    def parse(
        self,
        spec: JsonType,
        *,
        allow_unknown_intfs: bool = True,
        resolve_graphs: bool = True,
        source: Optional[Path] = None,
    ) -> Iterator[tuple[Module, dict[Identifier, Positions]]]:
        """
        Parse a KPM specification into multiple IR modules.

        :param spec: The specification in the parsed JSON format
        :param allow_unknown_intfs: If True, KPM interfaces that represent IR interfaces
            but have no known definition loaded will be represented as a `Bit` port.
            Otherwise an exception will be raised.
        :param resolve_graphs: If True, graphs under the "graphs" field in the
            specification will be resolved and yielded as top-level modules with
            designs by the dataflow frontend. Otherwise they'll be ignored.
        """

        if (vers := spec.get("version", None)) != SPECIFICATION_VERSION:
            logger.warning(
                f"Trying to load KPM specification version '{vers}'. The "
                f"version currently supported by Topwrap is '{SPECIFICATION_VERSION}'."
            )
        if "includeGraphs" in spec or "include" in spec:
            logger.warning("Remote includes in the KPM specification are not supported")

        if len((graphs := spec.get("graphs", ()))) > 0 and resolve_graphs:
            modules = [
                *self.parse(
                    spec,
                    allow_unknown_intfs=allow_unknown_intfs,
                    resolve_graphs=False,
                    source=source,
                )
            ]
            front = KpmDataflowFrontend([m[0] for m in modules])
            # GUI saves can omit unchanged subgraphs and refer to specification templates.
            for graph in graphs:
                yield front.parse({"graphs": graphs}, target_subgraph_id=graph["id"])
            yield from modules
            return

        node: JsonType
        for node in spec.get("nodes", []):
            if node.get("layer", "") not in (LayerType.MODULE.value, "IP Cores"):
                continue

            add = node.get("additionalData", None)
            if add is None:
                raise KpmFrontendParseException(
                    f"Node {node['name']} lacks additionalData vith VLNV"
                )

            mod = self._create_module(node)

            intf: JsonType
            for intf in node.get("interfaces", ()):
                type: str = ""
                if isinstance(intf["type"], str):
                    type = intf["type"]
                elif PORT_INTF_TYPE in intf["type"]:
                    type = PORT_INTF_TYPE
                else:
                    raise KpmFrontendParseException(
                        f"Unexpected KPM interface type '{intf['type']}'"
                    )

                dir = cast(
                    Direction,
                    Direction._value2member_map_[intf.get("direction", Direction.INOUT.value)],
                )
                if (idef := self._intfmap.get(type)) is not None:
                    params = self._create_hidden_intf_params(node, intf, idef)

                    mod.add_interface(
                        Interface(
                            name=intf["name"],
                            mode=kpm_dir_to_ir_intf(dir),
                            definition=idef,
                            signals={s._id: None for s in idef.signals},
                            parameters=params,
                        )
                    )
                elif type == PORT_INTF_TYPE or allow_unknown_intfs:
                    if type != PORT_INTF_TYPE:
                        logger.warning(
                            f"KPM interface '{intf['name']}' for module '{mod.id}' references"
                            f" an IR interface of type '{intf['type']}', but a definition for"
                            f" such an interface does not exist or is not loaded"
                        )
                    mod.add_port(Port(name=intf["name"], direction=kpm_dir_to_ir_port(dir)))
                else:
                    raise KpmFrontendParseException(
                        "KPM interface represents an IR interface, but no such"
                        " interface definition exists"
                    )

            yield mod, {}

    def _create_module(self, node: JsonType) -> Module:
        add = node["additionalData"]
        refs = _source_refs(add.get("source"))
        mod = Module(id=Identifier(**add["full_module_id"]), refs=refs)

        if (config := add.get("config")) is not None:
            mod.implementation = Implementation.GENERATED
            mod.add_config(ConfigDescription.from_dict(config))

        for prop in node.get("properties", ()):
            if prop["name"].startswith(("Domain for", "Interface Param")):
                continue
            default = kpm_val_to_elab_val(prop["default"]) if prop["default"] != "" else None
            mod.add_parameter(Parameter(name=prop["name"], default_value=default))
        return mod

    def _create_hidden_intf_params(
        self, node: JsonType, intf: JsonType, idef: InterfaceDefinition
    ) -> dict[ObjectId[Parameter], ElaboratableValue]:
        params = dict[ObjectId[Parameter], ElaboratableValue]()

        props = node.get("properties", ())
        for param in idef.parameters:
            for prop in props:
                if prop["name"] == f"Interface Param {intf['name']} {param.name}":
                    params[param._id] = kpm_val_to_elab_val(prop["default"])
                    break
        return params
