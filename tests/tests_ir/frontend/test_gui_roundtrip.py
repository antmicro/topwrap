# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import asyncio
import base64
import copy
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import yaml
from pipeline_manager_backend_communication.misc_structures import MessageType

from tests.tests_plugin.test_pipeline import MockPluginManager
from topwrap.backend.kpm.backend import KpmBackend
from topwrap.backend.yaml.backend import ModuleDescriptionBackend
from topwrap.frontend.kpm.frontend import KpmFrontend
from topwrap.frontend.yaml.frontend import YamlFrontend
from topwrap.kpm_common import RPCparams
from topwrap.kpm_topwrap_client import RPCMethods
from topwrap.model.config import ConfigDescription
from topwrap.model.misc import Identifier, Parameter
from topwrap.model.module import Implementation, Module, ModuleInstance
from topwrap.plugin.base import BasePlugin, OutputDir
from topwrap.plugin.pipeline import BuildPipeline
from topwrap.plugin.steps import KpmSpecificationOutputStage, YamlModuleOutputStage, _replace_file
from topwrap.resource_field import FileReferenceHandler
from topwrap.util import get_config


def hierarchy():
    worker = Module(id=Identifier("worker"))
    child = Module(
        id=Identifier("child"),
        implementation=Implementation.GENERATED,
        components=[ModuleInstance(name="worker", module=worker)],
    )
    return Module(
        id=Identifier("top"),
        implementation=Implementation.GENERATED,
        components=[ModuleInstance(name="child", module=child)],
    )


def module_name(graph):
    """The module name in the graph's Identifier node."""
    identifier = next(node for node in graph["nodes"] if node["name"] == "Identifier")
    return next(p for p in identifier["properties"] if p["name"] == "Name")


def prepare(output, modules=()):
    pipeline = BuildPipeline.kpm_yaml_pipeline(modules=modules)
    pipeline.prepare_str([json.dumps(output.specification)], json.dumps(output.dataflow))
    return pipeline


def external_hierarchy(tmp_path):
    """A generated top instantiating an external module whose structure lives in its own file."""
    external = Module(
        id=Identifier("external"),
        implementation=Implementation.EXTERNAL,
        components=[ModuleInstance(name="worker", module=Module(id=Identifier("worker")))],
    )
    path = tmp_path / "external.yaml"
    ModuleDescriptionBackend().represent(external).description.save(path)
    loaded = YamlFrontend().parse_files([path]).modules[0]
    top = Module(
        id=Identifier("top"),
        implementation=Implementation.GENERATED,
        components=[ModuleInstance(name="ext", module=loaded)],
    )
    return top, path


def file_backed_hierarchy(tmp_path, instances=("u",)):
    """A generated top instantiating a generated module stored in `src/child.yaml`."""
    child = Module(
        id=Identifier("child"),
        implementation=Implementation.GENERATED,
        components=[ModuleInstance(name="worker", module=Module(id=Identifier("worker")))],
    )
    path = tmp_path / "src" / "child.yaml"
    path.parent.mkdir()
    ModuleDescriptionBackend().represent(child).description.save(path)
    loaded = YamlFrontend().parse_files([path]).modules[0]
    top = Module(
        id=Identifier("top"),
        implementation=Implementation.GENERATED,
        components=[ModuleInstance(name=name, module=loaded) for name in instances],
    )
    return top, path


def rename_in_instance(dataflow, instance, new_name, *, own_graph=False):
    """Rename the worker inside the subgraph of `instance`, as the GUI would."""
    graphs = {graph["id"]: graph for graph in dataflow["graphs"]}
    node = next(
        node
        for graph in graphs.values()
        for node in graph["nodes"]
        if node.get("instanceName") == instance and node.get("subgraph")
    )
    graph = graphs[node["subgraph"]]
    if own_graph:
        # The GUI gives every instance its own copy of the subgraph.
        graph = copy.deepcopy(graph)
        graph["id"] = node["subgraph"] = f"{instance}-graph"
        dataflow["graphs"].append(graph)
    worker = next(n for n in graph["nodes"] if n.get("instanceName") == "worker")
    worker["instanceName"] = new_name


