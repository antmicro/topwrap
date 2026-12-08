# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import itertools
import json
import logging
import os
from abc import ABC, abstractmethod
from collections import Counter
from dataclasses import replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Iterable, Optional, cast

import yaml
from typing_extensions import override

from topwrap.backend.backend import BackendOutputInfo
from topwrap.backend.ipxact.backend import IPXACTBackend
from topwrap.backend.kpm.dataflow import KpmDataflowBackend
from topwrap.backend.kpm.specification import KpmSpecificationBackend
from topwrap.backend.sv.backend import SystemVerilogBackend
from topwrap.backend.yaml.backend import (
    ModuleDescriptionBackend,
    ModulePositionsBackend,
)
from topwrap.config import _resolve_library_uris
from topwrap.frontend.kpm.frontend import KpmFrontend
from topwrap.frontend.yaml.frontend import YamlFrontend
from topwrap.fuse_helper import FuseSocBuilder
from topwrap.library import fusesoc_core_of, library_core_of
from topwrap.model.config import ConfigDescription
from topwrap.model.misc import Identifier
from topwrap.model.module import Implementation, Module
from topwrap.plugin.base import (
    BuildContext,
    BuildException,
    FileSource,
    Source,
    StringSource,
    ValidationException,
)
from topwrap.resource_field import PathContext
from topwrap.util import JsonType, get_config

logger = logging.getLogger(__name__)


class InputStage(ABC):
    #: Name of the input stage.
    name: str

    @abstractmethod
    def process_input(
        self, design_source: Optional[Source], sources: list[Source], ctx: BuildContext
    ):
        """
        Process the given input file and add modules to the context.
        """
        ...

    def pre_parse_input(self, design_source: Optional[Source], sources: list[Source]):  # noqa: B027
        """
        Pre-Process the given input files. This is done before repo-discovery
        """
        pass


class Transformation(ABC):
    #: Name of the transformation.
    name: str

    #: Priority of the transformation. Transformations are applied in order of decreasing priority.
    priority: int

    #: Restrict this transformation to modules with internal structure.
    structure_only: bool

    @abstractmethod
    def apply_transformation(self, mod: Module, ctx: BuildContext):
        """
        Perform an in-place transformation on the module. In case the result of
        the transformation might be loaded again, care should be taken to make
        the transformations idempotent.
        """
        ...


class Validation(ABC):
    #: Name of the validation.
    name: str

    #: Priority of the validation. Validations are performed in order of decreasing priority.
    priority: int

    #: Restrict this validation to modules with internal structure.
    structure_only: bool

    # The number corresponding to the log level of a validation check
    log_level: int

    @abstractmethod
    def validate(self, mod: Module, ctx: BuildContext):
        """
        Perform validation of a module.
        """
        ...


class OutputStage(ABC):
    #: Name of the output stage. Used as a key for the outputs in `BuildContext`.
    name: str

    def generate_output(self, ctx: BuildContext):  # noqa: B027
        """
        Generate some output and save it in the context.
        This method may be unimplemented if this stage does not save any intermediates.
        """
        pass

    @abstractmethod
    def write_output_to(self, target_dir: Path, ctx: BuildContext):
        """
        Write out generated output to disk in the `target_dir` directory.
        """
        ...


