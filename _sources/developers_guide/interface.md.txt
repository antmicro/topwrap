# Interface Definition

Topwrap uses [interface definition files](../description_files.md#interface-definition-files) to describe interface signals and match them to HDL ports during inference.

`InterfaceDefinitionDescription` is the dataclass schema used to load and validate YAML. `InterfaceDefinitionDescriptionFrontend` converts it to the IR `InterfaceDefinition`. The [IR class](internal_representation.md#interface) is an ordinary Python class, with an `implementation` policy indicating whether the definition is generated or already exists in HDL sources.

```{eval-rst}
.. autoclass:: topwrap.backend.yaml.common.interface_schema.InterfaceDefinitionDescription
   :members:

.. autoclass:: topwrap.frontend.yaml.interface.InterfaceDefinitionDescriptionFrontend
   :members:

.. autofunction:: topwrap.util.get_interface_by_id
```