def save(output, path, save_as=False):
    pipeline = BuildPipeline.kpm_yaml_pipeline(output_path=path, save_as=save_as)
    pipeline.prepare_str([json.dumps(output.specification)], json.dumps(output.dataflow))
    pipeline.process()
    pipeline.build(OutputDir(path.parent, path.parent))
    return yaml.safe_load(path.read_text())["structure"]["ips"]


def referenced(top_path, ip):
    assert "module" not in ip
    return (top_path.parent / ip["file"]).resolve()


def components(path):
    return [c.name for c in YamlFrontend().parse_files([path]).modules[0].components]


def test_save_keeps_unedited_module_referenced(tmp_path):
    top, child = file_backed_hierarchy(tmp_path)
    original = child.read_text()
    ips = save(KpmBackend(depth=-1).represent(top), tmp_path / "top.yaml")
    assert referenced(tmp_path / "top.yaml", ips["u"]) == child.resolve()
    assert child.read_text() == original


def test_save_writes_edited_module_back_in_place(tmp_path):
    top, child = file_backed_hierarchy(tmp_path)
    output = KpmBackend(depth=-1).represent(top)
    rename_in_instance(output.dataflow, "u", "renamed")
    ips = save(output, tmp_path / "top.yaml")
    assert referenced(tmp_path / "top.yaml", ips["u"]) == child.resolve()
    assert components(child) == ["renamed"]


@pytest.mark.parametrize("directory", ["out", "src"])
def test_save_as_writes_edited_module_to_new_file(tmp_path, directory):
    top, child = file_backed_hierarchy(tmp_path)
    original = child.read_text()
    output = KpmBackend(depth=-1).represent(top)
    rename_in_instance(output.dataflow, "u", "renamed")
    top_path = tmp_path / directory / "top.yaml"
    top_path.parent.mkdir(exist_ok=True)
    copy_path = referenced(top_path, save(output, top_path, save_as=True)["u"])
    assert copy_path.parent == top_path.parent.resolve()
    assert copy_path.name == ("child.yaml" if directory == "out" else "child_1.yaml")
    assert components(copy_path) == ["renamed"]
    assert child.read_text() == original


def test_diverging_instances_need_save_as(tmp_path):
    top, child = file_backed_hierarchy(tmp_path, instances=("u0", "u1"))
    original = child.read_text()
    output = KpmBackend(depth=-1).represent(top)
    rename_in_instance(output.dataflow, "u1", "renamed", own_graph=True)
    with pytest.raises(Exception, match="differ"):
        save(output, tmp_path / "top.yaml")
    assert child.read_text() == original

    top_path = tmp_path / "out" / "top.yaml"
    top_path.parent.mkdir()
    ips = save(output, top_path, save_as=True)
    assert referenced(top_path, ips["u0"]) == child.resolve()
    assert components(referenced(top_path, ips["u1"])) == ["renamed"]
    assert child.read_text() == original
    # The copy is renamed, as module identifiers in a design must be unique.
    reloaded = YamlFrontend().parse_files([top_path]).modules[0]
    assert [c.module.id.name for c in reloaded.components] == ["child", "child_1"]


@pytest.mark.parametrize("save_as", [False, True])
def test_diverging_inline_instances_are_renamed(tmp_path, save_as):
    child = hierarchy().components[0].module
    top = Module(
        id=Identifier("top"),
        implementation=Implementation.GENERATED,
        components=[ModuleInstance(name=name, module=child) for name in ("u0", "u1", "u2")],
    )
    output = KpmBackend(depth=-1).represent(top)
    rename_in_instance(output.dataflow, "u1", "renamed", own_graph=True)
    rename_in_instance(output.dataflow, "u2", "renamed", own_graph=True)
    save(output, tmp_path / "top.yaml", save_as=save_as)
    reloaded = YamlFrontend().parse_files([tmp_path / "top.yaml"]).modules[0]
    assert [c.module.id.name for c in reloaded.components] == ["child", "child_1", "child_1"]


