# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0
from functools import cached_property
from pathlib import Path
from typing import (
    Annotated,
    Any,
    ClassVar,
    Dict,
    Iterator,
    List,
    Literal,
    Mapping,
    Optional,
    Tuple,
    Type,
    Union,
    cast,
)

import marshmallow
import marshmallow_dataclass

from topwrap.backend.yaml.common.identifier_field import IdentifierField
from topwrap.backend.yaml.common.structure_schema import (
    ConnectionsSection,
    MemoryMap,
    StructureClockDomain,
    StructureInterconnect,
    StructureResetDomain,
)
from topwrap.backend.yaml.common.types import ComplexParameter, StrOrInt, YamlBounds, YamlDimension
from topwrap.common_serdes import MarshmallowDataclassExtensions, ResourcePathT, ext_field
from topwrap.hdl_parsers_utils import PortDefinition as LegacyPortDefinition
from topwrap.hdl_parsers_utils import PortDirection as LegacyPortDirection
from topwrap.model.config import ConfigDescription
from topwrap.model.inference.port_selector import PortSelector
from topwrap.model.interface import (
    InterfaceMode,
)
from topwrap.model.misc import ElaboratableValue, Identifier, Implementation
from topwrap.repo.exceptions import ResourceNotFoundException
from topwrap.util import get_config, get_interface_by_id


class PortSelectorField(marshmallow.fields.Field):
    def _serialize(
        self, value: Optional[PortSelector], attr: Optional[str], obj: Any, **kwargs: Any
    ) -> Optional[str]:
        return str(value) if value is not None else None

    def _deserialize(
        self,
        value: Optional[str],
        attr: Optional[str],
        data: Optional[Mapping[str, Any]],
        **kwargs: Any,
    ) -> Optional[PortSelector]:
        try:
            if value is not None:
                return PortSelector.from_str(value)
            else:
                return None
        except ValueError as e:
            raise marshmallow.ValidationError(f"Malformed port selector: {str(e)}") from e


PortSelectorT = Annotated[PortSelector, PortSelectorField]


@marshmallow_dataclass.dataclass(frozen=True)
class ModuleComplexSignal(MarshmallowDataclassExtensions):
    name: Optional[str] = ext_field(None)
    bound: Optional[YamlBounds] = ext_field(None)
    slice: Optional[tuple[StrOrInt, StrOrInt]] = ext_field(None)
    default: Optional[StrOrInt] = ext_field(None)
    path: Optional[PortSelectorT] = ext_field(None)
    type: Optional[str] = ext_field(None)

    @marshmallow.validates_schema
    def _validate(self, self_obj: Dict[str, Any], **kwargs: Any) -> bool:
        if self_obj["name"] is None and self_obj["path"] is None:
            raise marshmallow.ValidationError("Signal requires either a port name, or a path")

        if self_obj["bound"] is not None and self_obj["type"] is not None:
            raise marshmallow.ValidationError("Signal requires either a bound or a type, not both")

        if isinstance(self_obj["bound"], tuple) and len(self_obj["bound"]) == 0:
            raise marshmallow.ValidationError("Signal dimensions cannot be empty")

        return True


Signal = Union[
    str,
    Tuple[str, StrOrInt, StrOrInt],
    Tuple[str, StrOrInt, StrOrInt, StrOrInt, StrOrInt],
    ModuleComplexSignal,
]


