# Interconnect

This chapter is about implementing new {class}`~topwrap.model.interconnect.Interconnect`, check [Interconnect generation](../interconnect_gen.md) to read about `Interconnect` concept in Topwrap.

`Interconnect` is the base class for all interconnects.
It is generic over three types: concrete implementations choose a class for each of the following sets of parameters:

- {class}`~topwrap.model.interconnect.InterconnectParams`: settings for the whole interconnect, such as address and data widths.
- {class}`~topwrap.model.interconnect.InterconnectManagerParams`: settings for each manager interface.
- {class}`~topwrap.model.interconnect.InterconnectSubordinateParams`: settings for each subordinate interface, including its address and address-space size.

These classes describe configuration data, not three kinds of interconnect.
For example, `WishboneInterconnect` specializes `Interconnect` with `WishboneRRParams`, `WishboneRRManagerParams`, and `WishboneRRSubordinateParams`.
The interconnect stores instances of these classes in `params`, `managers`, and `subordinates`, respectively.

All new implementations of interconnect need to be placed in `topwrap/interconnects/`, and added to {const}`~topwrap.interconnects.types.INTERCONNECT_TYPES`.
Each interconnect needs to have a {class}`~topwrap.backend.generator.Generator` implemented.
Refer to [Generator](generator.md) to check how to implement one.

```{eval-rst}
.. automodule:: topwrap.model.interconnect.Interconnect
   :members:
   :private-members:
   :no-index:
```

```{eval-rst}
.. automodule:: topwrap.model.interconnect.InterconnectParams
   :members:
   :private-members:
   :no-index:
```

```{eval-rst}
.. automodule:: topwrap.model.interconnect.InterconnectSubordinateParams
   :members:
   :private-members:
   :no-index:
```

```{eval-rst}
.. automodule:: topwrap.model.interconnect.InterconnectManagerParams
   :members:
   :private-members:
   :no-index:
```

```{eval-rst}
.. automodule:: topwrap.interconnects.types.InterconnectTypeInfo
   :members:

.. autodata:: topwrap.interconnects.types.INTERCONNECT_TYPES
   :no-value:

```
