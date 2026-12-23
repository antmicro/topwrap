# Interface inference

:::{warning}
SystemVerilog modules with parameter types are not fully supported by inference.
There is no way to override default parameter values, and as such, you must create a wrapper module that has concrete parameter values specified.
Ports with non-parameterized types are unaffected by this.

This is particularly important to keep in mind when using modules that use ports with struct types, since the types are likely realized using parameter types.
:::

## Automatic inference process

In addition to explicit interface definitions, Topwrap also supports automatically inferring interfaces from module ports based on the interface and module definitions.
This can be done when parsing SystemVerilog modules using `topwrap package` by specifying the `--inference` flag.

Inference can be performed on groups of module ports, or fields of ports with struct types.
In the latter case, it also supports ports that are one-dimensional arrays of structs, creating separate interfaces for each array element.

The inference process has two steps:
1. Finding groups.
2. Verifying and forming groups.

### Finding groups

First, Topwrap locates all groups which might form an interface.
For module ports, this is done by identifying common prefixes in port names.
For structures, all struct members (recursively including members of members) of a port are considered to be within one group, named after the port.

The inference logic accepts grouping hints, which describe which groups should be merged together, and what the resulting group should be called.
This is particularly useful in conjunction with the struct-based inference, as usually there are separate ports for the input and output signal structs, which need to be considered together to form a full interface.
For example, modules found in [`pulp-platform/axi`](https://github.com/pulp-platform/axi) have two ports for each AXI interface: `req_i/o` and `resp_o/i`, each being a struct which contains all the signals.

When specified on the command line via the `--grouping-hint` argument (which can be specified multiple times to add multiple hints), grouping hints use the following syntax: `old1,old2,...,oldN=new`.
Whitespace between names, commas, and the equal sign is ignored, and all group names must be non-empty.
For example, grouping hints arguments for `axi_cdc` would look as follows: `--grouping-hint=src_req_i,src_resp_o=src` and `--grouping-hint=dst_req_o,dst_resp_i=dst`.

### Verifying and forming groups

The second step identifies which interface definitions match each group of existing ports.
Inference groups and labels existing signals, without changing the HDL protocol.
Topwrap infers a manager or subordinate [mode](developers_guide/internal_representation.md#interface) by comparing the group's port directions with the interface definition.
If the directions do not identify a valid mode, the candidate interface is rejected.
If a particular port is used by two or more interfaces, the interfaces are ranked in order to determine which should take precedence (with the remaining interfaces being ignored).
They are ranked by the number of signals they require, then by the number of optional signals matched, and lastly by how much the given ports fill their definition.
The last criterion makes ports without burst signals become `AXI4Lite` rather than `AXI4` or `AXI3`, which also match them.
If interfaces tie, they are tried in the order of their combined `vendor_library_name_version` identifiers, regardless of the load order of their definitions.

The definitions considered during the inference process can be limited to desired interfaces using the `--inference-interface` argument.
The argument takes an interface definition name, and can be specified multiple times.
If executed, only interfaces with names matching the specified ones will be considered during inference.
For example, to only attempt to infer `AXI4` and `AHB` interfaces, the arguments could look as follows: `--inference-interface AXI4` and `--inference-interface AHB`.
