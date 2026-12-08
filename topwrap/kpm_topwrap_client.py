# Copyright (c) 2023-2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import asyncio
import json
import logging
import os
import threading
from base64 import b64encode
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional, TypedDict, Union, cast

from pipeline_manager_backend_communication.communication_backend import (
    CommunicationBackend,
)
from pipeline_manager_backend_communication.misc_structures import MessageType
from pipeline_manager_backend_communication.utils import convert_message_to_string
from typing_extensions import NotRequired

from topwrap.backend.backend import BackendOutputInfo
from topwrap.backend.kpm.backend import KpmBackend
from topwrap.backend.yaml.backend import (
    ModuleDescriptionBackend,
)
from topwrap.model.misc import Identifier, QuerableView
from topwrap.model.module import Implementation, Module
from topwrap.plugin.pipeline import BuildPipeline, OutputDir
from topwrap.plugin.steps import (
    InPlaceSaveException,
    KpmDataflowOutputStage,
    KpmSpecificationOutputStage,
    YamlModuleOutputStage,
)
from topwrap.util import JsonType

from .kpm_common import (
    RPCparams,
    find_dataflow_node_by_id,
    get_graph_with_id,
    get_toplevel_graph,
    is_external_metanode,
)
from .kpm_dataflow_validator import DataflowValidator
from .util import read_json_file, save_file_to_json


class RPCEndpointReturnType(TypedDict):
    type: int
    content: NotRequired[Union[str, JsonType]]


class RPCExportEndpointReturnType(RPCEndpointReturnType):
    filename: str


class NonexistentNodeException(Exception):
    pass


class KpmDialogResponseException(Exception):
    pass


