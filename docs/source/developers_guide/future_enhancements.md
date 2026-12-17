# Future planned enhancements in Topwrap

## Library of open-source cores

Topwrap can load cores from [libraries](../libraries.md), including ones hosted in git repositories.
In the future, a curated library of reusable open-source cores will be provided, allowing users to quickly put together designs from premade hardware blocks.

# Other possible improvements

## Ability to produce top-level wrappers in VHDL

Topwrap currently has a SystemVerilog backend and an [IP-XACT backend](backends.md#IPXACTBackend) for generating top-level designs.
We would also like to add the ability to produce such designs in VHDL.

## Bus management

Another feature that could be introduced is allowing users to create full-featured designs with processors by providing proper support for bus management.

This should include:

* the ability to specify the address of a peripheral device on the bus
* support for the most popular buses (AXI, TileLink, Wishbone)

This will require writing or creating bus arbiters (`round-robin`, `crossbar`) and providing a mechanism for connecting manager(s) and subordinate(s) together.
As a result, the user would be able to create complex SoCs directly in Topwrap.

Currently, only experimental support for [Wishbone round-robin and AXI interconnects](../interconnect_gen.md#supported-interconnect-types) is available.

## Parameter-dependent sets of ports and interfaces

The IR can represent parameter-dependent port widths, but does not support varying the set of ports or interfaces based on a parameter.
Supporting this would allow an IP core or hierarchy to expose different ports and interfaces for different parameter values.

## Deeper integration with other tools

Topwrap can build designs, but testing and synthesis rely on the user - they have to automate this process themselves (e.g., with makefiles).
To improve the usability of Topwrap, a potential area of improvement is to integrate tools for synthesis, simulation and co-simulation (e.g., with [Renode](https://www.renode.io)) with Topwrap, accessible through scripts.
The [Renode plugin](plugins.md#examples) already generates Renode platform descriptions from designs.
Some of these tools could be pre-packaged with Topwrap (e.g., simulation with Verilator, synthesis with Vivado).

It could also be possible to invoke these from the GUI by adding custom buttons, or through the integrated terminal.

## Provide a way to parse HDL sources from the GUI level

Another issue related to HDL parsing is that the user has to manually parse HDL sources to obtain the module description YAMLs.
These files then need to be provided as command-line parameters when launching the Topwrap GUI client application.
Therefore, we aim to provide a way of parsing HDL files directly from the GUI.
