# YAML descriptions

## Module description

Topwrap uses one YAML format for module descriptions. A file describes either an IP implemented by existing HDL or a module whose body Topwrap generates from connected instances. Both map to the IR `Module` class and can be instantiated in the same way.
Filenames such as `project.yaml` and `module.yaml` use this schema.

Every module requires an `id`, preferably a full `vendor:library:name:version` string.
Identifier mappings remain accepted: `name` is required, while `vendor`, `library` and `version` default to `vendor`, `libdefault` and `"0.1"`. Its public declaration uses `signals`, `interfaces`, `parameters`, `clocks`, `resets` and `types`.
The same string form is accepted for interface-definition and positions-file IDs.
Exports currently retain the mapping form.

- `implementation: generated` makes Topwrap emit the module body. It is the default when `structure` is present.
- `implementation: external` uses existing HDL. It is the default without `structure`. An optional `structure` describes its internals without requesting HDL generation.

`structure` contains the instances and connections. Omitting it or setting it to `null` supplies no internal topology. `structure: {}` is valid.

The optional root fields `config`, `extensions` and `positions` carry build settings, plugin settings and a path to GUI positions. Relative file references and positions paths are resolved against the YAML file containing them. Libraries in `config` are scoped to the parse operation. Their relative paths are also relative to that file.

The `--design` CLI option selects the top module.

The following module description uses the built-in AXI4-Stream definition. Its interface signal mappings also declare the physical ports `valid_i`, `data_i` and `ready_o`.

```yaml
id: example.com:peripherals:stream_receiver:1.0
implementation: external

parameters:
  DATA_WIDTH: 32

signals:
  in:
    - sys_clk
    - sys_rst
  out:
    - name: data_out
      bound: [DATA_WIDTH-1, 0]
    - name: status
      type: status_t

types:
  status_t:
    members:
      - name: overflow
        type: [0, 0]
      - name: count
        type: [7, 0]

clocks:
  clk:
    signal: sys_clk
resets:
  rst:
    signal: sys_rst
    polarity: active high
    synchronous_to: clk

interfaces:
  input_stream:
    type: antmicro.com:topwrap-interfaces:axi4stream:0.1
    mode: subordinate
    clock: clk
    reset: rst
    parameters:
      TDATA_WIDTH: DATA_WIDTH
    signals:
      in:
        tvalid: valid_i
        tdata: [data_i, DATA_WIDTH-1, 0]
      out:
        tready: ready_o
```

### File format explanation