class RPCMethods:
    def __init__(self, params: RPCparams, client: Optional[CommunicationBackend] = None):
        self.host = params.host
        self.port = params.port
        self.specification = params.specification
        self.build_dir = params.build_dir
        self.design = params.design
        self.extra_yamls = params.extra_yamls
        self.positions = params.positions
        self.client = client
        self.design_path = params.design_path
        self.loaded_modules = params.loaded_modules
        # Use the $XDG_DATA_HOME as a destination for saving the dataflow, which defaults to
        # ~/.local/share
        xdg_data_home_var = Path(os.environ.get("XDG_DATA_HOME", "~/.local/share")).expanduser()
        self.default_save_file = xdg_data_home_var / "topwrap/dataflow_latest_save.json"
        self.initial_load = True
        # Used to schedule the async response to a dialog_open request
        self.dialog_future = None

    def app_capabilities_get(self) -> list[None]:
        return []

    def specification_get(self) -> RPCEndpointReturnType:
        logging.debug(f"Specification get request from {self.host}:{self.port}")

        return {"type": MessageType.OK.value, "content": self.specification}

    def dataflow_validate(self, dataflow: JsonType) -> RPCEndpointReturnType:
        logging.debug(f"Dataflow validation request received from {self.host}:{self.port}")
        messages = DataflowValidator(dataflow).validate_kpm_design()
        if messages["errors"]:
            # note: only the first error is sent to the KPM frontend
            return {"type": MessageType.ERROR.value, "content": messages["errors"][0]}
        elif messages["warnings"]:
            return {
                "type": MessageType.WARNING.value,
                "content": messages["warnings"][0],
            }
        else:
            return {"type": MessageType.OK.value, "content": "Design is valid"}

    def dataflow_run(self, dataflow: JsonType) -> RPCEndpointReturnType:
        logging.debug(f"Dataflow run request received from {self.host}:{self.port}")
        errors = _kpm_dataflow_run_handler(
            dataflow, self.specification, self.build_dir, self._known_modules(), self.design
        )
        if errors:
            # note: only the first error is sent to the KPM frontend
            return {"type": MessageType.ERROR.value, "content": errors[0]}
        else:
            return {"type": MessageType.OK.value, "content": "Build succeeded"}

    def _known_modules(self) -> list[Module]:
        """Modules the specification was built from, whose declarations it only represents."""
        hierarchy = self.design.hierarchy() if self.design is not None else ()
        return [*self.loaded_modules, *hierarchy]

    def _kpm_pipeline(self, **kwargs: Any) -> BuildPipeline:
        return BuildPipeline.kpm_yaml_pipeline(
            modules=self._known_modules(), top=self.design, **kwargs
        )

    def dataflow_stop(self, method: str) -> RPCEndpointReturnType:
        logging.debug(f"Dataflow stop request from {self.host}:{self.port}")
        return {"type": MessageType.OK.value}

    async def dataflow_export(self, dataflow: JsonType) -> RPCExportEndpointReturnType:
        logging.debug(f"Dataflow export request received from {self.host}:{self.port}")

        pipeline = self._kpm_pipeline()
        pipeline.prepare_str([json.dumps(self.specification)], json.dumps(dataflow))
        pipeline.process()

        ctx = pipeline.ctx
        assert ctx.top_module

        self.positions.update(ctx.positions)

        out_des = cast(BackendOutputInfo, ctx.outputs[YamlModuleOutputStage.name][0])

        basename = (
            datetime.now()
            .strftime("design_{}_{}_{}_%Y%m%d_%H%M%S")
            .format(
                ctx.top_module.id.vendor,
                ctx.top_module.id.library,
                ctx.top_module.id.name,
            )
        )

        target_dir = Path(basename)
        target_dir.mkdir(exist_ok=True)

        pipeline.build(OutputDir(target_dir, target_dir))

        if self.client is not None:
            await self.client.request(
                "notification_send",
                {
                    "type": "info",
                    "title": "Design and positions YAML files saved",
                    "details": (
                        f"The design and positions YAML files have been saved to the {target_dir} "
                        "directory."
                    ),
                },
            )

        flow_b64encoded = b64encode(out_des.content.encode("utf-8")).decode("utf-8")
        return {
            "type": MessageType.OK.value,
            "content": flow_b64encoded,
            "filename": f"{basename}.yaml",
        }

    async def dataflow_import(
        self, external_application_dataflow: str, mime: str, base64: bool
    ) -> RPCEndpointReturnType:
        logging.debug(f"Dataflow import request received from {self.host}:{self.port}")
        yaml_str = convert_message_to_string(external_application_dataflow, base64, mime)

        try:
            pipeline = BuildPipeline.yaml_kpm_pipeline(None)
            pipeline.prepare_str([open(f).read() for f in self.extra_yamls], yaml_str)
            pipeline.process()
        except Exception as e:
            return {
                "type": MessageType.ERROR.value,
                "content": str(e),
            }

        ctx = pipeline.ctx
        if ctx.top_module is None:
            return {
                "type": MessageType.ERROR.value,
                "content": "Given YAML file does not contain a design",
            }

        spec = cast(JsonType, ctx.outputs[KpmSpecificationOutputStage.name])
        flow = cast(JsonType, ctx.outputs[KpmDataflowOutputStage.name])
        self.design = ctx.top_module
        self.loaded_modules = ctx.loaded_modules
        self.specification = spec
        self.positions.update(pipeline.ctx.positions)

        if self.client is not None:
            await self.client.request("specification_change", {"specification": self.specification})

        return {
            "type": MessageType.OK.value,
            "content": flow,
        }

    async def frontend_on_connect(self):
        """Gets run when frontend connects, loads initial design"""
        logging.debug("frontend on connect")
        if self.client is None:
            logging.debug("The client to send a request to is not defined")
            return
        if self.default_save_file.exists() and not self.initial_load:
            # User reloaded the page
            latest_dataflow = read_json_file(self.default_save_file)
            await self.client.request("graph_change", {"dataflow": latest_dataflow})
        elif self.design is not None:
            # Started topwrap with a design
            self.initial_load = False

            backend = KpmBackend(depth=-1, positions=self.positions)
            output = backend.represent(self.design)

            if self.client is None:
                logging.debug("The client to send request to is not defined")
                return

            self.specification = output.specification
            await self.client.request("specification_change", {"specification": self.specification})
            await self.client.request("graph_change", {"dataflow": output.dataflow})
        else:
            # Started topwrap without any design
            self.initial_load = False
            current_graph = await self.client.request("graph_get")
            # On a fresh frontend connection there may be no dataflow yet, in
            # which case the response carries no "result" to save.
            result = current_graph.get("result")
            if result is not None:
                # Save the current dataflow to save_file to ensure that the newest dataflow is there
                save_file_to_json(
                    self.default_save_file.parent,
                    self.default_save_file.name,
                    result["dataflow"],
                )

    def dialog_boxes_get(self) -> JsonType:
        logging.debug("dialog_boxes_get request")
        return {
            "DesignSaveDialog": {
                "title": "Choose save location",
                "confirmText": "Save",
                "template": {
                    "designSavePath": {"name": "file", "type": "text", "default": "project.yaml"}
                },
            }
        }

    def dialog_on_submit(self, name: str, data: JsonType):
        if self.dialog_future and not self.dialog_future.done():
            self.dialog_future.set_result(data)

    async def _ask(self, name: str) -> JsonType:
        """Open the dialog `name` and wait until the user submits it."""
        assert self.client is not None
        # KPM does not report closing a dialog, so only a submission ends the wait.
        self.dialog_future = asyncio.get_running_loop().create_future()
        try:
            await self.client.request("dialog_open", {"name": name})
            return await self.dialog_future
        finally:
            self.dialog_future = None

    async def _prompt_for_path(self, dialog: str = "DesignSaveDialog"):
        if self.client is None:
            logging.debug("Nonexistent RPC client; cannot save design changes")
            return

        # Closing the dialog submits empty data.
        res = await self._ask(dialog)

        if res.get("designSavePath", None):
            self.design_path = Path(res["designSavePath"])
            if self.design_path.suffix != ".yaml":
                self.design_path = self.design_path.with_suffix(".yaml")
        else:
            raise KpmDialogResponseException(
                "DesignSaveDialog request returned withoutdesignSavePath"
            )

    # This function assumes that self.design_path is not None
    def _save_design_from_dataflow(self, dataflow: JsonType, save_as: bool = False) -> JsonType:
        if not self.design_path:
            logging.error("_save_design_from_dataflow called without self.design_path")
            return {
                "type": MessageType.ERROR.value,
                "content": "Internal error: topwrap has no save location",
            }

        # The KPM Frontend treats the graph defined in `entryGraph`
        # as the toplevel module. However, if the user goes into
        # a subgraph, that subgraph is now the entryGraph, but
        # we want to pass the whole design
        dataflow["entryGraph"] = get_toplevel_graph(dataflow)["id"]

        try:
            pipeline = self._kpm_pipeline(
                positions_filename=self.design_path.stem,
                output_path=self.design_path,
                save_as=save_as,
            )
            pipeline.prepare_str([json.dumps(self.specification)], json.dumps(dataflow))
            pipeline.process()
        except InPlaceSaveException:
            raise
        except Exception as e:
            return {
                "type": MessageType.ERROR.value,
                "content": str(e),
            }

        ctx = pipeline.ctx
        if ctx.top_module is None:
            return {
                "type": MessageType.ERROR.value,
                "content": "Given dataflow seems to not contain a design",
            }
        if ctx.top_module.implementation is Implementation.EXTERNAL:
            return {
                "type": MessageType.ERROR.value,
                "content": f"Module '{ctx.top_module.id.name}' describes existing HDL, "
                "which the GUI only displays",
            }

        try:
            pipeline.build(OutputDir(self.design_path.parent, self.design_path.parent))
        except Exception as e:
            return {
                "type": MessageType.ERROR.value,
                "content": f"Failed to save to design file: {e}",
            }

        nested = [str(path) for path, _ in ctx.outputs[YamlModuleOutputStage.name][2]]
        return {
            "type": MessageType.OK.value,
            "content": f"Successfully saved changes to file {self.design_path}"
            + (f" and nested modules {', '.join(nested)}" if nested else ""),
        }

    async def _save_and_reload(self, dataflow: JsonType, save_as: bool) -> JsonType:
        """
        Save, then load the saved design again, so later saves compare against
        and write to the files as they are now on disk.
        """
        result = self._save_design_from_dataflow(dataflow, save_as=save_as)
        if result["type"] != MessageType.OK.value:
            return result
        assert self.design_path is not None
        try:
            pipeline = BuildPipeline.yaml_kpm_spec_pipeline()
            pipeline.prepare_files(list(self.extra_yamls), self.design_path)
            pipeline.process()
            assert pipeline.ctx.top_module is not None
        except Exception as e:
            return {
                "type": MessageType.ERROR.value,
                "content": f"Saved to {self.design_path}, but failed to reload it: {e}",
            }
        self.design = pipeline.ctx.top_module
        self.loaded_modules = pipeline.ctx.loaded_modules
        self.positions.update(pipeline.ctx.positions)
        output = KpmBackend(depth=-1, positions=self.positions).represent(self.design)
        self.specification = cast(JsonType, pipeline.ctx.outputs[KpmSpecificationOutputStage.name])
        if self.client is not None:
            # The GUI must use the new templates and module types, e.g. renamed copies.
            spec = {"specification": self.specification}
            await self.client.request("specification_change", spec)
            await self.client.request("graph_change", {"dataflow": output.dataflow})
        return result

    async def custom_save_design_changes(self, dataflow: JsonType):
        """
        This procedure is run when the user wants to modify their
        design file in-place.
        """
        if self.design_path is None:
            try:
                await self._prompt_for_path()
            except KpmDialogResponseException:
                return {
                    "type": MessageType.ERROR.value,
                    "content": "No save location provided",
                }

        try:
            return await self._save_and_reload(dataflow, save_as=False)
        except InPlaceSaveException as e:
            if self.client is None:
                return {"type": MessageType.ERROR.value, "content": str(e)}
            path = {"name": "file", "type": "text", "default": str(self.design_path)}
            box = {
                "title": str(e),
                "confirmName": "Save as new files",
                "template": {"designSavePath": path},
            }
            await self.client.request(
                "dialog_template_add", {"name": "SaveAsNewFilesDialog", "box": box}
            )
            return await self._save_as(dataflow, "SaveAsNewFilesDialog")

    async def custom_save_as_design_changes(self, dataflow: JsonType):
        """
        This procedure is run when the user wants to provide a save location for the design file
        regardless of whether a file is already being worked on.
        """
        return await self._save_as(dataflow, "DesignSaveDialog")

    async def _save_as(self, dataflow: JsonType, dialog: str) -> JsonType:
        try:
            await self._prompt_for_path(dialog)
        except KpmDialogResponseException:
            return {
                "type": MessageType.ERROR.value,
                "content": "No save location provided",
            }

        return await self._save_and_reload(dataflow, save_as=True)

    async def nodes_on_change(self, graph_id: str, nodes: JsonType, **kwargs: Any):
        logging.debug("Reacting to node change event")
        diff = {"graph_id": graph_id, "nodes": nodes}
        await _kpm_handle_graph_change(self, None, diff)

    async def name_on_change(self, graph_id: str, node_id: str, name: str):
        logging.debug("Reacting to node rename event")
        diff = {"graph_id": graph_id, "node_id": node_id, "name": name}
        await _kpm_handle_graph_change(self, None, diff)

    async def properties_on_change(self, **kwargs: Any):
        await _kpm_handle_graph_change(self)

    async def connections_on_change(self, graph_id: str, connections: JsonType):
        logging.debug("Reacting to connection change event")
        diff = {"graph_id": graph_id, "connections": connections}
        await _kpm_handle_graph_change(self, None, diff)

    async def position_on_change(self, **kwargs: Any):
        await _kpm_handle_graph_change(self)

    async def interfaces_on_change(self, **kwargs: Any):
        logging.debug("Reacting to interface change event")
        await _kpm_handle_graph_change(self)

    async def graph_on_change(self, dataflow: JsonType):
        await _kpm_handle_graph_change(self, dataflow)

    # Only changes regarding the user-created graph are important
    # and saved, but in order to not cause warnings in the KPM GUI
    # all `[...]_on_[...]` RPC methods have to be implemented when `notifyWhenChanged` is True
    async def specification_on_change(self, **kwargs: Any):
        pass

    async def metadata_on_change(self, **kwargs: Any):
        pass

    async def viewport_on_center(self):
        pass

    async def nodes_on_highlight(self, **wargs: Any):
        pass

    def custom_download_ip(self, node_id: str) -> RPCExportEndpointReturnType:
        logging.debug(f"IP export request received from {self.host}:{self.port}")

        latest_dataflow = read_json_file(self.default_save_file)

        clicked_node = find_dataflow_node_by_id(latest_dataflow, node_id)
        if clicked_node is None:
            raise NonexistentNodeException(f"There is no node with id {node_id}")

        node_type = QuerableView(self.specification["nodes"]).find_by(
            lambda n: n["name"] == clicked_node["name"]
        )
        if node_type is None:
            raise ValueError(f"Clicked node with nonexistent type {clicked_node['name']}")

        if (add := node_type.get("additionalData", None)) is None:
            raise KeyError("Selected IP node doesn't have additional data")
        id = Identifier(**add["full_module_id"])

        pipeline = self._kpm_pipeline()
        pipeline.prepare_str([json.dumps(self.specification)], json.dumps(latest_dataflow))
        pipeline.process()

        ctx = pipeline.ctx
        assert ctx.all_modules

        module = QuerableView(list(ctx.all_modules)).find_by_id_or_error(id)

        backend = ModuleDescriptionBackend()

        repr = backend.represent(module)
        out = next(backend.serialize(repr))

        flow_b64encoded = b64encode(out.content.encode("utf-8")).decode("utf-8")
        return {"type": MessageType.OK.value, "content": flow_b64encoded, "filename": out.filename}

    def custom_download_hierarchy(self, node_id: str) -> RPCExportEndpointReturnType:
        logging.debug(f"Hierarchy export request received from {self.host}:{self.port}")

        latest_dataflow = read_json_file(self.default_save_file)
        clicked_node = find_dataflow_node_by_id(latest_dataflow, node_id)
        if clicked_node is None:
            raise NonexistentNodeException(f"There is no node with id {node_id}")

        subgraph_id = clicked_node["subgraph"]

        pipeline = self._kpm_pipeline(target_subgraph=subgraph_id)
        pipeline.prepare_str([json.dumps(self.specification)], json.dumps(latest_dataflow))
        pipeline.process()

        ctx = pipeline.ctx
        assert ctx.top_module

        out = cast(BackendOutputInfo, ctx.outputs[YamlModuleOutputStage.name][0])

        flow_b64encoded = b64encode(out.content.encode("utf-8")).decode("utf-8")
        return {"type": MessageType.OK.value, "content": flow_b64encoded, "filename": out.filename}


