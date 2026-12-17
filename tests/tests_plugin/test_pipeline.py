# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import logging
from pathlib import Path
from typing import Optional, cast

import pytest
import yaml
from pyfakefs.fake_filesystem import FakeFilesystem

from topwrap.fuse_helper import FuseSocBuilder, FuseSocFlowApi, FuseSocTarget, SourceFile
from topwrap.model.misc import FileReference, Identifier
from topwrap.model.module import ClockDomain, Implementation, Module, ModuleInstance
from topwrap.plugin.base import (
    BasePlugin,
    BuildContext,
    BuildException,
    IPGeneratorConflictException,
    OutputDir,
    Source,
    StringSource,
)
from topwrap.plugin.manager import PluginManager
from topwrap.plugin.pipeline import BuildPipeline
from topwrap.plugin.steps import (
    DomainDrivenValidationStage,
    FuseSocOutputStage,
    InputStage,
    OutputStage,
    Transformation,
    Validation,
)


class MockPluginManager(PluginManager):
    def __init__(self, plugins: list[BasePlugin]):
        super().__init__()
        self.plugins = [(p.priority, type(p).__name__, p) for p in plugins]
        self.plugins = sorted(self.plugins, key=lambda x: x[0], reverse=True)
        self.loaded = True

    def load_plugins(self):
        pass


class MockInputStage(InputStage):
    name: str = "Mock input"

    def process_input(
        self, design_source: Optional[Source], sources: list[Source], ctx: BuildContext
    ):
        for s in sources:
            assert isinstance(s, StringSource)
            mod = Module(id=Identifier(s.content))
            ctx.loaded_modules += [Module(id=Identifier(s.content))]
        if design_source:
            assert isinstance(design_source, StringSource)
            mod = Module(id=Identifier(design_source.content))
            mod.implementation = Implementation.GENERATED
            ctx.loaded_modules += [mod]
            ctx.top_module = mod


class MockTransformation(Transformation):
    name: str = "Mock transformation"

    def __init__(self, priority: int, structure_only: bool, steps: list[str]):
        self.priority = priority
        self.structure_only = structure_only
        self.steps = steps

    def apply_transformation(self, mod: Module, ctx: BuildContext):
        self.steps += [f"transform {mod.id.name} {self.priority} {self.structure_only}"]


class MockValidation(Validation):
    name: str = "Mock validation"

    def __init__(self, priority: int, structure_only: bool, steps: list[str]):
        self.priority = priority
        self.structure_only = structure_only
        self.steps = steps

    def validate(self, mod: Module, ctx: BuildContext):
        self.steps += [f"validate {mod.id.name} {self.priority} {self.structure_only}"]


class MockOutputStage(OutputStage):
    name: str = "Mock output stage"

    def __init__(self, parent_name: str, steps: list[str]):
        self.parent_name = parent_name
        self.steps = steps

    def generate_output(self, ctx: BuildContext):
        ctx.outputs[self.name + self.parent_name] = f"mock.{self.parent_name}.output"
        self.steps += [f"generate_output {self.parent_name}"]

    def write_output_to(self, target_dir: Path, ctx: BuildContext):
        assert (self.name + self.parent_name) in ctx.outputs
        out = cast(str, ctx.outputs[self.name + self.parent_name])

        with open(target_dir / out, "w") as f:
            f.write(out)
        self.steps += [f"write_output_to {target_dir / out} {self.parent_name}"]


class MockPlugin(BasePlugin):
    priority: int = 1

    def __init__(self, steps: list[str]):
        self.steps = steps

    def pre_ir_generation(self, ctx: BuildContext):
        self.steps += [f"pre_ir_generation {self.__class__.__name__}"]

    def post_ir_generation(self, ctx: BuildContext):
        self.steps += [f"post_ir_generation {self.__class__.__name__}"]

    def pre_transform(self, ctx: BuildContext):
        self.steps += [f"pre_transform {self.__class__.__name__}"]

    def post_transform(self, ctx: BuildContext):
        self.steps += [f"post_transform {self.__class__.__name__}"]

    def pre_validate(self, ctx: BuildContext):
        self.steps += [f"pre_validate {self.__class__.__name__}"]

    def post_validate(self, ctx: BuildContext):
        self.steps += [f"post_validate {self.__class__.__name__}"]

    def pre_output_generation(self, ctx: BuildContext):
        self.steps += [f"pre_output_generation {self.__class__.__name__}"]

    def post_output_generation(self, ctx: BuildContext):
        self.steps += [f"post_output_generation {self.__class__.__name__}"]

    def pre_output_writing(self, ctx: BuildContext, target_dir: Path):
        self.steps += [f"pre_output_writing {self.__class__.__name__} {target_dir}"]

    def post_output_writing(self, ctx: BuildContext, target_dir: Path):
        self.steps += [f"post_output_writing {self.__class__.__name__} {target_dir}"]