@marshmallow_dataclass.dataclass(frozen=True)
class ModulePort:
    name: str
    upper_bound: StrOrInt
    lower_bound: StrOrInt
    upper_slice: StrOrInt
    lower_slice: StrOrInt
    direction: LegacyPortDirection = ext_field(by_value=True)

    @property
    def bounds(self) -> Tuple[StrOrInt, StrOrInt, StrOrInt, StrOrInt]:
        return (self.upper_bound, self.lower_bound, self.upper_slice, self.lower_slice)

    @cached_property
    def raw(self) -> Signal:
        out = self.bounds
        if out == (0, 0, 0, 0):
            out = self.name
        elif out[:2] == out[2:]:
            out = (self.name, *out[:2])
        else:
            out = (self.name, *out)
        return out

    @staticmethod
    def from_sig_and_dir(sig: Signal, dir: LegacyPortDirection) -> "ModulePort":
        if isinstance(sig, ModuleComplexSignal):
            name = sig.name if sig.name is not None else str(sig.path)
            assert name is not None

            bounds = sig.bound
            if bounds is not None and isinstance(bounds[0], tuple):
                bounds = cast(YamlDimension, bounds[0])
            elif bounds is not None:
                bounds = cast(YamlDimension, bounds)

            return ModulePort(
                name=name,
                direction=dir,
                upper_bound=bounds[0] if bounds else 0,
                lower_bound=bounds[1] if bounds else 0,
                upper_slice=sig.slice[0] if sig.slice else 0,
                lower_slice=sig.slice[1] if sig.slice else 0,
            )

        data = [sig] if isinstance(sig, str) else sig
        if len(data) == 1:
            bounds = [0, 0, 0, 0]
        elif len(data) == 3:
            bounds = data[1:3] * 2
        else:
            bounds = data[1:]

        [upper_bound, lower_bound, upper_slice, lower_slice] = bounds
        return ModulePort(
            name=data[0],
            direction=dir,
            upper_bound=upper_bound,
            lower_bound=lower_bound,
            upper_slice=upper_slice,
            lower_slice=lower_slice,
        )

    @staticmethod
    def from_port_def(port: LegacyPortDefinition) -> "ModulePort":
        def _try_int(v: str) -> Union[int, str]:
            try:
                return int(v)
            except ValueError:
                return v

        return ModulePort(
            name=port.name,
            direction=port.direction,
            upper_bound=_try_int(port.upper_bound),
            lower_bound=_try_int(port.lower_bound),
            upper_slice=_try_int(port.upper_bound),
            lower_slice=_try_int(port.lower_bound),
        )


@marshmallow_dataclass.dataclass(frozen=True)
class ModulePorts(MarshmallowDataclassExtensions):
    # Lists keep declaration order
    input: List[Signal] = ext_field(list, data_key="in", inline_depth=1)
    output: List[Signal] = ext_field(list, data_key="out", inline_depth=1)
    inout: List[Signal] = ext_field(list, inline_depth=1)


@marshmallow_dataclass.dataclass(frozen=True)
class ModuleInterfacePorts(MarshmallowDataclassExtensions):
    input: Dict[str, Optional[Signal]] = ext_field(dict, data_key="in", inline_depth=1)
    output: Dict[str, Optional[Signal]] = ext_field(dict, data_key="out", inline_depth=1)
    inout: Dict[str, Optional[Signal]] = ext_field(dict, inline_depth=1)

    @cached_property
    def flat(self):
        ports: Dict[str, ModulePort] = {}
        for dir, sigs in (
            (LegacyPortDirection.IN, self.input),
            (LegacyPortDirection.OUT, self.output),
            (LegacyPortDirection.INOUT, self.inout),
        ):
            for iport_name, sig in sigs.items():
                if sig:
                    ports[iport_name] = ModulePort.from_sig_and_dir(sig, dir)
                else:
                    ports[iport_name] = ModulePort.from_sig_and_dir(iport_name, dir)
        return ports

    @staticmethod
    def from_port_def_map(ports: Mapping[str, LegacyPortDefinition]) -> "ModuleInterfacePorts":
        (inp, out, ino) = ({}, {}, {})
        for name, port in ports.items():
            (
                inp
                if port.direction == LegacyPortDirection.IN
                else out
                if port.direction == LegacyPortDirection.OUT
                else ino
            )[name] = ModulePort.from_port_def(port).raw
        return ModuleInterfacePorts(input=inp, output=out, inout=ino)