class YamlInputStage(InputStage):
    name: str = "YAML"

    @override
    def process_input(
        self, design_source: Optional[Source], sources: list[Source], ctx: BuildContext
    ):
        frontend = YamlFrontend(
            ctx.all_modules, ctx.repo_interfaces, ip_generators=ctx.ip_generators
        )

        if sources:
            for src in sources:
                if isinstance(src, FileSource):
                    frontend_output = frontend.parse_files([src.path])
                    ctx.loaded_modules += frontend_output.modules
                    ctx.positions.update(frontend_output.positions)
                else:
                    assert isinstance(src, StringSource)
                    frontend_output = frontend.parse_str([src.content])
                    ctx.loaded_modules += frontend_output.modules
                    ctx.positions.update(frontend_output.positions)

        if design_source:
            if isinstance(design_source, FileSource):
                frontend_output = frontend.parse_files([design_source.path])
            else:
                assert isinstance(design_source, StringSource)
                frontend_output = frontend.parse_str([design_source.content])

            ctx.top_module = frontend_output.modules[0]
            ctx.loaded_modules += [ctx.top_module]
            ctx.positions.update(frontend_output.positions)

    @override
    def pre_parse_input(self, design_source: Optional[Source], sources: list[Source]):
        if design_source:
            if isinstance(design_source, FileSource):
                raw = yaml.safe_load(design_source.path.read_text()) or {}
                base = design_source.path.parent
            else:
                assert isinstance(design_source, StringSource)
                raw = yaml.safe_load(design_source.content) or {}
                base = Path()

            schema = ConfigDescription.Schema()
            if isinstance(design_source, FileSource):
                schema.context[PathContext.CONTEXT_LOAD.value] = design_source.path
            config_options = (
                cast(ConfigDescription, schema.load(raw["config"])) if raw.get("config") else None
            )
            if config_options:
                get_config().update_repo(config_options.repositories)
                get_config().update_libraries(_resolve_library_uris(config_options.libraries, base))
                get_config().update_interface_compliance(config_options.force_interface_compliance)


class KpmInputStage(InputStage):
    name: str = "KPM"
    target_subgraph: Optional[str] = None

    def __init__(
        self,
        target_subgraph: Optional[str] = None,
        modules: Iterable[Module] = (),
        top: Optional[Module] = None,
    ):
        """
        :param modules: Modules whose declarations the specification only represents,
            e.g. the hierarchy of the design opened in the GUI.
        :param top: The module the dataflow's entry graph was created from.
        """
        super().__init__()
        self.target_subgraph = target_subgraph
        self.modules = list(modules)
        self.top = top

    @override
    def process_input(
        self, design_source: Optional[Source], sources: list[Source], ctx: BuildContext
    ):
        frontend = KpmFrontend([*ctx.all_modules, *self.modules], ctx.repo_interfaces)
        frontend.top = self.top
        if self.target_subgraph:
            frontend.set_target_subgraph(self.target_subgraph)

        all_strings = all(isinstance(f, StringSource) for f in sources) and (
            design_source is None or isinstance(design_source, StringSource)
        )
        all_files = all(isinstance(f, FileSource) for f in sources) and (
            design_source is None or isinstance(design_source, FileSource)
        )

        if not all_strings and not all_files:
            raise BuildException("KPM input requires all sources be given as strings or files")

        if all_strings:
            strs = []
            if design_source:
                assert isinstance(design_source, StringSource)
                strs += [design_source.content]
            for s in sources:
                assert isinstance(s, StringSource)
                strs += [s.content]
            output = frontend.parse_str(strs)
        else:
            files = []
            if design_source:
                assert isinstance(design_source, FileSource)
                files += [design_source.path]
            for s in sources:
                assert isinstance(s, FileSource)
                files += [s.path]
            output = frontend.parse_files(files)

        ctx.loaded_modules += output.modules
        if design_source:
            ctx.top_module = frontend.get_top_module(output.modules)
        ctx.positions.update(output.positions)
        ctx.edited_modules += output.edited_modules


class InterfaceFlattenTransformation(Transformation):
    name = "Flatten all interface modports on the module into plain ports"
    priority = 0
    structure_only = False

    @override
    def apply_transformation(self, mod: Module, ctx: BuildContext):
        if mod is not ctx.top_module:
            return

        for intf in mod.interfaces:
            intf.flatten()


class SystemVerilogOutputStage(OutputStage):
    name: str = "SystemVerilog module"

    @override
    def write_output_to(self, target_dir: Path, ctx: BuildContext):
        if ctx.top_module is None:
            raise BuildException("SystemVerilog output requires a top module")
        if not ctx.top_module.has_structure:
            raise BuildException(
                f"Module '{ctx.top_module.id.name}' has no structure, so there is no "
                "SystemVerilog to generate"
            )

        backend = SystemVerilogBackend()
        repr = backend.represent(ctx.top_module)
        [out] = backend.serialize(repr, combine=True)

        out.save(target_dir)


class IPXACTOutputStage(OutputStage):
    name: str = "IP-XACT 2022 module"

    @override
    def write_output_to(self, target_dir: Path, ctx: BuildContext):
        if ctx.top_module is None:
            raise BuildException("IP-XACT output requires a top module")

        backend = IPXACTBackend()
        repr = backend.represent(ctx.top_module)
        out = backend.serialize(repr)

        for file in out:
            file.save(target_dir)