class MockPluginHiPrio(MockPlugin):
    priority: int = 10


class TestBuildPipeline:
    @pytest.mark.usefixtures("fs")
    def test_blank_pipeline(self, fs: FakeFilesystem):
        steps: list[str] = []

        pipeline = BuildPipeline(
            inputs=[MockInputStage()],
            transformations=[
                MockTransformation(1, False, steps),
                MockTransformation(2, True, steps),
            ],
            validations=[MockValidation(1, False, steps), MockValidation(2, True, steps)],
            outputs=[MockOutputStage("A", steps), MockOutputStage("B", steps)],
            plugin_manager=MockPluginManager(
                [
                    MockPlugin(steps),
                    MockPluginHiPrio(steps),
                ]
            ),
        )

        outdir = fs.create_dir("output")
        outdir_path = Path(outdir.path)
        pipeline.run_str(["a", "b", "c"], "d", OutputDir(outdir_path, outdir_path))

        assert steps == [
            "pre_ir_generation MockPluginHiPrio",
            "pre_ir_generation MockPlugin",
            "post_ir_generation MockPluginHiPrio",
            "post_ir_generation MockPlugin",
            "pre_transform MockPluginHiPrio",
            "pre_transform MockPlugin",
            "transform d 2 True",
            "transform a 1 False",
            "transform b 1 False",
            "transform c 1 False",
            "transform d 1 False",
            "post_transform MockPluginHiPrio",
            "post_transform MockPlugin",
            "pre_validate MockPluginHiPrio",
            "pre_validate MockPlugin",
            "validate d 2 True",
            "validate a 1 False",
            "validate b 1 False",
            "validate c 1 False",
            "validate d 1 False",
            "post_validate MockPluginHiPrio",
            "post_validate MockPlugin",
            "pre_output_generation MockPluginHiPrio",
            "pre_output_generation MockPlugin",
            "generate_output A",
            "generate_output B",
            "post_output_generation MockPluginHiPrio",
            "post_output_generation MockPlugin",
            "pre_output_writing MockPluginHiPrio "
            "OutputDir(target_dir=PosixPath('/output'), gensrc_dir=PosixPath('/output'))",
            "pre_output_writing MockPlugin "
            "OutputDir(target_dir=PosixPath('/output'), gensrc_dir=PosixPath('/output'))",
            "write_output_to /output/mock.A.output A",
            "write_output_to /output/mock.B.output B",
            "post_output_writing MockPluginHiPrio "
            "OutputDir(target_dir=PosixPath('/output'), gensrc_dir=PosixPath('/output'))",
            "post_output_writing MockPlugin "
            "OutputDir(target_dir=PosixPath('/output'), gensrc_dir=PosixPath('/output'))",
        ]

        assert set(fs.listdir(outdir.path)) == {
            "mock.A.output",
            "mock.B.output",
        }


def test_fusesoc_output_plugin_dependencies(tmp_path: Path):
    ctx = BuildContext([], [], None, [], Module(id=Identifier("top")), [], FuseSocBuilder())
    ctx.fusesoc_builder.add_dependency("vendor:lib:dep:1.0")

    FuseSocOutputStage().write_output_to(tmp_path, ctx)

    assert "vendor:lib:dep:1.0" in (tmp_path / "top.core").read_text()


def test_fusesoc_external_top_retains_its_core_dependency(tmp_path, monkeypatch):
    top = Module(id=Identifier("top"), refs=[FileReference(tmp_path / "top.yaml")])
    monkeypatch.setattr("topwrap.plugin.steps.fusesoc_core_of", lambda _: "vendor:lib:rtl:1.0")
    ctx = BuildContext([], [], None, [], top, [top], FuseSocBuilder())
    FuseSocOutputStage().write_output_to(tmp_path, ctx)
    assert "vendor:lib:rtl:1.0" in (tmp_path / "top.core").read_text()


