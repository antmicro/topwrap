# Topwrap

Copyright (c) 2021-2026 [Antmicro](https://antmicro.com)

![Topwrap logo](docs/source/img/topwrap--github-readme.png)

Topwrap is a tool for composing hardware designs from reusable IP cores.
You can describe connections between cores in YAML or create them in a graphical
editor, then generate a SystemVerilog top-level wrapper or an IP-XACT 2022
description of the design. The wrapper instantiates the cores, connects their
ports, and exposes the design's external ports.

Topwrap can parse HDL source files to create module descriptions, share packaged
cores through libraries or user repositories, and construct designs
programmatically through its Python API.

![GUI example](docs/source/img/soc-diagram-anim.gif)

## Installation

On Debian Bookworm follow these steps to install the required dependencies:

```bash
apt install -y python3 python3-pip yosys npm
```
and
```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```
for `uv`. For more details see [uv installation page](https://docs.astral.sh/uv/getting-started/installation).

Once the dependencies are installed, you can install Topwrap with the following command:
```
uv tool install "topwrap @ git+https://github.com/antmicro/topwrap"
```

More detailed instructions, are available in the
[installation guide](https://antmicro.github.io/topwrap/getting_started.html#installation).

## Functionality

Topwrap offers functionality in three main areas via the following commands:

- `topwrap package` - automatically parses HDL modules and can infer interfaces
  from their ports to enable connecting them more conveniently in the design.
- `topwrap generate` - generates the top level based on a design description file.
- `topwrap gui` - spawns a [GUI](https://github.com/antmicro/kenning-pipeline-manager) for creating designs.

## Resources

Additional information, example projects, tutorials and the developer's guide
can be found in the [project documentation](https://antmicro.github.io/topwrap/introduction.html).
