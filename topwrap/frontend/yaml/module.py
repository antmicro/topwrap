# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0
import copy
import logging
from dataclasses import asdict, replace
from pathlib import Path
from typing import (
    Any,
    Dict,
    Iterable,
    Mapping,
    Optional,
    Sequence,
    Union,
    cast,
)

import marshmallow
import yaml

from topwrap import library
from topwrap.backend.kpm.common import Positions
from topwrap.backend.yaml.common.module_schema import (
    ModuleComplexSignal,
    ModuleDescription,
    ModuleDescriptionFrontendException,
    ModuleInstanceDescription,
    ModuleStruct,
    ModuleType,
    Signal,
    param_to_ir_param,
)
from topwrap.backend.yaml.common.structure_schema import (
    ConstantValue,
    MemoryMap,
    MemoryMapEntry,
    StructureInterconnect,
)
from topwrap.frontend.yaml.positions import ModulePositionsFrontend
from topwrap.interconnects.types import INTERCONNECT_TYPES, InterconnectTypeInfo
from topwrap.model.connections import (
    Clock,
    ConstantConnection,
    InterfaceConnection,
    Port,
    PortConnection,
    PortDirection,
    ReferencedInterface,
    ReferencedIO,
    ReferencedPort,
    Reset,
    ResetPolarity,
)
from topwrap.model.hdl_types import (
    Bit,
    Bits,
    BitStruct,
    Dimensions,
    ElabvalueEvaluator,
    Logic,
    LogicBitSelect,
    LogicSelect,
    StructField,
)
from topwrap.model.inference.port_selector import PortSelector
from topwrap.model.interconnect import Interconnect
from topwrap.model.interface import (
    Interface,
    InterfaceDefinition,
    InterfaceMode,
    InterfaceSignal,
)
from topwrap.model.memory_map import MemoryMap as IRMemoryMap
from topwrap.model.memory_map import MemoryMapSubordinate
from topwrap.model.misc import (
    ElaboratableValue,
    ExtensionData,
    FileReference,
    Identifier,
    ObjectId,
    Parameter,
)
from topwrap.model.module import (
    ClockDomain,
    GeneratorInvocation,
    Implementation,
    Module,
    ModuleInstance,
    ResetDomain,
)
from topwrap.plugin.base import IPGenerator, IPGeneratorException, IPGeneratorNotFoundException
from topwrap.resource_field import PathContext, RepoReferenceHandler
from topwrap.util import get_interface_by_id

logger = logging.getLogger(__name__)


def _annotate_error_messages(messages: Any, suffix: str) -> Any:
    """Append ``suffix`` to every leaf string in a marshmallow error structure."""
    if isinstance(messages, dict):
        return {k: _annotate_error_messages(v, suffix) for k, v in messages.items()}
    if isinstance(messages, list):
        return [_annotate_error_messages(v, suffix) for v in messages]
    return f"{messages}{suffix}"


def _implementation(desc: ModuleDescription) -> Implementation:
    """The implementation of a module, external by default when it has no structure."""
    if desc.implementation is not None:
        return desc.implementation
    return Implementation.GENERATED if desc.structure is not None else Implementation.EXTERNAL