class FuseSocOutputStage(OutputStage):
    name: str = "FuseSoC core"

    def __init__(self, part: Optional[str] = None, src_dirs: Optional[list[Path]] = None):
        self.part = part
        self.src_dirs = src_dirs if src_dirs is not None else []

    @override
    def write_output_to(self, target_dir: Path, ctx: BuildContext):
        if ctx.top_module is None:
            raise BuildException("FuseSoC output requires a top module")

        if self.part is None:
            logging.warning(
                "You didn't specify the part number using the --part option. "
                "It will remain unspecified in the generated FuseSoC .core "
                "and your further implementation/synthesis may fail."
            )

        fuse_builder = FuseSocBuilder(self.part)

        fuse_builder.add_source(Path(f"{ctx.top_module.id.name}.sv"), "systemVerilogSource")

        for module in ctx.top_module.hierarchy():
            if not module.refs or (
                module is ctx.top_module and module.implementation is Implementation.GENERATED
            ):
                continue
            vlnv = fusesoc_core_of(module.refs[0].file)
            if vlnv is not None:
                fuse_builder.add_dependency(vlnv)
        for vlnv in ctx.fusesoc_dependencies:
            fuse_builder.add_dependency(vlnv)

        fuse_builder.build(
            ctx.top_module.id.name,
            target_dir / f"{ctx.top_module.id.name}.core",
            sources_dir=self.src_dirs,
        )


class KpmSpecificationOutputStage(OutputStage):
    name: str = "KPM specification"

    def __init__(self, output_path: Optional[Path], *, hidden_layers: tuple[str, ...] = ()):
        self.output_path = output_path
        self.hidden_layers = hidden_layers

    @override
    def generate_output(self, ctx: BuildContext):
        spec = KpmSpecificationBackend.default()
        for module in itertools.chain(ctx.repo_modules, ctx.loaded_modules):
            try:
                spec.add_module(
                    module,
                    recursive=module is ctx.top_module,
                )
            except Exception as e:
                desc = "design " if module is ctx.top_module else ""
                raise BuildException(
                    f"An error occurred while generating specification for {desc}module "
                    f"'{module.id.name}' from '{module.refs[0].file}'"
                ) from e

        spec = spec.build()
        if ctx.top_module:
            flow = KpmDataflowBackend(spec, disabled_layers=list(self.hidden_layers))
            flow.represent_module(ctx.top_module, depth=-1)
            spec = flow.apply_subgraphs_to_spec(spec)

        assert self.name not in ctx.outputs
        ctx.outputs[self.name] = spec

    @override
    def write_output_to(self, target_dir: Path, ctx: BuildContext):
        assert self.name in ctx.outputs
        spec = cast(JsonType, ctx.outputs[self.name])

        if self.output_path:
            with open(self.output_path, "w") as f:
                f.write(json.dumps(spec))
        else:
            with open(target_dir / "kpm_spec.json", "w") as f:
                f.write(json.dumps(spec))


class KpmDataflowOutputStage(OutputStage):
    name: str = "KPM dataflow"

    def __init__(
        self,
        output_path: Optional[Path],
        *,
        specification: Optional[JsonType] = None,
        hidden_layers: tuple[str, ...] = (),
    ):
        self.output_path = output_path
        self.specification = specification
        self.hidden_layers = hidden_layers

    @override
    def generate_output(self, ctx: BuildContext):
        if ctx.top_module is None:
            raise BuildException("KPM dataflow output requires a top module")

        if not self.specification:
            spec = KpmSpecificationBackend.default()
            for module in ctx.all_modules:
                try:
                    spec.add_module(
                        module,
                        recursive=module is ctx.top_module,
                    )
                except Exception as e:
                    desc = "design " if module is ctx.top_module else ""
                    raise BuildException(
                        f"An error occurred while generating specification for {desc}module "
                        f"'{module.id.name}' from '{module.refs[0].file}'"
                    ) from e

            self.specification = spec.build()

        flow = KpmDataflowBackend(
            self.specification, positions=ctx.positions, disabled_layers=list(self.hidden_layers)
        )
        flow.represent_module(ctx.top_module, depth=-1)

        self.specification = flow.apply_subgraphs_to_spec(self.specification)

        flow = flow.build()

        assert self.name not in ctx.outputs
        ctx.outputs[self.name] = flow

    @override
    def write_output_to(self, target_dir: Path, ctx: BuildContext):
        assert self.name in ctx.outputs
        flow = cast(JsonType, ctx.outputs[self.name])

        if self.output_path:
            with open(self.output_path, "w") as f:
                f.write(json.dumps(flow))
        else:
            with open(target_dir / "kpm_dataflow.json", "w") as f:
                f.write(json.dumps(flow))


