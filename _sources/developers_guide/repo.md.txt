# Repository

:::{deprecated} 1.0.0
User repositories and the `topwrap repo` commands are being removed. Use [libraries](libraries.md) instead, and reference their cores with `core:` in a design.
:::

Repositories are used for storing, packaging and loading different types of resources that can be used by Topwrap.

An example of the implementation of a concrete repository is the {class}`topwrap.repo.user_repo.UserRepo` class.
Its user interface is documented in [Constructing, configuring and loading repositories](../user_repositories.md).

## API reference
```{eval-rst}
.. autoclass:: topwrap.repo.resource.Resource
   :members:
   :private-members:
```
```{eval-rst}
.. autoclass:: topwrap.repo.resource.ResourceHandler
   :members:
   :private-members:
```
```{eval-rst}
.. autoclass:: topwrap.repo.repo.Repo
   :members:
   :private-members:
```
```{eval-rst}
.. autoclass:: topwrap.repo.resource.FileHandler
   :members:
   :private-members:
```
