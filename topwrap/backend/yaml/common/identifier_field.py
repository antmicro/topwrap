# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

from typing import AbstractSet, Any, Mapping, Optional, Sequence

import marshmallow
import marshmallow_dataclass

from topwrap.model.misc import Identifier


class IdentifierField(marshmallow.fields.Nested):
    """Accept VLNV strings and identifier mappings without changing serialized output."""

    def __init__(self, *, require_version: bool = True):
        super().__init__(marshmallow_dataclass.class_schema(Identifier), required=True)
        self.require_version = require_version

    def _deserialize(
        self,
        value: Any,
        attr: Optional[str],
        data: Optional[Mapping[str, Any]],
        partial: bool | Sequence[str] | AbstractSet[str] | None = None,
        **kwargs: Any,
    ):
        if isinstance(value, str):
            parts = value.split(":")
            if len(parts) not in ((4,) if self.require_version else (3, 4)) or not all(parts):
                version = ":version" if self.require_version else "[:version]"
                raise marshmallow.ValidationError(f"Expected vendor:library:name{version}")
            value = dict(zip(("vendor", "library", "name", "version"), parts, strict=False))
        return super()._deserialize(value, attr, data, partial=partial, **kwargs)
