# Getting started

The purpose of this chapter is to provide a step by step guide on how to create a simple design with Topwrap.
All the necessary files needed to follow this guide are in the [examples/getting_started_demo](https://github.com/antmicro/topwrap/tree/main/examples/getting_started_demo) directory.

Before starting, follow the [installation instructions](installation.md).

## Design overview

The created design will be visually represented in an [interactive GUI](advanced_options.md#creating-block-designs-in-the-gui), as seen below.

```{pipeline_manager}
:spec: ../build/kpm_jsons/spec_getting_started_demo.json
:graph: ../build/kpm_jsons/data_getting_started_demo.json
```

It consists of two cores: `simple_core_1` and `simple_core_2` that connect to each other, and to an external input/output.

:::{note}
Metanodes are always utilized in designs to represent external input/output ports, module hierarchy ports or constant values.
They can be found in the "Metanode" section.
:::

## Packaging Verilog sources

The `cores` directory contains two Verilog files, `simple_core_1.v` and `simple_core_2.v`.
Topwrap can automatically scan them and create the necessary module description files using `topwrap package`:

```bash
topwrap package cores/simple_core_1.v --output cores
topwrap package cores/simple_core_2.v --output cores
```

This is the most basic way of using Topwrap.
Once `topwrap package` has been executed, you can start building systems.

## Building designs in the GUI

### Creating the design

The previously parsed source files can be loaded into the GUI with:

```bash
topwrap gui cores/simple_core_1.yaml cores/simple_core_2.yaml
```

The loaded modules appear in the node browser:

```{image} img/side_bar_kpm.png
```

With these IP cores and default metanodes, you can easily create designs by dragging and connecting cores.

Connect the cores as shown in the [design overview](#design-overview).

```{image} img/getting_started_project.png
```

:::{note} You can change the name of an individual node by right clicking on it and selecting `rename`.
This is useful when creating multiple instances of the same IP core.
:::

You can save the design using the `Save graph file` option from the menu.
Doing so will create a [graph JSON format](https://antmicro.github.io/kenning-pipeline-manager/dataflow-format.html) file used by the GUI.
This file is a snapshot of the design graph in the editor and can be loaded again later.
It does not include the HDL source files.

Use `Save file` to download the design as a [module description](description_files.md#structure) YAML file.
Topwrap also saves a copy and a [positions YAML](description_files.md#positions-yaml) file in a new subdirectory where `topwrap gui` was run.
The saved module references the node positions through its `positions` field.
Topwrap loads them when you reopen the design.

### Generating Verilog in the GUI

To generate SystemVerilog from the graph, click the `Build the design` button on the top bar.
If the design passes validation, Topwrap generates a top-level wrapper that instantiates the IP cores, connects their ports, and exposes the design's external ports.
Generated files are written to the build directory (`./build` by default), relative to the directory where `topwrap gui` was run.

## Command-line flow

### Building designs from YAML

Create a [module description](description_files.md#module-description) for the top module.
Its public ports belong in `signals`.
The connected instances and their wiring belong in `structure`.
Every module, including an inline subsystem, uses this format.

In the demo, `simple_core_1.z` drives `simple_core_2.a`.
Public clock/reset and result ports are connected explicitly:

```yaml
id: vendor:libdefault:top:0.1
signals:
  in: [rst, clk]
  out: [Output_y, Output_c]
structure:
  ips:
    simple_core_1: # instance name
      file: cores/simple_core_1.yaml
    simple_core_2: # instance name
      file: cores/simple_core_2.yaml
  connections:
    ports:
      simple_core_1: # instance name
        clk: clk
        rst: rst
      simple_core_2:
        a: [simple_core_1, z]
        c: Output_c
        y: Output_y
```

The files referenced by `file` use the same schema.
Set `implementation: external` when their HDL already exists.
The top module omits `implementation` and uses `structure` to describe the wrapper Topwrap generates.

### Generating Verilog top files

To generate the top file, use `topwrap generate --verilog` and provide the design.
To do this, ensure you are in the `examples/getting_started_demo` directory and run:

```bash
topwrap generate --verilog {design_name.yaml}
```

In this instance, `{design_name.yaml}` is the design that was created and saved at the end of the previous section.
This generates a `top.sv` SystemVerilog top wrapper in the target directory (`./build/src` by default).

### Generating IPXACT 2022 files

To generate IP-XACT 2022 files from a design, use `topwrap generate --ipxact`:

```bash
topwrap generate --ipxact {design_name.yaml}
```

By default, the generated files are written to the `build/src` directory.
Change the parent directory with the `--target-dir` argument.
Use `--iface-compliance` to force interface compliance checking.

See [Backends](/developers_guide/backends.md#ipxactbackend) for details on the backend driving this command.

### Synthesis & FuseSoC

You can additionally generate a [FuseSoC core](fusesoc.md) file during `topwrap generate --verilog` to automate further synthesis and implementation by adding `--fusesoc`.
The command also accepts `--part` for the FPGA part and repeatable `--sources` directories containing additional HDL or constraint sources.

### Logging

Topwrap uses Python’s built-in `logging` module. By default, logging is configured with the `INFO` level.
The default can be changed using the `--log-level` option:

```bash
topwrap --log-level DEBUG generate --verilog {design_name.yaml}
```

## Using libraries

So far, the IP cores in this guide were referenced directly by their YAML files with `file:`.
Once you have cores that you want to reuse across multiple designs or projects, it is more convenient to register them as a library and reference them by name with `core:` instead.

A library is a directory (or git repository) of CAPI2 `.core` files, leveraging the FuseSoC package management infrastructure.
To also add those extra files, just add `--lib` to `topwrap package`:

```bash
topwrap package --lib cores/simple_core_1.v --output cores
topwrap package --lib cores/simple_core_2.v --output cores
```

This writes `simple_core_1.core` and `simple_core_2.core` next to the YAML files, which is enough to register the directory as a library:

```bash
topwrap library add mycores cores/
```

You can check what the registered library provides with:

```bash
topwrap library list all
```

With the library registered, a design can reference a module by name instead of a file path:

```yaml
structure:
  ips:
    simple_core_1:
      core: simple_core_1
    simple_core_2:
      core: simple_core_2
```

The main advantage of libraries is sharing: since a library can be a git repository, a set of cores can be published once and reused across as many projects as needed, simply by registering the same URL wherever it is needed, instead of copying files.
In the provided example, you would push the library into a repository and then use it:

```bash
topwrap library add mycores https://github.com/example/topwrap-cores.git
```

See the [Libraries](libraries.md) chapter for the full picture, including versioning and interface definitions.
