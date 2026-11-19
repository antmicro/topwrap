# Generator

{class}`~topwrap.backend.generator.Generator` creates {class}`~topwrap.model.module.ModuleInstance` objects and HDL code.
There can be a {class}`~topwrap.backend.generator.Generator` for each {class}`~topwrap.model.interconnect.Interconnect` and for each {class}`~topwrap.backend.backend.Backend`.

Each Generator needs to implement the {meth}`~topwrap.backend.generator.Generator.generate()` method that will generate interconnect code specific for used backend.
```python
generate(self, interconnect: _IT, module_instance: ModuleInstance) -> _T:
  pass
```
`_IT` is bound to `Interconnect` and is set by interconnect-specific implementation (e.g. `WishboneRRSystemVerilogGenerator`). \
`_T` isn't bound and is set by backend-specific implementation (e.g. `SystemVerilogGenerator`).

:::{note}
Backend-specific generators inheritance from Generator (e.g. {class}`~topwrap.backend.sv.generators.SystemVerilogGenerator`). \
Interconnect-specific generators inheritance from backend-specific (e.g. {class}`~topwrap.backend.sv.generators.WishboneRRSystemVerilogGenerator`).
:::

Generated HDL must use the port names returned by {meth}`~topwrap.backend.generator.Generator.get_name()`.
The default module name is `interconnect_{interconnect.name}`.
Backends may rename it to avoid collisions.
Generate HDL using `module_instance.module.id.name` so the definition and its instances agree.
{meth}`~topwrap.backend.generator.Generator.add_module_instance()` creates a `ModuleInstance` and adds it to the {class}`~topwrap.model.module.Module` containing the interconnect.
Override it when the generated HDL requires a different declaration.

:::{important}
`add_module_instance()` adds `clk` and `rst` ports by default.
Override it if `generate()` emits HDL without these ports.
:::

Backend-specific implementation can introduce new methods that the interconnect-specific class can implement or use.
Each backends need to have its own lookup list that contains `Interconnect` and is mapped to `Generator`


## How to implement a Generator
Based on example of `WishboneRRSystemVerilogGenerator`, a new SystemVerilog-based generator can be implemented as follows.
Create subclass of `SystemVerilogGenerator` and implement `generate()`.
It needs to return generated System Verilog code, the code needs to have same ports as generated `ModuleInstance`.
To make name generation less prone to errors use `get_name()` in implementation of `generate()` or override `get_name()` with your naming convention.

## Lookup maps
`SystemVerilogBackend` uses {const}`~topwrap.backend.sv.generators.verilog_generators_map` as lookup map.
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