- `id` \- a full VLNV string or a mapping describing the [Identifier IR class](/developers_guide/internal_representation.md#internal-representation). Mapping fields:
  - `library` \- by default `libdefault`
  - `vendor` \- by default `vendor`
  - `name` \- name of the module or interface definition
  - `version` \- by default `0.1`
- `parameters` \- a dictionary of parameter declarations and default values. Overrides for a particular instance belong under `structure.ips.<instance>.parameters`.
- `implementation` \- optional `generated` or `external`. It defaults to `generated` when `structure` is present, otherwise to `external`.
- `signals` \- contains the names of signals used in the module ports
  - `out` \- a list of signals that are in the output direction
  - `in` \- a list of signals that are in the input direction
  - `inout` \- a list of signals that can be both input and output, similar to an `inout` port in Verilog
- `interfaces` \- a dictionary of interface instances keyed by name
  - `type` \- the interface definition as `vendor:library:name:version`. An omitted version defaults to `0.1`. An identifier mapping is also accepted. See the [Interface Definition YAML](#interface-definition-files).
  - `mode` \- `manager`, `subordinate` or `unspecified`. When generating ports, the mode is used to determine the direction of the port. `unspecified` uses the signal directions of that mode in the interface definition, which default to those of `manager`. Interface inference chooses the mode according to its inference configuration. It does not change the definition `type`.
  - `size` \- optional size for a subordinate interface referenced by `structure.memory_maps`.
  - `signals` \- mappings grouped under `in`, `out` and `inout`. Each key is a signal in the interface definition and each value describes its physical port or port selection. A `null` value realizes the signal as a native interface signal.
  - `clock` \- (optional) name of the clock input this interface is synchronous to.
  - `reset` \- (optional) name of the reset input for this interface.
  - `parameters` \- (optional) values for parameters (described in [Interface Definition YAML](#interface-definition-files)) for this interface instance
- `types` \- structure type definitions used by signals (described below in more detail)
  - `members` \- member fields of a struct type.
- `clocks` \- (optional) clock inputs keyed by name. `signal` names the port carrying the clock. See [Clock and reset inputs](#clock-and-reset-inputs).
- `resets` \- (optional) reset inputs keyed by name
  - `signal` \- the port carrying the reset
  - `polarity` \- `active high` or `active low`
  - `synchronous_to` \- the clock input this reset is synchronous to, or `null` for an asynchronous reset
- `config` \- (optional) build settings, using the keys of the [configuration file](config.md#available-config-options). Relative library paths are resolved against this YAML file.
- `positions` \- (optional) path to a [positions YAML](#positions-yaml) file with GUI node positions, relative to this YAML file.
- `extensions` \- an optional dictionary of plugin settings, keyed by plugin scope.
- `structure` \- (optional) the module's internals: instances of other IP cores (`ips`), port and interface `connections`, `interconnects`, clock and reset domains, and `memory_maps`. A generated module emits its body from it. See [Structure](#structure).

When both connected interfaces have clock inputs assigned, Topwrap checks for clock-domain mismatches.

### Signals

Each signal (for both port and interface definitions) can be specified in one of two formats.

#### Signal objects

The signal is defined by a YAML object, with the following properties:

 - `name` (optional) - the name of the signal.
 - `bound` (optional) - the bounds of the signal. The signal can be multidimensional.
 - `slice` (optional) - the bounds of the slice bit range (only applicable to signal mappings in an IP-core interface instance).
 - `default` (optional) - default value to assign to this port if nothing is connected to it, applicable only to input ports.
 - `type` (optional) - the name of the type (defined in the `types` section) used for this signal
 - `path` (optional) - the path to a field to use as the source for this signal

A signal must specify at least one of `name` or `path`. Use `name` for a port and `path` for a port selection. If both are supplied, the current parser uses `name`.

Additionally, `path` may only be specified for interface signals.
For example, a path of `some_port.some_field` describes a signal that uses a subfield of a port.
Paths can also describe slices, e.g. `some_port[31:0]` is equivalent to specifying a `name` of `some_port` and a `slice` of `[31, 0]`.
Paths can use any combination of slicing and field selection operations, e.g. `some_port[3].some_field[1].some_other_field[31:0]`.

A signal may specify `bound` or `type` (or neither for a single bit port), but not both at the same time.

Example port definitions using this format:

```yaml
signals:
    in:
        - name: foo
          bound: [31, 0]
          default: 32'hDEADBEEF
        - name: bar
          type: some_struct_t
```

Example interface signal definitions using this format:

```yaml
interfaces:
  input_stream:
    type: antmicro.com:topwrap-interfaces:axi4stream:0.1
    mode: subordinate
    signals:
      in:
        tdata:
          name: data_bus
          bound: [63, 0]
          slice: [47, 16]
        tvalid:
          path: request.valid
```

#### Signal shorthand

The signal is defined by either:

 - just a name (implied one-bit signal):

   ```yaml
   signals:
       in:
           - foo
   ```

 - an array consisting of the name and the bounds of the bit range:

   ```yaml
   signals:
       in:
           - [foo, 31, 0]
   ```

 - an array consisting of the name, the bounds of the bit range, and the bounds of the slice bit range (only applicable to signal mappings in an IP-core interface instance):

   ```yaml
   interfaces:
       stream:
           type: antmicro.com:topwrap-interfaces:axi4stream:0.1
           mode: subordinate
           signals:
               in:
                   tdata: [foo, 63, 0, 47, 16]
   ```

As an example, this is the description of ports in the `Clock Crossing` IP:

```yaml
# file: clock_crossing.yaml
id: example.com:demo:cdc_flag:1.0
signals:
    in:
        - clkA
        - A
        - clkB
    out:
        - B
```

### Types

Module YAML files may additionally describe types used by the module's ports in a dedicated section.
This is primarily intended to support modules using structure ports.

Each named type is defined in the `types` section:

```yaml

types:
  my_struct_type_t:
    ...
  my_other_type_t:
    ...
```

Each type is either:

 - a two element array describing a bit vector (incl. single bits), e.g. `[31, 0]` or `[0, 0]`
 - an object with a `members` describing a struct, described below

The members of a struct are defined in an array of field objects, each of which consists of the following properties:

 - `name` - the name of the field
 - `type` - the type definition for the field

Example struct definition describing AXI output signals:

```yaml

types:
  my_axi_req_t:
    members:
      - name: aw_valid
        type: [0, 0]
      - name: aw
        type:
          members:
            - name: addr
              type: [31, 0]
            ...
      ...
```

### Parameterization

Use parameters to define configurable port widths. Override defaults for each instance in `structure.ips.<instance>.parameters`.

```yaml
parameters:
    DATA_WIDTH: 8
    KEEP_WIDTH: (DATA_WIDTH+7)/8
    ID_WIDTH: 8
    DEST_WIDTH: 8
    USER_WIDTH: 1

interfaces:
    s_axis:
        type: antmicro.com:topwrap-interfaces:axi4stream:0.1
        mode: subordinate
        parameters:
          TID_WIDTH: ID_WIDTH
          TDATA_WIDTH: DATA_WIDTH
          TDEST_WIDTH: DEST_WIDTH
          TUSER_WIDTH: USER_WIDTH
        signals:
            in:
                tdata: s_axis_tdata
                tkeep: s_axis_tkeep
                ...
                tid: s_axis_tid
                tdest: s_axis_tdest
                tuser: s_axis_tuser
signals:
  in:
    - name: other_dat_in
      bound: [DATA_WIDTH-1, 0]
      default: 0
```

Parameter values may be integers, expression strings, `null` (no default), or objects containing `value` and `width` for explicitly sized values. For example:

```yaml
parameters:
  COUNT: 8
  LIMIT: COUNT-1
  REQUIRED_VALUE: null
  RESET_VALUE:
    value: 255
    width: 8
```

These forms are also accepted for interface parameter values and instance overrides. Use a concrete value when overriding a parameter.

### Clock and reset inputs

IPs can define clock and reset inputs, which allow for automatic connections to clock/reset domains within a design.
Each clock/reset specifies a port that is used for it.
Additionally, reset inputs specify polarity and synchronicity similarly to `structure.reset_domains`.

Example clock and reset definition:

```yaml
signals:
  in:
    - some_clock_port
    - some_other_clock_port
    - some_reset_port
    - some_other_reset_port

# Two independent clocks
clocks:
  some_clock:
    signal: some_clock_port
  some_other_clock:
    signal: some_other_clock_port

# Two resets, one synchronous, one asynchronous
resets:
  some_reset:
    signal: some_reset_port
    polarity: active high
    synchronous_to: some_other_clock
  some_other_reset:
    signal: some_other_reset_port
    polarity: active low
    synchronous_to: null
```

In both cases, the `signal` key defines which of the module's ports belongs to this clock/reset.
The `polarity` and `synchronous_to` keys are the same as the ones in `structure.reset_domains`, with one difference: in IP cores `synchronous_to` references a clock input, not a clock domain.

## Structure

`structure` is an optional field of the [module description](#module-description). It describes the module's internals:

- `ips` \- instances of referenced or inline module descriptions
- `connections`
  - `ports` \- port connections, inversions and constant assignments
  - `interfaces` \- connections between interface instances
- `interconnects` \- [interconnect generation](interconnect_gen.md) requests
- `clock_domains` \- clock sources used by instances inside the module
- `reset_domains` \- reset sources, polarity and clock-domain synchronicity
- `memory_maps` \- named address maps referenced by interconnects

Public ports and interfaces are declared at the root, using the same fields as an external HDL core.
Their types and widths are explicit. They are not inferred from internal connections.

```yaml
id: example.com:demo:wrapper:1.0
parameters:
  WIDTH: 8
signals:
  in:
    - clk
    - name: data
      bound: [WIDTH-1, 0]
  out:
    - name: result
      bound: [WIDTH-1, 0]
structure:
  ips:
    worker: # instance name
      file: cores/worker.yaml
      parameters:
        WIDTH: WIDTH
  connections:
    ports:
      worker: # instance name
        clk: clk
        data: data
        result: result
```

`parameters` at the root declares module parameters and their defaults.
`structure.ips.worker.parameters` supplies values for that particular instance, and may refer to parameters of the enclosing module.

### Instances and nested modules

Each `ips` entry is keyed by an instance name and has exactly one source:

- `file` \- a [resource path](#resource-path-syntax) to another module description
- `core` \- the full or partial VLNV of a module in a registered [library](libraries.md)
- `module` \- an inline module description using the same schema, including its own `id`
- `generate` \- a plugin generator
  - `provider` \- the generator name
  - `options` \- (optional) provider-specific settings

An entry may also contain:

- `parameters` \- (optional) parameter values for this instance, keyed by parameter name. They may refer to parameters of the enclosing module.
- `clocks` \- (optional) the clock domain for each clock input of the instance, keyed by clock name. See [Clock and reset domains](#clock-and-reset-domains).
- `resets` \- (optional) the reset domain for each reset input of the instance, keyed by reset name

Generators receive the instance name, options and the containing YAML file’s directory.
The provider must be supplied by a loaded plugin.

For example, this wrapper contains an inline leaf declaration:

```yaml
id: example.com:demo:wrapper:1.0
signals:
  in: [clk]
structure:
  ips:
    worker:
      module:
        id: example.com:demo:worker:1.0
        signals:
          in: [clk]
  connections:
    ports:
      worker:
        clk: clk
```

An inline module can itself contain `structure` and further instances. Instance names and module IDs are distinct: the dictionary key identifies the instance, while `module.id` identifies its definition.

Referencing the same file more than once shares one module definition. Instance parameters and clock/reset assignments remain independent. Recursive file references and recursive YAML aliases are rejected.

### Connections

A connection is stored under an instance and its port or interface name.
Its value is one of:

- An external port/interface name, such as `clk`.
- A pair `[instance, port_or_interface]` referencing another instance.
- For ports, an integer or `{value: expression}` for a constant or parameter expression.

Port references may select fields and constant bit ranges, for example `"request.address[7:0]"` for a public port or `[producer, "data[7:0]"]` for an instance port.

```yaml
structure:
  connections:
    ports:
      worker:
        enable: 1
        reset_vector: {value: "32'h80000000"}
        data: "data[7:0]"
        clk: "~clk"
    interfaces:
      consumer:
        bus: [producer, bus]
```

This is a structure fragment. The enclosing module must declare the referenced instances and public IO. Prefix a port reference with `~` to invert it. Quote an inverted pair, for example `"~[producer, flag]"`. Interface connections and constant assignments cannot be inverted. `{value: ...}` distinguishes an expression from an external port name, including expressions containing only an identifier.

`inout` ports use ordinary public declarations and explicit port connections.
External and instance port names need not match. Declare distinct external names when exposing several instance ports with the same name.

Unknown ports, interfaces, instances and parameter overrides are reported as errors.

### Clock and reset domains

Root `clocks` and `resets` describe the module's public clock/reset inputs.
`structure.clock_domains` and `structure.reset_domains` describe sources used to wire its internal instances. These are separate roles.

```yaml
structure:
  clock_domains:
    default:
      signal: clk
    peripheral:
      signal: [pll, peripheral_clk]
  reset_domains:
    default:
      signal: rst_n
      polarity: active low
      synchronous_to: default
  ips:
    worker:
      file: cores/worker.yaml
      clocks: {clk: peripheral}
      resets: {rst: default}
```

- `clock_domains` \- clock domains keyed by domain name
  - `signal` \- the clock source: an external port name, `[instance, port]`, or `null` for an undriven domain
- `reset_domains` \- reset domains keyed by domain name
  - `signal` \- the reset source, in the same form as for a clock domain
  - `polarity` \- `active high` or `active low`
  - `synchronous_to` \- (optional) the clock domain this reset is synchronous to. Omit it or use `null` for an asynchronous reset.

Instance clock and reset inputs not listed in `clocks` or `resets` use the domain named `default`. An input whose domain does not exist, or whose domain has `signal: null`, is left unconnected with a warning. Topwrap inserts inversion when reset polarities differ and checks domain compatibility. It does not insert clock-domain crossing or reset synchronizer hardware.

### Memory maps

A memory map assigns byte addresses to the subordinate interfaces on an interconnect.
Maps are named and defined in `structure.memory_maps`. An interconnect selects one by name with its `memory_map` field.
Each entry is keyed by an instance name and, when the instance has several interfaces, by the interface name.

```yaml
structure:
  interconnects:
    wishbone_interconnect:
      type: Wishbone Round-Robin
      memory_map: system # name of a map below
  memory_maps:
    system: # map name
      memory: # instance name
        bus: # interface of memory
          address: 0x00000000
          params:
            size: 0x1000
      registers: # instance with a single interface
        address: 0x00010000
```

- `memory_maps` \- a dictionary of memory maps keyed by map name
  - `<instance>` \- an entry for an instance in `structure.ips`. Its value is either an address entry, when the instance has a single interface, or a dictionary of address entries keyed by interface name.
- Address entry:
  - `address` \- the base byte address of the interface
  - `params` \- (optional) subordinate settings for this interface
    - `size` \- the size of the address range in bytes. Overrides the interface's default `size`.

### Saving and extracting modules

The YAML backend preserves public declarations, implementation structure, parameter overrides, domain assignments, interconnects, address maps, configuration and extensions.
Referenced module files remain references. Inline definitions remain inline.
A GUI save writes an edited nested module back to its own file. Save As instead writes edited nested modules, and the modules referencing them, to new files next to the design.
A library core, or a file whose instances were edited differently, cannot be written back. Save then offers to write new files, as Save As does.
The GUI shows the structure of an external module read-only.
GUI saves keep named memory maps separate from interconnect subordinate settings.
GUI saves may also write a positions file and reference it through root `positions`.
Generator-backed instances retain their `generate` provider and options through YAML and GUI saves, so loading the saved description runs the provider again.

`topwrap extract --design project.yaml` deliberately emits only the public declaration as an external module description. HDL packaging likewise describes the existing HDL.
These outputs use the same schema with `implementation: external` and `structure` omitted.

## Interface definition files

The purpose of the interface definition YAML file is to store information about an interface: its signals and their directions, whether they're optional, default values, etc.
The signals also contain regex patterns used for matching them up to module ports during interface inference.

Example of a (simplified) definition of the Wishbone interface:

```yaml

id: example.com:demo:wishbone:1.0

parameters:
  GRANULARITY: 8
  ADDR_WIDTH: 32
  DATA_WIDTH: 64
  TGA_WIDTH: 32
  TGD_WIDTH: 32
  TGC_WIDTH: 32

signals:
  adr:
    pattern: adr
    modes: {manager: [out, required]}
    bound: ['ADDR_WIDTH-1', '$clog2(DATA_WIDTH/GRANULARITY)']
  dat_w:
    pattern: mosi|dat_(w|mosi)
    modes: {manager: [out, required]}
    bound: ['DATA_WIDTH-1', '0']
  dat_r:
    pattern: miso|dat_(r|miso)
    modes: {manager: [in, required]}
    bound: ['DATA_WIDTH-1', '0']
  sel:
    pattern: sel
    modes: {manager: [out, required]}
    bound: ['DATA_WIDTH/8-1', '0']
  cyc:
    pattern: cyc
    modes: {manager: [out, required]}
  stb:
    pattern: stb
    modes: {manager: [out, required]}
  we:
    pattern: we
    modes: {manager: [out, required]}
  ack:
    pattern: ack
    modes: {manager: [in, required]}
  err:
    pattern: err
    modes: {manager: [in, optional]}
  rty:
    pattern: rty
    modes: {manager: [in, optional]}
  stall:
    pattern: stall
    modes: {manager: [in, optional]}
  lock:
    pattern: lock
    modes: {manager: [out, optional]}

  ...
```

File format explanation:

- `id` - identifier of the interface
- `implementation` - (optional) `external` when the SystemVerilog `interface` construct of this definition already exists in HDL sources, e.g. when the definition was parsed from them. Topwrap then only uses it and never emits it. Omit the field, or set `implementation: generated`, to let Topwrap generate the `interface` construct whenever a module uses the interface natively.
- `parameters` - dictionary of parameter names and their default values. Those can be used to allow Interfaces to have e.g. adjustable size data signals
- `signals` - dictionary of signals that this interface is comprised of; each item's key is the signal name, and the value is an object with the following keys:
  - `pattern` - the regex pattern used for matching signals to ports during interface inference
  - `modes` - a non-empty dictionary whose keys are `manager`, `subordinate` or `unspecified`. Each value specifies the direction and whether the signal is required in that mode, for example `modes: {manager: [out, required]}`
  - `default` - (optional) the value assigned to the signal if the other side does not contain the signal
  - `bound` - (optional) bounds of the signal (can be parameterized)

For each mode specification, the first value is one of `in`, `out` or `inout`, and the second value is one of `required`, `optional`.

At least one of `manager`, `subordinate` or `unspecified` must be specified inside `modes` for each signal.

If only one of `manager` or `subordinate` is specified, the other is inferred as having an opposite direction and the same optionality.
Explicitly specifying both `manager` and `subordinate` allows for specifying the same direction and/or different optionality.
If not defined, `unspecified` is inferred to be the same as `manager`.

### Interface compliance

During the [build process](getting_started.md#building-designs-with-topwrap), an optional verification of whether the interface instances used in IP cores are compliant with their respective descriptions can be enabled. The verification consists of checking in the instance if:

- all signals designated as required in the description are included.
- no additional signals beyond those defined in the description are included.

This feature is controlled by the `--iface-compliance` CLI flag or the `force_interface_compliance` key in the [configuration file](config.md#available-config-options) and is turned off by default.


## Resource path syntax

Fields specified in the YAML file as a "resource path" support extended functionality and have their own specific syntax.

This field type is used for example in a [module description](#module-description) for specifying a module description location:

```yaml
structure:
  ips:
    ip_inst_name:
      file: {resource path}
...
```

A value with no scheme is a filesystem path, resolved relative to the YAML file it appears in:

```yaml
structure:
  ips:
    ip_inst_name:
      file: ./my_directory/core.yaml
```

To reach anything else, prefix the value with a scheme:

```
SCHEME[ARG1|ARG2...]:SCHEME_PATH
```

- `SCHEME` is the scheme of this path (e.g. `get` for remote resources)
- `ARGS` are `|`-separated positional arguments for the specific scheme (e.g. the user repo name for the `repo` scheme)
  - If there are no arguments to supply you can omit the square brackets entirely
- `SCHEME_PATH` is the path to the resource interpreted by the specific scheme (e.g. the URL for the `get` scheme)

### Available schemes

- `file`
  - `SCHEME_ARGS`: None
  - `SCHEME_PATH`: A filesystem path relative from the currently edited YAML file to the resource
  - :::{deprecated} 1.0.0
    Write the path directly, without the `file:` prefix.
    :::
- `repo`
  - `SCHEME_ARGS`: Repository name
  - `SCHEME_PATH`: A name of resource
  - :::{deprecated} 1.0.0
    The user repository mechanism is being removed. Register the sources as a [library](libraries.md) and reference them with `core:` instead.
    :::
- `get`
  - `SCHEME_ARGS`: None
  - `SCHEME_PATH`: The URL address of the remote resource. Only `http(s)://` URLs are currently supported.
- `git`
  - `SCHEME_ARGS`:
    1. An optional git ref (branch, tag, or commit SHA) to check out. If omitted, the repository's default branch is used.
    2. An optional subdirectory inside the repository to use as the resolved path.
  - `SCHEME_PATH`: The URL of a git repository to clone.


:::{warning}
If a repository was injected to the config with the `--repo` CLI option, the name of such repository will be the name of the directory containing it.
:::

### Examples


```
./my_directory/file.txt
```

A path to the file on the filesystem, relative to the YAML file it is written in.

```
repo[my_repo]:res.txt
```

This loads the `res.txt` file inside the `my_repo` loaded user repository.

```
get:https://raw.githubusercontent.com/antmicro/topwrap/refs/heads/main/pyproject.toml
```

This loads the remote resource.
When necessary, it's automatically downloaded into a temporary directory.

```
git[main]:https://github.com/antmicro/topwrap.git
```

This clones the `main` branch of the given git repository into a persistent cache directory and uses it as the resource location. Omitting the `[main]` argument checks out the repository's default branch instead. A commit SHA can be used in place of a branch or tag name.

```
git[main|topwrap/builtin]:https://github.com/antmicro/topwrap.git
```

This clones the `main` branch as above, but resolves to the `topwrap/builtin` subdirectory of the repository instead of its root.

Cloned repositories are cached persistently between runs. To remove all locally cached clones, run:

```
topwrap clean-cache --target git
```

Omitting `--target` removes every cache topwrap maintains.

## Positions YAML

Positions YAML files are auxiliary files that save the positions of elements set in the GUI when saving the design to the YAML format.
These files are not meant to be edited or inspected by hand, and ought to be treated as ephemeral.

The structure of the positions file is shown below:

```yaml
modules:
- id:
    vendor: vendor
    library: libdefault
    name: my_module
    version: 0.1
  identifier: [-1000.0, -1000.0]
  components:
  - name: foo
    position: [-100.0, 200.0]
  - ...
  externals:
  - name: clk
    position: [-200.0, 200.0]
  - ...
  constants:
  - name: 32
    position: [-200.0, 200.0]
  - ...
  clock_domains:
  - ...
  reset_domains:
  - ...
  interconnects:
  - ...
  inverters:
  - source: clk
    target: [foo, clk]
    position: [-150.0, 200.0]
  - ...
```

### File format explanation

 - `modules` - list of objects describing positions of elements within modules
   - `id` - the identifier of the module this description is for
   - `identifier` - the position of the identifier node
   - `components` - list of objects describing positions of components
     - `name` - the name of the component
     - `position` - the component's position
   - `externals` - list of objects describing positions of external I/O nodes
     - entries use the same format as `components`
   - `constants` - list of objects describing positions of constant value nodes
     - entries use the same format as `components`
   - `clock_domains` - list of objects describing positions of clock domain nodes
     - entries use the same format as `components`
   - `reset_domains` - list of objects describing positions of reset domain nodes
     - entries use the same format as `components`
   - `interconnects` - list of objects describing positions of interconnect nodes
     - entries use the same format as `components`
   - `inverters` - list of objects describing positions of inverter nodes
     - `source` - the source signal of the connection with an inverter
	 - `target` - the target signal of the connection with an inverter
	 - `position` - the inverter's position


## Optional fields and validation

Topwrap allows a design to be saved in an incomplete state to facilitate the GUI workflow.
Currently the following are allowed:

 - interconnects without any manager
 - interconnects without any subordinate
 - clock and reset domains without a driving signal
 - modules with unassigned clock and reset domains

### Validation

During the processing of a design topwrap validates it for incompleteness as described above.
Any found issues are printed. If the user tries to generate SystemVerilog or IPXACT from an incomplete design,
the process will fail by default. Validation errors for `topwrap generate` can be ignored with the `--skip-validation` flag.
