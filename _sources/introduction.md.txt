# Introduction to Topwrap

![Topwrap logo](img/logo.png)

Topwrap is a tool for composing hardware designs from reusable IP cores.
You can describe connections between cores in YAML or create them in a graphical editor, then generate a SystemVerilog top-level wrapper or an [IP-XACT 2022 description](getting_started.md#generating-ipxact-2022-files) of the design.
The top-level wrapper instantiates the cores, connects their ports, and exposes the design's external ports.

Topwrap can parse HDL source files to create module descriptions for use in designs.
You can share and reuse packaged cores through [libraries](libraries.md) or [user repositories](user_repositories.md), and use the Python API to construct designs programmatically.
See [Getting started](getting_started.md) for a walkthrough of the graphical and command-line workflows.

![GUI example](img/soc-diagram-anim.gif)
