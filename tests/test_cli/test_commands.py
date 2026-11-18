# Copyright (c) 2023-2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import concurrent.futures
import logging
import shutil
import socket
import subprocess
import threading
from itertools import chain
from pathlib import Path
from typing import List

import pytest
import yaml

import topwrap.cli.main  # noqa: F401
from tests.tests_ir.kpm_helpers import _compare_modules
from topwrap.backend.yaml.interface import InterfaceDefinitionDescriptionBackend
from topwrap.cli import cli
from topwrap.config import ConfigManager
from topwrap.frontend.ipxact.frontend import IpXactFrontend
from topwrap.frontend.yaml.design import DesignDescriptionFrontend
from topwrap.frontend.yaml.ip_core import IPCoreDescriptionFrontend
from topwrap.library import clear_index_cache
from topwrap.plugin.base import BuildException
from topwrap.util import get_config, read_json_file

pytest_plugins = "tests.tests_ir.frontend.test_automatic"


def run_cli(*tokens: str, exit_on_error: bool = True):
    return cli.meta(list(tokens), result_action="return_value", exit_on_error=exit_on_error)


def fail_to_run_server(**_kwargs):
    raise RuntimeError("server startup failed")


class TestCli:
    test_data_path = "tests/data/"

    @pytest.fixture
    def build_yaml_files(self):
        return [
            Path(f"{self.test_data_path}data_build/DMATop.yaml"),
            Path(f"{self.test_data_path}data_build/axi_dispctrl_v1_0.yaml"),
        ]

    @pytest.fixture
    def build_design_yaml(self):
        return Path(self.test_data_path + "data_build/design.yaml")

    @pytest.fixture
    def getting_started_demo_yaml(self):
        return Path("examples/getting_started_demo/project.yaml")

    def test_top_level_command(self, tmpdir: Path):
        # Using `topwrap specification` because it's a dummy command option-wise
        repo = Path(tmpdir) / "this_could_be_a_repo" / "cores"
        repo.mkdir(parents=True)
        run_cli(
            "--log-level",
            "DEBUG",
            "--repo",
            str(repo.parent),
            "specification",
            "-o",
            str(tmpdir / "out"),
        )
        assert logging.getLevelName(logging.getLogger().level) == "DEBUG"
        assert "this_could_be_a_repo" in get_config().repositories
        # Removing invalid repo so other tests won't be affected by it
        del get_config().repositories["this_could_be_a_repo"]

    def test_build_main(self, build_design_yaml: Path, tmp_path: Path):
        run_cli("build", "-d", str(build_design_yaml), "-b", str(tmp_path))
        assert Path(tmp_path / "top.sv").exists()

    def test_generate_fusesoc_includes_library_dependencies_and_options(self, tmp_path: Path):
        example_dir = tmp_path / "library"
        shutil.copytree(Path(__file__).resolve().parents[2] / "examples" / "library", example_dir)
        subprocess.run(["make", "clean"], cwd=example_dir, check=True)
        subprocess.run(["make", "cores"], cwd=example_dir, check=True)

        sources = tmp_path / "additional_sources"
        sources.mkdir()
        (sources / "constraints.xdc").write_text("# constraints\n")
        run_cli(
            "generate",
            str(example_dir / "project.yaml"),
            "--verilog",
            "--fusesoc",
            "--part",
            "xc7z020clg400-3",
            "--sources",
            str(sources),
            "--target-dir",
            str(tmp_path / "build"),
        )

        core = (tmp_path / "build" / "src" / "library_example.core").read_text()
        assert "example.com:demo:producer:0.1" in core
        assert "example.com:demo:consumer:0.1" in core
        assert "constraints.xdc" in core
        assert "part: xc7z020clg400-3" in core
        subprocess.run(["make", "clean"], cwd=example_dir, check=True)

    def test_main_handle_validation_exception(self):
        with pytest.raises(SystemExit) as exc_info:
            run_cli("build", "-d", "./tests/test_cli/sample_design.yaml")
        assert exc_info.value.code == 1

    @pytest.mark.parametrize(
        ("command", "pipeline_factory"),
        [
            (("build", "-d", "tests/test_cli/sample_design.yaml"), "yaml_sv_pipeline"),
            (("specification",), "yaml_kpm_spec_pipeline"),
            (("dataflow", "-d", "tests/test_cli/sample_design.yaml"), "yaml_kpm_flow_pipeline"),
        ],
    )
    def test_pipeline_commands_return_error_status(
        self, monkeypatch: pytest.MonkeyPatch, command: tuple[str, ...], pipeline_factory: str
    ):
        class FailingPipeline:
            def run_files(self, *_args, **_kwargs):
                raise BuildException("pipeline failed")

        def create_failing_pipeline(*_args, **_kwargs):
            return FailingPipeline()

        monkeypatch.setattr(
            topwrap.cli.main.BuildPipeline,
            pipeline_factory,
            staticmethod(create_failing_pipeline),
        )

        with pytest.raises(SystemExit) as exc_info:
            run_cli(*command)

        assert exc_info.value.code == 1

    @pytest.mark.parametrize(
        ("command", "pipeline_factory", "replacement"),
        [
            (
                ("build", "-d", "tests/test_cli/sample_design.yaml"),
                "yaml_sv_pipeline",
                "generate",
            ),
        ],
    )
    def test_deprecated_commands_warn(
        self,
        monkeypatch: pytest.MonkeyPatch,
        command: tuple[str, ...],
        pipeline_factory: str,
        replacement: str,
    ):
        class NoopPipeline:
            def run_files(self, *_args, **_kwargs):
                pass

        monkeypatch.setattr(
            topwrap.cli.main.BuildPipeline,
            pipeline_factory,
            staticmethod(lambda *_args, **_kwargs: NoopPipeline()),
        )

        with pytest.warns(DeprecationWarning, match=f"'{command[0]}'.*'{replacement}'"):
            run_cli(*command)

    def test_kpm_client_returns_error_status_when_pipeline_preparation_fails(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        class FailingPipeline:
            def prepare_files(self, *_args, **_kwargs):
                raise BuildException("pipeline preparation failed")

        monkeypatch.setattr(
            topwrap.cli.main.BuildPipeline,
            "yaml_kpm_spec_pipeline",
            staticmethod(lambda *_args, **_kwargs: FailingPipeline()),
        )

        with pytest.raises(SystemExit) as exc_info:
            run_cli("kpm_client")

        assert exc_info.value.code == 1

    def create_socket_client(self, sock: socket.socket, exit: threading.Event):
        sock.listen(1)
        sock.settimeout(0.5)
        while True:
            if exit.is_set():
                return True
            try:
                connection, client_address = sock.accept()
                break
            except socket.timeout:
                pass
        logging.info(f"Client connected: {client_address}")
        connection.close()
        sock.shutdown(socket.SHUT_WR)  # Send FIN(finish) packet
        sock.close()
        return True

    def test_kpm_gui_cli(self):
        server_addr = "127.0.0.1"
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind((server_addr, 0))  # Bind to port picked by OS
        server_port = sock.getsockname()[1]
        with concurrent.futures.ThreadPoolExecutor() as executor:
            socket_exit = threading.Event()
            future = executor.submit(self.create_socket_client, sock, socket_exit)

            try:
                run_cli(
                    "gui",
                    "--server-host",
                    server_addr,
                    "--server-port",
                    str(server_port),
                    "--no-use-server",
                    "--raise-exception",
                    exit_on_error=False,
                )
            except Exception as e:
                socket_exit.set()
                raise e
            assert future.result()

    def test_kpm_run_server_returns_error_status(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(topwrap.cli.main.KPM, "run_server", staticmethod(fail_to_run_server))

        with pytest.raises(SystemExit) as exc_info:
            run_cli("kpm_run_server")

        assert exc_info.value.code == 1

    def test_gui_returns_error_status_when_server_startup_fails(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(topwrap.cli.main.KPM, "run_server", staticmethod(fail_to_run_server))

        with pytest.raises(SystemExit) as exc_info:
            run_cli(
                "gui",
            )

        assert exc_info.value.code == 1

    def test_generate_kpm_spec(self, build_yaml_files: List[Path], tmp_path: Path):
        converted = tuple(map(lambda p: str(p), build_yaml_files))
        spec_path = Path(tmp_path / "gen_kpm_spec.json")
        assert not spec_path.exists(), "Specification to generate already exists"
        run_cli("specification", *converted, "-o", str(spec_path))
        assert spec_path.exists()

    def test_generate_kpm_design(self, build_yaml_files: List[Path], tmp_path: Path):
        converted = tuple(map(lambda p: str(p), build_yaml_files))
        design_path = Path(tmp_path / "gen_kpm_design.json")
        design_build = Path(f"{self.test_data_path}data_build/design.yaml")

        assert not design_path.exists(), "Design to generate already exists"

        run_cli("dataflow", *converted, "-d", str(design_build), "-o", str(design_path))
        assert design_path.exists()

    def test_generate_writes_kpm_output_into_target_dir(
        self, build_design_yaml: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        design = build_design_yaml.resolve()
        # Run from elsewhere so that a stray relative path is visible as such.
        cwd = tmp_path / "cwd"
        cwd.mkdir()
        target = tmp_path / "out"
        monkeypatch.chdir(cwd)

        run_cli(
            "generate",
            str(design),
            "--target-dir",
            str(target),
            "--specification",
            "--diagram",
        )

        assert (target / "kpm_spec.json").exists()
        assert (target / "kpm_dataflow.json").exists()
        assert not list(cwd.glob("*.json")), "KPM output leaked into the working directory"

    def test_repo_parse_incdir(self, tmp_path: Path):
        repo_name = "repo"
        repo_path = tmp_path / repo_name
        sources_path = Path(self.test_data_path) / "data_parse" / "verilogs"
        incdir_path = Path(self.test_data_path) / "data_parse" / "hdl"
        repo_path.mkdir()
        assert not (repo_path / "cores").exists()
        run_cli(
            "--repo",
            str(repo_path),
            "repo",
            "parse",
            repo_name,
            str(sources_path),
            "+incdir+{}".format(str(incdir_path)),
        )
        assert (repo_path / "cores").exists()

    def test_repo_parse_filelist(self, tmp_path: Path):
        repo_name = "repo"
        repo_path = tmp_path / repo_name
        filelist_path = Path(self.test_data_path) / "data_parse" / "filelist.f"
        repo_path.mkdir()
        assert not (repo_path / "cores").exists()
        run_cli("--repo", str(repo_path), "repo", "parse", repo_name, "-f", str(filelist_path))
        assert (repo_path / "cores").exists()

    def test_generate_ignores_kpm_hidden_layers(
        self, getting_started_demo_yaml: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        design = getting_started_demo_yaml.resolve()
        # Run from elsewhere so that a stray relative path is visible as such.
        cwd = tmp_path / "cwd"
        cwd.mkdir()
        target = tmp_path / "out"
        monkeypatch.chdir(cwd)

        run_cli(
            "generate",
            str(design),
            "--target-dir",
            str(target),
            "--specification",
            "--diagram",
            "--hidden-layers",
            "Externals",
            "--hidden-layers",
            "Identifiers",
        )

        assert (target / "kpm_spec.json").exists()
        assert (target / "kpm_dataflow.json").exists()
        flow = read_json_file(target / "kpm_dataflow.json")

        assert len(flow["graphs"]) == 1
        graph = flow["graphs"][0]
        assert graph.get("disabledLayers", None) == ["Externals", "Identifiers"]

    @pytest.mark.parametrize(
        ("design", "should_fail", "should_fail_without_validations"),
        [
            ("empty.yaml", False, False),
            ("no_external_ports.yaml", False, False),
            ("only_id.yaml", False, False),
            ("only_subgraph.yaml", False, False),
            ("not_driven_clock.yaml", True, False),
            ("not_driven_reset.yaml", True, False),
            ("subgraph_not_driven_clock.yaml", True, False),
            ("no_manager.yaml", True, True),
            ("no_subordinate.yaml", True, False),
            ("nonexistent_clock_domain.yaml", True, False),
            ("nonexistent_reset_domain.yaml", True, False),
            ("no_clock_interconnect.yaml", True, False),
            ("no_reset_interconnect.yaml", True, False),
        ],
    )
    def test_generate_incomplete_designs(
        self,
        design: str,
        should_fail: bool,
        should_fail_without_validations: bool,
        monkeypatch: pytest.MonkeyPatch,
    ):
        # Prepare AXI cores
        monkeypatch.chdir("examples/axi_interconnect")
        subprocess.run(["make"], check=True)
        monkeypatch.undo()

        monkeypatch.chdir("tests/data/data_yaml/incomplete")
        # Reload config for the duration of this test
        monkeypatch.setattr("topwrap.config.config", ConfigManager().load())

        try:
            run_cli("generate", "--verilog", design)
            fail = False
        except SystemExit:
            fail = True
        assert should_fail == fail

        try:
            run_cli("generate", "--verilog", design, "--skip-validation")
            fail_without_validations = False
        except SystemExit:
            fail_without_validations = True
        assert should_fail_without_validations == fail_without_validations

        build = Path("build")
        # Dataflow and specification should always be generated
        run_cli("generate", "--specification", design)
        assert (build / "kpm_spec.json").exists()
        run_cli("generate", "--diagram", design)
        assert (build / "kpm_dataflow.json").exists()


class TestCleanCacheCli:
    @pytest.fixture()
    def git_cache_dir(self, tmpdir: Path, monkeypatch: pytest.MonkeyPatch):
        cache_dir = Path(tmpdir) / "git_cache"
        monkeypatch.setattr(topwrap.cli.main, "DEFAULT_GIT_CACHE_DIR", cache_dir)
        return cache_dir

    def test_clean_cache_empty(
        self,
        git_cache_dir: Path,
        caplog: pytest.LogCaptureFixture,
    ):
        with caplog.at_level(logging.INFO):
            run_cli("--log-level", "info", "clean-cache")

        assert "No 'git' cache found" in caplog.text
        assert not git_cache_dir.exists()

    def test_clean_cache_removes_all_by_default(
        self,
        git_cache_dir: Path,
        caplog: pytest.LogCaptureFixture,
    ):
        (git_cache_dir / "repo1").mkdir(parents=True)

        with caplog.at_level(logging.INFO):
            run_cli("--log-level", "info", "clean-cache")

        assert "Removed 'git' cache" in caplog.text
        assert not git_cache_dir.exists()

    def test_clean_cache_removes_only_selected_target(
        self,
        git_cache_dir: Path,
        caplog: pytest.LogCaptureFixture,
    ):
        (git_cache_dir / "repo1").mkdir(parents=True)

        with caplog.at_level(logging.INFO):
            run_cli("--log-level", "info", "clean-cache", "--target", "git")

        assert "Removed 'git' cache" in caplog.text
        assert not git_cache_dir.exists()

    def test_clean_cache_removes_all_explicitly(
        self,
        git_cache_dir: Path,
        caplog: pytest.LogCaptureFixture,
    ):
        (git_cache_dir / "repo1").mkdir(parents=True)

        with caplog.at_level(logging.INFO):
            run_cli("--log-level", "info", "clean-cache", "--target", "all")

        assert "Removed 'git' cache" in caplog.text
        assert not git_cache_dir.exists()


class TestRepoCli:
    def test_repo_with_unloadable_core_returns_error_status(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ):
        repo_path = tmp_path / "broken_repo"
        (repo_path / "cores" / "broken").mkdir(parents=True)
        (repo_path / "cores" / "broken" / "module.yaml").write_text("this: is: not: a: module\n")

        try:
            with pytest.raises(SystemExit) as exc_info:
                run_cli(
                    "--repo",
                    str(repo_path),
                    "specification",
                    "-o",
                    str(tmp_path / "spec.json"),
                )

            assert exc_info.value.code == 1
            assert "Could not load core 'broken'" in caplog.text
        finally:
            del get_config().repositories[repo_path.name]
            get_config().__dict__.pop("loaded_repos", None)

    def test_repo_parse_without_sources_returns_error_status(self, tmp_path: Path):
        repo_path = tmp_path / "repo_without_sources"
        repo_path.mkdir()

        with pytest.raises(SystemExit) as exc_info:
            run_cli("--repo", str(repo_path), "repo", "parse", repo_path.name)

        assert exc_info.value.code == 1

    def test_repo_parse_with_unknown_repository_returns_error_status(self):
        with pytest.raises(SystemExit) as exc_info:
            run_cli(
                "repo",
                "parse",
                "unknown_repository",
                "tests/test_cli/sample_design.yaml",
            )

        assert exc_info.value.code == 1

    def test_repo_init(self, tmpdir: Path):
        tmpdir = Path(tmpdir)
        path = tmpdir / "repos" / "repo_directory"

        run_cli("repo", "init", "--no-config-update", "name_repo", str(path))

        assert path.exists()
        assert list(path.iterdir()) == []

    def test_repo_init_add_to_config(self, tmpdir: Path):
        tmpdir = Path(tmpdir)

        with pytest.MonkeyPatch().context() as ctx:
            ctx.chdir(tmpdir)
            path = tmpdir / "repos" / "repo_directory"
            assert not Path("topwrap.yaml").exists()
            run_cli("repo", "init", "name_repo", str(path))
            content: str = f"repositories:\n  name_repo: {str(path.relative_to(tmpdir))}\n"
            assert Path("topwrap.yaml").read_text() == content

            path = tmpdir / "repos" / "another_repo"
            run_cli("repo", "init", "repo2", str(path))
            assert (
                Path("topwrap.yaml").read_text()
                == content + f"  repo2: {str(path.relative_to(tmpdir))}\n"
            )

    def test_repo_init_existing_dir(self, tmpdir: Path, caplog: pytest.LogCaptureFixture):
        tmpdir = Path(tmpdir)
        (tmpdir / "hello.file").write_text("I am a file")

        with pytest.raises(SystemExit) as exc_info:
            run_cli("repo", "init", "name", str(tmpdir))

        assert exc_info.value.code == 1

        for _, level, message in caplog.record_tuples:
            if level == logging.ERROR and "not empty" in message:
                break
        else:
            raise AssertionError("Repo created in a nonempty directory")

    def test_repo_parse_handle_traceback(self, tmpdir: Path, caplog: pytest.LogCaptureFixture):
        caplog.set_level(logging.ERROR)

        invalid_yaml_path = Path("tests/data/data_parse/ip_core_invalid.yaml")
        tmpdir = Path(tmpdir)
        repo_name = "repo"
        repo_path = tmpdir / repo_name
        repo_path.mkdir()

        try:
            run_cli("--repo", str(repo_path), repo_name, "parse", repo_name, str(invalid_yaml_path))
        except SystemExit:
            pass

        assert len(caplog.records) > 0

    @pytest.fixture
    def all_sources(
        self,
        sv_sources: list[Path],
        kpm_sources: list[Path],
        yaml_sources: list[Path],
    ):
        mods_in_srcs = {
            "advanced_top", "axi_dispctrl_v1_0", "BETWEEN", "char_processor", "c_mod_2",
            "DMATop", "s1_mod_2", "s1_mod_3", "s2_mod_1", "s2_mod_2", "seq_to_sci4_bridge",
            "string_sequencer", "SUB", "SUBEMPTY", "top", "SUB0", "SUBEMPTY0"
        }  # fmt: skip

        return (mods_in_srcs, sv_sources + kpm_sources + yaml_sources)

    def invoke_parse(self, repo_path: Path, *args: str) -> list[str]:
        repo_path.mkdir(parents=True)
        arg_list = ["--repo", str(repo_path), "repo", "parse", repo_path.name]
        arg_list.extend(list(args))
        run_cli(*arg_list)
        return [str(f).split("/")[7] for f in repo_path.glob("cores/**/module.yaml")]

    def test_repo_parse_minimal(self, all_sources: tuple[set[str], list[Path]], tmpdir: Path):
        mods_in_srcs, sources = all_sources

        # TODO: Remove when IPCoreYamlBackend starts supporting multiple dim bit vectors
        sources_str = set()
        for s in sources:
            if "string_sequencer" in str(s):
                continue
            sources_str.add(str(s))
        mods_in_srcs.remove("string_sequencer")

        repo_path = Path(tmpdir) / "repo_parse_norm"
        cores = self.invoke_parse(
            repo_path,
            "--exists-strategy",
            "overwrite",
            "--frontend-approach",
            "best-effort",
            *(sources_str),
        )
        assert set(cores) == mods_in_srcs

    def test_repo_parse_with_duplicate(
        self,
        all_sources: tuple[set[str], list[Path]],
        tmpdir: Path,
        caplog: pytest.LogCaptureFixture,
    ):
        _, sources = all_sources

        repo_path = Path(tmpdir) / "repo_parse_norm"
        with pytest.raises(SystemExit) as exc_info:
            self.invoke_parse(repo_path, *(str(p) for p in sources))

        assert exc_info.value.code == 1

        for _, level, message in caplog.record_tuples:
            if level == logging.ERROR and '"top" already exists' in message:
                break
        else:
            raise AssertionError("Expected resource already exists error")

        assert list(repo_path.glob("**/*")) == []

    def test_repo_parse_module_filtering(
        self,
        all_sources: tuple[set[str], list[Path]],
        tmpdir: Path,
    ):
        _, sources = all_sources
        only_mods = {"advanced_top", "SUB"}

        repo_path = Path(tmpdir) / "repo_parse_norm"
        cores = self.invoke_parse(
            repo_path,
            *chain(*(("-m", m) for m in only_mods)),
            *(str(p) for p in sources),
            *("-e", "skip"),
        )

        assert set(cores) == only_mods

    def test_repo_parse_custom_correct_frontend(
        self,
        sv_sources: list[Path],
        tmpdir: Path,
    ):
        repo_path = Path(tmpdir) / "repo_parse_norm"

        # TODO: Remove when IPCoreYamlBackend starts supporting multiple dim bit vectors
        sources = []
        for s in sv_sources:
            if "string_sequencer" in str(s):
                continue
            sources.append(s)

        cores = self.invoke_parse(
            repo_path,
            "--frontend",
            "systemverilog",
            "--frontend-approach",
            "best-effort",
            *(str(p) for p in sources),
            *("-e", "skip"),
        )

        assert cores != []

    def test_repo_parse_ipxact_iface_from_repo(self, tmpdir: Path):
        repo_path = Path(tmpdir) / "ipxact_repo"

        iface_yaml = (
            IpXactFrontend()
            .parse_files(
                [Path("examples/ir_examples/interface/ipxact/amba.com/AMBA4/axi4stream.xml")]
            )
            .interfaces[0]
        )
        ifaces_dir = repo_path / "interfaces"
        ifaces_dir.mkdir(parents=True)
        InterfaceDefinitionDescriptionBackend().represent(iface_yaml).save(
            ifaces_dir / f"{iface_yaml.id.combined()}.yaml"
        )

        get_config().__dict__.pop("loaded_repos", None)
        try:
            run_cli(
                "--repo",
                str(repo_path),
                "repo",
                "parse",
                "--exists-strategy",
                "overwrite",
                repo_path.name,
                str(
                    Path(
                        "examples/ir_examples/interface/ipxact/antmicro.com/interface"
                        "/receiver/1.0/receiver.1.0.xml"
                    )
                ),
            )
            assert (repo_path / "cores" / "receiver" / "module.yaml").exists()
        finally:
            del get_config().repositories[repo_path.name]
            get_config().__dict__.pop("loaded_repos", None)


class TestLibraryCli:
    @pytest.fixture
    def isolated_libraries(self):
        """Keep registered libraries and the VLNV index out of other tests."""
        original = dict(get_config().libraries)
        yield
        get_config().libraries.clear()
        get_config().libraries.update(original)
        clear_index_cache()

    @pytest.fixture
    def a_library(self, tmpdir: Path) -> Path:
        """A minimal on-disk library providing one module."""
        cores = Path(tmpdir) / "a_library"
        cores.mkdir(parents=True)
        (cores / "demo.yaml").write_text(
            "id: {vendor: example.com, library: demo, name: demo_core}\n"
            "signals: {in: [{name: clk}]}\n"
        )
        (cores / "demo.core").write_text(
            "CAPI=2:\n\nname : example.com:demo:demo_core\n\n"
            "filesets:\n  topwrap:\n    files:\n"
            "        - demo.yaml : { file_type : topwrapModule }\n"
        )
        return cores

    def test_add_registers_and_writes_config(
        self, tmpdir: Path, a_library: Path, isolated_libraries: None
    ):
        with pytest.MonkeyPatch().context() as ctx:
            ctx.chdir(tmpdir)
            assert not Path("topwrap.yaml").exists()

            run_cli("library", "add", "demo", str(a_library))

            assert "demo" in get_config().libraries
            assert yaml.safe_load(Path("topwrap.yaml").read_text())["libraries"] == {
                "demo": str(a_library)
            }

    def test_add_rejects_a_duplicate_name(
        self, tmpdir: Path, a_library: Path, isolated_libraries: None
    ):
        with pytest.MonkeyPatch().context() as ctx:
            ctx.chdir(tmpdir)
            run_cli("library", "add", "demo", str(a_library))
            with pytest.raises(SystemExit) as exc:
                run_cli("library", "add", "demo", str(a_library))
            assert exc.value.code == 1

    def test_add_reports_a_missing_directory(self, tmpdir: Path, isolated_libraries: None):
        with pytest.MonkeyPatch().context() as ctx:
            ctx.chdir(tmpdir)
            with pytest.raises(SystemExit) as exc:
                run_cli("library", "add", "nope", str(Path(tmpdir) / "no_such_dir"))
            assert exc.value.code == 1
            assert "nope" not in get_config().libraries
            assert not Path("topwrap.yaml").exists(), "a failed add must not write the config"

    def test_list_shows_a_registered_library_and_its_module(
        self,
        tmpdir: Path,
        a_library: Path,
        isolated_libraries: None,
        capsys: pytest.CaptureFixture[str],
    ):
        with pytest.MonkeyPatch().context() as ctx:
            ctx.chdir(tmpdir)
            run_cli("library", "add", "demo", str(a_library))
            capsys.readouterr()

            run_cli("library", "list", "modules")

            out = capsys.readouterr().out
            assert "demo" in out
            assert "example.com:demo:demo_core:0.1" in out

    def test_update_without_git_libraries_says_so(
        self,
        tmpdir: Path,
        a_library: Path,
        isolated_libraries: None,
        caplog: pytest.LogCaptureFixture,
    ):
        with pytest.MonkeyPatch().context() as ctx:
            ctx.chdir(tmpdir)
            run_cli("library", "add", "demo", str(a_library))

            with caplog.at_level(logging.INFO):
                run_cli("library", "update")

            assert "No git libraries to update." in caplog.text

    def test_update_rejects_an_unregistered_name(
        self, tmpdir: Path, a_library: Path, isolated_libraries: None
    ):
        with pytest.MonkeyPatch().context() as ctx:
            ctx.chdir(tmpdir)
            run_cli("library", "add", "demo", str(a_library))

            with pytest.raises(SystemExit) as exc:
                run_cli("library", "update", "nope")
            assert exc.value.code == 1


class TestExtractCli:
    test_data_path = "tests/data/"

    @pytest.fixture
    def build_design_yaml(self):
        return Path(self.test_data_path + "data_build/design.yaml")

    def test_extract(self, build_design_yaml: Path, tmp_path: Path):
        run_cli(
            "extract", "-d", str(build_design_yaml), "-b", str(tmp_path), "--output", "topwrapIP"
        )
        assert Path(tmp_path / "topwrapIP").exists()

    @pytest.mark.parametrize(
        ["example_dir", "example_file", "run_make"],
        [
            (Path("examples/axi_interconnect"), "design.yaml", True),
            (Path("examples/constant"), "project.yaml", False),
            (Path("examples/design_config"), "project.yaml", False),
            (Path("examples/existing_iface"), "design.yaml", True),
            (Path("examples/getting_started_demo"), "project.yaml", True),
            (Path("examples/hdmi"), "project.yaml", False),
            (Path("examples/hierarchy"), "project.yaml", False),
            (Path("examples/inout"), "project.yaml", True),
            (Path("examples/ipxact"), "design.yaml", True),
            (Path("examples/memory_map"), "project.yaml", False),
            (Path("examples/pwm"), "project.yaml", False),
            (Path("examples/user_repository"), "project.yaml", False),
        ],
    )
    def test_examples(
        self,
        example_dir: Path,
        example_file: str,
        run_make: bool,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        monkeypatch.chdir(example_dir)
        assert Path(example_file).exists()

        if run_make:
            subprocess.run(["make", "clean"], check=True)
            subprocess.run("make", check=True)

        # Reload config for the duration of this test
        monkeypatch.setattr("topwrap.config.config", ConfigManager().load())

        run_cli("extract", "-d", str(example_file), "-b", str(tmp_path), "--output", "topwrapIP")
        des_front = DesignDescriptionFrontend()
        ip_front = IPCoreDescriptionFrontend()

        orig_des, _ = des_front.parse_file(Path(example_file))
        assert orig_des is not None

        new_mod = ip_front.parse_file(tmp_path / "topwrapIP")
        assert new_mod is not None

        _compare_modules(orig_des.parent, new_mod, compare_designs=False)

        if run_make:
            subprocess.run(["make", "clean"], check=True)