@pytest.mark.parametrize("confirm", [True, False])
def test_refused_save_offers_save_as(tmp_path, confirm):
    top, child = file_backed_hierarchy(tmp_path, instances=("u0", "u1"))
    original = child.read_text()
    ModuleDescriptionBackend().represent(top).description.save(tmp_path / "top.yaml")
    saved_top = (tmp_path / "top.yaml").read_text()
    rpc, dataflow = open_in_gui(tmp_path / "top.yaml")
    rename_in_instance(dataflow, "u1", "renamed", own_graph=True)
    boxes = {}

    async def request(method, params):
        if method == "dialog_template_add":
            boxes[params["name"]] = params["box"]
        if method == "dialog_open":
            # Like KPM: confirming submits the form defaults, closing submits nothing.
            template = boxes[params["name"]]["template"]
            data = {key: field["default"] for key, field in template.items()}
            rpc.dialog_on_submit(params["name"], data if confirm else {})
        return {}

    rpc.client.request.side_effect = request
    result = asyncio.run(rpc.custom_save_design_changes(dataflow))
    (box,) = boxes.values()
    # KPM drops dialogs without fields.
    assert "differ" in box["title"] and box["template"]
    if not confirm:
        assert result["type"] == MessageType.ERROR.value
        assert (tmp_path / "top.yaml").read_text() == saved_top
        assert child.read_text() == original
        return
    assert result["type"] == MessageType.OK.value, result["content"]
    ips = yaml.safe_load((tmp_path / "top.yaml").read_text())["structure"]["ips"]
    assert referenced(tmp_path / "top.yaml", ips["u0"]) == child.resolve()
    assert components(referenced(tmp_path / "top.yaml", ips["u1"])) == ["renamed"]
    assert child.read_text() == original


@pytest.mark.parametrize("supplied", [False, True])
def test_identifier_rename_of_nested_module_is_kept(supplied):
    top = hierarchy()
    output = KpmBackend(depth=-1).represent(top)
    child_graph = next(g for g in output.dataflow["graphs"] if module_name(g)["value"] == "child")
    module_name(child_graph)["value"] = "renamed"
    pipeline = prepare(output, top.hierarchy() if supplied else ())
    pipeline.process()
    assert pipeline.ctx.top_module.components[0].module.id.name == "renamed"


def test_export_inlines_parents_of_edited_module(tmp_path):
    leaf = Module(
        id=Identifier("leaf"),
        implementation=Implementation.GENERATED,
        components=[ModuleInstance(name="worker", module=Module(id=Identifier("worker")))],
    )
    ModuleDescriptionBackend().represent(leaf).description.save(tmp_path / "leaf.yaml")
    leaf = YamlFrontend().parse_files([tmp_path / "leaf.yaml"]).modules[0]
    mid = Module(
        id=Identifier("mid"),
        implementation=Implementation.GENERATED,
        components=[ModuleInstance(name="l", module=leaf)],
    )
    ModuleDescriptionBackend().represent(mid).description.save(tmp_path / "mid.yaml")
    mid = YamlFrontend().parse_files([tmp_path / "mid.yaml"]).modules[0]
    top = Module(
        id=Identifier("top"),
        implementation=Implementation.GENERATED,
        components=[ModuleInstance(name="m", module=mid)],
    )
    output = KpmBackend(depth=-1).represent(top)
    rename_in_instance(output.dataflow, "l", "renamed")
    pipeline = prepare(output)
    pipeline.process()
    content = pipeline.ctx.outputs[YamlModuleOutputStage.name][0].content
    exported = YamlFrontend().parse_str([content]).modules[0]
    assert [c.name for c in exported.components[0].module.components[0].module.components] == [
        "renamed"
    ]