class InPlaceSaveException(BuildException):
    """Edited nested modules cannot be written back to their own files."""


def _yaml_source(module: Module) -> Optional[Path]:
    return next((ref.file for ref in module.refs if ref.file.suffix in (".yaml", ".yml")), None)


def _changed_modules(top: Module, edited: list[Module]) -> list[Module]:
    """Nested modules that are edited or contain an edited module, in hierarchy order."""
    changed = dict[Module, bool]()

    def visit(module: Module) -> bool:
        if module not in changed:
            changed[module] = False
            children = [visit(comp.module) for comp in module.components]
            changed[module] = module in edited or any(children)
        return changed[module]

    visit(top)
    return [m for m in top.hierarchy() if changed.get(m) and m is not top]


def _free_id(ident: Identifier, taken: set[Identifier]) -> Identifier:
    """`ident`, or a `_N` suffixed variant of it, that is not in `taken`; claims it."""
    new, suffix = ident, 0
    while new in taken:
        suffix += 1
        new = replace(ident, name=f"{ident.name}_{suffix}")
    taken.add(new)
    return new


def _rename_clashing(top: Module) -> None:
    """Rename modules sharing an identifier with a different module, as GUI edits of
    inline instances produce. Module identifiers in a design must be unique, and
    modules stored in their own file keep theirs."""
    modules = sorted(top.hierarchy(), key=lambda m: _yaml_source(m) is None)
    counts = Counter(m.id for m in modules)
    taken = {ident for ident, count in counts.items() if count == 1}
    variants = dict[tuple[Identifier, str], Identifier]()
    backend = ModuleDescriptionBackend()
    for module in modules:
        if counts[module.id] > 1:
            key = (module.id, backend.represent(module).description.to_yaml())
            if key not in variants:
                variants[key] = _free_id(module.id, taken)
            module.id = variants[key]


def _header(path: Path) -> str:
    """The leading comment lines of an existing file, e.g. a copyright notice."""
    if not path.exists():
        return ""
    with open(path) as f:
        lines = list(itertools.takewhile(lambda line: line.startswith("#"), f))
    return "".join(lines) + ("\n" if lines else "")


def _positions_file(source: Path, target: Path) -> Optional[Path]:
    """The positions file `source` references, relative to `target`."""
    positions = (yaml.safe_load(source.read_text()) or {}).get("positions")
    if positions is None:
        return None
    return Path(os.path.relpath(source.parent / positions, target.parent))


def _replace_file(path: Path, content: str) -> None:
    """Atomically replace `path`, keeping the mode of an existing file."""
    file = NamedTemporaryFile("w", dir=path.parent, delete=False)
    temporary_path = Path(file.name)
    try:
        with file:
            file.write(content)
        # The temporary file is created owner-only.
        os.chmod(temporary_path, path.stat().st_mode if path.exists() else 0o644)
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


