# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path

import pytest
import yaml

import topwrap.cli.main  # noqa: F401 - register CLI commands
from topwrap.cli import cli, load_interfaces_from_repos
from topwrap.cli.package import _collect_sources
from topwrap.frontend.sv.frontend import SystemVerilogFrontend
from topwrap.frontend.yaml.module import ModuleDescriptionFrontend
from topwrap.library import clear_index_cache, library_contents, module_index
from topwrap.model.misc import Implementation
from topwrap.util import get_config


def run_cli(*tokens: str):
    return cli.meta(list(tokens), result_action="return_value", exit_on_error=True)


def load_core(path: Path) -> dict:
    _, yaml_body = path.read_text().split("\n", 1)
    return yaml.safe_load(yaml_body)


def test_loaded_interfaces_are_unique_by_vlnv():
    interface_ids = [interface.id for interface in load_interfaces_from_repos()]

    assert len(interface_ids) == len(set(interface_ids))


def test_package_does_not_parse_internal_structure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    source = tmp_path / "existing.sv"
    source.write_text("""
module leaf(input logic a, output logic y);
    assign y = a;
endmodule
module top(input logic a, output logic y);
    leaf u(.a(a), .y(y));
endmodule
""")
    output = tmp_path / "package"

    def reject_structure(*args):
        pytest.fail("Packaging must not recover module internals.")

    monkeypatch.setattr(
        "topwrap.frontend.sv.module._ModuleAstParserState._init_parsing_state", reject_structure
    )
    run_cli("package", str(source), "--output", str(output))

    module = ModuleDescriptionFrontend().parse_file(output / "top.yaml")
    assert module.implementation is Implementation.EXTERNAL
    assert {port.name for port in module.ports} == {"a", "y"}
    assert not module.components and not module.connections
    assert "structure" not in yaml.safe_load((output / "top.yaml").read_text())
    assert not (output / "leaf.yaml").exists()


@pytest.mark.parametrize("approach", [None, "strict", "best-effort"])
def test_package_frontend_approach_with_unknown_module(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, approach: str | None
):
    source = tmp_path / "widget.sv"
    source.write_text(
        "module widget(input logic clk); missing_module u_missing(.clk(clk)); endmodule\n"
    )
    output = tmp_path / "package"
    args = () if approach is None else ("--frontend-approach", approach)

    if approach == "best-effort":
        run_cli("package", str(source), "--output", str(output), *args)

        module = ModuleDescriptionFrontend().parse_file(output / "widget.yaml")
        assert module.id.name == "widget"
        assert [port.name for port in module.ports] == ["clk"]
    else:
        with pytest.raises(SystemExit) as exc_info:
            run_cli("package", str(source), "--output", str(output), *args)

        assert exc_info.value.code == 1
        assert not (output / "widget.yaml").exists()

    assert "unknown module 'missing_module'" in caplog.text


@pytest.mark.parametrize("approach", ["strict", "best-effort"])
def test_package_frontend_approach_with_valid_module(tmp_path: Path, approach: str):
    source = tmp_path / "widget.sv"
    source.write_text("module widget(input logic clk); endmodule\n")
    output = tmp_path / "package"

    run_cli("package", str(source), "--output", str(output), "--frontend-approach", approach)

    module = ModuleDescriptionFrontend().parse_file(output / "widget.yaml")
    assert module.id.name == "widget"
    assert [port.name for port in module.ports] == ["clk"]


def test_package_core_preserves_include_dirs_and_defines(tmp_path: Path):
    output = tmp_path / "cores" / "widget"
    include_dir = output
    include_dir.mkdir(parents=True)
    (include_dir / "config.svh").write_text("// Package include file.\n")
    (output / "widget.core").write_text("stale generated output\n")

    source = output / "widget.sv"
    source.write_text(
        """`include "config.svh"
module widget(input logic [`WIDTH-1:0] data);
endmodule
"""
    )

    run_cli(
        "package",
        str(source),
        f"+incdir+{include_dir}",
        "+define+WIDTH=8",
        "+define+ENABLE_STATUS",
        "--lib",
        "--output",
        str(output),
    )

    core = load_core(output / "widget.core")
    rtl_files = core["filesets"]["rtl"]["files"]
    source_attrs = next(entry["widget.sv"] for entry in rtl_files if "widget.sv" in entry)
    header = next(entry for entry in rtl_files if "config.svh" in next(iter(entry)))
    header_attrs = next(iter(header.values()))

    assert "is_include_file" not in source_attrs
    assert {next(iter(entry)) for entry in rtl_files} == {"widget.sv", "config.svh"}
    assert header_attrs["is_include_file"] is True
    assert header_attrs["include_path"] == "."
    parameters = core["parameters"]
    assert parameters["WIDTH"] == {
        "datatype": "int",
        "paramtype": "vlogdefine",
        "default": 8,
    }
    assert parameters["ENABLE_STATUS"] == {
        "datatype": "bool",
        "paramtype": "vlogdefine",
        "default": True,
    }
    assert core["targets"]["default"]["parameters"] == ["WIDTH", "ENABLE_STATUS"]
    modules, _ = library_contents("packaged", str(output))
    assert modules == ["vendor:libdefault:widget:0.1"]


def test_package_core_rejects_sources_outside_output(tmp_path: Path):
    source = tmp_path / "widget.sv"
    source.write_text("module widget; endmodule\n")
    output = tmp_path / "package"

    with pytest.raises(SystemExit):
        run_cli("package", str(source), "--lib", "--output", str(output))

    assert not output.exists()