async def _kpm_handle_graph_change(
    rpc_object: RPCMethods,
    current_graph: Optional[JsonType] = None,
    diff: Optional[JsonType] = None,
):
    if rpc_object.client is None:
        return
    if current_graph is None:
        response = await rpc_object.client.request("graph_get")
        current_graph = cast(JsonType, response["result"]["dataflow"])
        if diff is not None:
            if diff.get("name", None):
                await _kpm_handle_node_rename(current_graph, diff, rpc_object)
            elif diff.get("nodes", None) is None:
                await _kpm_handle_connections_change(current_graph, diff, rpc_object)
            else:
                await _kpm_handle_nodes_change(current_graph, diff, rpc_object)
            response = await rpc_object.client.request("graph_get")
            current_graph = cast(JsonType, response["result"]["dataflow"])
    save_file_to_json(
        rpc_object.default_save_file.parent,
        rpc_object.default_save_file.name,
        current_graph,
    )


# Expose the unconnected interface of an "External I/O"
# This function assumes it gets only external I/O metanodes
async def _expose_nodes(
    nodes: list[JsonType],
    new_dataflow: JsonType,
    graph_id: str,
    notify: bool,
    rpc_object: RPCMethods,
) -> None:
    if rpc_object.client is None:
        logging.debug("No client to expose nodes")
        return

    iface_name = {
        "External Input": "in",
        "External Output": "out",
        "External Inout": "inout",
    }

    for node in nodes:
        interfaces = []
        internal, external = node["interfaces"]
        if internal["name"].startswith("external"):
            external, internal = internal, external
        external_name = node.get("instanceName", None)
        if external_name is None or external_name == node["name"]:
            external_name = f"{iface_name.get(node['name'], 'port')}_{external['id'][:6]}"
            if notify:
                await rpc_object.client.request(
                    "notification_send",
                    {
                        "type": "warning",
                        "title": f"{node['name']}: Exposed interface cannot be named",
                        "details": (
                            f"interface {external['name']}(id {external['id']})"
                            "cannot be named\n"
                            f"Please give {node['name']}(id {node['id']})"
                            "a unique name\n"
                            "Assigning temp name for now"
                        ),
                    },
                )
        interfaces.append({"id": external["id"], "externalName": external_name})
        if interfaces:
            await rpc_object.client.request(
                "interfaces_change",
                {"node_id": node["id"], "graph_id": graph_id, "interfaces": interfaces},
            )


