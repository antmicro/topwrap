# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0
from dataclasses import field
from typing import Any, Dict, List, Literal, Optional, Tuple, Union

import marshmallow
import marshmallow_dataclass

from topwrap.backend.yaml.common.identifier_field import IdentifierField
from topwrap.common_serdes import HexInt, HexIntField, MarshmallowDataclassExtensions, ext_field
from topwrap.interconnects.types import INTERCONNECT_TYPES
from topwrap.model.misc import Identifier


@marshmallow_dataclass.dataclass(frozen=True)
class StructureInterconnect(MarshmallowDataclassExtensions):
    @marshmallow_dataclass.dataclass(frozen=True)
    class Subordinate:
        address: HexInt = field(metadata={"marshmallow_field": HexIntField()})
        size: HexInt = field(metadata={"marshmallow_field": HexIntField()})

    @marshmallow.validates("type")
    def _validate_type(self, type: str) -> bool:
        if type not in INTERCONNECT_TYPES:
            raise marshmallow.ValidationError(f"Invalid interconnect type: '{type}'")
        return True

    type: str
    clock: Optional[Union[str, Tuple[str, str]]] = ext_field(inline_depth=0)
    reset: Optional[Union[str, Tuple[str, str]]] = ext_field(inline_depth=0)
    params: Dict[str, Any] = ext_field(dict)
    managers: Dict[str, Union[List[str], Dict[str, Dict[str, Any]]]] = ext_field(dict)
    subordinates: Dict[str, Dict[str, Subordinate]] = ext_field(dict)
    memory_map: Optional[str] = ext_field(None)


@marshmallow_dataclass.dataclass(frozen=True)
class StructureClockDomain(MarshmallowDataclassExtensions):
    signal: Optional[Union[str, Tuple[str, str]]]


@marshmallow_dataclass.dataclass(frozen=True)
class StructureResetDomain(MarshmallowDataclassExtensions):
    signal: Optional[Union[str, Tuple[str, str]]]
    polarity: Union[Literal["active low"], Literal["active high"]]
    synchronous_to: Optional[str] = ext_field(None)


@marshmallow_dataclass.dataclass(frozen=True)
class ConstantValue(MarshmallowDataclassExtensions):
    """An explicit constant/expression, distinct from an external IO name."""

    value: Union[int, str]


DS_PortsT = Dict[str, Dict[str, Union[int, str, tuple[str, str], ConstantValue]]]
DS_InterfacesT = Dict[str, Dict[str, Union[str, tuple[str, str]]]]


@marshmallow_dataclass.dataclass(frozen=True)
class ConnectionsSection(MarshmallowDataclassExtensions):
    ports: DS_PortsT = ext_field(dict, deep_cleanup=True, inline_depth=2)
    interfaces: DS_InterfacesT = ext_field(dict, deep_cleanup=True, inline_depth=2)


@marshmallow_dataclass.dataclass(frozen=True)
class MemoryMapEntry(MarshmallowDataclassExtensions):
    address: int
    params: dict[str, Any] = field(default_factory=dict)


MemoryMapSubordinate = Union[MemoryMapEntry, dict[str, MemoryMapEntry]]
MemoryMap = dict[str, MemoryMapSubordinate]


@marshmallow_dataclass.dataclass(frozen=True)
class InverterPosition(MarshmallowDataclassExtensions):
    source: Union[str, tuple[str, str]]
    target: Union[str, tuple[str, str]]
    position: tuple[float, float]


@marshmallow_dataclass.dataclass(frozen=True)
class NodePosition(MarshmallowDataclassExtensions):
    name: str
    position: tuple[float, float]


@marshmallow_dataclass.dataclass(frozen=True)
class ModulePositionDefinition(MarshmallowDataclassExtensions):
    id: Identifier = ext_field(marshmallow_field=IdentifierField())
    identifier: Optional[tuple[float, float]] = ext_field(None, inline_depth=0)
    components: list[NodePosition] = ext_field(list, inline_depth=2)
    externals: list[NodePosition] = ext_field(list, inline_depth=2)
    constants: list[NodePosition] = ext_field(list, inline_depth=2)
    clock_domains: list[NodePosition] = ext_field(list, inline_depth=2)
    reset_domains: list[NodePosition] = ext_field(list, inline_depth=2)
    interconnects: list[NodePosition] = ext_field(list, inline_depth=2)
    inverters: list[InverterPosition] = ext_field(list, inline_depth=2)


@marshmallow_dataclass.dataclass(frozen=True)
class ModulePositions(MarshmallowDataclassExtensions):
    modules: list[ModulePositionDefinition]
