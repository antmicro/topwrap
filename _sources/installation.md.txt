# Installing Topwrap

:::{caution}
Topwrap has been tested on Debian Bullseye and Bookworm.
While other distributions may also be compatible, Bullseye and Bookworm reflect environments where functionality has been verified.
:::

## Installation using uv

On Debian and Debian-based distributions, install required dependencies:
```bash
apt install -y python3 python3-pip yosys npm
```
Install `uv`:
```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```
For more details, see [uv's installation page](https://docs.astral.sh/uv/getting-started/installation)

Use [uv](https://docs.astral.sh/uv/) to directly install Topwrap as a user package:
```bash
uv tool install "topwrap @ git+https://github.com/antmicro/topwrap"
```

## Installation with pip

Alternatively, Topwrap can be installed using regular pip.
It may be necessary to do it in a Python virtual environment, such as [venv](https://docs.python.org/3/library/venv.html):
```bash
python3 -m venv venv
source venv/bin/activate
pip install "topwrap@git+https://github.com/antmicro/topwrap"
```

## Verifying the installation

Make sure that Topwrap was installed correctly and is available in your shell:

```bash
topwrap --help
```

This should print out the help string with Topwrap subcommands listed out.

:::{seealso}
If you want to contribute to the project, check the [Developer's setup guide](developers_guide/setup.md) for more information.
:::
