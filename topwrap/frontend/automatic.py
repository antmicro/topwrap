# Copyright (c) 2025-2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import ClassVar, Iterable, Type

from topwrap.frontend.frontend import (
    Frontend,
    FrontendApproach,
    FrontendMetadata,
    FrontendParseOutput,
)
from topwrap.frontend.ipxact.frontend import IpXactFrontend
from topwrap.frontend.kpm.frontend import KpmFrontend
from topwrap.frontend.sv.frontend import SystemVerilogFrontend
from topwrap.frontend.yaml.frontend import YamlFrontend
from topwrap.model.interface import InterfaceDefinition
from topwrap.model.module import Module


@dataclass
class UnknownInfoOutput:
    parsed: FrontendParseOutput
    unknown_sources: list[Path]


class AutomaticFrontend(Frontend):
    """
    This class can automatically dispatch files to appropriate
    frontends based on the file extension
    """

    _unknown_sources: list[Path]

    def __init__(
        self,
        modules: Iterable[Module] = (),
        interfaces: Iterable[InterfaceDefinition] = (),
        approach: FrontendApproach = FrontendApproach.STRICT,
        *,
        parse_structure: bool = False,
    ) -> None:
        super().__init__(modules, interfaces, approach)
        self.parse_structure = parse_structure

    @property
    def metadata(self):
        return FrontendMetadata(name="automatic")

    def parse_files(
        self, sources: Iterable[Path], *, include_dirs: Iterable[Path] = ()
    ) -> FrontendParseOutput:
        self._unknown_sources = []
        split = dict[Type[Frontend], list[Path]]()

        for source in sources:
            for ext, frontend in FrontendRegistry.FILE_ASSOCIATIONS.items():
                if str(source).lower().endswith(ext):
                    split.setdefault(frontend, []).append(source)
                    break
            else:
                self._unknown_sources.append(source)

        modules = list[Module]()
        interfaces = list[InterfaceDefinition]()
        positions = {}

        for frontend, sources in split.items():
            parser = frontend(
                modules=self.modules, interfaces=self.interfaces, approach=self.approach
            )
            if isinstance(parser, SystemVerilogFrontend):
                parser.parse_structure = self.parse_structure
            frontend_output = parser.parse_files(sources, include_dirs=include_dirs)
            modules.extend(frontend_output.modules)
            interfaces.extend(frontend_output.interfaces)
            positions.update(frontend_output.positions)

        return FrontendParseOutput(modules=modules, interfaces=interfaces, positions=positions)

    def parse_files_with_unknown_info(self, sources: Iterable[Path]) -> UnknownInfoOutput:
        """
        Parse an iterable of sources just like :py:meth:`parse_files`,
        but return additional information about files that weren't matched
        to any existing frontend and thus weren't parsed.
        """

        parsed = self.parse_files(sources)
        return UnknownInfoOutput(parsed, self._unknown_sources)


class FrontendRegistry:
    class FrontendType(str, Enum):
        Systemverilog = "systemverilog"
        Yaml = "yaml"
        Kpm = "kpm"
        Ipxact = "ipxact"
        Automatic = "automatic"

    FRONTENDS: ClassVar[dict[FrontendType, type[Frontend]]] = {
        FrontendType.Systemverilog: SystemVerilogFrontend,
        FrontendType.Yaml: YamlFrontend,
        FrontendType.Kpm: KpmFrontend,
        FrontendType.Ipxact: IpXactFrontend,
        FrontendType.Automatic: AutomaticFrontend,
    }

    FILE_ASSOCIATIONS: ClassVar[dict[str, Type["Frontend"]]] = {}
    BY_NAME: ClassVar[dict[str, Type["Frontend"]]] = {}

    @classmethod
    def initialize(cls):
        for frontend in cls.FRONTENDS.values():
            meta = frontend().metadata
            cls.BY_NAME[meta.name] = frontend
            for ext in meta.file_association:
                cls.FILE_ASSOCIATIONS[ext] = frontend


FrontendRegistry.initialize()
