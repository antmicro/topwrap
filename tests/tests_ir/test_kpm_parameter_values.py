# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import pytest

from topwrap.backend.kpm.common import elab_val_to_kpm_val
from topwrap.backend.yaml.common.types import ComplexParameter
from topwrap.frontend.kpm.common import kpm_val_to_elab_val
from topwrap.model.misc import ElaboratableValue


@pytest.mark.parametrize(
    ("value", "literal"),
    [(233, "32'd233"), (0, "32'd0"), (-42, "-32'd42"), ("WIDTH+1", "32'(WIDTH+1)")],
)
def test_complex_parameter_kpm_round_trip(value, literal):
    parameter = ComplexParameter(width=32, value=value)
    original = ElaboratableValue(parameter)
    serialized = elab_val_to_kpm_val(original)
    assert serialized == original.value == literal
    assert kpm_val_to_elab_val(serialized).raw == parameter


def test_legacy_complex_parameter_kpm_value():
    value = kpm_val_to_elab_val("{'value': 'WIDTH+1', 'width': 32}")
    assert value.raw == ComplexParameter(width=32, value="WIDTH+1")


def test_negative_complex_parameter_kpm_uppercase_literal():
    assert kpm_val_to_elab_val("-16'D42").raw == ComplexParameter(width=16, value=-42)