def open_in_gui(path, extra_yamls=(), *, supply_modules=True):
    """An RPC client with the design at `path` loaded as the CLI does, and the dataflow shown."""
    pipeline = BuildPipeline.yaml_kpm_spec_pipeline()
    pipeline.prepare_files(list(extra_yamls), path)
    pipeline.process()
    ctx = pipeline.ctx
    spec = ctx.outputs[KpmSpecificationOutputStage.name]
    loaded = ctx.loaded_modules if supply_modules else []
    params = RPCparams(
        "127.0.0.1", 9000, spec, path.parent, ctx.top_module, list(extra_yamls), {}, path, loaded
    )
    client = AsyncMock()
    client.request.return_value = {}
    rpc = RPCMethods(params, client)
    return rpc, KpmBackend(depth=-1).represent(rpc.design).dataflow


def gui_save(rpc, dataflow, save_as=False):
    """Save as the GUI would; returns the dataflow the GUI shows afterwards."""
    result = asyncio.run(rpc._save_and_reload(dataflow, save_as=save_as))
    assert result["type"] == MessageType.OK.value, result["content"]
    call = rpc.client.request.await_args_list[-1]
    assert call.args[0] == "graph_change"
    return call.args[1]["dataflow"]


@pytest.mark.parametrize("in_design", [False, True])
def test_renaming_inline_module_like_a_file_keeps_the_file(tmp_path, in_design):
    child = tmp_path / "child.yaml"
    child.write_text("id: {name: child}\nstructure:\n  ips: {w: {module: {id: {name: w}}}}\n")
    original = child.read_text()
    ips = "u0: {module: {id: {name: other}, structure: {}}}"
    (tmp_path / "top.yaml").write_text(
        f"id: {{name: top}}\nstructure:\n  ips:\n    {ips}\n"
        + ("    u1: {file: child.yaml}\n" if in_design else "")
    )
    rpc, dataflow = open_in_gui(tmp_path / "top.yaml", [] if in_design else [child])
    graph = next(g for g in dataflow["graphs"] if module_name(g)["value"] == "other")
    module_name(graph)["value"] = "child"
    gui_save(rpc, dataflow)
    assert child.read_text() == original
    reloaded = YamlFrontend().parse_files([tmp_path / "top.yaml"]).modules[0]
    assert reloaded.components[0].module.id.name == ("child_1" if in_design else "child")


def test_save_after_save_as_keeps_original(tmp_path):
    top, child = file_backed_hierarchy(tmp_path)
    original = child.read_text()
    ModuleDescriptionBackend().represent(top).description.save(tmp_path / "top.yaml")
    rpc, dataflow = open_in_gui(tmp_path / "top.yaml")
    rename_in_instance(dataflow, "u", "renamed")
    rpc.design_path = tmp_path / "out" / "top.yaml"
    rpc.design_path.parent.mkdir()
    dataflow = gui_save(rpc, dataflow, save_as=True)
    gui_save(rpc, dataflow)
    ips = yaml.safe_load(rpc.design_path.read_text())["structure"]["ips"]
    assert referenced(rpc.design_path, ips["u"]) == (tmp_path / "out" / "child.yaml").resolve()
    assert child.read_text() == original


def test_save_writes_undone_edit(tmp_path):
    top, child = file_backed_hierarchy(tmp_path)
    ModuleDescriptionBackend().represent(top).description.save(tmp_path / "top.yaml")
    rpc, dataflow = open_in_gui(tmp_path / "top.yaml")
    rename_in_instance(dataflow, "u", "renamed")
    dataflow = gui_save(rpc, dataflow)
    assert components(child) == ["renamed"]
    for graph in dataflow["graphs"]:
        for node in graph["nodes"]:
            if node.get("instanceName") == "renamed":
                node["instanceName"] = "worker"
    gui_save(rpc, dataflow)
    assert components(child) == ["worker"]


def test_gui_save_references_external_structure(tmp_path):
    top, path = external_hierarchy(tmp_path)
    original = path.read_text()
    pipeline = prepare(KpmBackend(depth=-1).represent(top))
    pipeline.process()
    pipeline.build(OutputDir(tmp_path, tmp_path))
    built = tmp_path / "vendor_libdefault_top_0.1.yaml"
    ip = yaml.safe_load(built.read_text())["structure"]["ips"]["ext"]
    assert "module" not in ip
    assert Path(ip["file"]).name == "external.yaml"
    assert path.read_text() == original