async def _kpm_handle_node_rename(
    new_dataflow: JsonType, name_diff: JsonType, rpc_object: RPCMethods
) -> None:
    """
    This function reacts to the `name_on_change` event from `KPM`.
    When a node's name is changed and it is an External I/O node,
    expose the interface opposite to a connected interface.
    The external name will be the same as the node's name.
    """
    graph_id = name_diff["graph_id"]
    graph = get_graph_with_id(new_dataflow, graph_id)
    if graph is None:
        return

    external_nodes = [
        node
        for node in graph["nodes"]
        if node["id"] == name_diff["node_id"] and is_external_metanode(node)
    ]
    if external_nodes:
        await _expose_nodes(external_nodes, new_dataflow, graph_id, True, rpc_object)


async def _kpm_handle_connections_change(
    new_dataflow: JsonType, conns_diff: JsonType, rpc_object: RPCMethods
) -> None:
    """
    This function reacts to the `nodes_on_change` event from `KPM`.
    When a connection node is added, expose the interface opposite
    a connected interface
    """
    logging.debug("Handling connection change event")
    logging.debug(f"Diff is: {conns_diff}")

    # Data for interfaces_change API call to KPM
    graph_id = conns_diff["graph_id"]
    graph = get_graph_with_id(new_dataflow, graph_id)
    if graph is None:
        return

    # Rerender exposed interfaces
    external_nodes = [node for node in graph["nodes"] if is_external_metanode(node)]
    await _expose_nodes(external_nodes, new_dataflow, graph_id, True, rpc_object)


