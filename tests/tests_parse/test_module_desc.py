# Copyright (c) 2024-2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import tempfile
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml
from deepdiff import DeepDiff
from marshmallow import ValidationError

from topwrap.backend.yaml.common.module_schema import (
    ModuleDescription,
    ModuleInterface,
    ModuleInterfacePorts,
    ModulePorts,
)
from topwrap.backend.yaml.common.types import ComplexParameter
from topwrap.model.interface import InterfaceMode
from topwrap.model.misc import Identifier, Implementation
from topwrap.util import get_config


@pytest.mark.parametrize(
    "reference",
    [
        "antmicro.com:topwrap-interfaces:axi4stream",
        "antmicro.com:topwrap-interfaces:axi4stream:0.1",
        {"vendor": "antmicro.com", "library": "topwrap-interfaces", "name": "axi4stream"},
    ],
)
def test_interface_type_reference(reference):
    document = {"type": reference, "mode": "subordinate"}
    interface = ModuleInterface.from_dict(document)
    assert interface.type == Identifier(
        vendor="antmicro.com", library="topwrap-interfaces", name="axi4stream"
    )
    assert document["type"] == reference
    assert ModuleInterface.from_yaml(interface.to_yaml()) == interface


@pytest.mark.parametrize("reference", ["axi4stream", "antmicro.com::axi4stream", "a:b:c:d:e"])
def test_invalid_interface_type_reference(reference):
    with pytest.raises(ValidationError, match="Expected vendor:library:name"):
        ModuleInterface.from_dict({"type": reference, "mode": "subordinate"})


