# Copyright (c) 2025 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import json
from pathlib import Path
from typing import Iterable, Optional

from typing_extensions import override

from topwrap.frontend.frontend import Frontend, FrontendMetadata, FrontendParseOutput
from topwrap.frontend.kpm.common import KpmFrontendParseException
from topwrap.frontend.kpm.dataflow import KpmDataflowFrontend
from topwrap.frontend.kpm.specification import KpmSpecificationFrontend
from topwrap.model.module import Implementation, Module


class KpmFrontend(Frontend):
    _target_subgraph_id: Optional[str] = None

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
            for mod, pos in spec_front.parse(spec, source=source):
                spec_mods.append(mod)
                positions.update(pos)

        flow_front = KpmDataflowFrontend([*spec_mods, *self.modules])
        for source, flow in flows:
            mod, pos = flow_front.parse(
                flow, source=source, target_subgraph_id=self._target_subgraph_id
            )
            spec_mods.append(mod)
            positions.update(pos)

        return FrontendParseOutput(modules=spec_mods, positions=positions)

    def get_top_module(self, modules: Iterable[Module]) -> Module:
        *_, design_module = modules

        if design_module.implementation is not Implementation.GENERATED:
            raise KpmFrontendParseException("Trying to get top design with no dataflow given")

        return design_module

    def set_target_subgraph(self, graph_id: str) -> None:
        self._target_subgraph_id = graph_id
