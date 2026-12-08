# Copyright (c) 2025 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import json
import logging
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from typing import Any, Iterable, Optional

import yaml
from typing_extensions import override

from topwrap.backend.yaml.backend import ModuleDescriptionBackend
from topwrap.frontend.frontend import Frontend, FrontendMetadata, FrontendParseOutput
from topwrap.frontend.kpm.common import KpmFrontendParseException
from topwrap.frontend.kpm.dataflow import KpmDataflowFrontend
from topwrap.frontend.kpm.specification import KpmSpecificationFrontend
from topwrap.model.module import Implementation, Module

logger = logging.getLogger(__name__)


def _resolve_subgraphs(
    graphs: dict[str, Any], templates: dict[str, Any], graph_types: dict[str, str]
) -> None:
    """Link nodes to their subgraphs, adding the templates of graphs the GUI omitted."""
    pending = list(graphs.values())
    while pending:
        graph = pending.pop()
        for node in graph.get("nodes", ()):
            graph_id = node.get("subgraph") or graph_types.get(node["name"])
            if graph_id is None:
                continue
            node["subgraph"] = graph_id
            if graph_id not in graphs and graph_id in templates:
                graphs[graph_id] = deepcopy(templates[graph_id])
                pending.append(graphs[graph_id])


def _describe(flow_front: KpmDataflowFrontend, graphs: dict[str, Any], entry: str) -> Any:
    """The YAML description of the module the graph `entry` defines."""
    flow = {"graphs": list(graphs.values()), "entryGraph": entry}
    mod, _ = flow_front.parse(flow, target_subgraph_id=entry)
    return yaml.safe_load(ModuleDescriptionBackend().represent(mod).description.to_yaml())


class KpmFrontend(Frontend):
    _target_subgraph_id: Optional[str] = None
    #: The module the dataflow's entry graph was created from.
    top: Optional[Module] = None
    _dataflow_top: Optional[Module] = None

    @property
    def metadata(self):
        return FrontendMetadata(name="kpm", file_association=[".kpm.json"])

    @override
    def parse_files(
        self, sources: Iterable[Path], *, include_dirs: Iterable[Path] = ()
    ) -> FrontendParseOutput:
        specs, flows = [], []

        for src in sources:
            with open(src) as f:
                loaded = json.load(f)
                if not isinstance(loaded, dict):
                    raise KpmFrontendParseException(
                        f"Unexpected type for the KPM object '{type(loaded)}'"
                    )
                if any(k in loaded for k in ("nodes", "include", "includeGraphs")):
                    specs.append((src, loaded))
                elif "graphs" in loaded:
                    flows.append((src, loaded))
                else:
                    raise KpmFrontendParseException(
                        "Supplied file is neither a specification nor a dataflow"
                    )

        spec_front = KpmSpecificationFrontend(self.interfaces)
        spec_mods = list[Module]()
        positions = {}
        for source, spec in specs:
            for mod, pos in spec_front.parse(spec, source=source, resolve_graphs=False):
                spec_mods.append(mod)
                positions.update(pos)

        # Public declarations supply types and defaults; graph templates supply structure.
        # Resolve only templates reached from the selected dataflow, so incomplete or
        # unsupported palette entries cannot prevent saving an unrelated design.
        templates = {g["id"]: g for _, spec in specs for g in spec.get("graphs", ())}
        graph_types = {
            n["name"]: n["subgraphId"]
            for _, spec in specs
            for n in spec.get("nodes", ())
            if "subgraphId" in n
        }
        external = [
            asdict(m.id) for m in self.modules if m.implementation is Implementation.EXTERNAL
        ]
        external_types = {
            n["name"]
            for _, spec in specs
            for n in spec.get("nodes", ())
            if "subgraphId" in n and n.get("additionalData", {}).get("full_module_id") in external
        }
        # Modules rebuilt from the specification lack types, defaults and extensions,
        # so they only stand in for modules that were not supplied.
        real = {m.id: m for m in self.modules}
        rebuilt = {m.id for m in spec_mods} - real.keys()
        spec_mods = [real.get(m.id, m) for m in spec_mods]
        flow_front = KpmDataflowFrontend([*spec_mods, *self.modules], self.top)
        edited_modules = list[Module]()
        for source, flow in flows:
            flow = deepcopy(flow)
            graphs = {g["id"]: g for g in flow["graphs"]}
            supplied = [
                (node, node["subgraph"])
                for graph in graphs.values()
                for node in graph.get("nodes", ())
                if node["name"] in graph_types and node.get("subgraph")
            ]
            _resolve_subgraphs(graphs, templates, graph_types)
            # Each subgraph is compared with its template once, however many instances use it.
            checked = {graph_id: node for node, graph_id in reversed(supplied)}
            compared = {
                graph_types[node["name"]]: deepcopy(templates[graph_types[node["name"]]])
                for node in checked.values()
                if graph_types[node["name"]] in templates
            }
            compared.update(graphs)
            _resolve_subgraphs(compared, templates, graph_types)
            template_descriptions = dict[str, Any]()
            edited_graphs = list[str]()
            for graph_id, node in checked.items():
                template_id = graph_types[node["name"]]
                if graph_id == template_id or template_id not in templates:
                    continue
                if template_id not in template_descriptions:
                    template_descriptions[template_id] = _describe(
                        flow_front, compared, template_id
                    )
                if _describe(flow_front, compared, graph_id) == template_descriptions[template_id]:
                    continue
                if node["name"] in external_types:
                    raise KpmFrontendParseException(
                        f"Instance '{node.get('instanceName') or node['name']}' is an externally "
                        "implemented module; its structure describes existing HDL and cannot "
                        "be edited in the GUI"
                    )
                edited_graphs.append(graph_id)
            flow["graphs"] = list(graphs.values())
            mod, pos = flow_front.parse(
                flow, source=source, target_subgraph_id=self._target_subgraph_id
            )
            for used in {m.id for m in mod.hierarchy()} & rebuilt:
                logger.warning(
                    f"Module '{used}' is known only from the KPM specification;"
                    " its types, defaults and extensions are lost"
                )
            parsed = flow_front.subgraph_modules
            edited_modules += [parsed[g] for g in edited_graphs if g in parsed]
            spec_mods.append(mod)
            positions.update(pos)
            self._dataflow_top = mod

        return FrontendParseOutput(
            modules=spec_mods, positions=positions, edited_modules=edited_modules
        )

    def get_top_module(self, modules: Iterable[Module]) -> Module:
        *_, design_module = modules

        if design_module is not self._dataflow_top:
            raise KpmFrontendParseException("Trying to get top design with no dataflow given")

        return design_module

    def set_target_subgraph(self, graph_id: str) -> None:
        self._target_subgraph_id = graph_id
