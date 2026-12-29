# Frontend

Frontend is a class that transforms a specific format into IR. There are multiple frontends:
 - SystemVerilogFrontend class supports SystemVerilog and Verilog files
 - KpmFrontend class supports Pipeline Manager files
 - YamlFrontend class supports YAML files
 - IpXactFrontend class supports IP-XACT 2022 files

Frontends may be initialized with predefined modules and interfaces, which are used to resolve references while parsing. Parsed modules are returned in `FrontendParseOutput`, including modules whose identifiers match predefined modules.
The handling of interfaces in `FrontendParseOutput` differs between frontends: `SystemVerilogFrontend` returns parsed or reused interface definitions, `IpXactFrontend` returns interface definitions parsed from `abstractionDefinition` files, while `YamlFrontend` and `KpmFrontend` only use predefined interfaces during parsing and do not return them.
`AutomaticFrontend` preserves the behavior of the frontend it delegates to.

## Error handling

A frontend raises `FrontendParseException` when its input is malformed or invalid.
The `approach` parameter selects how errors are handled: `strict` (the default) raises on errors, while `best_effort` logs them and returns IR that may be incomplete, for example to fix it manually or to work around a false positive.
Frontends that do not support `best_effort` behave as with `strict`.

## Frontends

### SystemVerilogFrontend

The SystemVerilogFrontend class is used to parse System Verilog and Verilog files.
By default, parsed modules contain declarations only and use `Implementation.EXTERNAL`.
This returns declarations for the root and instantiated modules without recovering their internal topology.
`top_only=True` restricts collection to root declarations and is used by packaging.
Use `SystemVerilogFrontend(parse_structure=True)` to recover internal topology for YAML export and diagrams.
The modules remain external, because the original HDL supplies their bodies.
HDL packaging always uses declaration-only parsing and export.
It supports both `strict` and `best_effort` approaches.

The default `strict` approach raises `FrontendParseException` when the parser reports at least one error.
Warnings in module headers are logged, but do not cause an exception.
The `best_effort` approach does not raise `FrontendParseException` for parser errors.
Instead, it logs them and returns the IR recovered by Slang.
The returned IR may be incomplete or invalid and should be treated as a starting point for manual correction, not as a validated design.

The current diagnostic classification is:

| Input condition | `strict` | `best_effort` |
| --- | --- | --- |
| Syntax or semantic diagnostic in a module header | Raises `FrontendParseException` | Logs an error and returns recovered modules when possible |
| Missing included file (`\`include`) | Raises `FrontendParseException` | Logs an error and returns recovered modules when possible |
| Syntax error, undeclared identifier or instance of an unknown module in a module body | Raises `FrontendParseException` | Logs an error and returns recovered modules when possible |
| Diagnostics originating from macros or preprocessed locations in a header | Logs a warning and returns recovered modules when possible | Logs a warning and returns recovered modules when possible |
| Other diagnostics in a module body | Ignored by this classifier; returns recovered modules when possible | Ignored by this classifier; returns recovered modules when possible |

Instances of modules passed to the frontend in `modules` are not reported as unknown.

In particular, `best_effort` does not create a valid black-box component for an unknown module instance.
The containing module can still be returned, but its components may not contain the unresolved instance.
Similarly, syntax recovery can produce a module with missing ports or other incomplete IR.
Callers using `best_effort` should therefore validate the returned modules, ports, interfaces, designs, and connections before using or storing them.

### AutomaticFrontend

`AutomaticFrontend` forwards modules, interface definitions and positions from the frontends selected for each input format. Its `parse_structure=True` argument enables SystemVerilog hierarchy recovery. The default reads HDL declarations only.

### KpmFrontend

The KpmFrontend class is used to parse KPM-specific files.
It is mainly used for getting a design from a GUI.
Supplied module definitions provide port types, defaults and clock/reset annotations.
Renaming instances or external ports preserves their declarations.

### YamlFrontend

The `YamlFrontend` class reads the [module description](../description_files.md#module-description) schema through `ModuleDescriptionFrontend`.
The optional `implementation` field defaults to `generated` when `structure` is present, and to `external` otherwise.
`external` selects existing HDL. Both can contain `structure`.
File, library and inline instance definitions use the same schema.
Parsed GUI positions are returned in `FrontendParseOutput.positions`.

### IpXactFrontend

The IpXactFrontend class is used to parse existing IP-XACT files the same way as SystemVerilogFrontend. Not all tags defined in the 2022 specification are supported.
An RTL `componentInstantiation` selects `Implementation.EXTERNAL`, even when a hierarchical design is also provided.
A design-only component uses `Implementation.GENERATED`.
This frontend supports parsing `component`, `design` and `abstractionDefinition` root tags. Supported features are:
 - `VLNV`, `parameters`, `ports` and `busInterfaces` in `component` root tag. `views` tag is unused and only one `designConfigurationInstantiation` is supported. Only one `componentInstantiation` tag is supported.
 - `componentInstances`, `adHocConnections` and `interconnections` in `design` root tag.
 - `ports`, with support for only `logicalName`, `onTarget` and `onInitiator` in `port` in `abstractionDefinition` root tag.
