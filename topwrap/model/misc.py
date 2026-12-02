# Copyright (c) 2024-2025 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import functools
import logging
import re
from abc import ABC
from dataclasses import dataclass, field
from enum import Enum
from itertools import chain
from math import inf
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    Callable,
    ClassVar,
    Generic,
    Iterator,
    Mapping,
    Optional,
    Sequence,
    TypeVar,
)

import marshmallow
from typing_extensions import Self

from topwrap.backend.yaml.common.types import ComplexParameter

if TYPE_CHECKING:
    from topwrap.model.interface import InterfaceDefinition
    from topwrap.model.module import Module


logger = logging.getLogger(__name__)


class TranslationError(Exception):
    """Fatal error while translating between IR and other formats"""


class RelationshipError(Exception):
    """Logic error of an IR hierarchy, like trying to double-assign a parent to an object"""


class NotElaboratedException(Exception):
    """Elaboratable value accessed before it could be properly elaborated"""


def set_parent(child: Any, parent: Any):
    if getattr(child, "parent", None) is not None:
        raise RelationshipError(f"{child} already has a parent reference")
    child.parent = parent


#: A placeholder for a future, possibly bounded type for IR object names.
#: For example we may want to reduce possible names to only alphanumerical
#: strings in the future.
VariableName = str

_E = TypeVar("_E")


class QuerableView(Sequence[_E]):
    """
    A lightweight proxy for exploring sequences of elements
    or concatenations of multiple sequences of elements
    in our IR, e.g. `Module.components`, `Module.ios`, etc.
    that has convenient methods for finding specific entries,
    for example by their name, which can replace such cumbersome constructs:

        comp = next((c for c in design.components if c.name == "name"), None)

    with:

        comp = design.components.find_by_name("name")
    """

    def __init__(self, *parts: Sequence[_E]) -> None:
        super().__init__()
        self._parts = parts

    def __eq__(self, value: object) -> bool:
        if isinstance(value, Sequence) and len(self) == len(value):
            for i in range(len(self)):
                if self[i] != value[i]:
                    return False
            return True
        return NotImplemented

    def __contains__(self, x: object) -> bool:
        return any(x in part for part in self._parts)

    def __iter__(self) -> Iterator[_E]:
        return chain(*self._parts)

    def __len__(self) -> int:
        return sum(len(part) for part in self._parts)

    def __getitem__(self, key: int) -> _E:  # type: ignore # slicing is explicitly unsupported
        if key >= len(self) or key * -1 > len(self):
            raise IndexError
        acc = 0
        key = key if key >= 0 else len(self) + key
        for part in self._parts:
            acc += len(part)
            if key < acc:
                return part[key - acc + len(part)]

    def find_by(self, filter: Callable[[_E], bool]) -> Optional[_E]:
        for elem in self:
            if filter(elem):
                return elem

    def find_by_name(self, name: str) -> Optional[_E]:
        return self.find_by(lambda e: getattr(e, "name", None) == name)

    def find_by_name_or_error(self, name: str) -> _E:
        val = self.find_by_name(name)
        if val is None:
            raise ValueError(f"Could not find value named {name!r}")
        return val

    def find_by_id_or_error(self, id: Identifier) -> _E:
        val = self.find_by(lambda e: getattr(e, "id", None) == id)
        if val is None:
            raise ValueError(f"Could not find value by VLNV: {id}")
        return val


class ModelBase(ABC):
    """
    This is a base class for all IR objects implementing common
    behavior that should be shared by all of them. Currently it
    only assigns them unique ``ObjectId`` s.
    """

    _id: ObjectId[Self]

    def __init__(self) -> None:
        self._id = ObjectId(self)


_T = TypeVar("_T", bound=ModelBase, covariant=True)


class ObjectId(Generic[_T]):
    """
    Represents a runtime-unique id for an IR object that can
    always be resolved to that object and can be used as a
    dictionary key/set value.
    """

    _last_id: ClassVar[int] = 0

    _id: int
    _objref: _T

    def __init__(self, obj: _T) -> None:
        id = self._last_id + 1
        self._id = ObjectId._last_id = id
        self._objref = obj

    def __hash__(self) -> int:
        return self._id

    def resolve(self) -> _T:
        """Resolve this id to a concrete object instance"""

        return self._objref


