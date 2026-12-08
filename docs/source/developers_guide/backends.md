# Backend

Backend is a class that transforms IR into a specific output format. There are multiple backends:
 - SystemVerilogBackend class generates SystemVerilog top files
 - KpmBackend class generates Pipeline Manager files
 - ModuleDescriptionBackend generates module-description YAML files
 - IPXACTBackend class generates IP-XACT 2022 files

## SystemVerilogBackend

SystemVerilogBackend class is used to generate a SystemVerilog top wrapper from a design.
It is the backend used by `topwrap generate`, see [Generating Verilog top files](../getting_started.md#generating-verilog-top-files).

## KpmBackend

KpmBackend class is used to generate Pipeline Manager specification and dataflow files.
It is mainly used to export a design to the GUI.
Specifications describe module IO and parameters. Dataflows preserve memory maps and generator recipes.
Clock/reset domains remain local to each graph.

Selected connections are shown as whole-port connections.
Importing these graphs raises an error. Use module YAML to retain the selections.

## YAML backends

`ModuleDescriptionBackend` writes the [module description](../description_files.md#module-description) schema. Both generated and external HDL modules can include `structure`.
External modules save `implementation: external`. Generated modules omit the default.
Set `include_structure=False` to export only the public declaration, as `topwrap extract` and HDL packaging do. `ModulePositionsBackend` writes the separate GUI positions metadata, referenced through the module's root `positions` field.

## IPXACTBackend

IPXACTBackend class is used to generate IP-XACT 2022 files from a design.
It produces `component`, `design` and `abstractionDefinition`/`busDefinition` files and relies on the `topwrap-ipxact-parser` library.
For interconnects it reuses the SystemVerilog generators, as different HDL backends may yield different IR modules.

This is the backend used by `topwrap generate --ipxact`, see [Generating IPXACT 2022 files](../getting_started.md#generating-ipxact-2022-files).
For details on the IP-XACT format and the Topwrap to IP-XACT conversion, see the [IP-XACT format](ipxact-design.md) document.

Port inversions and selected port connections are not supported by this backend.
Export raises an error rather than dropping these operations.

### UNSPECIFIED interface type

Interfaces defined in module can have MANAGER, SUBORDINATE or UNSPECIFIED types.
This types are used to select direction of port.
IPXACT 2022 don't have ability to represent UNSPECIFIED type.
When IPXACTBackend encounters UNSPECIFIED type it will log warning and proceed as if it was MANAGER type.

### Elaborating parameters

Elaboration of parameters that are present in widths of ports and interfaces is not supported.
Generated IPXACT files can contain illegal widths, it is recommended to use `sed` to change them to selected values.
