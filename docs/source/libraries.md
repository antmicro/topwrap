# Libraries

A library contains [CAPI2](https://fusesoc.readthedocs.io/en/stable/ref/capi2.html) `.core` files that reference module descriptions and interface definitions.
Topwrap resolves libraries with FuseSoC.
Each library can be a local directory or a git repository.

A library is not laid out by convention: each `.core` file states which of its files Topwrap should read, and what they are.

## Registering a library

The command syntax is:

```text
topwrap library add <library_name> <uri>
```

For example:

```bash
topwrap library add my_cores ./path/to/cores
topwrap library add remote_cores https://github.com/example/cores.git
```

`<library_name>` identifies the registered library (`my_cores` and `remote_cores` in these examples).
`<uri>` specifies a local directory or a git URL.
A git URL may carry a `@<ref>` suffix to pin a branch, tag, or commit:

```bash
topwrap library add pinned https://github.com/example/cores.git@v1.2.0
```

Registering writes the entry to the `libraries:` section of `topwrap.yaml` in the current directory, and checks a git library out into a project-local `.fusesoc-cores/` directory.
Because the checkout is project-local, two projects never contend over the same clone.

To fetch the latest upstream state of the registered git libraries:

```bash
topwrap library update            # all of them
topwrap library update my_cores   # or just one
```

### Git submodules

Submodules are initialized recursively when a Git library is cloned and updated to the
commits recorded by the library when it is updated. Local directory libraries are unaffected.

### Checking Git repository origins

When reusing an existing Git library checkout, Topwrap checks that its `origin` URL matches the configured library URI. Git URL rewriting, such as an `url.<base>.insteadOf` rule used for CI authentication, can make Git report a different URL and cause this check to fail.

If the checkout is the intended repository, disable the check in `topwrap.yaml`:

```yaml
skip_library_origin_check: true
```

Origin checking is enabled by default. This option allows reusing a checkout with a different origin URL; it does not change the remote URL or bypass Git authentication.

## Inspecting libraries

```bash
topwrap library list              # registered libraries and their checkout state
topwrap library list modules      # IP modules each one provides
topwrap library list interfaces   # interface definitions each one provides
topwrap library list all          # both
```

Each of the listing commands accepts `--design <file>`, which also takes into account the libraries declared in that design's `config:` section.

## Describing library contents

A `.core` file marks each file it contributes with a `file_type`, which tells Topwrap how to read it:

- `topwrapModule` — a [module description](description_files.md#module-description), with or without `structure`
- `topwrapInterface` — an [interface definition](description_files.md#interface-definition-files)

Topwrap indexes only these description files; other files listed in a core, such as RTL sources, do not need to be present when the library is indexed.
As a current limitation, description files must already be available locally, either in the core directory or in the FuseSoC provider cache.
Topwrap does not fetch provider sources when indexing a library, so do not rely on a provider to supply these files in a fresh environment; include them in the library checkout instead.

```yaml
CAPI=2:

name : example.com:my-cores:fifo

filesets:
  topwrap:
    files:
        - module.yaml : { file_type : topwrapModule }
```

A single `.core` may contribute any number of modules and interfaces.
Files without one of these types are ignored by Topwrap.

Every module and interface definition takes its identifier from the `id:` mapping of its YAML file.
Modules with `structure` are loaded and instantiated through the same library mechanism as external HDL cores.
The `.core` name identifies the owning FuseSoC package and may differ, for example when one package provides several Topwrap modules.
Generated FuseSoC dependencies use that owning `.core` name.

## Referencing a library module

In the `structure` of a module description, `core:` identifies the module to instantiate by its VLNV from a registered library:

```yaml
structure:
  ips:
    adapter:
      core: vendor:libdefault:axi_axil_adapter:0.1
```

The reference may be partial and is matched right-aligned onto `vendor:library:name`.
These forms select the same module when unambiguous:

```yaml
core: axi_axil_adapter                 # just the name
core: libdefault:axi_axil_adapter      # library and name
core: :libdefault:axi_axil_adapter     # an empty field is a wildcard
```

Spelling out all four fields also constrains the version.
A reference that matches nothing, or more than one module, is an error that names the candidates.

Each IP instance uses exactly one of `core`, `file` or an inline `module` description.

## Declaring libraries in a design

A design can register libraries for its own parse, without touching `topwrap.yaml`:

```yaml
config:
  libraries:
    my_cores: ./cores
```

Relative paths are resolved against the design file.
Library declarations apply only to that parse operation.

## Creating a library core

`topwrap package --lib` writes a CAPI2 `.core` file next to the generated module description:

```text
cores/widget/
└── rtl/
    ├── include/
    │   └── config.svh
    └── widget.sv
```

```bash
topwrap package cores/widget/rtl/widget.sv \
  +incdir+cores/widget/rtl/include +define+WIDTH=8 \
  --vlnv example.com:widgets:widget:1.0 --lib --output cores/widget
```

This creates `widget.yaml` and `widget.core` in `cores/widget`.

By default, `--frontend-approach strict` stops packaging when the SystemVerilog parser reports an error.
Use `--frontend-approach best-effort` to generate a module description from the content the parser can recover.
Check and correct the generated YAML before adding it to a library, as it may be incomplete.

`topwrap package` packages exactly one module.
If the given sources define more than one (e.g. a file with internal submodules alongside the top), pass `--top <name>` to select it by name or by its combined `vendor_library_name_version` identifier.
Otherwise the command reports every module found and exits with an error.

Interface definitions declared by the input HDL and used by the packaged module are written as separate YAML files and, with `--lib`, listed in the generated core as `topwrapInterface`.
Topwrap saves each full interface VLNV once.
Definitions already supplied by a built-in, registered library, or user repository are referenced rather than duplicated in the new package.

Filelists supplied with `--flist` may contain source paths, `+incdir+`, `+define+`, and nested `-f` or `-F` entries.
Relative paths inside a filelist are resolved from that filelist's directory.

The generated core records source files in its RTL fileset.
Files found under `+incdir+` directories are marked as include files with their include path, while `+define+NAME` and `+define+NAME=VALUE` entries become FuseSoC `vlogdefine` parameters enabled on the default target.

With `--lib`, every source and include directory must be inside the output directory.
If they are elsewhere, pass `--copy` to copy them into it while packaging.
Source files are copied by filename, and include directories by directory name, so the generated `.core` refers to the copies.
For example:

```bash
topwrap package ../rtl/widget.sv +incdir+../rtl/include \
  --lib --copy --output cores/widget
```

Without `--copy`, Topwrap reports an error without writing the package when sources are outside output directory.
You can also choose a common parent as `--output` or move the sources beneath the package directory.
Keeping all files alongside the `.core` avoids references to files outside its directory, which FuseSoC is deprecating.