def test_package_core_copies_sources_outside_output(tmp_path: Path):
    source = tmp_path / "src" / "widget.sv"
    source.parent.mkdir()
    source.write_text('`include "config.svh"\nmodule widget(input logic data); endmodule\n')
    include_dir = tmp_path / "includes"
    include_dir.mkdir()
    (include_dir / "config.svh").write_text("// Include file.\n")
    output = tmp_path / "package"

    run_cli(
        "package",
        str(source),
        f"+incdir+{include_dir}",
        "--lib",
        "--copy",
        "--output",
        str(output),
    )

    assert (output / "widget.sv").read_text() == source.read_text()
    assert (output / "includes" / "config.svh").read_text() == (
        include_dir / "config.svh"
    ).read_text()
    rtl_files = load_core(output / "widget.core")["filesets"]["rtl"]["files"]
    rtl_files_by_name = {name: attrs for entry in rtl_files for name, attrs in entry.items()}
    source_attrs = rtl_files_by_name["widget.sv"]
    header_attrs = rtl_files_by_name["includes/config.svh"]
    assert source_attrs.get("is_include_file") is None
    assert header_attrs["is_include_file"] is True
    assert header_attrs["include_path"] == "includes"


def test_package_rejects_vlnv_name_outside_output(tmp_path: Path):
    source = tmp_path / "widget.sv"
    source.write_text("module widget; endmodule\n")
    output = tmp_path / "package"

    with pytest.raises(SystemExit):
        run_cli(
            "package",
            str(source),
            "--output",
            str(output),
            "--vlnv",
            "vendor:library:../escaped:1.0",
        )

    assert not (tmp_path / "escaped.yaml").exists()


def test_package_saves_only_new_interface_definitions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    output = tmp_path / "package"
    output.mkdir()
    source = output / "widget.sv"
    known_source = "interface known_if; logic ready; modport manager(output ready); endinterface"
    source.write_text(
        known_source
        + "\ninterface new_if; logic valid; modport manager(output valid); endinterface"
        + "\nmodule widget(new_if.manager stream); endmodule\n"
    )
    known = SystemVerilogFrontend().parse_str([known_source]).interfaces[0]
    monkeypatch.setattr("topwrap.cli.package.load_interfaces_from_repos", lambda: iter([known]))

    run_cli("package", str(source), "--lib", "--output", str(output))

    core = load_core(output / "widget.core")
    files = {
        name: attrs["file_type"]
        for entry in core["filesets"]["topwrap"]["files"]
        for name, attrs in entry.items()
    }
    assert files == {
        "widget.yaml": "topwrapModule",
        "vendor_libdefault_new_if_0.1.yaml": "topwrapInterface",
    }
    monkeypatch.setitem(get_config().libraries, "packaged", str(output))
    clear_index_cache()
    try:
        module = ModuleDescriptionFrontend().parse_file(
            module_index()["vendor:libdefault:widget:0.1"]
        )
        assert module.interfaces[0].definition.id.name == "new_if"
    finally:
        clear_index_cache()


def test_package_rejects_multiple_modules_without_top(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    source = tmp_path / "multi.sv"
    source.write_text("module alpha; endmodule\nmodule beta; endmodule\n")

    with pytest.raises(SystemExit) as exc_info:
        run_cli("package", str(source), "--output", str(tmp_path / "out"))

    assert exc_info.value.code == 1
    assert "Found 2 modules" in caplog.text
    assert "use '--top' to select one" in caplog.text


def test_package_top_selects_one_module(tmp_path: Path):
    output = tmp_path / "out"
    source = tmp_path / "multi.sv"
    source.write_text("module alpha; endmodule\nmodule beta; endmodule\n")

    run_cli("package", str(source), "--top", "beta", "--output", str(output))

    assert (output / "beta.yaml").exists()
    assert not (output / "alpha.yaml").exists()


def test_package_top_accepts_combined_identifier(tmp_path: Path):
    output = tmp_path / "out"
    source = tmp_path / "multi.sv"
    source.write_text("module alpha; endmodule\nmodule beta; endmodule\n")

    run_cli("package", str(source), "--top", "vendor_libdefault_beta_0.1", "--output", str(output))

    assert sorted(p.name for p in output.iterdir()) == ["beta.yaml"]


def test_package_top_skips_interfaces_of_other_modules(tmp_path: Path):
    output = tmp_path / "out"
    source = tmp_path / "multi.sv"
    source.write_text(
        "interface bus_if; logic valid; modport manager(output valid); endinterface\n"
        "module alpha; endmodule\n"
        "module beta(bus_if.manager bus); endmodule\n"
    )

    run_cli("package", str(source), "--top", "alpha", "--output", str(output))

    assert sorted(p.name for p in output.iterdir()) == ["alpha.yaml"]


def test_package_top_with_no_match_returns_error_status(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    source = tmp_path / "widget.sv"
    source.write_text("module widget; endmodule\n")

    with pytest.raises(SystemExit) as exc_info:
        run_cli("package", str(source), "--top", "nonexistent", "--output", str(tmp_path / "out"))

    assert exc_info.value.code == 1
    assert "No module matching '--top' (nonexistent) found" in caplog.text


def test_filelist_accepts_multiple_tokens_and_inline_comments(tmp_path: Path):
    first = tmp_path / "first.sv"
    second = tmp_path / "second.sv"
    first.touch()
    second.touch()
    filelist = tmp_path / "sources.f"
    filelist.write_text("first.sv second.sv +define+WIDTH=8 // inputs\n")

    files, _, defines = _collect_sources((), (filelist,))

    assert files == [first, second]
    assert defines == ["WIDTH=8"]


def test_filelist_cycle_is_reported(tmp_path: Path):
    filelist = tmp_path / "recursive.f"
    filelist.write_text("-f recursive.f\n")

    with pytest.raises(ValueError, match="recursive filelist reference"):
        _collect_sources((), (filelist,))
