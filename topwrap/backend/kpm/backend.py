# Copyright (c) 2025 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import json
from dataclasses import dataclass
from typing import Iterator, Optional

from typing_extensions import override

from topwrap.backend.backend import Backend, BackendOutputInfo
from topwrap.backend.kpm.common import Positions
from topwrap.backend.kpm.dataflow import KpmDataflowBackend
from topwrap.backend.kpm.specification import KpmSpecificationBackend
from topwrap.model.misc import Identifier
from topwrap.model.module import Implementation, Module
from topwrap.util import JsonType


@dataclass
class KpmOutput:
    common_name: str
    specification: JsonType
    dataflow: JsonType


class KpmBackend(Backend[KpmOutput]):
    depth: int

    def __init__(
        self,
        depth: int = 0,
        *,
        disabled_layers: Optional[list[str]] = None,
        positions: Optional[dict[Identifier, Positions]] = None,
        merge_ports_into_intfs: bool = False,
    ) -> None:
        super().__init__()
        self.depth = depth
        self.disabled_layers = disabled_layers
        self.positions = positions
        self.merge_ports_into_intfs = merge_ports_into_intfs

    @override
    def represent(self, module: Module) -> KpmOutput:
        spec = KpmSpecificationBackend.default(self.merge_ports_into_intfs)
        spec.add_module(module, recursive=True)
        spec = spec.build()
        flow = KpmDataflowBackend(
            spec,
            disabled_layers=self.disabled_layers,
            positions=self.positions,
            merge_ports_into_intfs=self.merge_ports_into_intfs,
        )
        if module.implementation is Implementation.GENERATED:
            flow.represent_module(module, depth=self.depth)
        spec = flow.apply_subgraphs_to_spec(spec)
        flow = flow.build()

        return KpmOutput(specification=spec, dataflow=flow, common_name=module.id.combined())

    @override
    def serialize(self, repr: KpmOutput) -> Iterator[BackendOutputInfo]:
        yield BackendOutputInfo(
            content=json.dumps(repr.specification), filename=f"{repr.common_name}_spec.json"
        )
        yield BackendOutputInfo(
            content=json.dumps(repr.dataflow), filename=f"{repr.common_name}_flow.json"
        )