@functools.total_ordering
class ElaboratableValue:
    """
    A WIP class aiming to represent any generic value that can
    be resolved to a concrete constant during elaboration.

    It should be able to e.g. reference multiple ``Parameter`` s by name
    and perform arbitrary arithmetic operations on them.
    """

    value: str
    raw: int | str | ComplexParameter

    def __init__(self, expr: int | str | ComplexParameter) -> None:
        self.raw = expr
        self.value = self._parse_expr_into_str(expr)

    @staticmethod
    def _parse_expr_into_str(expr: int | str | ComplexParameter) -> str:
        # self.value should always be an "elaboratable" expression, meaning
        # parsable by a potential SV expression evaluator
        match expr:
            case int(v) | str(v):
                return str(v)
            case ComplexParameter(val, wid):
                match val:
                    case int():
                        sign = "-" if val < 0 else ""
                        return f"{sign}{wid}'d{abs(val)}"
                    case str():
                        return f"{wid}'({val})"

    def __eq__(self, value: object) -> bool:
        if isinstance(value, ElaboratableValue):
            elab1, elab2 = self.elaborate(), value.elaborate()
            if elab1 is not None and elab2 is not None:
                return elab1 == elab2
            return self.value == value.value
        return NotImplemented

    def __add__(self, value: object) -> ElaboratableValue:
        if isinstance(value, ElaboratableValue):
            return ElaboratableValue(f"({self.value} + {value.value})")
        return NotImplemented

    def __sub__(self, value: object) -> ElaboratableValue:
        if isinstance(value, ElaboratableValue):
            return ElaboratableValue(f"({self.value} - {value.value})")
        return NotImplemented

    def __mul__(self, value: object) -> ElaboratableValue:
        if isinstance(value, ElaboratableValue):
            return ElaboratableValue(f"({self.value} * {value.value})")
        return NotImplemented

    def __lt__(self, value: object) -> bool:
        if isinstance(value, ElaboratableValue):
            s_elab, v_elab = self.elaborate(), value.elaborate()
            if s_elab is None or v_elab is None:
                logger.warning(
                    f"Unelaboratable `ElaboratableValue` in comparison: ({self.value!r}"
                    f" = {self.elaborate()}) < ({value.value!r} = {value.elaborate()})"
                    f". Treating `None`s as -inf."
                )
            s_elab = -inf if s_elab is None else s_elab
            v_elab = -inf if v_elab is None else v_elab
            return s_elab < v_elab
        return NotImplemented

    def elaborate(self) -> Optional[int]:
        try:
            val = int(self.value)
            return val
        except ValueError:
            return None

    def __str__(self) -> str:
        return self.value

    class DataclassRepr(marshmallow.fields.Field):
        def _serialize(
            self, value: ElaboratableValue, attr: str | None, obj: Any, **kwargs: Any
        ) -> Any:
            elab = value.elaborate()
            if elab:
                return elab
            else:
                return value.value

        def _deserialize(
            self, value: Any, attr: str | None, data: Mapping[str, Any] | None, **kwargs: Any
        ) -> Any:
            return ElaboratableValue(value)

    Field = Annotated["ElaboratableValue", DataclassRepr]


# FIXME: this is **very** permissive
VLNV_RE = re.compile(r"^([^:]*):([^:]*):([^:]*)(?::([^:]*))?$")


class Implementation(Enum):
    """The HDL source for a module or interface definition."""

    #: Existing HDL; backends omit its definition.
    EXTERNAL = "external"

    #: Backends emit the module body or interface definition.
    GENERATED = "generated"


@dataclass(frozen=True)
class Identifier:
    """
    An advanced identifier of some IR objects that
    can benefit from storing more information than
    just their name. Based on the VLNV convention.
    """

    name: str
    vendor: str = field(default="vendor")
    library: str = field(default="libdefault")
    version: str = field(default="0.1")

    @staticmethod
    def parse_vlnv(src: str) -> "Identifier":
        vlnv_match = VLNV_RE.fullmatch(src)

        if not vlnv_match:
            raise ValueError(f"Failed to parse VLNV: {src}")

        return Identifier(
            vendor=vlnv_match[1],
            library=vlnv_match[2],
            name=vlnv_match[3],
            version=vlnv_match[4],
        )

    def refers_to(self, other: "Identifier") -> bool:
        """Whether this identifier - given as just a name, or as
        ``vendor:library:name`` - refers to ``other``.

        Mirrors how FuseSoC resolves a core name (``eq_vln`` in the resolver,
        the bare-name lookup in ``fusesoc.main._get_core``): ``name`` is
        compared case-insensitively, ``vendor`` / ``library`` are only checked
        when this identifier specifies them (i.e. is not left at the empty
        string or the field default), and ``version`` is ignored. Uniqueness /
        ambiguity is the caller's concern.
        """
        if self.name.lower() != other.name.lower():
            return False
        if self.vendor not in ("", "vendor") and self.vendor != other.vendor:
            return False
        if self.library not in ("", "libdefault") and self.library != other.library:
            return False
        return True

    def combined(self) -> str:
        return "_".join([self.vendor, self.library, self.name, self.version])

    def __str__(self) -> str:
        return f"{self.vendor}:{self.library}:{self.name}:{self.version}"


@dataclass
class FileReference:
    """A reference to a particular location in a text file on the filesystem"""

    file: Path
    line: int = field(default=0)
    column: int = field(default=0)


class Parameter(ModelBase):
    """Represents a parameter definition for a HDL module"""

    parent: Module | InterfaceDefinition
    name: VariableName

    #: If a value for this parameter was not provided
    #: during elaboration, this default will be used.
    default_value: Optional[ElaboratableValue]

    def __init__(
        self, *, name: VariableName, default_value: Optional[ElaboratableValue] = None
    ) -> None:
        super().__init__()
        self.name = name
        self.default_value = default_value

    def __eq__(self, value: object) -> bool:
        if isinstance(value, Parameter):
            return self.name == value.name and self.default_value == value.default_value
        return NotImplemented


class ExtensionData(ModelBase):
    """Represents generic module data"""

    parent: Module
    name: VariableName
    data: Any

    def __init__(self, *, name: VariableName, data: Any) -> None:
        super().__init__()
        self.name = name
        self.data = data
