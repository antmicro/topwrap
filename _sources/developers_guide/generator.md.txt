# Generator

{class}`~topwrap.backend.generator.Generator` creates {class}`~topwrap.model.module.ModuleInstance` objects and HDL code.
There can be a {class}`~topwrap.backend.generator.Generator` for each {class}`~topwrap.model.interconnect.Interconnect` and for each {class}`~topwrap.backend.backend.Backend`.

Each generator implements {meth}`~topwrap.backend.generator.Generator.generate` to produce the code for one interconnect type in a backend's output format:

```python
def generate(self, interconnect: _INTERCONNECT, module_instance: ModuleInstance) -> _HDL:
    ...
```

`_INTERCONNECT` and `_HDL` are type parameters: placeholders for the interconnect class and output type used by a particular implementation.
For example, {class}`~topwrap.backend.sv.generators.SystemVerilogGenerator` inherits from `Generator` and fixes the output type to `SVFile`.
{class}`~topwrap.backend.sv.generators.WishboneRRSystemVerilogGenerator` then inherits from `SystemVerilogGenerator` and fixes the interconnect type to `WishboneInterconnect`.
Its `generate()` method therefore accepts a `WishboneInterconnect` and returns an `SVFile` containing the generated HDL.

Generated HDL must use the port names returned by {meth}`~topwrap.backend.generator.Generator.get_name()`.
The default module name is `interconnect_{interconnect.name}`.
Backends may rename it to avoid collisions.
Generate HDL using `module_instance.module.id.name` so the definition and its instances agree.

{meth}`~topwrap.backend.generator.Generator.add_module_instance` creates a `ModuleInstance`, adds it to the {class}`~topwrap.model.module.Module` containing the interconnect, and connects it to the managers and subordinates.
The instance's ports must match the generated HDL module's ports.

:::{important}
The base implementation adds and connects `clk` and `rst` ports when the interconnect has corresponding clock and reset signals assigned.
Override `add_module_instance()` if the generated HDL uses different clock/reset ports or omits them.
For example, `WishboneRRSystemVerilogGenerator` omits these ports when there is only one manager, because that interconnect uses no sequential logic.
:::

A backend-specific generator class may provide helper methods for its interconnect-specific subclasses.
The backend also needs a way to select the generator for a concrete interconnect class.
For SystemVerilog, `verilog_generators_map` maps each supported interconnect class to its generator class. For example, `WishboneInterconnect` maps to `WishboneRRSystemVerilogGenerator`.
Register a new generator in this map so the backend can find it (see [Lookup maps](#lookup-maps)).


## How to implement a Generator

Use `WishboneRRSystemVerilogGenerator` in [`topwrap/backend/sv/generators.py`](https://github.com/antmicro/topwrap/blob/main/topwrap/backend/sv/generators.py) as a reference implementation.
Create a subclass of `SystemVerilogGenerator`, and implement `generate()`.
`generate()` returns an `SVFile` whose HDL ports match those on the `ModuleInstance`.
The backend creates that instance by calling `add_module_instance()` before calling `generate()`.
The following excerpt shows the sequence used for a Wishbone interconnect:

```python
from topwrap.backend.sv.generators import WishboneRRSystemVerilogGenerator

# interconnect is an existing WishboneInterconnect attached to a Module.
generator = WishboneRRSystemVerilogGenerator()
module_instance = generator.add_module_instance(interconnect)
verilog_file = generator.generate(interconnect, module_instance)
```

Use `get_name()` to keep HDL port names consistent with the IR instance, or provide a matching implementation of `get_name()` in your subclass.

## Lookup maps

`SystemVerilogBackend` uses {const}`~topwrap.backend.sv.generators.verilog_generators_map` as a lookup map.
`IPXACTBackend` reuses the same {const}`~topwrap.backend.sv.generators.verilog_generators_map`, since different HDL backends may yield different IR modules for interconnects.

## API Reference

```{eval-rst}
.. autoclass:: topwrap.backend.generator.Generator
   :members:
   :private-members:
```

```{eval-rst}
.. autoclass:: topwrap.backend.sv.generators.SystemVerilogGenerator
   :members:
   :private-members:
```

```{eval-rst}
.. autoclass:: topwrap.backend.sv.generators.WishboneRRSystemVerilogGenerator
   :members:
   :private-members:
```

```{eval-rst}
.. autoclass:: topwrap.backend.sv.generators.AXIVerilogGenerator
   :members:
   :private-members:
```

```{eval-rst}
.. autodata:: topwrap.backend.sv.generators.verilog_generators_map
   :no-value:
```
