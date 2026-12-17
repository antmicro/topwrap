# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import logging
from pathlib import Path
from typing import Iterable, Iterator, Optional

from topwrap.cli import load_interfaces_from_repos, load_modules_from_repos
from topwrap.config import library_scope
from topwrap.fuse_helper import FuseSocBuilder
from topwrap.model.module import Module
from topwrap.plugin.base import (
    BasePlugin,
    BuildContext,
    BuildException,
    FileSource,
    IPGeneratorConflictException,
    OutputDir,
    Source,
    StringSource,
    ValidationException,
)
from topwrap.plugin.manager import PluginManager
from topwrap.plugin.steps import (
    DomainAssignedValidation,
    DomainDrivenValidationStage,
    FuseSocOutputStage,
    InputStage,
    InterconnectHasClockReset,
    InterconnectHasManagerSubordinateValidation,
    IPXACTOutputStage,
    KpmDataflowOutputStage,
    KpmInputStage,
    KpmSpecificationOutputStage,
    OutputStage,
    SystemVerilogOutputStage,
    Transformation,
    Validation,
    YamlDeclarationOutputStage,
    YamlInputStage,
    YamlModuleOutputStage,
)
from topwrap.util import JsonType, get_config

logger = logging.getLogger(__name__)


class BuildPipeline:
    inputs: list[InputStage]
    transformations: list[Transformation]
    validations: list[Validation]
    outputs: list[OutputStage]
    _ctx: Optional[BuildContext]
    _libraries: dict[str, str]

    def __init__(
        self,
        inputs: list[InputStage],
        transformations: list[Transformation],
        validations: list[Validation],
        outputs: list[OutputStage],
        *,
        plugin_manager: Optional[PluginManager] = None,
    ):
        self.plugin_manager = plugin_manager or PluginManager()
        self.plugin_manager.load_plugins()

        self.inputs = inputs
        self.transformations = sorted(transformations, key=lambda t: t.priority, reverse=True)
        self.validations = sorted(validations, key=lambda v: v.priority, reverse=True)
        self.outputs = outputs

        self._ctx = None
        self._libraries = {}

    @property
    def ctx(self) -> BuildContext:
        if not self._ctx:
            raise BuildException("prepare must be called before obtaining the context")
        return self._ctx

    def prepare(
        self,
        sources: list[Source],
        design_source: Optional[Source],
    ):
        logger.debug("Preparing modules")

        # Pre-parse logic
        with library_scope({}):
            for i in self.inputs:
                logger.debug(f"Pre-parsing design using: {i.name}")
                i.pre_parse_input(design_source, sources)
            self._libraries = dict(get_config().libraries)

        with self._library_scope():
            repo_interfaces = load_interfaces_from_repos()
            repo_modules = load_modules_from_repos()

            self._ctx = BuildContext(
                repo_modules=[*repo_modules],
                repo_interfaces=list(repo_interfaces),
                design_source=design_source,
                extra_sources=sources,
                top_module=None,
                loaded_modules=[],
                fusesoc_builder=FuseSocBuilder(),
            )
            providers = {}
            for _, plugin_name, plugin in self.plugin_manager.plugins:
                for name, gen in plugin.ip_generators().items():
                    if name in providers:
                        raise IPGeneratorConflictException(
                            f"IP generator '{name}' is provided by both "
                            f"'{providers[name]}' and '{plugin_name}' plugins"
                        )
                    providers[name] = plugin_name
                    self._ctx.ip_generators[name] = gen

            self.plugin_manager.trigger(BasePlugin.pre_ir_generation, self.ctx)
            for i in self.inputs:
                logger.debug(f"Processing inputs using: {i.name}")
                i.process_input(design_source, sources, self.ctx)
            self.plugin_manager.trigger(BasePlugin.post_ir_generation, self.ctx)

    def prepare_files(
        self,
        sources: list[Path],
        design_source: Optional[Path],
    ):
        self.prepare(
            [FileSource(f) for f in sources],
            design_source and FileSource(design_source),
        )

    def prepare_str(
        self,
        sources: list[str],
        design_source: Optional[str],
    ):
        self.prepare(
            [StringSource(f) for f in sources],
            StringSource(design_source) if design_source is not None else None,
        )

    def process(self, skip_validation: bool = False):
        if not self.ctx:
            raise BuildException("prepare must be called before process")

        with self._library_scope():
            self._process(skip_validation)

    def _evaluate_validation(self, v: Validation, mod: Module):
        exceptions = []
        if v.structure_only and not mod.has_structure:
            return []
        logger.info(f"Running validation: {v.name} on module {mod.id}")
        try:
            v.validate(mod, self.ctx)
        except ValidationException as e:
            exceptions.append((v.name, e, v.log_level))
        return exceptions

    def _process(self, skip_validation: bool = False):
        self.plugin_manager.trigger(BasePlugin.pre_transform, self.ctx)
        for t in self.transformations:
            for mod in self._loaded_hierarchy():
                if t.structure_only and not mod.has_structure:
                    continue
                logger.info(f"Running transformation: {t.name}")
                t.apply_transformation(mod, self.ctx)
        self.plugin_manager.trigger(BasePlugin.post_transform, self.ctx)

        self.plugin_manager.trigger(BasePlugin.pre_validate, self.ctx)
        exceptions = []
        for v in self.validations:
            for mod in self._loaded_hierarchy():
                exceptions.extend(self._evaluate_validation(v, mod))
        if exceptions:
            fail = False
            for vname, e, lvl in exceptions:
                if skip_validation:
                    lvl = min(lvl, logging.WARNING)
                logger.log(lvl, f"Validation {vname} return error {e}")
                if lvl >= logging.ERROR:
                    fail = True
            if fail:
                raise BuildException("Validation failed; see log for list of errors")

        self.plugin_manager.trigger(BasePlugin.post_validate, self.ctx)

        self.plugin_manager.trigger(BasePlugin.pre_output_generation, self.ctx)
        for o in self.outputs:
            logger.info(f"Generating output: {o.name}")
            o.generate_output(self.ctx)
        self.plugin_manager.trigger(BasePlugin.post_output_generation, self.ctx)

    def _loaded_hierarchy(self) -> Iterator[Module]:
        visited = set()
        for root in self.ctx.loaded_modules:
            for module in root.hierarchy():
                if module._id not in visited:
                    visited.add(module._id)
                    yield module

    def build(
        self,
        outdir: OutputDir,
    ):
        if not self.ctx:
            raise BuildException("prepare must be called before build")

        with self._library_scope():
            self._build(outdir)

    def _build(self, outdir: OutputDir):
        outdir.target_dir.mkdir(exist_ok=True)
        outdir.gensrc_dir.mkdir(exist_ok=True)

        self.plugin_manager.trigger(BasePlugin.pre_output_writing, self.ctx, outdir)
        for o in self.outputs:
            logger.info(f"Writing output: {o.name}")
            o.write_output_to(outdir.gensrc_dir, self.ctx)
        self.plugin_manager.trigger(BasePlugin.post_output_writing, self.ctx, outdir)

    def _library_scope(self):
        return library_scope(self._libraries, replace=True)

    def run(
        self,
        sources: list[Source],
        design_source: Optional[Source],
        outdir: OutputDir,
        skip_validation: bool = False,
    ):
        try:
            self.prepare(sources, design_source)
            self.process(skip_validation)
            self.build(outdir)
        except Exception as e:
            raise BuildException(f"Exception occurred during pipeline: {e}") from e

    def run_files(
        self,
        sources: list[Path],
        design_source: Optional[Path],
        outdir: OutputDir,
        skip_validation: bool = False,
    ):
        self.run(
            [FileSource(f) for f in sources],
            design_source and FileSource(design_source),
            outdir,
            skip_validation,
        )

    def run_str(
        self,
        sources: list[str],
        design_source: Optional[str],
        outdir: OutputDir,
        skip_validation: bool = False,
    ):
        self.run(
            [StringSource(f) for f in sources],
            StringSource(design_source) if design_source is not None else None,
            outdir,
            skip_validation,
        )

    @staticmethod
    def yaml_sv_pipeline(
        *,
        fuse: bool = False,
        fuse_part: Optional[str] = None,
        fuse_src_dirs: Optional[list[Path]] = None,
    ):
        outputs: list[OutputStage] = [SystemVerilogOutputStage()]
        if fuse:
            outputs += [FuseSocOutputStage(fuse_part, fuse_src_dirs)]

        return BuildPipeline(
            inputs=[
                YamlInputStage(),
            ],
            transformations=[],
            validations=[
                DomainAssignedValidation(logging.ERROR),
                DomainDrivenValidationStage(logging.ERROR),
                InterconnectHasManagerSubordinateValidation(logging.ERROR),
                InterconnectHasClockReset(logging.ERROR),
            ],
            outputs=outputs,
        )

    @staticmethod
    def yaml_ipxact_pipeline():
        return BuildPipeline(
            inputs=[
                YamlInputStage(),
            ],
            transformations=[],
            validations=[
                DomainAssignedValidation(logging.ERROR),
                DomainDrivenValidationStage(logging.ERROR),
                InterconnectHasManagerSubordinateValidation(logging.ERROR),
                InterconnectHasClockReset(logging.ERROR),
            ],
            outputs=[IPXACTOutputStage()],
        )

    @staticmethod
    def kpm_sv_pipeline(
        *,
        fuse: bool = False,
        fuse_part: Optional[str] = None,
        fuse_src_dirs: Optional[list[Path]] = None,
        modules: Iterable[Module] = (),
        top: Optional[Module] = None,
    ):
        """
        :param modules: Modules whose declarations the specification only represents.
        :param top: The module the dataflow's entry graph was created from.
        """
        outputs: list[OutputStage] = [SystemVerilogOutputStage()]
        if fuse:
            outputs += [FuseSocOutputStage(fuse_part, fuse_src_dirs)]

        return BuildPipeline(
            inputs=[
                KpmInputStage(modules=modules, top=top),
            ],
            transformations=[],
            validations=[
                DomainAssignedValidation(logging.ERROR),
                DomainDrivenValidationStage(logging.ERROR),
                InterconnectHasManagerSubordinateValidation(logging.ERROR),
                InterconnectHasClockReset(logging.ERROR),
            ],
            outputs=outputs,
        )

    @staticmethod
    def kpm_yaml_pipeline(
        target_subgraph: Optional[str] = None,
        positions_filename: Optional[str] = None,
        output_path: Optional[Path] = None,
        save_as: bool = False,
        modules: Iterable[Module] = (),
        top: Optional[Module] = None,
    ):
        """
        :param save_as: Write edited nested modules to new files beside `output_path`
            instead of their own files.
        :param modules: Modules whose declarations the specification only represents.
        :param top: The module the dataflow's entry graph was created from.
        """
        return BuildPipeline(
            inputs=[
                KpmInputStage(target_subgraph, modules, top),
            ],
            transformations=[],
            validations=[
                DomainAssignedValidation(logging.WARNING),
                DomainDrivenValidationStage(logging.WARNING),
                InterconnectHasManagerSubordinateValidation(logging.WARNING),
                InterconnectHasClockReset(logging.WARNING),
            ],
            outputs=[
                YamlModuleOutputStage(
                    save_positions=True,
                    positions_filename=positions_filename,
                    output_path=output_path,
                    save_as=save_as,
                ),
            ],
        )

    @staticmethod
    def yaml_kpm_spec_pipeline(
        output_path: Optional[Path] = None, *, hidden_layers: tuple[str, ...] = ()
    ):
        return BuildPipeline(
            inputs=[
                YamlInputStage(),
            ],
            transformations=[],
            validations=[],
            outputs=[
                KpmSpecificationOutputStage(output_path, hidden_layers=hidden_layers),
            ],
        )

    @staticmethod
    def yaml_kpm_flow_pipeline(
        output_path: Optional[Path] = None,
        *,
        specification: Optional[JsonType] = None,
        hidden_layers: tuple[str, ...] = (),
    ):
        return BuildPipeline(
            inputs=[
                YamlInputStage(),
            ],
            transformations=[],
            validations=[],
            outputs=[
                KpmDataflowOutputStage(
                    output_path, specification=specification, hidden_layers=hidden_layers
                ),
            ],
        )

    @staticmethod
    def yaml_kpm_pipeline(output_path: Optional[Path] = None):
        return BuildPipeline(
            inputs=[
                YamlInputStage(),
            ],
            transformations=[],
            validations=[],
            outputs=[
                KpmSpecificationOutputStage(output_path),
                KpmDataflowOutputStage(output_path),
            ],
        )

    @staticmethod
    def yaml_declaration_pipeline(filename: Optional[Path] = None):
        return BuildPipeline(
            inputs=[
                YamlInputStage(),
            ],
            transformations=[],
            validations=[],
            outputs=[YamlDeclarationOutputStage(filename)],
        )