def test_fusesoc_plugin_modification(tmpdir):
    class TempPlugin(MockPlugin):
        def pre_output_generation(self, ctx: BuildContext):
            ctx.fusesoc_builder.add_fileset(
                "extra",
                [SourceFile(Path("file.ext"), "FileType")],
                [Identifier.parse_vlnv("vendor:lib:rtl:1.0")],
            )
            ctx.fusesoc_builder.add_target(
                FuseSocTarget(
                    "extra",
                    "top",
                    FuseSocFlowApi("flow_name", {"foo": ["bar"]}),
                    ["extra"],
                )
            )

    # Just verify that the pipeline actually sends the shared context to the fuse-output stage
    pipeline = BuildPipeline(
        [],
        [],
        [],
        [FuseSocOutputStage()],
        plugin_manager=MockPluginManager([TempPlugin([])]),
    )
    pipeline.prepare([], None)
    top = Module(
        id=Identifier("top"),
        implementation=Implementation.GENERATED,
        components=[],
    )
    pipeline.process()
    pipeline.ctx.top_module = top
    pipeline.ctx.loaded_modules = [top]
    p = Path(tmpdir)
    pipeline.build(OutputDir(p, p))

    fuse_file = Path(tmpdir) / "top.core"
    fuse_src = fuse_file.read_text()
    assert fuse_src.startswith("CAPI=2:\n")
    fuse_content = yaml.safe_load(fuse_src.removeprefix("CAPI=2:\n"))
    assert fuse_content == {
        "name": "::top",
        "description": "Core file generated by Topwrap",
        "filesets": {
            "extra": {
                "files": [{"file.ext": {"file_type": "FileType"}}],
                "depend": ["vendor:lib:rtl:1.0"],
            },
            "rtl": {
                "files": [{"top.sv": {"file_type": "systemVerilogSource"}}],
            },
        },
        "targets": {
            "default": {
                "toplevel": "top",
                "filesets": ["rtl"],
                "default_tool": "vivado",
                "tools": {"vivado": {}},
            },
            "extra": {
                "toplevel": "top",
                "filesets": ["extra"],
                "flow": "flow_name",
                "flow_options": {"foo": ["bar"]},
            },
        },
    }


def test_transformations_and_validations_visit_shared_nested_modules_once():
    steps = []
    child = Module(id=Identifier("child"), implementation=Implementation.GENERATED)
    wrapper = Module(
        id=Identifier("wrapper"),
        components=[
            ModuleInstance(name="nested", module=child),
            ModuleInstance(name="leaf", module=Module(id=Identifier("leaf"))),
        ],
    )
    top = Module(
        id=Identifier("top"),
        implementation=Implementation.GENERATED,
        components=[
            ModuleInstance(name="direct", module=child),
            ModuleInstance(name="wrapped", module=wrapper),
        ],
    )
    pipeline = BuildPipeline(
        [],
        [MockTransformation(0, True, steps)],
        [MockValidation(0, True, steps)],
        [],
        plugin_manager=MockPluginManager([]),
    )
    pipeline.prepare([], None)
    pipeline.ctx.loaded_modules = [top, wrapper]
    pipeline.process()
    assert steps == [
        "transform top 0 True",
        "transform child 0 True",
        "transform wrapper 0 True",
        "validate top 0 True",
        "validate child 0 True",
        "validate wrapper 0 True",
    ]


@pytest.mark.parametrize("implementation", [Implementation.EXTERNAL, Implementation.GENERATED])
@pytest.mark.parametrize("nested", [False, True])
def test_undriven_domain_validation_checks_existing_and_generated_structure(
    implementation: Implementation, nested: bool
):
    module = Module(
        id=Identifier("undriven"),
        implementation=implementation,
        clock_domains=[ClockDomain(name="clk")],
    )
    top = (
        Module(
            id=Identifier("top"),
            implementation=Implementation.GENERATED,
            components=[ModuleInstance(name="child", module=module)],
        )
        if nested
        else module
    )
    pipeline = BuildPipeline(
        [],
        [],
        [DomainDrivenValidationStage(logging.ERROR)],
        [],
        plugin_manager=MockPluginManager([]),
    )
    pipeline.prepare([], None)
    pipeline.ctx.loaded_modules = [top]
    with pytest.raises(BuildException, match="Validation failed"):
        pipeline.process()


def test_ip_generator_conflict():
    class GenA(BasePlugin):
        def ip_generators(self):
            return {"gen": lambda name, opts, base: Module(id=Identifier("a"))}

    class GenB(GenA):
        pass

    pipeline = BuildPipeline([], [], [], [], plugin_manager=MockPluginManager([GenA(), GenB()]))
    with pytest.raises(IPGeneratorConflictException, match="'gen' is provided by both"):
        pipeline.prepare([], None)
