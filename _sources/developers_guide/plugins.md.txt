# Plugins

Plugins are Python modules that are installed in the same environment as Topwrap.
They must define an entry point in the `topwrap.plugins` group.
The entry point is a class that inherits from {class}`~topwrap.plugin.base.BasePlugin`.
`pyproject.toml` must contain the following:

```toml
[project.entry-points."topwrap.plugins"]
<plugin-name> = "<plugin-name>.<module-path>:<PluginBase-subclass>"
```

:::{important}
Plugin support is experimental. Both the mechanism and API may change partially or completely between Topwrap versions.
:::

## Examples

The [Renode plugin](https://github.com/antmicro/topwrap-utils/tree/main/topwrap-renode-plugin) generates Renode platform descriptions (`.repl`) from Topwrap designs.
It uses metadata under `extensions` in module descriptions to map IP cores to existing Renode device models and configure their properties.
The design's memory maps supply the devices' addresses.
This lets you reuse the hardware design's configuration when setting up a platform for software testing in Renode.
The plugin requires explicit mappings to Renode models and does not translate arbitrary RTL into emulator models.

For example, the [resc-gen example](https://github.com/antmicro/topwrap-utils/tree/main/topwrap-renode-plugin/examples/resc-gen) maps a CPU and peripheral to Renode models and selects an output `.repl` file.
Its `renode_resc` settings select a peripheral analyzer for the generated `.resc` script.
The plugin also supports CPU/ELF mappings for loading software from a generated script.
The [plugin usage guide](https://github.com/antmicro/topwrap-utils/blob/main/topwrap-renode-plugin/docs/source/usage.md) explains the required mappings and build workflow.

To develop your own plugin, use this implementation as a reference for reading `BuildContext`, processing design metadata in `post_transform`, and writing artifacts in `pre_output_writing`.

## Plugin Base

By defining implementations for the various hooks defined by {class}`~topwrap.plugin.base.BasePlugin`, the plugin can modify or extend Topwrap's capabilities.
All methods are passed the current {class}`~topwrap.plugin.base.BuildContext` which contains the [internal representation](./internal_representation.md) of the design and other metadata.


```{eval-rst}
.. automodule:: topwrap.plugin.base
    :members: BasePlugin
    :show-inheritance:
    :undoc-members:
    :member-order: bysource
```

Transformations and validations declare `structure_only`. When it is true, the pipeline runs them only on modules with internal structure (`Module.has_structure`), including modules with an existing external implementation.

## Build Context

The {class}`~topwrap.plugin.base.BuildContext` exposes runtime metadata including the internal representation of the design.
It is **shared** between Topwrap and any loaded plugins.
Use the documentation on the [internal representation](./internal_representation.md) for insight into what the metadata represents.

```{eval-rst}
.. automodule:: topwrap.plugin.base
    :members: BuildContext
    :show-inheritance:
    :undoc-members:
    :member-order: bysource
```