def test_gui_shows_external_structure_read_only(tmp_path):
    top, _ = external_hierarchy(tmp_path)
    output = KpmBackend(depth=-1).represent(top)
    for graphs in (output.dataflow["graphs"], output.specification["graphs"]):
        flags = {module_name(g)["value"]: g.get("readonly") for g in graphs}
        assert flags.pop("external") is True
        assert not any(flags.values())


def test_gui_pills_tell_external_and_generated_modules_apart(tmp_path):
    top, _ = external_hierarchy(tmp_path)
    nodes = KpmBackend(depth=-1).represent(top).specification["nodes"]
    pills = {n["name"].split()[0]: n["pill"]["text"] for n in nodes if "pill" in n}
    assert pills == {"top": "Generated", "external": "External", "worker": "External"}


def test_gui_rejects_edited_external_structure(tmp_path):
    top, _ = external_hierarchy(tmp_path)
    output = KpmBackend(depth=-1).represent(top)
    worker = next(
        node
        for graph in output.dataflow["graphs"]
        for node in graph["nodes"]
        if node.get("instanceName") == "worker"
    )
    worker["instanceName"] = "renamed"
    with pytest.raises(Exception, match="externally implemented module"):
        prepare(output, top.hierarchy()).process()


def appending_plugin(hook):
    """A plugin whose `hook` appends a marker to the module YAML output."""

    def append(self, ctx, *args):
        ctx.outputs[YamlModuleOutputStage.name][0].content += "# generated-by-plugin\n"

    return MockPluginManager([type("Plugin", (BasePlugin,), {hook: append})()])


plugin_hooks = pytest.mark.parametrize("hook", ["post_output_generation", "pre_output_writing"])


@plugin_hooks
def test_yaml_plugin_content_survives_build(tmp_path, hook):
    pipeline = prepare(KpmBackend(depth=-1).represent(hierarchy()))
    pipeline.plugin_manager = appending_plugin(hook)
    pipeline.process()
    pipeline.build(OutputDir(tmp_path, tmp_path))
    assert "# generated-by-plugin" in (tmp_path / "vendor_libdefault_top_0.1.yaml").read_text()
    assert "# generated-by-plugin" in pipeline.ctx.outputs[YamlModuleOutputStage.name][0].content


def test_destination_does_not_mutate_configuration(tmp_path):
    mod = hierarchy()
    handler = FileReferenceHandler(tmp_path / "source_repo")
    mod.config = ConfigDescription(repositories={"local": handler})
    before = mod.config.to_dict()
    meta = copy.deepcopy(handler.meta)
    description = ModuleDescriptionBackend().represent(mod).description
    for directory in ["one", "two"]:
        description.to_yaml(path=tmp_path / directory / "saved.yaml")
        assert handler.meta == meta
        spec = KpmBackend(depth=-1).represent(mod).specification
        node = next(n for n in spec["nodes"] if n.get("additionalData", {}).get("config"))
        assert node["additionalData"]["config"] == before


@pytest.mark.parametrize("invalid", [{"has_selected_connections": True}, {}])
def test_unused_template_does_not_block_design(invalid):
    output = KpmBackend(depth=-1).represent(hierarchy())
    unused = copy.deepcopy(output.specification["graphs"][0])
    unused.update(id="unused", name="unused", additionalData=invalid)
    if not invalid:
        unused["nodes"] = [{"name": "Unknown", "id": "unknown", "interfaces": []}]
    output.specification["graphs"].append(unused)
    pipeline = prepare(output)
    assert pipeline.ctx.top_module.components[0].module.components[0].name == "worker"


