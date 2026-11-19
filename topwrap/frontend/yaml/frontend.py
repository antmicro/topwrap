# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0
from pathlib import Path
from typing import Iterable, Mapping, Union

from topwrap.frontend.frontend import (
    Frontend,
    FrontendApproach,
    FrontendMetadata,
    FrontendParseOutput,
    FrontendParseStrInput,
)
from topwrap.frontend.yaml.module import ModuleDescriptionFrontend
from topwrap.model.interface import InterfaceDefinition
from topwrap.model.module import Module
from topwrap.plugin.base import IPGenerator


class YamlFrontend(Frontend):
    def __init__(
        self,
        modules: Iterable[Module] = (),
        interfaces: Iterable[InterfaceDefinition] = (),
        approach: FrontendApproach = FrontendApproach.STRICT,
        *,
        ip_generators: Mapping[str, IPGenerator] = {},
    ) -> None:
        super().__init__(modules, interfaces, approach)
        self.ip_generators = ip_generators

    @property
    def metadata(self):
        return FrontendMetadata(name="yaml", file_association=[".yaml", ".yml"])

    def parse_files(
        self, sources: Iterable[Path], *, include_dirs: Iterable[Path] = ()
    ) -> FrontendParseOutput:
        modules = []
        positions = {}
        for path in sources:
            parser = ModuleDescriptionFrontend(
                [*self.modules, *modules],
                interfaces=self.interfaces,
                ip_generators=self.ip_generators,
            )
            module = parser.parse_file(path)
            modules.append(module)
            positions.update(parser.positions)
        return FrontendParseOutput(modules=modules, positions=positions)

    def parse_str(
        self, sources: Iterable[Union[str, FrontendParseStrInput]]
    ) -> FrontendParseOutput:
        modules = []
        positions = {}
        for source in sources:
            parser = ModuleDescriptionFrontend(
                [*self.modules, *modules],
                interfaces=self.interfaces,
                ip_generators=self.ip_generators,
            )
            module = parser.parse_str(
                source.content if isinstance(source, FrontendParseStrInput) else source
            )
            modules.append(module)
            positions.update(parser.positions)
        return FrontendParseOutput(modules=modules, positions=positions)
