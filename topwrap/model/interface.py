# Copyright (c) 2024-2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Iterable, Iterator, Mapping, Optional

from topwrap.model.connections import Clock, Port, PortDirection, ReferencedPort, Reset
from topwrap.model.hdl_types import ElabvalueEvaluator, Logic
from topwrap.model.misc import (
    ElaboratableValue,
    Identifier,
    Implementation,
    ModelBase,
    ObjectId,
    Parameter,
    QuerableView,
    RelationshipError,
    VariableName,
    set_parent,
)

if TYPE_CHECKING:
    from topwrap.model.module import Module


class InterfaceMode(Enum):
    MANAGER = "manager"
    SUBORDINATE = "subordinate"
    UNSPECIFIED = "unspecified"


@dataclass
class InterfaceSignalConfiguration:
    """Holds the mode-specific configuration of an interface signal"""

    #: The direction of this signal in a given ``InterfaceMode``
    direction: PortDirection

    #: Whether this signal is required or optional
    required: bool

    def reverse(self) -> InterfaceSignalConfiguration:
        """Returns a configuration with the opposite direction."""
        return InterfaceSignalConfiguration(self.direction.reverse(), self.required)


class InterfaceSignal(ModelBase):
    """
    This class represents a signal in an interface definition.
    E.g.: The ``awaddr`` signal in the AXI interface etc.
    """

    name: VariableName

    #: While automatically deducing interfaces, if an arbitrary signal's
    #: name matches this regular expression then that signal is considered
    #: as a candidate for realizing this signal definition
    regexp: re.Pattern[str]

    #: A dictionary of modes for this signal and their specific configurations
    #: E.g.: A signal that only has an ``InterfaceMode.MANAGER`` entry in this
    #: dictionary means that it's valid only on the manager's side.
    modes: dict[InterfaceMode, InterfaceSignalConfiguration]

    #: The logical type of this signal. Fulfills the same function as ``Port.type``
    type: Logic

    #: The default value for this signal, if any
    default: Optional[ElaboratableValue] = None

    #: The definition that this signal belongs to
    parent: InterfaceDefinition

    def __init__(
        self,
        *,
        name: VariableName,
        regexp: re.Pattern[str],
        type: Logic,
        default: Optional[ElaboratableValue] = None,
        modes: Mapping[InterfaceMode, InterfaceSignalConfiguration] = {},
    ) -> None:
        super().__init__()
        self.name = name
        self.regexp = regexp
        self.type = type
        self.default = default
        self.modes = {}
        self.modes.update(modes)

    def __eq__(self, value: object) -> bool:
        if isinstance(value, InterfaceSignal):
            return (
                self.name == value.name
                and self.modes == value.modes
                and self.regexp == value.regexp
            )
        return NotImplemented


class InterfaceDefinition(ModelBase):
    """This represents a definition of an entire interface/bus. E.g. AXI, AHB, Wishbone, etc."""

    id: Identifier
    _signals: list[InterfaceSignal]
    _parameters: list[Parameter]

    #: Whether native interface use requires generating its HDL definition.
    implementation: Implementation

    def __init__(
        self,
        *,
        id: Identifier,
        signals: Iterable[InterfaceSignal] = (),
        parameters: Iterable[Parameter] = (),
        implementation: Implementation = Implementation.GENERATED,
    ) -> None:
        super().__init__()
        self.id = id
        self.implementation = implementation
        self._signals = [*signals]
        self._parameters = []
        for param in parameters:
            self.add_parameter(param)

    @property
    def signals(self) -> QuerableView[InterfaceSignal]:
        """
        A list of signal definitions that make up this interface
        E.g. awaddr, araddr, wdata, rdata, etc.... in AXI
        """
        return QuerableView(self._signals)

    @property
    def parameters(self) -> QuerableView[Parameter]:
        return QuerableView(self._parameters)

    def add_signal(self, signal: InterfaceSignal):
        set_parent(signal, self)
        self._signals.append(signal)

    def add_parameter(self, parameter: Parameter):
        set_parent(parameter, self)
        self._parameters.append(parameter)

    def __eq__(self, value: object) -> bool:
        if isinstance(value, InterfaceDefinition):
            return (
                self.id == value.id
                and all(s in self.signals for s in value.signals)
                and all(s in value.signals for s in self.signals)
            )
        return NotImplemented