class YamlModuleOutputStage(OutputStage):
    """
    Writes the top module YAML. Nested modules edited in the GUI are written back
    to their own files in place, or with `save_as` to new files beside the top YAML.
    Without an `output_path` they are inlined along with the modules containing them;
    unedited modules stay file references. Rewritten files keep their comment header.
    """

    name: str = "Module YAML"

    save_positions: bool

    def __init__(
        self,
        *,
        save_positions: bool = False,
        positions_filename: Optional[str] = None,
        output_path: Optional[Path] = None,
        save_as: bool = False,
    ):
        self.output_path = output_path
        self.save_positions = save_positions
        self.positions_filename = positions_filename
        self.save_as = save_as

    def _module_files(self, ctx: BuildContext) -> dict[Module, Path]:
        """Files to write the edited nested modules, and the parents referencing them, to."""
        assert ctx.top_module is not None
        edited = [m for m in ctx.edited_modules if _yaml_source(m) is not None]
        # Edited modules without a file of their own are inlined in their parent.
        if not edited or self.output_path is None:
            return {}
        if self.save_as:
            return self._new_module_files(ctx.top_module, edited)
        return self._in_place_module_files(ctx.top_module, edited)

    @staticmethod
    def _in_place_module_files(top: Module, edited: list[Module]) -> dict[Module, Path]:
        files = {}
        for module in edited:
            path = cast(Path, _yaml_source(module))
            if library_core_of(path) is not None:
                raise InPlaceSaveException(
                    f"Module '{module.id.name}' is the library core '{path}', which cannot be "
                    "modified in place; save the design as new files instead"
                )
            files[module] = path
        backend = ModuleDescriptionBackend()
        for path in set(files.values()):
            versions = {
                backend.represent(module).description.to_yaml(path=path)
                for module in top.hierarchy()
                if _yaml_source(module) == path
            }
            if len(versions) > 1:
                raise InPlaceSaveException(
                    f"Instances of '{path}' differ, so they cannot share the file; "
                    "save the design as new files instead"
                )
        return files

    def _new_module_files(self, top: Module, edited: list[Module]) -> dict[Module, Path]:
        assert self.output_path is not None
        directory = self.output_path.parent
        # A parent whose reference changes needs a copy of its own as well.
        copies = [m for m in _changed_modules(top, edited) if _yaml_source(m) is not None]
        kept_ids = {m.id for m in top.hierarchy() if m not in copies}
        taken = {self.output_path.resolve()}
        files = dict[Module, Path]()
        for module in copies:
            # Module identifiers must stay unique, or the saved design cannot be loaded.
            ident = module.id = _free_id(module.id, kept_ids)
            path, suffix = directory / f"{ident.name}.yaml", 0
            while path.exists() or path.resolve() in taken:
                suffix += 1
                path = directory / f"{ident.name}_{suffix}.yaml"
            taken.add(path.resolve())
            files[module] = path
        return files

    @override
    def generate_output(self, ctx: BuildContext):
        if ctx.top_module is None:
            raise BuildException("Module YAML output requires a top module")

        if self.save_positions:
            pos_backend = ModulePositionsBackend()
            fname = self.positions_filename or ctx.top_module.id.combined()
            repr_pos = pos_backend.represent(fname, ctx.positions)
            out_pos = next(pos_backend.serialize(repr_pos))
        else:
            out_pos = None

        module_files = self._module_files(ctx)
        _rename_clashing(ctx.top_module)
        des_backend = ModuleDescriptionBackend(
            positions_file=out_pos and Path(out_pos.filename),
            module_files=module_files,
            inline_modules=(
                _changed_modules(ctx.top_module, ctx.edited_modules)
                if self.output_path is None
                else ()
            ),
        )
        repr_des = des_backend.represent(ctx.top_module)
        # Serialize before output hooks. Without a known destination, absolute file
        # references keep the generated content valid wherever build() writes it.
        out_des = BackendOutputInfo(
            filename=f"{repr_des.base_name}.yaml",
            content=(self.output_path and _header(self.output_path) or "")
            + repr_des.description.to_yaml(
                path=self.output_path, absolute_paths=self.output_path is None
            ),
        )

        out_modules = list[tuple[Path, str]]()
        for module, path in module_files.items():
            source = cast(Path, _yaml_source(module))
            module_backend = ModuleDescriptionBackend(
                module_files=module_files, positions_file=_positions_file(source, path)
            )
            description = module_backend.represent(module).description
            out_modules.append((path, _header(source) + description.to_yaml(path=path)))

        assert self.name not in ctx.outputs
        ctx.outputs[self.name] = (out_des, out_pos, out_modules)

    @override
    def write_output_to(self, target_dir: Path, ctx: BuildContext):
        assert self.name in ctx.outputs
        out_des, out_pos, out_modules = cast(
            tuple[BackendOutputInfo, Optional[BackendOutputInfo], list[tuple[Path, str]]],
            ctx.outputs[self.name],
        )

        # Nested modules first, so the top YAML never references a file not yet written.
        for path, content in out_modules:
            _replace_file(path, content)
        if self.output_path is None:
            out_des.save(target_dir)
        else:
            # RPC saves use a chosen filename and atomically replace the YAML.
            _replace_file(self.output_path, out_des.content)
        if self.save_positions:
            assert out_pos is not None
            out_pos.save(self.output_path.parent if self.output_path else target_dir)