async def _kpm_handle_nodes_change(
    new_dataflow: JsonType, nodes_diff: JsonType, rpc_object: RPCMethods
):
    """
    This function reacts to the `nodes_on_change` event from `KPM`.
    When an `External I/O` node is added, expose its unconnected interfaces
    via `interface_change` requests.
    """
    logging.debug("Handling node change event")
    graph_id = nodes_diff["graph_id"]

    # When an `External I/O` node is added, expose its unconnected interfaces
    # This is always safe, even if the node was already there, as we check for
    # connection
    added_external = [node for node in nodes_diff["nodes"]["added"] if is_external_metanode(node)]
    if len(added_external) > 0:
        await _expose_nodes(added_external, new_dataflow, graph_id, False, rpc_object)

    # There are two cases for what happens when a node is deleted:
    # 1. The node is deleted, its interfaces won't be shown
    # 2. The node is hidden (when going into a subgraph), its exposed
    #    interfaces should not be changes
    # In both cases we can just pass


def _kpm_dataflow_run_handler(
    data: JsonType,
    spec: JsonType,
    build_dir: Path,
    modules: Iterable[Module] = (),
    top: Optional[Module] = None,
) -> list[str]:
    """Parse information about design from KPM dataflow format into Topwrap's
    internal representation and build the design.
    """
    messages = DataflowValidator(data).validate_kpm_design()
    if not messages["errors"]:
        # TODO: No part or source dir specified here, because the user can't specify it when doing
        # the "run" action from KPM currently.
        pipeline = BuildPipeline.kpm_sv_pipeline(
            fuse=True, fuse_part=None, fuse_src_dirs=[], modules=modules, top=top
        )
        pipeline.run_str([json.dumps(spec)], json.dumps(data), OutputDir(build_dir, build_dir))

    return messages["errors"]


async def kpm_run_client(
    rpc_params: RPCparams,
    client_ready_event: Optional[threading.Event] = None,
):
    client = CommunicationBackend(rpc_params.host, rpc_params.port)
    logging.debug("Initializing RPC client")
    await client.initialize_client(RPCMethods(rpc_params, client))
    if client_ready_event is not None:
        client_ready_event.set()
    logging.debug("starting json rpc client")
    await client.start_json_rpc_client()