def test_supplied_declaration_preserves_template_structure():
    output = KpmBackend(depth=-1).represent(hierarchy())
    output.dataflow["graphs"] = output.dataflow["graphs"][:1]
    for node in output.dataflow["graphs"][0]["nodes"]:
        node.pop("subgraph", None)
    declaration = Module(id=Identifier("child"), parameters=[Parameter(name="PUBLIC")])
    restored = (
        KpmFrontend(modules=[declaration])
        .parse_str([json.dumps(output.specification), json.dumps(output.dataflow)])
        .modules[-1]
    )
    child = restored.components[0].module
    assert [i.name for i in child.components] == ["worker"]
    assert child.parameters.find_by_name("PUBLIC") is not None
    assert not declaration.has_structure


def test_memory_map_edits_survive_processing(tmp_path):
    get_config().update_repo(
        {"my_repo": FileReferenceHandler(Path("examples/memory_map/my_repo").resolve())}
    )
    mod = YamlFrontend().parse_files([Path("examples/memory_map/project.yaml")]).modules[0]
    output = KpmBackend(depth=-1).represent(mod)
    node = next(n for n in output.dataflow["graphs"][0]["nodes"] if n["name"] == "Interconnect")
    prop = next(p for p in node["properties"] if p["name"] == "Subordinates configuration")
    config = yaml.safe_load("{" + prop["value"] + "}")
    entry = next(v for v in config.values() if v["address"] == 268435456)
    entry.update(address=805306368, size=8192)
    prop["value"] = yaml.safe_dump(config, default_flow_style=True).strip()[1:-1]
    pipeline = prepare(output)
    pipeline.process()
    pipeline.build(OutputDir(tmp_path, tmp_path))
    built = tmp_path / "vendor_libdefault_simple_soc_0.1.yaml"
    restored = YamlFrontend().parse_files([built]).modules[0]
    memory_map = restored.memory_maps["test1"]
    assert 268435456 not in memory_map.map
    assert int(memory_map.map[805306368].parameters["size"]) == 8192
    subordinate = next(
        v
        for v in restored.interconnects[0].subordinates.values()
        if v.address.elaborate() == 805306368
    )
    assert subordinate.size.elaborate() == 8192


