# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0
from pathlib import Path

from topwrap.backend.kpm.common import Positions
from topwrap.backend.yaml.common.structure_schema import (
    ModulePositionDefinition,
    ModulePositions,
    NodePosition,
)
from topwrap.model.misc import Identifier


class ModulePositionsFrontend:
    def parse_file(self, path: Path) -> dict[Identifier, Positions]:
        """Load GUI positions keyed by module identifier."""

        desc = ModulePositions.load(path)
        return self._parse(desc)

    def parse_str(self, source: str) -> dict[Identifier, Positions]:
        """Parse GUI positions keyed by module identifier."""

        desc = ModulePositions.from_yaml(source)
        return self._parse(desc)

    def _parse(self, positions: ModulePositions) -> dict[Identifier, Positions]:
        return {pos.id: self._parse_def(pos) for pos in positions.modules}

    def _parse_def(self, positions: ModulePositionDefinition) -> Positions:
        def _handle_nodes(nodes: list[NodePosition], tgt: dict[str, tuple[float, float]]):
            for node in nodes:
                tgt[node.name] = node.position

        out = Positions()

        out.identifier = positions.identifier
        _handle_nodes(positions.components, out.components)
        _handle_nodes(positions.externals, out.externals)
        _handle_nodes(positions.constants, out.constants)
        _handle_nodes(positions.clock_domains, out.clock_domains)
        _handle_nodes(positions.reset_domains, out.reset_domains)
        _handle_nodes(positions.interconnects, out.interconnects)

        for inv in positions.inverters:
            if isinstance(inv.source, str):
                sinst = None
                sio = inv.source
            else:
                assert isinstance(inv.source, tuple)
                sinst = inv.source[0]
                sio = inv.source[1]

            if isinstance(inv.target, str):
                tinst = None
                tio = inv.target
            else:
                assert isinstance(inv.target, tuple)
                tinst = inv.target[0]
                tio = inv.target[1]

            out.inverters[((sinst, sio), (tinst, tio))] = inv.position

        return out