ModuleParameter = Optional[Union[ComplexParameter, int, str]]


@marshmallow_dataclass.dataclass(frozen=True)
class ModuleInterface(MarshmallowDataclassExtensions):
    """Interface specified in module YAML file. `Type` field has name of InterfaceDefinition"""

    type: Identifier = ext_field(marshmallow_field=IdentifierField(require_version=False))
    mode: InterfaceMode = ext_field(by_value=True)
    signals: ModuleInterfacePorts = ext_field(ModuleInterfacePorts)
    clock: Optional[str] = ext_field(None)
    reset: Optional[str] = ext_field(None)
    size: Optional[int] = ext_field(None)
    parameters: dict[str, ModuleParameter] = ext_field(dict)

    @marshmallow.validates("type")
    def _validate_type(self, id: Identifier) -> bool:
        schema = cast(marshmallow.Schema, self)
        if get_interface_by_id(id, schema.context.get("interfaces", ())) is None:
            raise marshmallow.ValidationError(f"Invalid interface type: {id}")
        return True

    @marshmallow.validates_schema
    def _validate(self, self_obj: Dict[str, Any], **kwargs: Any) -> bool:
        if get_config().force_interface_compliance:
            errors: List[str] = []
            iface_def_resource = get_interface_by_id(
                self_obj["type"], cast(marshmallow.Schema, self).context.get("interfaces", ())
            )
            if iface_def_resource is None:
                raise ResourceNotFoundException(self_obj["type"].combined())
            i_def = iface_def_resource.definition
            for sig in i_def.signals:
                mode = sig.modes[InterfaceMode.UNSPECIFIED]
                if mode.required:
                    if sig.name not in self_obj["signals"].flat:
                        errors.append(
                            f'Required {mode.direction} port "{sig.name}" of interface'
                            f' "{self_obj["type"]}" not present'
                        )
            for name, sig in self_obj["signals"].flat.items():
                if name not in [s.name for s in i_def.signals]:
                    errors.append(
                        f'Unknown {sig.direction.value} port "{name}", not present in interface'
                        f' "{self_obj["type"].combined()}"'
                    )
            if errors:
                raise marshmallow.ValidationError(errors)
        return True


class ModuleParameterField(marshmallow.fields.Field):
    def _serialize(self, value: ModuleParameter, attr: Optional[str], obj: Any, **kwargs: Any):
        if value is None:
            return value
        if isinstance(value, ComplexParameter):
            return ComplexParameter.Schema().dump(value)
        try:
            return int(value)
        except ValueError:
            return value

    def _deserialize(
        self, value: Any, attr: Optional[str], data: Optional[Mapping[str, Any]], **kwargs: Any
    ):
        if value is None:
            return None

        if isinstance(value, dict):
            return ComplexParameter.Schema().load(value)

        if isinstance(value, int):
            return value

        if isinstance(value, str):
            return value

        raise ValueError(f"Unsupported ModuleParameter value: {value!r}")


@marshmallow_dataclass.dataclass(frozen=True)
class ModuleClock(MarshmallowDataclassExtensions):
    signal: str


@marshmallow_dataclass.dataclass(frozen=True)
class ModuleReset(MarshmallowDataclassExtensions):
    signal: str
    polarity: Union[Literal["active low"], Literal["active high"]]
    synchronous_to: Optional[str] = ext_field(None)


ModuleType = Union[tuple[StrOrInt, StrOrInt], "ModuleStruct"]


@marshmallow_dataclass.dataclass(frozen=True)
class ModuleStructField(MarshmallowDataclassExtensions):
    name: str
    type: ModuleType


@marshmallow_dataclass.dataclass(frozen=True)
class ModuleStruct(MarshmallowDataclassExtensions):
    members: list[ModuleStructField] = ext_field(list)


class BuiltinModuleException(Exception):
    """Error while handling a built-in module."""