class YamlDeclarationOutputStage(OutputStage):
    name: str = "Module declaration YAML"

    filename: Optional[Path] = None

    #: The path this stage actually wrote its output to, set by write_output_to.
    written_path: Optional[Path] = None

    def __init__(self, filename: Optional[Path] = None):
        self.filename = filename
        super().__init__()

    @override
    def generate_output(self, ctx: BuildContext):
        if ctx.top_module is None:
            raise BuildException("Module declaration output requires a top module")

        ip_backend = ModuleDescriptionBackend(include_structure=False)
        repr_ip = ip_backend.represent(ctx.top_module)
        out_ip = next(ip_backend.serialize(repr_ip))

        assert self.name not in ctx.outputs
        ctx.outputs[self.name] = out_ip

    @override
    def write_output_to(self, target_dir: Path, ctx: BuildContext):
        assert self.name in ctx.outputs
        out_ip = cast(BackendOutputInfo, ctx.outputs[self.name])
        self.written_path = target_dir / (self.filename or out_ip.filename)
        out_ip.save(self.written_path)


class DomainAssignedValidation(Validation):
    name: str = "Check whether clock and reset domains are assigned"
    priority: int = 10
    structure_only: bool = True

    def __init__(self, log_level: int):
        self.log_level = log_level
        super().__init__()

    def validate(self, mod: Module, ctx: BuildContext):
        msgs = []

        for comp in mod.components:
            for clock_id, dom in comp.clocks.items():
                if dom is None:
                    msgs.append(
                        f"Clock {clock_id.resolve().name} in module {mod.id} is not "
                        "assigned to any domain"
                    )

            for reset_id, dom in comp.resets.items():
                if dom is None:
                    msgs.append(
                        f"Reset {reset_id.resolve().name} in module {mod.id} is not "
                        "assigned to any domain"
                    )

        if msgs:
            raise ValidationException(msgs)


class DomainDrivenValidationStage(Validation):
    name: str = "Check whether clock and reset domains are driven"
    priority: int = 10
    structure_only: bool = True

    def __init__(self, log_level: int):
        self.log_level = log_level
        super().__init__()

    def validate(self, mod: Module, ctx: BuildContext):
        msgs = []

        for dom in mod.clock_domains:
            if dom.clock is None:
                msgs.append(f"Clock domain {dom.name} in module {mod.id} is not driven")

        for dom in mod.reset_domains:
            if dom.reset is None:
                msgs.append(f"Reset domain {dom.name} in module {mod.id} is not driven")

        if msgs:
            raise ValidationException(msgs)


class InterconnectHasManagerSubordinateValidation(Validation):
    name: str = "Check whether each interconnect has at least one subordinate and one manager"
    priority: int = 10
    structure_only: bool = True

    def __init__(self, log_level: int):
        self.log_level = log_level
        super().__init__()

    def validate(self, mod: Module, ctx: BuildContext):
        msgs = []

        for intr in mod.interconnects:
            if len(intr.managers) == 0:
                msgs.append(f"Interconnect {intr.name} in module {mod.id} has no manager")
            if len(intr.subordinates) == 0:
                msgs.append(f"Interconnect {intr.name} in module {mod.id} has no subordinate")

        if msgs:
            raise ValidationException(msgs)


class InterconnectHasClockReset(Validation):
    name: str = "Check whether each interconnect has a clock and a reset"
    priority: int = 10
    structure_only: bool = True

    def __init__(self, log_level: int):
        self.log_level = log_level
        super().__init__()

    def validate(self, mod: Module, ctx: BuildContext):
        msgs = []

        for intr in mod.interconnects:
            if intr.clock is None:
                msgs.append(f"Interconnect {intr.name} in module {mod.id} has no clock")
            if intr.reset is None:
                msgs.append(f"Interconnect {intr.name} in module {mod.id} has no reset")

        if msgs:
            raise ValidationException(msgs)
