# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

import pytest
import yaml
from marshmallow import ValidationError

from topwrap.backend.yaml.common.identifier_field import IdentifierField
from topwrap.backend.yaml.common.interface_schema import InterfaceDefinitionDescription
from topwrap.backend.yaml.common.module_schema import ModuleDescription
from topwrap.backend.yaml.common.structure_schema import ModulePositionDefinition
from topwrap.frontend.yaml.module import ModuleDescriptionFrontend
from topwrap.model.misc import Identifier


@pytest.mark.parametrize(
    "schema,extra",
    [
        (ModuleDescription, {}),
        (InterfaceDefinitionDescription, {"signals": {}}),
        (ModulePositionDefinition, {}),
    ],
)
@pytest.mark.parametrize("compact", [False, True])
def test_identifier_forms_are_equivalent(schema, extra, compact):
    mapping = {"vendor": "example.org", "library": "blocks", "name": "counter", "version": "1.0"}
    identifier = "example.org:blocks:counter:1.0" if compact else mapping
    document = {"id": identifier, **extra}
    parsed = schema.from_dict(document)
    assert parsed.id == Identifier(**mapping)
    assert document["id"] == identifier
    assert yaml.safe_load(parsed.to_yaml())["id"] == mapping
    assert schema.from_yaml(parsed.to_yaml()) == parsed
    with pytest.raises(ValidationError, match="id"):
        schema.from_dict(extra)


@pytest.mark.parametrize(
    "value", ["counter", "example.org:blocks:counter", "example.org::counter:1.0", "a:b:c:d:e"]
)
def test_identifier_string_requires_full_vlnv(value):
    with pytest.raises(ValidationError, match="Expected vendor:library:name:version"):
        IdentifierField().deserialize(value)


def test_nested_module_string_ids():
    module = ModuleDescriptionFrontend().parse_str("""
id: example.org:blocks:top:1.0
structure:
  ips:
    worker:
      module:
        id: example.org:blocks:counter:1.0
""")
    assert str(module.id) == "example.org:blocks:top:1.0"
    assert str(module.components[0].module.id) == "example.org:blocks:counter:1.0"