@marshmallow_dataclass.dataclass(frozen=True)
class ModuleGenerator(MarshmallowDataclassExtensions):
    provider: str
    options: Dict[str, Any] = ext_field(dict)


@marshmallow_dataclass.dataclass(frozen=True)
class ModuleInstanceDescription(MarshmallowDataclassExtensions):
    """An instance sourced from a file, library, inline definition or generator."""

    file: Optional[ResourcePathT] = ext_field(None)
    core: Optional[str] = ext_field(None)
    module: Optional["ModuleDescription"] = ext_field(None)
    generate: Optional[ModuleGenerator] = ext_field(None)
    parameters: Dict[str, ModuleParameter] = ext_field(
        dict,
        marshmallow_field=marshmallow.fields.Dict(
            keys=marshmallow.fields.Str(), values=ModuleParameterField()
        ),
    )
    clocks: dict[str, Optional[str]] = ext_field(dict)
    resets: dict[str, Optional[str]] = ext_field(dict)

    @marshmallow.validates_schema
    def _validate_source(self, data: Dict[str, Any], **kwargs: Any):
        if sum(data.get(key) is not None for key in ("file", "core", "module", "generate")) != 1:
            raise marshmallow.ValidationError(
                "exactly one of 'file', 'core', 'module' or 'generate' must be set"
            )

    @property
    def path(self) -> Path:
        if self.file is None:
            raise ValueError("path is only available for file-based instances")
        return self.file.to_path()


@marshmallow_dataclass.dataclass(frozen=True)
class ModuleStructure(MarshmallowDataclassExtensions):
    ips: Dict[str, ModuleInstanceDescription] = ext_field(dict)
    connections: ConnectionsSection = ext_field(ConnectionsSection)
    interconnects: Dict[str, StructureInterconnect] = ext_field(dict)
    clock_domains: Dict[str, StructureClockDomain] = ext_field(dict)
    reset_domains: Dict[str, StructureResetDomain] = ext_field(dict)
    memory_maps: Dict[str, MemoryMap] = ext_field(dict)


@marshmallow_dataclass.dataclass(frozen=True)
class ModuleDescription(MarshmallowDataclassExtensions):
    """A module declaration and its optional internal structure."""

    id: Identifier = ext_field(marshmallow_field=IdentifierField())
    implementation: Optional[Implementation] = ext_field(None, by_value=True)
    signals: ModulePorts = ext_field(ModulePorts)
    parameters: Dict[str, ModuleParameter] = ext_field(dict)
    interfaces: Dict[str, ModuleInterface] = ext_field(dict)
    clocks: Dict[str, ModuleClock] = ext_field(dict)
    resets: Dict[str, ModuleReset] = ext_field(dict)
    types: Dict[str, ModuleType] = ext_field(dict)
    extensions: Dict[str, Any] = ext_field(dict)
    structure: Optional[ModuleStructure] = ext_field(None, self_cleanup=False)
    config: Optional[ConfigDescription] = ext_field(None)
    positions: Optional[str] = ext_field(None)

    @marshmallow.post_dump(pass_original=True)
    def _omit_absent_structure(self, data: Dict[str, Any], original: Any, **kwargs: Any):
        if original.structure is None:
            data.pop("structure", None)
        return data

    @property
    def all_ips(self) -> Iterator[ModuleInstanceDescription]:
        if self.structure is not None:
            for instance in self.structure.ips.values():
                yield instance
                if instance.module is not None:
                    yield from instance.module.all_ips

    Schema: ClassVar[Type[marshmallow.Schema]]

    def save(self, path: Optional[Path] = None, **kwargs: Any):
        super().save(path if path is not None else Path(self.id.name + ".yaml"), **kwargs)


class ModuleDescriptionFrontendException(Exception):
    pass


def param_to_ir_param(par: ModuleParameter) -> Optional[ElaboratableValue]:
    return ElaboratableValue(par) if par is not None else None
