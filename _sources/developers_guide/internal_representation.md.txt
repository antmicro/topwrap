# Internal representation

Topwrap uses a custom object hierarchy, further called "internal representation" or "IR", in order to store block design and related data in memory and operate on it.

## Class diagram

```{mermaid} ../../build/ir_classes.mmd
:alt: Internal representation class diagram
:zoom:
```

## Frontend & Backend

The `Frontend` based classes converts external formats, such as SystemVerilog, YAML, KPM or IP-XACT into the IR.
Complementarily, the `Backend` based classes convert our IR into external formats, such as SystemVerilog, YAML, KPM or IP-XACT.

Separating frontends and backends lets each support new formats independently.

### API interface

```{eval-rst}
.. automodule:: topwrap.frontend.frontend
    :members:
    :show-inheritance:
    :undoc-members:
    :member-order: bysource
```

```{eval-rst}
.. automodule:: topwrap.backend.backend
    :members:
    :show-inheritance:
    :undoc-members:
    :member-order: bysource
```

## Module

`Module` represents both an existing HDL module and a module assembled by Topwrap.
Its public declarations are ports, interfaces, parameters, clocks and resets. Its internal topology is stored directly in components (`ModuleInstance` objects), connections, interconnects, clock/reset domains and memory maps.

`ModuleInstance.generator` optionally stores a `GeneratorInvocation` with its provider and options. The recipe belongs to the instance, even when instances share a module.

`Module.implementation` uses `Implementation` from `topwrap.model.misc`:

- `EXTERNAL` (the Python constructor default) represents existing HDL. Its internal topology can still be described, but HDL backends do not regenerate its body.
- `GENERATED` tells Topwrap to emit the module body from its topology. An empty generated module is valid. The implementation flag, rather than the presence of components, selects generation.

For example:

```python
from topwrap.model.misc import Identifier, Implementation
from topwrap.model.module import Module, ModuleInstance

leaf = Module(id=Identifier(name="leaf"))
top = Module(
    id=Identifier(name="top"),
    implementation=Implementation.GENERATED,
    components=[ModuleInstance(name="u", module=leaf)],
)
```

`InterfaceDefinition.implementation` uses the same enum, but defaults to `GENERATED`. Set it to `EXTERNAL` when the SystemVerilog interface definition already exists in HDL sources. Module and interface implementation policies are independent.

Module YAML defaults to `implementation: generated` when it has `structure`, otherwise to `implementation: external`. Interface YAML defaults to `implementation: generated`. Use `implementation: external` for existing HDL. Module `structure` can also describe the internals of external modules.


```{eval-rst}
.. automodule:: topwrap.model.module
    :members:
    :show-inheritance:
    :undoc-members:
    :member-order: bysource
```

## Interface

An interface's mode (`Interface.mode`) specifies its role: `MANAGER`, `SUBORDINATE`, or `UNSPECIFIED` when no role is assigned.
An interface definition uses these modes to specify signal directions and which signals are required.

```{eval-rst}
.. automodule:: topwrap.model.interface
    :members:
    :show-inheritance:
    :undoc-members:
    :member-order: bysource
```

## Interface inference

### Port selector

```{eval-rst}
.. automodule:: topwrap.model.inference.port_selector
    :members:
    :show-inheritance:
    :undoc-members:
    :member-order: bysource
```

### Inference

```{eval-rst}
.. automodule:: topwrap.model.inference.inference
    :members:
    :show-inheritance:
    :undoc-members:
    :member-order: bysource
```

## Connections

```{eval-rst}
.. automodule:: topwrap.model.connections
    :members:
    :show-inheritance:
    :undoc-members:
    :member-order: bysource
```

## HDL Types

```{eval-rst}
.. automodule:: topwrap.model.hdl_types
    :members:
    :show-inheritance:
    :undoc-members:
    :member-order: bysource
```

## Interconnects

```{eval-rst}
.. automodule:: topwrap.model.interconnect
    :members:
    :show-inheritance:
    :undoc-members:
    :member-order: bysource
```

## Miscellaneous

```{eval-rst}
.. automodule:: topwrap.model.misc
    :members:
    :show-inheritance:
    :undoc-members:
    :member-order: bysource
```

(sliced_vs_independent)=
## A note on "sliced" vs. "independent" signals

There is specific terminology used in Topwrap in the context of interface signals.
An interface is a collection of signals, each one being either `sliced` or `independent`.
A `sliced` signal exists as a plain external port in `Module.ports`, either the entire port, or some arbitrary slice of it.
It is a mapping intended to communicate to Topwrap that such a plain port actually realizes a specific signal of some defined interface.

For example, if the user had an IP core written in pure Verilog that used the AHB interface for data exchange and control, it would most likely have all AHB signals (`haddr`, `htrans`, `hresp`, etc.) present as individual external ports on it:

```verilog
module custom_core (
    input  wire [31:0] haddr,
    input  wire [1:0]  htrans,
    output wire        hresp,
    ...
);

endmodule
```

If such a core was parsed into Topwrap's internal representation, each such port would end up in `Module.ports`.
All of these ports are realizing specific signals of the AHB interface.
To store that information clearly in the IR, an `Interface` instance should be created and added to `Module.interfaces`.
During the creation of this interface instance, the `Interface.signals` field needs to be filled with the mapping of each `InterfaceSignal` from the AHB's `InterfaceDefinition` to a `ReferencedPort` referencing the plain port from `Module.ports`.
Now each backend will know that despite there being an interface instance on this module, all of its signals are in reality just plain ports and when such a module is used in a design, appropriate code will be generated to interact with these ports.

The situation in which an `InterfaceSignal` is mapped to a concrete plain port in the module, the signal is defined as `sliced`.

On the other hand, `independent` signals are not, and cannot be mapped to plain ports.
They are transparent and get automatically connected to each other just by the action of connecting two interface instances together.
This situation naturally corresponds to using the `interface` construct in SystemVerilog:

```SystemVerilog
interface AHB_intf;
    logic [31:0] haddr,
    logic [1:0]  htrans,
    logic        hresp,
    ...
endinterface

module custom_core (
    AHB_intf ahb_sub,
    ...
);

endmodule
```

In the above example, the AHB interface is now explicit in the module definition itself.
The individual signals still exist, but are enclosed in the interface instance and will get automatically connected in case two such interface instances are connected.
There is still a need to store that interface in `Module.interfaces`, but now there doesn't exist any plain port that the interface signals would map onto, thus instead of an `InterfaceSignal` mapping to a `ReferencedPort` in the IR, it's mapped to `None` instead.
With that, the backends will know that this signal is represented by the interface instance itself and generate appropriate code.

Generally, in a single IR `Interface` all signals are either `sliced` or `independent`, but a situation in which the majority of the signals are independent and a few are sliced or vice-versa is entirely possible, and should appropriately handled by a specific backend.