def test_failed_replace_leaves_no_temporary_file(tmp_path, monkeypatch):
    target = tmp_path / "top.yaml"
    target.write_text("original")
    monkeypatch.setattr("os.chmod", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        _replace_file(target, "new")
    assert [p.name for p in tmp_path.iterdir()] == ["top.yaml"]
    assert target.read_text() == "original"


@plugin_hooks
def test_rpc_save_and_save_as_preserve_content_and_layout(tmp_path, monkeypatch, hook):
    factory = BuildPipeline.kpm_yaml_pipeline

    def with_plugin(*args, **kwargs):
        pipeline = factory(*args, **kwargs)
        pipeline.plugin_manager = appending_plugin(hook)
        return pipeline

    monkeypatch.setattr(BuildPipeline, "kpm_yaml_pipeline", staticmethod(with_plugin))
    work = tmp_path / "work"
    export = tmp_path / "export"
    work.mkdir()
    export.mkdir()
    monkeypatch.chdir(work)
    output = KpmBackend(depth=-1).represent(hierarchy())
    identifier = next(n for n in output.dataflow["graphs"][0]["nodes"] if n["name"] == "Identifier")
    identifier["position"] = {"x": 123, "y": 456}
    rpc = RPCMethods(
        RPCparams("localhost", 0, output.specification, work, None, [], {}, export / "saved.yaml")
    )
    for name in ["saved", "saved", "saved_as"]:
        rpc.design_path = export / f"{name}.yaml"
        result = rpc._save_design_from_dataflow(copy.deepcopy(output.dataflow))
        assert result["type"] == MessageType.OK.value, result
        assert "# generated-by-plugin" in rpc.design_path.read_text()
        reloaded = YamlFrontend().parse_files([rpc.design_path])
        assert reloaded.positions[Identifier("top")].identifier == (123, 456)
        assert (export / f"{name}.kpm_positions.yaml").is_file()
        assert not (work / f"{name}.kpm_positions.yaml").exists()


@pytest.mark.parametrize("save_as", [False, True])
def test_rewritten_module_keeps_header_and_positions(tmp_path, save_as):
    child = tmp_path / "src" / "child.yaml"
    child.parent.mkdir()
    (child.parent / "child_pos.yaml").write_text("modules: []\n")
    description = ModuleDescriptionBackend().represent(
        Module(
            id=Identifier("child"),
            implementation=Implementation.GENERATED,
            components=[ModuleInstance(name="worker", module=Module(id=Identifier("worker")))],
        )
    )
    child.write_text(
        "# SPDX-License-Identifier: Apache-2.0\n\n" + description.description.to_yaml()
    )
    child.write_text(child.read_text() + "positions: child_pos.yaml\n")
    loaded = YamlFrontend().parse_files([child]).modules[0]
    top = Module(
        id=Identifier("top"),
        implementation=Implementation.GENERATED,
        components=[ModuleInstance(name="u", module=loaded)],
    )
    output = KpmBackend(depth=-1).represent(top)
    rename_in_instance(output.dataflow, "u", "renamed")
    top_path = tmp_path / ("out" if save_as else "") / "top.yaml"
    top_path.parent.mkdir(exist_ok=True)
    written = referenced(top_path, save(output, top_path, save_as=save_as)["u"])
    assert written.read_text().startswith("# SPDX-License-Identifier: Apache-2.0\n")
    positions = yaml.safe_load(written.read_text())["positions"]
    assert (written.parent / positions).resolve() == (child.parent / "child_pos.yaml").resolve()


def test_shared_subgraph_is_compared_once(tmp_path, monkeypatch):
    from topwrap.frontend.kpm import frontend

    top, _ = file_backed_hierarchy(tmp_path, instances=("u0", "u1", "u2"))
    output = KpmBackend(depth=-1).represent(top)
    rename_in_instance(output.dataflow, "u0", "renamed")
    calls = []
    describe = frontend._describe
    monkeypatch.setattr(
        frontend, "_describe", lambda *args: calls.append(args[2]) or describe(*args)
    )
    prepare(output).process()
    # The subgraph shared by all instances and its template.
    assert len(calls) == 2


def test_gui_save_preserves_declarations(tmp_path):
    path = tmp_path / "top.yaml"
    path.write_text("""
id: {name: top}
parameters: {WIDTH: 8, REQUIRED: null}
types: {packet: {members: [{name: payload, type: [WIDTH-1, 0]}]}}
extensions: {review: {kept: true}}
signals:
  in: [{name: data, bound: [WIDTH-1, 0], default: 0}]
  out: [{name: result, type: packet}]
structure:
  ips:
    child:
      module:
        id: {name: child}
        extensions: {review: {nested: true}}
        signals: {in: [{name: data, bound: [7, 0], default: 42}]}
        structure: {}
  connections: {ports: {child: {data: data}}}
""")
    rpc, dataflow = open_in_gui(path)
    gui_save(rpc, dataflow)
    saved = YamlFrontend().parse_files([path]).modules[0]
    assert saved.extensions[0].data == {"kept": True}
    assert saved.ports.find_by_name_or_error("data").default_value.elaborate() == 0
    assert saved.ports.find_by_name_or_error("result").type.name == "packet"
    assert {p.name: p.default_value for p in saved.parameters}["REQUIRED"] is None
    child = saved.components[0].module
    assert child.extensions[0].data == {"nested": True}
    assert child.ports.find_by_name_or_error("data").default_value.elaborate() == 42


EDITED_WITH_EXTRA = """
id: {name: top}
signals: {in: [[data, 7, 0]]}
structure:
  ips: {u: {file: extra.yaml}}
  connections: {ports: {u: {data: data}}}
"""


def open_with_extra(tmp_path, **kwargs):
    """An empty design open with `extra.yaml` in the palette, and the dataflow after the
    user adds `extra` and exposes its 8-bit port."""
    extra = tmp_path / "extra.yaml"
    extra.write_text("id: {name: extra}\nsignals: {in: [[data, 7, 0]]}\n")
    edited = tmp_path / "edited.yaml"
    edited.write_text(EDITED_WITH_EXTRA)
    top = tmp_path / "top.yaml"
    top.write_text("id: {name: top}\nstructure: {}\n")
    _, dataflow = open_in_gui(edited, [extra])
    rpc, _ = open_in_gui(top, [extra], **kwargs)
    return rpc, dataflow


def saved_width(rpc):
    top = YamlFrontend().parse_files([rpc.design_path]).modules[0]
    return top.ports.find_by_name_or_error("data").type.size.elaborate()


def test_gui_save_resolves_modules_from_extra_files(tmp_path, caplog):
    rpc, dataflow = open_with_extra(tmp_path)
    loaded = rpc.loaded_modules
    gui_save(rpc, dataflow)
    assert saved_width(rpc) == 8
    assert "known only from the KPM specification" not in caplog.text
    assert rpc.loaded_modules is not loaded
    assert Identifier("extra") in [m.id for m in rpc.loaded_modules]


def test_gui_save_reports_modules_known_only_from_specification(tmp_path, caplog):
    rpc, dataflow = open_with_extra(tmp_path, supply_modules=False)
    gui_save(rpc, dataflow)
    assert saved_width(rpc) == 1
    assert "'vendor:libdefault:extra:0.1' is known only from the KPM specification" in caplog.text


def test_gui_shows_but_does_not_save_external_top(tmp_path):
    path = tmp_path / "ip.yaml"
    path.write_text("id: {name: ip}\nsignals: {in: [[data, 7, 0]]}\n")
    original = path.read_text()
    rpc, dataflow = open_in_gui(path)
    for save_as in (False, True):
        result = rpc._save_design_from_dataflow(copy.deepcopy(dataflow), save_as=save_as)
        assert result["type"] == MessageType.ERROR.value
        assert "describes existing HDL" in result["content"]
    assert path.read_text() == original
    with pytest.raises(Exception, match="no SystemVerilog to generate"):
        rpc.dataflow_run(dataflow)


def test_gui_save_keeps_unused_modules_in_palette(tmp_path):
    (tmp_path / "extra.yaml").write_text("id: {name: extra}\n")
    (tmp_path / "top.yaml").write_text("id: {name: top}\nstructure: {}\n")
    rpc, dataflow = open_in_gui(tmp_path / "top.yaml", [tmp_path / "extra.yaml"])
    gui_save(rpc, dataflow)
    assert any(node["name"].startswith("extra ") for node in rpc.specification["nodes"])


def test_gui_run_keeps_widths(tmp_path):
    rpc, dataflow = open_with_extra(tmp_path)
    result = rpc.dataflow_run(dataflow)
    assert result["type"] == MessageType.OK.value, result["content"]
    assert "[7:0] data" in (tmp_path / "top.sv").read_text()


def test_gui_import_refreshes_loaded_modules(tmp_path):
    rpc, _ = open_with_extra(tmp_path)
    # Imported text has no location, so its module references must be absolute.
    imported = EDITED_WITH_EXTRA.replace("extra.yaml", str(tmp_path / "extra.yaml"))
    result = asyncio.run(rpc.dataflow_import(imported, "", False))
    assert result["type"] == MessageType.OK.value, result["content"]
    assert rpc.design in rpc.loaded_modules


def test_gui_download_ip_keeps_declaration(tmp_path):
    path = tmp_path / "top.yaml"
    path.write_text("""
id: {name: top}
structure:
  ips:
    u: {module: {id: {name: leaf}, signals: {in: [{name: data, bound: [7, 0], default: 42}]}}}
""")
    rpc, dataflow = open_in_gui(path)
    rpc.default_save_file = tmp_path / "latest.json"
    rpc.default_save_file.write_text(json.dumps(dataflow))
    node = next(n for g in dataflow["graphs"] for n in g["nodes"] if n.get("instanceName") == "u")
    result = rpc.custom_download_ip(node["id"])
    leaf = yaml.safe_load(base64.b64decode(result["content"]))
    assert leaf["signals"]["in"] == [{"name": "data", "bound": ["7", "0"], "default": "42"}]