class Interface(ModelBase):
    """
    A realised instance of an interface that can be connected with other
    interface instances through ``InterfaceConnection``.

    The relationship between this class and ``InterfaceDefinition`` is similar to
    the relationship between ``ModuleInstance`` and ``Module`` classes.
    """

    #: Name for this interface instance
    name: VariableName

    #: The mode of this instance (e.g. manager/subordinate)
    mode: InterfaceMode

    #: The definition of the interface that this is an instance of
    definition: InterfaceDefinition

    #: Concrete parameter values for the interface that this is an instance of.
    parameters: dict[ObjectId[Parameter], ElaboratableValue]

    #: The module definition that contains this interface instance
    parent: Module

    #: Realization of signals defined in this interface.
    #: A signal can be realized either by:
    #:
    #: - Slicing an already existing external port of
    #:   the module that this instance belongs to (self.parent), in that case
    #:   the value in this dictionary is the aforementioned port reference.
    #:
    #: - Independently, meaning that whenever necessary, e.g. during
    #:   output generation by a ``Backend`` that does not support interfaces,
    #:   an arbitrarily generated port based on the ``InterfaceSignal.type``
    #:   should be generated to represent it. In that case the value in this
    #:   dictionary is ``None``.
    #:
    #: For more information about sliced and independent signals, see :ref:`sliced_vs_independent`
    #:
    #: If an entry for a specific signal that exists in the definition is not
    #: present in this dictionary, then that signal will not be realized at all.
    #: E.g. when it was configured as optional or was given a default value in
    #: ``InterfaceSignalConfiguration``.
    signals: dict[ObjectId[InterfaceSignal], Optional[ReferencedPort]]

    #: Clock signal used by this interface.
    clock: Optional[Clock]

    #: Reset signal used by this interface.
    reset: Optional[Reset]

    size: Optional[int]

    def __init__(
        self,
        name: VariableName,
        mode: InterfaceMode,
        definition: InterfaceDefinition,
        signals: dict[ObjectId[InterfaceSignal], Optional[ReferencedPort]],
        clock: Optional[Clock] = None,
        reset: Optional[Reset] = None,
        size: Optional[int] = None,
        parameters: Mapping[ObjectId[Parameter], ElaboratableValue] = {},
    ):
        super().__init__()
        self.name = name
        self.mode = mode
        self.definition = definition
        self.signals = signals
        self.clock = clock
        self.reset = reset
        self.size = size
        self.parameters = {}
        self.parameters.update(parameters)

    @property
    def independent_signals(self) -> Iterator[InterfaceSignal]:
        """
        Yields signals that are not realized by any external ports of the Module

        For more information about sliced and independent signals, see :ref:`sliced_vs_independent`
        """

        yield from (s.resolve() for s, v in self.signals.items() if v is None)

    @property
    def sliced_signals(self) -> Iterator[InterfaceSignal]:
        """
        Yields signals that are realized by external ports of the Module

        For more information about sliced and independent signals, see :ref:`sliced_vs_independent`
        """

        yield from (s.resolve() for s, v in self.signals.items() if v is not None)

    @property
    def has_independent_signals(self) -> bool:
        return next(self.independent_signals, None) is not None

    @property
    def has_sliced_signals(self) -> bool:
        return next(self.sliced_signals, None) is not None

    def flatten(self):
        """
        Transforms all independently realized signals of this interface
        into sliced signals, creating the necessary ports and adding
        them to the parent module.
        """

        # TODO: This resolves all generated ports to have constant widths, but
        # it would actually be possible to spill the necessary parameters
        # of the interface into parameters of the module.
        _, types = ElabvalueEvaluator.resolve_intf_values(self, {})

        for sig in self.independent_signals:
            if self.mode not in sig.modes:
                raise RelationshipError(
                    f"{sig.name} present in {self.name} interface instance for {self.mode},"
                    " but it's illegal according to the interface signal definition."
                )

            i = 1
            base_name = unique_name = f"{self.name}_{sig.name}"
            while self.parent.ios.find_by_name(unique_name):
                unique_name = base_name + f"__{i}"
                i += 1

            newport = Port(
                name=unique_name,
                direction=sig.modes[self.mode].direction,
                type=types[sig._id],
                default_value=sig.default,
            )

            self.parent.add_port(newport)
            self.signals[sig._id] = ReferencedPort.external(newport)
