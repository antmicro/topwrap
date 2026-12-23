# Interconnect generation

Interconnects enable the connection of multiple interfaces in a many-to-many topology, as opposed to the traditional one-to-one manager-subordinate connection.
This approach facilitates data transmission between multiple IP cores over a single interface, with the interconnect serving as an middle-man.

:::{warning}
Interconnect generation is an experimental feature.

Interconnects are represented by interconnect nodes in the Topwrap GUI.
:::

Each manager can communicate with any subordinate connected to the interconnect.
Every connected subordinate must be assigned a predefined address range, allowing the interconnect to route data based on the address specified by the manager.

A typical interconnect topology diagram is shown below.


```{mermaid}
:alt: Interconnect topology diagram

%%{init: {'theme':'neutral'}}%%

flowchart TB;

m1[Manager 1] --> int[/<p style="margin: 1.5em 4em">Interconnect</p>\]
m2[Manager 2] --> int
mN[Manager 3, 4, 5 ...] --> int

%%mN@{ shape: st-rect }

int --> s1[Subordinate 1 <p style="font-size: 0.8em">Address: 0x0A</p>]
int --> s2[Subordinate 2 <p style="font-size: 0.8em">Address: 0x1A000</p>]
int --> sN[Subordinate 3, 4, 5... <p style="font-size: 0.8em">Address: 0x....</p>]

%%sN@{ shape: st-rect }
```

## Format

Configure interconnects under `structure.interconnects` in the [module description](description_files.md#structure).

For example, this connects a CPU's Wishbone manager to a memory interface. The referenced instances and their interfaces must be declared in the surrounding design.

```yaml
structure:
  interconnects:
    system_bus:
      type: Wishbone Round-Robin
      clock: clk
      reset: rst
      # An instance port can also supply either signal: [clock_source, clk_out].
      params:
        addr_width: 32
        data_width: 32
        granularity: 8
        features: []
      managers:
        cpu: [wb]
      subordinates:
        memory:
          wb:
            address: 0x00000000
            size: 0x00001000
      # Optional: memory_map: system_map
```
 - `type` \- a type of interconnect, listed in [Supported interconnect types](#supported-interconnect-types)
 - `clock` \- (optional) the clock source: an external port name or `[instance, port]`
 - `reset` \- (optional) the reset source: an external port name or `[instance, port]`
 - `params` \- a dictionary of parameters specific to the interconnect
 - `managers` \- manager interfaces, keyed by instance name. The value is a list of interface names, or a dictionary keyed by interface name with interconnect-specific manager parameters, such as the AXI `id_width`.
 - `subordinates` \- subordinate interfaces, keyed by instance name and then by interface name
   - `address` \- the base byte address of the interface
   - `size` \- the size of the address range in bytes
 - `memory_map` \- (optional) the name of a [memory map](description_files.md#memory-maps) in `structure.memory_maps` that supplies subordinate addresses and sizes

Use the enclosing module's name to refer to one of its public interfaces.

## Supported interconnect types

### `Wishbone Round-Robin`

This interconnect only supports Wishbone interfaces for managers and subordinates.
It supports multiple managers, but only one of them can drive the bus at a time (i.e. only one transaction can be happening on the bus at any given moment).
A round-robin arbiter decides which manager can currently drive the bus.

#### Parameters

##### Interconnect-wide (`params`)

- `addr_width` - bit width of the address line (addresses access `data_width`-sized chunks)
- `data_width` - bit width of the data line
- `granularity` - access granularity - the smallest unit of data transfer that the interconnect can transfer. Must be: 8, 16, 32, 64
- `features` - list of enabled optional Wishbone signals. Use `[]` for none. Can contain: `err`, `rty`, `stall`, `lock`, `cti`, `bte`

#### Known limitations

The currently known limitations are:

- only word-sized addressing is supported (in other words - consecutive addresses can only access word-sized chunks of data)
- crossing clock domains, down-converting (initiating multiple transactions on a narrow bus per one transaction on a wider bus) and up-converting are not supported

### `AXI`

This interconnect only supports AXI4 interfaces for managers and subordinates.
Uses [pulp-platform/axi](https://github.com/pulp-platform/axi) as dependency.
The SystemVerilog generator uses the installed `axi_interconnect_generator_plugin` package to generate the interconnect wrapper.

#### Parameters
- `atop` - `True` or `False`, enables or disables atomic operations

##### Manager

Use the mapping form of `managers` to supply per-interface options:

```yaml
managers:
  cpu:
    axi:
      id_width: 4
```

- `id_width` - bit width of ID signals