class TestModuleDescription:
    @pytest.fixture
    def invalid_interface_type_core(self):
        return yaml.safe_load(
            r"""

id:
  vendor: vendor
  library: libdefault
  name: test_ip
interfaces:
    intf1:
        mode: INVALID
        type: {name: IDONTEXIST}"""
        )

    @pytest.fixture
    def invalid_interface_compliance_core(self):
        return yaml.safe_load(
            r"""
id:
  vendor: vendor
  library: libdefault
  name: test_ip
interfaces:
    i1:
        mode: subordinate
        type:
            name: axi4stream
            vendor: antmicro.com
            library: topwrap-interfaces
        signals:
            out:
                tdata: p1
                tvalid: p2
                tbubu: p3
            in:
                tready: p4"""
        )

    @pytest.fixture
    def optional_missing_interface_compliance_core(self):
        return yaml.safe_load(
            r"""
id:
  vendor: vendor
  library: libdefault
  name: test_ip
interfaces:
    i1:
        mode: subordinate
        type:
            name: axi4stream
            vendor: antmicro.com
            library: topwrap-interfaces
        signals:
            out:
                tdata: p1
                tvalid: p2
                tlast: p3
            in:
                tready: p4"""
        )

    @pytest.fixture
    def completely_invalid_core(self):
        with open("tests/data/data_parse/ip_core_invalid.yaml") as f:
            return yaml.safe_load(f)

    @pytest.fixture
    def completely_valid_core(self):
        with open("tests/data/data_parse/ip_core_valid.yaml") as f:
            return yaml.safe_load(f)

    @pytest.fixture
    def expected_output(self) -> ModuleDescription:
        return ModuleDescription.load(Path("tests/data/data_parse/axi_axil_adapter.yaml"))

    @pytest.fixture
    def clog2_expected_output(self) -> ModuleDescription:
        return ModuleDescription.load(Path("tests/data/data_parse/clog2_core.yaml"))

    @pytest.fixture
    def force_compliance(self):
        with pytest.MonkeyPatch().context() as ctx:
            ctx.setattr(get_config(), "force_interface_compliance", True)
            yield

    def test_invalid_interface_type(self, invalid_interface_type_core):
        with pytest.raises(
            ValidationError, match="'Invalid interface type: {name: IDONTEXIST}'"
        ) and pytest.raises(ValidationError, match="'Must be one of: manager,"):
            ModuleDescription.from_dict(invalid_interface_type_core)

    def test_invalid_interface_compliance(
        self, invalid_interface_compliance_core, force_compliance
    ):
        with pytest.raises(
            ValidationError,
            match='Required out port "tlast" of interface '
            '"antmicro.com_topwrap-interfaces_axi4stream" not present',
        ) and pytest.raises(
            ValidationError,
            match='Unknown out port "tbubu", not present in interface '
            '"antmicro.com_topwrap-interfaces_axi4stream_0.1"',
        ):
            ModuleDescription.from_dict(invalid_interface_compliance_core)

    def test_optional_signal_missing_compliance(
        self, optional_missing_interface_compliance_core, force_compliance
    ):
        ModuleDescription.from_dict(optional_missing_interface_compliance_core)

    def test_interface_compliance_off(self, invalid_interface_compliance_core):
        ModuleDescription.from_dict(invalid_interface_compliance_core)

    def test_example_ip_cores_are_interface_compliant(self, force_compliance):
        """The real, non-synthetic IP cores shipped with the examples must
        still load under strict interface compliance. axi_axil_adapter is
        checked at both of its independent copies, since they can drift."""
        for path in (
            "examples/hdmi/cores/axi_axil_adapter.yaml",
            "examples/pwm/cores/axi_axil_adapter.yaml",
            "examples/hdmi/cores/axi_interconnect.yaml",
            "examples/hdmi/cores/axi_protocol_converter.yaml",
            "examples/hdmi/cores/axis_async_fifo.yaml",
            "examples/hdmi/cores/axis_dwidth_converter.yaml",
        ):
            ModuleDescription.load(Path(path))

    def test_save(self, expected_output: ModuleDescription):
        with tempfile.NamedTemporaryFile(suffix=".yaml") as f:
            expected_output.save(Path(f.name))
            loaded = ModuleDescription.load(Path(f.name))
            assert DeepDiff(expected_output, loaded) == {}

    def test_invalid_syntax(self, completely_invalid_core):
        EXPECTED = {
            "id": {
                "name": ["Missing data for required field."],
                "hey": ["Unknown field."],
                "hi": ["Unknown field."],
                "hello": ["Unknown field."],
            },
            "name": ["Unknown field."],
            "signals": {
                "in": {
                    1: [
                        {"_schema": ["Not a valid string."]},
                        {"_schema": ["Length must be 3."]},
                        {"_schema": ["Length must be 5."]},
                        {"_schema": ["Invalid input type."]},
                    ],
                    2: [
                        {"_schema": ["Not a valid string."]},
                        {"_schema": ["Length must be 3."]},
                        {"_schema": ["Length must be 5."]},
                        {"_schema": ["Invalid input type."]},
                    ],
                    3: [
                        {"_schema": ["Not a valid string."]},
                        {"_schema": ["Not a valid tuple."]},
                        {"_schema": ["Not a valid tuple."]},
                        {"_schema": ["Signal requires either a port name, or a path"]},
                    ],
                },
                "inout": ["Field may not be null."],
                "outbar": ["Unknown field."],
            },
            "parameters": {
                "param": {
                    "value": [
                        {
                            "width": ["Missing data for required field."],
                            "value": ["Missing data for required field."],
                        },
                        {"_schema": ["Not a valid integer."]},
                        {"_schema": ["Not a valid string."]},
                    ]
                },
                "param2": {
                    "value": [
                        {"_schema": ["Invalid input type."]},
                        {"_schema": ["Not a valid integer."]},
                        {"_schema": ["Not a valid string."]},
                    ]
                },
                "param5": {
                    "value": [
                        {
                            "width": ["Not a valid integer."],
                            "value": [
                                {"_schema": ["Not a valid string."]},
                                {"_schema": ["Not a valid integer."]},
                            ],
                        },
                        {"_schema": ["Not a valid integer."]},
                        {"_schema": ["Not a valid string."]},
                    ]
                },
            },
            "interfaces": {
                "foo_bar_adapter": {
                    "value": {
                        "type": {"_schema": ["Invalid input type."]},
                        "mode": ["Must be one of: manager, subordinate, unspecified."],
                        "signals": {
                            "out": {
                                "ABC": {
                                    "value": [
                                        {"_schema": ["Not a valid string."]},
                                        {"_schema": ["Length must be 3."]},
                                        {"_schema": ["Length must be 5."]},
                                        {"_schema": ["Invalid input type."]},
                                    ]
                                },
                                "non": {
                                    "value": [
                                        {"_schema": ["Not a valid string."]},
                                        {"_schema": ["Length must be 3."]},
                                        {"_schema": ["Length must be 5."]},
                                        {"_schema": ["Invalid input type."]},
                                    ]
                                },
                            },
                            "barfoo": ["Unknown field."],
                            "foobar": ["Unknown field."],
                        },
                    }
                }
            },
            "invalid": ["Unknown field."],
        }

        def deep_normalize(err):
            norm = err
            if isinstance(err, ValidationError):
                norm = err.normalized_messages()
            if isinstance(norm, defaultdict):
                norm = dict(norm)
            if isinstance(norm, Mapping):
                for key in norm:
                    norm[key] = deep_normalize(norm[key])
            elif isinstance(norm, list):
                for i in range(len(norm)):
                    norm[i] = deep_normalize(norm[i])
            return norm

        try:
            ModuleDescription.from_dict(completely_invalid_core)
        except ValidationError as e:
            assert DeepDiff(deep_normalize(e), deep_normalize(EXPECTED)) == {}

    def test_valid_syntax(self, completely_valid_core, force_compliance):
        ip: ModuleDescription = ModuleDescription.from_dict(completely_valid_core)

        assert ip == ModuleDescription(
            id=Identifier(name="correct_core"),
            implementation=Implementation.EXTERNAL,
            signals=ModulePorts(
                input=[
                    "clk",
                    "rst",
                    ("leds", 10, 0),
                    ("btns", 32, 0, 15, 10),
                    ("useless", 22, 10),
                ],
                output=[],
                inout=[],
            ),
            parameters={
                "p1": 3,
                "p2": "p1+4",
                "p3": ComplexParameter(width=4, value=5),
                "p4": ComplexParameter(width=4, value="p2"),
            },
            interfaces={
                "intf1": ModuleInterface(
                    type=Identifier(name="wishbone"),
                    mode=InterfaceMode.MANAGER,
                    signals=ModuleInterfacePorts(
                        input={"ack": ("ack", 2, 0), "dat_r": ("dat_r", 31, 0)},
                        output={
                            "cyc": "cyc",
                            "stb": ("cyc", 3, 0, 1, 0),
                            "adr": ("adr", 29, 0),
                            "dat_w": ("dat_w", 31, 0),
                            "we": "we",
                            "sel": ("sel", 3, 0),
                        },
                        inout={},
                    ),
                    size=0x2F,
                )
            },
        )