class ModuleDescriptionFrontend:
    def __init__(
        self,
        modules: Iterable[Module] = (),
        *,
        interfaces: Iterable[InterfaceDefinition] = (),
        ip_generators: Optional[Mapping[str, IPGenerator]] = None,
    ) -> None:
        self._ip_generators = ip_generators or {}
        self._interfaces = list(interfaces)
        self._preloaded = list(modules)
        self._modules = {":" + str(module.id): module for module in self._preloaded}
        self._parsing: set[Path] = set()
        self._active_modules: set[ObjectId[Module]] = set()
        self._inline_modules: dict[str, Module] = {}
        self.positions: dict[Identifier, Positions] = {}

    def _reset(self):
        self._modules = {":" + str(module.id): module for module in self._preloaded}
        self.positions = {}
        self._inline_modules = {}

    def parse_file(self, path: Path) -> Module:
        self._reset()
        return self._validate_module_ids(self._parse_file(path))

    def _parse_file(self, path: Path) -> Module:
        """Parse one module document, including optional structure."""
        resolved = path.resolve()
        if resolved in self._parsing:
            raise ModuleDescriptionFrontendException(f"Module '{path}' is instantiated recursively")
        self._parsing.add(resolved)
        try:
            raw = yaml.safe_load(path.read_text())
            self._check_recursive_data(raw)
            with self._raw_library_scope(raw, path.parent):
                try:
                    schema = ModuleDescription.Schema()
                    schema.context["interfaces"] = self._interfaces
                    schema.context[PathContext.CONTEXT_LOAD.value] = path
                    desc = cast(ModuleDescription, schema.load(raw))
                except marshmallow.ValidationError as e:
                    raise marshmallow.ValidationError(
                        _annotate_error_messages(e.messages, f" (in {path})")
                    ) from e
                return self.parse(path, desc)
        finally:
            self._parsing.remove(resolved)

    def parse_str(self, source: str) -> Module:
        self._reset()
        raw = yaml.safe_load(source)
        self._check_recursive_data(raw)
        with self._raw_library_scope(raw, Path()):
            schema = ModuleDescription.Schema()
            schema.context["interfaces"] = self._interfaces
            desc = cast(ModuleDescription, schema.load(raw))
            return self._validate_module_ids(self.parse(None, desc))

    @staticmethod
    def _validate_module_ids(module: Module) -> Module:
        known: set[Identifier] = set()
        for child in module.hierarchy():
            if child.id in known:
                raise ModuleDescriptionFrontendException(
                    f"Module is named '{child.id.name}' like another module"
                )
            known.add(child.id)
        return module

    @staticmethod
    def _check_recursive_data(raw: Any):
        active: set[int] = set()

        def visit(value: Any):
            if not isinstance(value, (dict, list)):
                return
            identity = id(value)
            if identity in active:
                raise ModuleDescriptionFrontendException("Recursive YAML aliases are not supported")
            active.add(identity)
            for item in value.values() if isinstance(value, dict) else value:
                visit(item)
            active.remove(identity)

        visit(raw)

    @staticmethod
    def _raw_library_scope(raw: Any, base: Path):
        """The libraries of a module document, including those of its inline modules."""
        from topwrap.config import _resolve_library_uris, library_scope

        def libraries(module: Any) -> dict[str, str]:
            if not isinstance(module, dict):
                return {}
            found = dict((module.get("config") or {}).get("libraries") or {})
            for ip in ((module.get("structure") or {}).get("ips") or {}).values():
                if isinstance(ip, dict):
                    found.update(libraries(ip.get("module")))
            return found

        return library_scope(_resolve_library_uris(libraries(raw), base))

    def parse(
        self,
        source: Optional[Path],
        desc: ModuleDescription,
        *,
        containing_file: Optional[Path] = None,
    ) -> Module:
        mod = Module(
            id=desc.id,
            refs=[FileReference(source)] if source else (),
            implementation=_implementation(desc),
        )
        containing_file = source if source is not None else containing_file

        types = {}

        for name, type in desc.types.items():
            if name in types:
                raise ModuleDescriptionFrontendException(f"Type '{name}' is already defined")

            types[name] = self._parse_type(type, name)

        for name, param in desc.parameters.items():
            mod.add_parameter(Parameter(name=name, default_value=param_to_ir_param(param)))

        for dir, ports in (
            (PortDirection.IN, desc.signals.input),
            (PortDirection.OUT, desc.signals.output),
            (PortDirection.INOUT, desc.signals.inout),
        ):
            for signal in ports:
                port = self._parse_signal(mod, dir, signal, types)

                if isinstance(port, ReferencedPort):
                    raise ModuleDescriptionFrontendException(
                        f"Unexpected slice in definition of port '{port.io.name}'"
                    )

        self._parse_clocks_resets(desc, mod)

        self._parse_intfs(desc, mod, types)

        self._parse_extensions(desc, mod)

        mod.config = desc.config
        if desc.structure is not None:
            self._modules.setdefault(":" + str(mod.id), mod)
            self._active_modules.add(mod._id)
            try:
                self._parse_structure(desc, mod, containing_file)
            finally:
                self._active_modules.remove(mod._id)
        self._load_positions(containing_file, desc)
        return mod

    def _parse_signal(
        self,
        mod: Module,
        direction: PortDirection,
        signal: Signal,
        types: dict[str, Logic],
        intf_sig: Optional[InterfaceSignal] = None,
        intf_mode: Optional[InterfaceMode] = None,
        intf_subs_types: dict[ObjectId[InterfaceSignal], Logic] | None = None,
    ) -> Union[Port, ReferencedPort]:
        inferred_type = (
            intf_subs_types.get(intf_sig._id, Bit())
            if intf_sig is not None and intf_subs_types is not None
            else Bit()
        )

        def to_dims(lst: Sequence[Union[str, int]]):
            return Dimensions(
                upper=ElaboratableValue(lst[0]),
                lower=ElaboratableValue(lst[1]),
            )

        if isinstance(signal, ModuleComplexSignal):
            if signal.name is not None:
                slice = None if signal.slice is None else to_dims(signal.slice)
                if signal.type is None:
                    bounds = signal.bound
                    if bounds is None:
                        type = inferred_type
                    else:
                        if not isinstance(bounds[0], tuple):
                            bounds = (cast(tuple[str | int, str | int], bounds),)
                        type = Bits(
                            dimensions=[
                                to_dims(dim) for dim in cast(Sequence[Sequence[str | int]], bounds)
                            ]
                        )
                else:
                    if signal.type not in types:
                        raise ModuleDescriptionFrontendException(
                            f"Signal '{signal.name}' references unknown type '{signal.type}'"
                        )
                    type = types[signal.type]
                default = ElaboratableValue(signal.default) if signal.default is not None else None

                if default is not None and direction is not PortDirection.IN:
                    raise ModuleDescriptionFrontendException(
                        f"Default value '{default}' assigned to non-input port '{signal.name}'"
                    )

                if not (port := mod.ports.find_by_name(signal.name)):
                    mod.add_port(
                        port := Port(
                            name=signal.name, type=type, direction=direction, default_value=default
                        )
                    )

                if slice is not None:
                    return ReferencedPort.external(
                        port, select=LogicSelect(logic=type, ops=[LogicBitSelect(slice)])
                    )
                else:
                    return port
            else:
                assert signal.path is not None

                if intf_sig is None or intf_mode is None:
                    raise ModuleDescriptionFrontendException(
                        f"Signal 'path': '{signal.path}' specified for non-interface signal"
                    )

                try:
                    return signal.path.resolve_and_check(mod, intf_mode, intf_sig)
                except ValueError as error:
                    raise ModuleDescriptionFrontendException(
                        f"Invalid signal 'path': '{signal.path}': {error}"
                    ) from error

        data = [signal] if isinstance(signal, str) else signal
        slice = to_dims(data[3:5]) if len(data) == 5 else None
        if len(data) == 1:
            type = inferred_type
        else:
            type = Bits(dimensions=[to_dims(data[1:3])])

        if not (port := mod.ports.find_by_name(data[0])):
            mod.add_port(port := Port(name=data[0], type=type, direction=direction))

        if slice is not None:
            return ReferencedPort.external(
                port, select=LogicSelect(logic=type, ops=[LogicBitSelect(slice)])
            )
        else:
            return port

    def _parse_intfs(self, desc: ModuleDescription, mod: Module, types: dict[str, Logic]):
        for iname, iface in desc.interfaces.items():
            res = get_interface_by_id(iface.type, self._interfaces)
            if res is None:
                raise ModuleDescriptionFrontendException(
                    f"Could not find interface {iface.type} among loaded interfaces"
                )
            ird = res.definition

            byname = {s.name: s for s in ird.signals}
            signals = {}

            params = dict[ObjectId[Parameter], ElaboratableValue]()
            for pname, param in iface.parameters.items():
                def_par = ird.parameters.find_by_name_or_error(pname)

                irp = param_to_ir_param(param)
                assert irp
                params[def_par._id] = irp

            intf_subs_types = ElabvalueEvaluator.substitute_intf_params_for_module(ird, mod, params)
            for dir, sigs in (
                (PortDirection.IN, iface.signals.input),
                (PortDirection.OUT, iface.signals.output),
                (PortDirection.INOUT, iface.signals.inout),
            ):
                for sname, sig in sigs.items():
                    if sig:
                        port = self._parse_signal(
                            mod, dir, sig, types, byname[sname], iface.mode, intf_subs_types
                        )

                        if isinstance(port, Port):
                            port = ReferencedPort.external(port)

                        signals[byname[sname]._id] = port
                    else:
                        signals[byname[sname]._id] = None

            clock = mod.clocks.find_by_name(iface.clock) if iface.clock is not None else None

            if clock is None and iface.clock is not None:
                raise ModuleDescriptionFrontendException(
                    f"Attempted to use non-existent clock '{iface.clock}' for interface '{iname}'"
                )

            reset = mod.resets.find_by_name(iface.reset) if iface.reset is not None else None

            if reset is None and iface.reset is not None:
                raise ModuleDescriptionFrontendException(
                    f"Attempted to use non-existent reset '{iface.reset}' for interface '{iname}'"
                )

            mod.add_interface(
                Interface(
                    name=iname,
                    mode=iface.mode,
                    definition=ird,
                    signals=signals,
                    clock=clock,
                    reset=reset,
                    size=iface.size,
                    parameters=params,
                )
            )

    def _parse_clocks_resets(self, desc: ModuleDescription, mod: Module):
        for name, domain in desc.clocks.items():
            sig = mod.ports.find_by_name(domain.signal)

            if not sig:
                raise ModuleDescriptionFrontendException(
                    f"Attempted to use non-existent port '{domain.signal}' as clock signal"
                )

            mod.add_clock(
                Clock(
                    name=name,
                    clock=sig,
                )
            )

        for name, domain in desc.resets.items():
            sig = mod.ports.find_by_name(domain.signal)

            if not sig:
                raise ModuleDescriptionFrontendException(
                    f"Attempted to use non-existent port '{domain.signal}' as reset signal"
                )

            synchronous_to = (
                mod.clocks.find_by_name(domain.synchronous_to)
                if domain.synchronous_to is not None
                else None
            )

            if synchronous_to is None and domain.synchronous_to is not None:
                raise ModuleDescriptionFrontendException(
                    f"Attempted to use non-existent clock '{domain.synchronous_to}'"
                    f" for reset '{name}'"
                )

            mod.add_reset(
                Reset(
                    name=name,
                    reset=sig,
                    polarity=ResetPolarity(domain.polarity),
                    synchronous_to=synchronous_to,
                )
            )

    def _parse_type(self, type: ModuleType, name: Optional[str]) -> Logic:
        if isinstance(type, tuple):
            if type[0] == type[1]:
                return Bit()

            dims = Dimensions(upper=ElaboratableValue(type[0]), lower=ElaboratableValue(type[1]))
            return Bits(dimensions=[dims])
        else:
            assert isinstance(type, ModuleStruct)

            fields = [
                StructField(name=field.name, type=self._parse_type(field.type, None))
                for field in type.members
            ]

            return BitStruct(fields=fields, name=name)

    def _parse_extensions(self, desc: ModuleDescription, mod: Module):
        for plugin_name, metadata in desc.extensions.items():
            md = ExtensionData(name=plugin_name, data=metadata)
            mod.add_extensions(md)

    def _parse_memory_maps(self, des: Module, memory_maps: Dict[str, MemoryMap]):
        ir_maps = dict[str, IRMemoryMap]()
        for map_name, memory_map in memory_maps.items():
            map = dict[int, MemoryMapSubordinate]()
            for module_name, entry_or_entries in memory_map.items():
                try:
                    component = des.components.find_by_name_or_error(module_name)
                    if isinstance(entry_or_entries, MemoryMapEntry):
                        # yaml don't specify iface
                        entry: MemoryMapEntry = entry_or_entries
                        ifaces = component.module.interfaces
                        # so there should be only one iface in module
                        if len(ifaces) > 1:
                            raise ModuleDescriptionFrontendException(
                                "subordinate has more that one interface, it is needed "
                                "to specify which one needs to be connected"
                            )
                        if len(ifaces) == 0:
                            raise ModuleDescriptionFrontendException(
                                "subordinate doesn't have any interface"
                            )
                        ref_iface = ReferencedInterface(instance=component, io=ifaces[0])
                        map[entry.address] = MemoryMapSubordinate(ref_iface, entry.params)
                    else:
                        # yaml specified iface's
                        entries: dict[str, MemoryMapEntry] = entry_or_entries
                        for iface_name, entry in entries.items():
                            iface = component.module.interfaces.find_by_name_or_error(iface_name)
                            ref_iface = ReferencedInterface(instance=component, io=iface)
                            map[entry.address] = MemoryMapSubordinate(ref_iface, entry.params)
                except ModuleDescriptionFrontendException as e:
                    logger.warning(
                        f"Skipping subordinate '{module_name}' in address map '{map_name}' "
                        f"because {e}"
                    )
            ir_maps[map_name] = IRMemoryMap(map_name, map)
        des.add_memory_maps(ir_maps)

    def _parse_instance_parameters(self, desc: ModuleDescription, design: Module):
        assert desc.structure is not None
        for cname, ip in desc.structure.ips.items():
            comp = design.components.find_by_name(cname)
            if comp is None:
                raise ModuleDescriptionFrontendException(f"Unresolved component: '{cname}'")
            for pname, val in ip.parameters.items():
                pdef = comp.module.parameters.find_by_name(pname)
                if pdef is None:
                    raise ModuleDescriptionFrontendException(
                        f"Unknown parameter '{pname}' on instance '{cname}'"
                    )

                maybe_param = param_to_ir_param(val)
                if maybe_param is None:
                    raise ModuleDescriptionFrontendException(
                        f"Instance parameter '{cname}.{pname}' requires a value"
                    )

                comp.parameters[pdef._id] = maybe_param

    def _parse_interconnect_managers(
        self,
        des: Module,
        intr: StructureInterconnect,
        ir_intr: Interconnect,
        itype: InterconnectTypeInfo,
        iname: str,
    ):
        def get_refio_from_manager(
            des: Module, mname: str, man: str
        ) -> Optional[ReferencedInterface]:
            try:
                refio, _ = self._resolve_interconnect_ref(des, mname, man)

                if not isinstance(refio, ReferencedInterface):
                    raise ModuleDescriptionFrontendException(
                        "Manager reference is not an interface"
                    )
                else:
                    return refio
            except ModuleDescriptionFrontendException as e:
                logger.warning(
                    f"Skipping manager '{man}' for interconnect '{iname}' because of: {e}"
                )

        for mname, mans in intr.managers.items():
            if isinstance(mans, list):
                for man in mans:
                    refio = get_refio_from_manager(des, mname, man)
                    if not refio:
                        continue
                    ir_intr.managers[refio._id] = itype.man_params()
            else:  # Dict
                for man, params in mans.items():
                    refio = get_refio_from_manager(des, mname, man)
                    if not refio:
                        continue
                    ir_intr.managers[refio._id] = itype.man_params.from_dict(params)

    def _parse_interconnect_subordinates(
        self,
        des: Module,
        intr: StructureInterconnect,
        ir_intr: Interconnect,
        itype: InterconnectTypeInfo,
        iname: str,
    ):
        for sname, subs in intr.subordinates.items():
            for sub, params in subs.items():
                try:
                    refio, _ = self._resolve_interconnect_ref(des, sname, sub)
                    if not isinstance(refio, ReferencedInterface):
                        raise ModuleDescriptionFrontendException(
                            "Subordinate reference is not an interface"
                        )

                except ModuleDescriptionFrontendException as e:
                    logger.warning(
                        f"Skipping subordinate '{sub}' for interconnect '{iname}' because of: {e}"
                    )
                    continue
                ir_intr.subordinates[refio._id] = itype.sub_params.from_dict(asdict(params))

    def _parse_interconnect(
        self,
        des: Module,
        iname: str,
        intr: StructureInterconnect,
    ):
        itype = INTERCONNECT_TYPES[intr.type]
        params = itype.params.from_dict(intr.params)
        clock = reset = None
        try:
            if intr.clock:
                clock, _ = self._resolve_ref(
                    des, *([None, intr.clock] if isinstance(intr.clock, str) else [*intr.clock])
                )
            if intr.reset:
                reset, _ = self._resolve_ref(
                    des, *([None, intr.reset] if isinstance(intr.reset, str) else [*intr.reset])
                )
        except ModuleDescriptionFrontendException:
            logger.warning(f"Couldn't resolve clock or reset reference in interconnect {iname}")

        if (
            clock
            and not isinstance(clock, ReferencedPort)
            or reset
            and not isinstance(reset, ReferencedPort)
        ):
            raise ModuleDescriptionFrontendException("Clock or reset is not connected to a port")

        mem_map = None
        try:
            if intr.memory_map is not None:
                if intr.memory_map not in des.memory_maps:
                    raise ModuleDescriptionFrontendException(
                        f"Memory map: '{intr.memory_map}' is not defined"
                    )
                else:
                    mem_map = des.memory_maps[intr.memory_map]
        except ModuleDescriptionFrontendException as e:
            logger.warning(f"Skipping memory map in '{iname}' interconnect, because of: {e}")

        ir_intr = itype.intercon(
            name=iname, params=params, clock=clock, reset=reset, memory_map=mem_map
        )

        self._parse_interconnect_managers(des, intr, ir_intr, itype, iname)
        self._parse_interconnect_subordinates(des, intr, ir_intr, itype, iname)

        des.add_interconnect(ir_intr)

    def _resolve_interconnect_ref(
        self, module: Module, instance: str, name: str
    ) -> tuple[ReferencedIO, Union[Port, Interface]]:
        try:
            return self._resolve_ref(module, instance, name, interface=True)
        except ModuleDescriptionFrontendException:
            if instance != module.id.name:
                raise
            return self._resolve_ref(module, None, name, interface=True)

    def _resolve_ref(
        self, des: Module, comp: Optional[str], io: str, *, interface: bool = False
    ) -> tuple[ReferencedIO, Union[Port, Interface]]:
        """
        Resolve a YAML-styled reference (described by the ``Signal`` type from
        ``ip_desc.py``) to a port of interface, to our IR's ``ReferencedIO``.

        :param des: Current design hierarchy
        :param comp: The name of the component containing the referenced IO.
            If ``None`` then the reference is to an external port
        :param io: The name of the referenced IO
        """

        instance = None
        if comp is not None:
            instance = des.components.find_by_name(comp)
            if instance is None:
                raise ModuleDescriptionFrontendException(
                    f"Module YAML contains an unresolved component: '{comp}'"
                )
        owner = des if instance is None else instance.module
        collection = owner.interfaces if interface else owner.ports
        declaration = collection.find_by_name(io)
        if declaration is not None:
            if isinstance(declaration, Interface):
                reference = ReferencedInterface(instance=instance, io=declaration)
            else:
                assert isinstance(declaration, Port)
                reference = ReferencedPort(instance=instance, io=declaration)
            return reference, declaration
        if not interface:
            try:
                reference = PortSelector.from_str(io).resolve(owner)
                reference.instance = instance
                return reference, reference.io
            except (KeyError, ValueError) as error:
                raise ModuleDescriptionFrontendException(
                    f"Invalid port reference '{comp or des.id.name}.{io}': {error}"
                ) from error
        raise ModuleDescriptionFrontendException(f"Unknown interface '{comp or des.id.name}.{io}'")

    def _get_module(self, ip: ModuleInstanceDescription, containing_file: Optional[Path]) -> Module:
        from topwrap.repo.user_repo import Core

        if ip.module is not None:
            # The same module may spell out its default implementation or not.
            key = replace(ip.module, implementation=_implementation(ip.module)).to_yaml()
            if key not in self._inline_modules:
                self._inline_modules[key] = self.parse(
                    None, ip.module, containing_file=containing_file
                )
            return self._inline_modules[key]
        if ip.core is not None:
            mod = self._modules.get(":" + ip.core)
            if mod is not None:
                if mod._id in self._active_modules:
                    raise ModuleDescriptionFrontendException(
                        f"Module '{mod.id}' is instantiated recursively"
                    )
                return mod
            try:
                path = library.resolve_module(ip.core)
            except library.LibraryError as e:
                raise ModuleDescriptionFrontendException(str(e)) from e
            mod = self._modules[":" + ip.core] = self._module_for_path(path)
            return mod

        if isinstance(ip.file, RepoReferenceHandler):
            key = list(ip.file.args)[0] + ":" + ip.file.value
            mod = self._modules.get(key)
            if mod is not None:
                return mod
            resource = ip.file.to_resource(Core)
            mod = (
                self._module_for_path(resource.top_or_source_yaml)
                if isinstance(resource.top_or_source_yaml, Path)
                else resource.top
            )
            id_key = ":" + str(mod.id)
            if id_key in self._modules:
                mod = self._modules[id_key]
            else:
                self._modules[id_key] = mod
            self._modules[key] = mod
        else:
            mod = self._module_for_path(ip.path)

        return mod

    def _module_for_path(self, path: Path) -> Module:
        """Parse the module described by ``path`` once, however it is referenced."""
        key = str(path.resolve())
        if (mod := self._modules.get(key)) is None:
            mod = self._modules[key] = self._register(self._parse_file(path), path)
        return mod

    def _register(self, mod: Module, path: Path) -> Module:
        """Reuse preloaded modules and repeated references to the same file."""
        known = self._modules.setdefault(":" + str(mod.id), mod)
        if known is mod or known in self._preloaded:
            return known
        if len(known.refs) > 0 and known.refs[0].file.resolve() == path.resolve():
            return known
        raise ModuleDescriptionFrontendException(
            f"Module '{path}' is named '{mod.id.name}' like another module"
        )

    def _parse_clock_reset_domains(self, design: Module, desc: ModuleDescription):
        assert desc.structure is not None
        for name, domain in desc.structure.clock_domains.items():
            if isinstance(domain.signal, str):
                comp = None
                sig = domain.signal
                refio, _ = self._resolve_ref(design, comp, sig)
            elif domain.signal is None:
                comp = None
                sig = None
                refio = None
            else:
                comp, sig = domain.signal
                refio, _ = self._resolve_ref(design, comp, sig)

            if isinstance(refio, ReferencedInterface):
                raise ModuleDescriptionFrontendException(
                    f"Attempted to use interface '{domain.signal}' as clock signal"
                )

            design.add_clock_domain(
                ClockDomain(
                    name=name,
                    clock=refio,
                )
            )

        for name, domain in desc.structure.reset_domains.items():
            if isinstance(domain.signal, str):
                comp = None
                sig = domain.signal
                refio, _ = self._resolve_ref(design, comp, sig)
            elif domain.signal is None:
                comp = None
                sig = None
                refio = None
            else:
                comp, sig = domain.signal
                refio, _ = self._resolve_ref(design, comp, sig)

            if isinstance(refio, ReferencedInterface):
                raise ModuleDescriptionFrontendException(
                    f"Attempted to use interface '{domain.signal}' as reset signal"
                )

            synchronous_to = (
                design.clock_domains.find_by_name(domain.synchronous_to)
                if domain.synchronous_to is not None
                else None
            )

            if synchronous_to is None and domain.synchronous_to is not None:
                raise ModuleDescriptionFrontendException(
                    f"Attempted to use non-existent clock domain '{domain.synchronous_to}'"
                    f" for reset domain '{name}'"
                )

            design.add_reset_domain(
                ResetDomain(
                    name=name,
                    reset=refio,
                    polarity=ResetPolarity(domain.polarity),
                    synchronous_to=synchronous_to,
                )
            )

    def _parse_clock_reset_assignments(
        self, design: Module, name: str, mod: Module, ip: ModuleInstanceDescription
    ) -> tuple[
        dict[ObjectId[Clock], Optional[ClockDomain]], dict[ObjectId[Reset], Optional[ResetDomain]]
    ]:
        clock_dom_names = {}
        for cname, dname in ip.clocks.items():
            clock = mod.clocks.find_by_name(cname)
            if clock is None:
                raise ModuleDescriptionFrontendException(
                    f"Instance '{name}' of module '{mod.id.name}' references "
                    f"non-existent clock '{cname}'"
                )
            clock_dom_names[clock._id] = dname

        # Assign default domain to all unmentioned clocks
        for clock in mod.clocks:
            if clock._id in clock_dom_names:
                continue
            clock_dom_names[clock._id] = "default"

        reset_dom_names = {}
        for rname, dname in ip.resets.items():
            reset = mod.resets.find_by_name(rname)
            if reset is None:
                raise ModuleDescriptionFrontendException(
                    f"Instance '{name}' of module '{mod.id.name}' references "
                    f"non-existent reset '{rname}'"
                )
            reset_dom_names[reset._id] = dname

        # Assign default domain to all unmentioned resets
        for reset in mod.resets:
            if reset._id in reset_dom_names:
                continue
            reset_dom_names[reset._id] = "default"

        clocks = {}
        for cid, dname in clock_dom_names.items():
            dom = design.clock_domains.find_by_name(dname) if dname is not None else None
            if dom is None and dname is not None:
                logger.warning(
                    f"Clock '{cid.resolve().name}' of instance '{name}' of "
                    f"module '{mod.id.name}' references non-existent clock domain '{dname}'"
                )
            clocks[cid] = dom

        resets = {}
        for rid, dname in reset_dom_names.items():
            dom = design.reset_domains.find_by_name(dname) if dname is not None else None
            if dom is None and dname is not None:
                logger.warning(
                    f"Reset '{rid.resolve().name}' of instance '{name}' of "
                    f"module '{mod.id.name}' references non-existent reset domain '{dname}'"
                )
            resets[rid] = dom

        return clocks, resets

    def _assign_clock_reset_domains(self, design: Module, desc: ModuleDescription):
        self._parse_clock_reset_domains(design, desc)

        assert desc.structure is not None
        for cname, ip in desc.structure.ips.items():
            inst = design.components.find_by_name(cname)
            assert inst is not None
            clocks, resets = self._parse_clock_reset_assignments(design, cname, inst.module, ip)

            inst.clocks.update(clocks)
            inst.resets.update(resets)

        design.lower_domains()

    def _parse_structure(
        self, desc: ModuleDescription, module: Module, containing_file: Optional[Path]
    ):
        assert desc.structure is not None
        for name, instance in desc.structure.ips.items():
            generator = None
            if instance.generate is None:
                child = self._get_module(instance, containing_file)
            else:
                provider = instance.generate.provider
                generator = GeneratorInvocation(provider, copy.deepcopy(instance.generate.options))
                if provider not in self._ip_generators:
                    raise IPGeneratorNotFoundException(
                        f"IP '{name}' uses generator '{provider}', "
                        "which is not provided by any installed plugin"
                    )
                base = containing_file.parent if containing_file is not None else Path()
                try:
                    child = self._ip_generators[provider](name, instance.generate.options, base)
                except IPGeneratorException as error:
                    raise type(error)(f"IP '{name}' (provider '{provider}'): {error}") from error
            module.add_component(ModuleInstance(name=name, module=child, generator=generator))
        self._parse_instance_parameters(desc, module)
        for interface, group in (
            (False, desc.structure.connections.ports),
            (True, desc.structure.connections.interfaces),
        ):
            for instance, ports in group.items():
                for name, target in ports.items():
                    self._parse_connection(module, instance, name, target, interface=interface)
        self._parse_memory_maps(module, desc.structure.memory_maps)
        for name, interconnect in desc.structure.interconnects.items():
            self._parse_interconnect(module, name, interconnect)
        module.update_interconnects_from_memory_maps()
        self._assign_clock_reset_domains(module, desc)

    def _parse_connection(
        self, module: Module, instance: str, name: str, value: Any, *, interface: bool
    ):
        target, _ = self._resolve_ref(module, instance, name, interface=interface)
        invert = isinstance(value, str) and value.startswith("~")
        if invert:
            # Parse only a flow sequence, so names like `on` stay strings.
            value = value[1:]
            if value.lstrip().startswith("["):
                value = yaml.safe_load(value)
        if isinstance(value, (int, ConstantValue)):
            if invert or not isinstance(target, ReferencedPort):
                raise ModuleDescriptionFrontendException(
                    "Only a port can receive an uninverted constant value"
                )
            expression = value.value if isinstance(value, ConstantValue) else value
            module.add_connection(ConstantConnection(ElaboratableValue(expression), target))
            return
        if isinstance(value, str):
            source, _ = self._resolve_ref(module, None, value, interface=interface)
        else:
            source, _ = self._resolve_ref(module, value[0], value[1], interface=interface)
        if isinstance(source, ReferencedPort) and isinstance(target, ReferencedPort):
            module.add_connection(PortConnection(source, target, invert=invert))
        elif isinstance(source, ReferencedInterface) and isinstance(target, ReferencedInterface):
            if invert:
                raise ModuleDescriptionFrontendException("Cannot invert an interface connection")
            module.add_connection(InterfaceConnection(source, target))
        else:
            raise ModuleDescriptionFrontendException(
                "Connection endpoints must both be ports or both be interfaces"
            )

    def _load_positions(self, source: Optional[Path], desc: ModuleDescription):
        if desc.positions:
            path = Path(desc.positions)
            if not path.is_absolute() and source is not None:
                path = source.parent / path
            if path.is_file():
                self.positions.update(ModulePositionsFrontend().parse_file(path))
            else:
                logger.warning("Positions file %s does not exist, ignoring", path)
