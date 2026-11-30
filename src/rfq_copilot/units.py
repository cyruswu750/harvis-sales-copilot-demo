"""Unit conversion for textile RFQ quantities.

Conversions are only allowed *within* a dimension. An unknown unit or a cross-dimension
conversion raises a typed :class:`UnitError` subclass; nothing is ever guessed.

Dimensions and units (canonical spellings, case-sensitive):

* linear density: ``Ne`` (English cotton count), ``Nm`` (metric count), ``tex``,
  ``denier``, ``dtex`` (``tex = 590.5 / Ne``; ``tex = 1000 / Nm``; ``denier = 9 * tex``;
  ``dtex = 10 * tex``). Ne and Nm are *indirect* systems: a higher count means a finer
  (lighter) yarn.
* force: ``N``, ``lbf`` (4.4482216 N), ``cN`` (0.01 N)
* temperature: ``degC``, ``degF``
* length: ``m``, ``yd`` (0.9144 m)
* areal weight: ``g/m2``, ``oz/yd2`` (33.906 g/m2)

Aliases (exact match, case-insensitive): ``gsm`` and ``g/m²`` -> ``g/m2``, ``°C`` -> ``degC``,
``°F`` -> ``degF``, ``oz/yd²`` -> ``oz/yd2``, ``den`` -> ``denier``.

Ply is kept separate from count: ``parse_yarn_count("40s/2")`` gives
``YarnCount(count_ne=40, ply=2)``. A bare ``"2/40"`` is ambiguous and raises
:class:`AmbiguousYarnCountError`. The nominal resultant count is only available through the
explicit :func:`nominal_resultant_count_ne`; it is never applied implicitly.

Error messages never contain the caller's input. :class:`UnknownUnitError` and
:class:`YarnCountParseError` (with its subclass :class:`AmbiguousYarnCountError`) keep the
raw input on a ``raw_input`` attribute instead, so a caller can choose to show it. That is
fine for RFQ text, which is not confidential. Callers handling sales records or invoices
must not print, log or re-raise it in a message (see ``AGENTS.md``). ``raw_input`` is not
part of ``args``, so it does not appear in ``str()``, ``repr()`` or a default traceback.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from numbers import Real
from typing import NamedTuple

__all__ = [
    "Dimension",
    "UnitError",
    "UnknownUnitError",
    "IncompatibleUnitsError",
    "InvalidValueError",
    "YarnCountParseError",
    "AmbiguousYarnCountError",
    "UNIT_ALIASES",
    "canonical_unit",
    "UNITS",
    "dimension_of",
    "convert",
    "YarnCount",
    "parse_yarn_count",
    "nominal_resultant_count_ne",
]


class Dimension(StrEnum):
    LINEAR_DENSITY = "linear_density"
    FORCE = "force"
    TEMPERATURE = "temperature"
    LENGTH = "length"
    AREAL_WEIGHT = "areal_weight"


# ---------------------------------------------------------------------------- errors


class UnitError(ValueError):
    """Base class for all unit-related errors."""


class UnknownUnitError(UnitError):
    """The unit string is not a known unit.

    The supplied value is on ``raw_input``, not in the message (see the module docstring).
    """

    def __init__(self, message: str, *, raw_input: object = None) -> None:
        super().__init__(message)
        self.raw_input = raw_input


class IncompatibleUnitsError(UnitError):
    """The two units belong to different dimensions."""


class InvalidValueError(UnitError):
    """The numeric value is not valid for the unit (non-finite, non-positive count, ...)."""


class YarnCountParseError(UnitError):
    """A yarn count string such as ``"40s/2"`` could not be parsed unambiguously.

    The supplied text is on ``raw_input``, not in the message (see the module docstring).
    """

    def __init__(self, message: str, *, raw_input: object = None) -> None:
        super().__init__(message)
        self.raw_input = raw_input


class AmbiguousYarnCountError(YarnCountParseError):
    """A bare ``"a/b"`` with no ``s`` and no ``Ne``, which reads either way round.

    ``count_first`` is the cotton-style reading (count ``a``, ply ``b``). ``ply_first`` is
    the worsted-style reading (ply ``a``, count ``b``). A reading is ``None`` if it would be
    invalid (e.g. a non-integer ply). The message does not echo the input text; the text
    is on ``raw_input``.
    """

    def __init__(
        self,
        count_first: YarnCount | None,
        ply_first: YarnCount | None,
        *,
        raw_input: object = None,
    ) -> None:
        self.count_first = count_first
        self.ply_first = ply_first
        super().__init__(
            "Ambiguous yarn count notation: a bare 'a/b' can mean count a with ply b, or "
            "ply a with count b. Write it as '40s/2' or 'Ne 40/2'.",
            raw_input=raw_input,
        )

    def __reduce__(self) -> tuple[object, ...]:
        # args holds only the message, so rebuild from the readings (keeps pickle/copy working).
        return (type(self), (self.count_first, self.ply_first), self.__dict__)

    @property
    def readings(self) -> tuple[YarnCount | None, YarnCount | None]:
        """``(count_first, ply_first)``."""
        return (self.count_first, self.ply_first)


# ---------------------------------------------------------------------------- constants

NE_TEX_CONSTANT = 590.5  # tex = 590.5 / Ne
NM_TEX_CONSTANT = 1000.0  # tex = 1000 / Nm
DENIER_PER_TEX = 9.0
DTEX_PER_TEX = 10.0
N_PER_LBF = 4.4482216
N_PER_CN = 0.01
M_PER_YD = 0.9144
GSM_PER_OZ_YD2 = 33.906
ABSOLUTE_ZERO_DEGC = -273.15


# ---------------------------------------------------------------------------- registry
#
# Each unit maps to (dimension, to_base, from_base). Base units: tex, N, degC, m, g/m2.
# Non-linear (Ne, inverse) and affine (degF) units are handled by the same mechanism.


class _Unit(NamedTuple):
    dimension: Dimension
    to_base: Callable[[float], float]
    from_base: Callable[[float], float]


def _identity(v: float) -> float:
    return v


_REGISTRY: dict[str, _Unit] = {
    # linear density, base = tex. Ne and Nm are inverse: tex = 590.5 / Ne, Ne = 590.5 / tex;
    # tex = 1000 / Nm, Nm = 1000 / tex.
    "tex": _Unit(Dimension.LINEAR_DENSITY, _identity, _identity),
    "Ne": _Unit(
        Dimension.LINEAR_DENSITY, lambda v: NE_TEX_CONSTANT / v, lambda v: NE_TEX_CONSTANT / v
    ),
    "Nm": _Unit(
        Dimension.LINEAR_DENSITY, lambda v: NM_TEX_CONSTANT / v, lambda v: NM_TEX_CONSTANT / v
    ),
    "denier": _Unit(
        Dimension.LINEAR_DENSITY, lambda v: v / DENIER_PER_TEX, lambda v: v * DENIER_PER_TEX
    ),
    "dtex": _Unit(Dimension.LINEAR_DENSITY, lambda v: v / DTEX_PER_TEX, lambda v: v * DTEX_PER_TEX),
    # force, base = N
    "N": _Unit(Dimension.FORCE, _identity, _identity),
    "lbf": _Unit(Dimension.FORCE, lambda v: v * N_PER_LBF, lambda v: v / N_PER_LBF),
    "cN": _Unit(Dimension.FORCE, lambda v: v * N_PER_CN, lambda v: v / N_PER_CN),
    # temperature, base = degC (affine)
    "degC": _Unit(Dimension.TEMPERATURE, _identity, _identity),
    "degF": _Unit(
        Dimension.TEMPERATURE, lambda v: (v - 32.0) * 5.0 / 9.0, lambda v: v * 9.0 / 5.0 + 32.0
    ),
    # length, base = m
    "m": _Unit(Dimension.LENGTH, _identity, _identity),
    "yd": _Unit(Dimension.LENGTH, lambda v: v * M_PER_YD, lambda v: v / M_PER_YD),
    # areal weight, base = g/m2
    "g/m2": _Unit(Dimension.AREAL_WEIGHT, _identity, _identity),
    "oz/yd2": _Unit(
        Dimension.AREAL_WEIGHT, lambda v: v * GSM_PER_OZ_YD2, lambda v: v / GSM_PER_OZ_YD2
    ),
}

#: Canonical unit name -> dimension.
UNITS: dict[str, Dimension] = {name: u.dimension for name, u in _REGISTRY.items()}


#: Explicit aliases -> canonical unit. Matched exactly after case-folding; no other
#: normalisation (no whitespace stripping, no partial matches).
UNIT_ALIASES: dict[str, str] = {
    "gsm": "g/m2",
    "g/m²": "g/m2",
    "°C": "degC",
    "°F": "degF",
    "oz/yd²": "oz/yd2",
    "den": "denier",
}
_ALIASES_FOLDED: dict[str, str] = {alias.casefold(): unit for alias, unit in UNIT_ALIASES.items()}


def canonical_unit(unit: str) -> str:
    """Return the canonical spelling of ``unit``.

    Canonical names match exactly (case-sensitive). Entries in :data:`UNIT_ALIASES` match
    exactly but case-insensitively. Anything else raises :class:`UnknownUnitError`.
    """
    if isinstance(unit, str):
        if unit in _REGISTRY:
            return unit
        alias = _ALIASES_FOLDED.get(unit.casefold())
        if alias is not None:
            return alias
    known = ", ".join(sorted(_REGISTRY))
    aliases = ", ".join(UNIT_ALIASES)
    # The supplied value is kept out of the message (it may come from a confidential cell)
    # and stored on the exception, so callers decide whether it may be displayed.
    got = "" if isinstance(unit, str) else f" (expected a string, got {type(unit).__name__})"
    raise UnknownUnitError(
        f"Unknown unit{got}. Known units: {known}. Aliases: {aliases}.", raw_input=unit
    )


def dimension_of(unit: str) -> Dimension:
    """Return the dimension of ``unit``. Raises :class:`UnknownUnitError` if unknown."""
    return _REGISTRY[canonical_unit(unit)].dimension


def _check_value(value: object, unit: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise InvalidValueError(f"Value must be a real number, got {type(value).__name__}.")
    v = float(value)
    if not math.isfinite(v):
        raise InvalidValueError("Value must be finite.")
    dim = _REGISTRY[unit].dimension
    if dim is Dimension.LINEAR_DENSITY and v <= 0:
        raise InvalidValueError(f"Linear density in {unit} must be > 0.")
    if dim is Dimension.TEMPERATURE and _REGISTRY[unit].to_base(v) < ABSOLUTE_ZERO_DEGC - 1e-9:
        raise InvalidValueError("Temperature is below absolute zero.")
    return v


def convert(value: float, from_unit: str, to_unit: str) -> float:
    """Convert ``value`` from ``from_unit`` to ``to_unit`` within one dimension.

    Units may be canonical names or entries of :data:`UNIT_ALIASES`.

    Raises:
        UnknownUnitError: either unit is not known.
        IncompatibleUnitsError: the units belong to different dimensions.
        InvalidValueError: the value is not a finite real number, a linear density is not
            positive, or a temperature is below absolute zero.
    """
    from_unit = canonical_unit(from_unit)
    to_unit = canonical_unit(to_unit)
    from_dim = _REGISTRY[from_unit].dimension
    to_dim = _REGISTRY[to_unit].dimension
    if from_dim is not to_dim:
        raise IncompatibleUnitsError(
            f"Cannot convert {from_unit!r} ({from_dim.value}) to {to_unit!r} ({to_dim.value})."
        )
    v = _check_value(value, from_unit)
    if from_unit == to_unit:
        return v
    return _REGISTRY[to_unit].from_base(_REGISTRY[from_unit].to_base(v))


# ---------------------------------------------------------------------------- yarn counts


@dataclass(frozen=True)
class YarnCount:
    """A cotton-system yarn count with ply kept as a separate field.

    ``count_ne`` is the count of the *single* (component) yarn, as written in the spec;
    ``ply`` is the number of singles twisted together (1 for a single yarn).
    """

    count_ne: float
    ply: int = 1

    def __post_init__(self) -> None:
        if isinstance(self.count_ne, bool) or not isinstance(self.count_ne, Real):
            raise InvalidValueError("count_ne must be a real number.")
        if not math.isfinite(self.count_ne) or self.count_ne <= 0:
            raise InvalidValueError("count_ne must be a finite number > 0.")
        if isinstance(self.ply, bool) or not isinstance(self.ply, int) or self.ply < 1:
            raise InvalidValueError("ply must be an integer >= 1.")


# Accepted: "40s", "40", "Ne 40", "40s/2", "Ne 40/2". A ply needs an explicit marker
# ("s" after the count, or an "Ne" prefix); a bare "a/b" is ambiguous (count/ply in the
# cotton system, ply/count in the worsted system) and raises AmbiguousYarnCountError.
_NUMBER = r"\d+(?:\.\d+)?"
_YARN_COUNT_RE = re.compile(
    rf"""^\s*
        (?P<ne>Ne\s*)?
        (?P<count>{_NUMBER})
        \s*(?P<s>[sS])?\s*
        (?:/\s*(?P<ply>{_NUMBER})\s*)?
        $""",
    re.VERBOSE,
)


def _reading(count_text: str, ply_text: str) -> YarnCount | None:
    """Build a YarnCount from text, or None if that combination is invalid."""
    if "." in ply_text:
        return None
    try:
        return YarnCount(count_ne=float(count_text), ply=int(ply_text))
    except InvalidValueError:
        return None


def parse_yarn_count(text: str) -> YarnCount:
    """Parse a cotton-count string such as ``"40s/2"`` into ``YarnCount(40, 2)``.

    Accepted forms: ``"40s"``, ``"40S"``, ``"40"``, ``"20.5s"``, ``"Ne 40"``, ``"40s/2"``,
    ``"40S/2"``, ``"Ne 40/2"``. A bare ``"a/b"`` (no ``s``, no ``Ne``) raises
    :class:`AmbiguousYarnCountError` carrying both readings. Anything else raises
    :class:`YarnCountParseError`. The ply is *not* applied to the count.
    """
    if not isinstance(text, str):
        raise YarnCountParseError(f"Expected a string, got {type(text).__name__}.", raw_input=text)
    match = _YARN_COUNT_RE.match(text)
    if match is None:
        raise YarnCountParseError(
            "Unrecognised yarn count format. Expected e.g. '40s', '40s/2' or 'Ne 40/2'.",
            raw_input=text,
        )
    count_text, ply_text = match.group("count"), match.group("ply")
    marked = match.group("ne") is not None or match.group("s") is not None
    if ply_text is not None and not marked:
        raise AmbiguousYarnCountError(
            count_first=_reading(count_text, ply_text),
            ply_first=_reading(ply_text, count_text),
            raw_input=text,
        )
    if float(count_text) <= 0:
        raise YarnCountParseError("Yarn count must be > 0.", raw_input=text)
    if ply_text is None:
        return YarnCount(count_ne=float(count_text), ply=1)
    yarn = _reading(count_text, ply_text)
    if yarn is None:
        raise YarnCountParseError("Ply must be an integer >= 1.", raw_input=text)
    return yarn


def nominal_resultant_count_ne(yarn: YarnCount) -> float:
    """Return the nominal resultant Ne of a plied yarn: ``count_ne / ply``.

    "Nominal" because it ignores twist contraction. Call this explicitly when a resultant
    count is wanted; no other function applies it.
    """
    if not isinstance(yarn, YarnCount):
        raise TypeError("nominal_resultant_count_ne expects a YarnCount.")
    return yarn.count_ne / yarn.ply
