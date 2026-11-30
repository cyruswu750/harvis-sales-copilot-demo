"""Load mill capability tables from ``rfq_copilot/data/capabilities/*.csv`` into Pydantic models.

The CSVs ship inside the package (``src/rfq_copilot/data/capabilities/`` in the repo), so the
default loaders work from a checkout, an editable install and a regular wheel install.

One explicit model per file; the model's field names are the file's exact column names.

* ``capabilities_yarn.csv``    -> :class:`YarnCapability`
* ``capabilities_fabric.csv``  -> :class:`FabricCapability`
* ``capabilities_general.csv`` -> :class:`GeneralCapability`

Rules:

* The header must contain exactly the model's columns (any order). A missing, unexpected or
  duplicated column raises :class:`CapabilityLoadError`.
* An empty cell means "not stated" and becomes ``None``, never 0. An explicit ``0`` stays 0.
* Numbers must be plain decimals (``"1,000"``, ``"approx 5"``, ``"nan"`` are errors).
* ``min <= max`` is enforced when both bounds of a range are stated.
* ``confirmed_by_tech``: ``true/yes/y/1`` -> True, ``false/no/n/0`` -> False, empty -> None.
* ``count_max_is_hard_limit`` (yarn): same spellings, but empty -> False (the default).
  True means ``count_max_ne`` (the single-yarn count) cannot be exceeded: the mill cannot
  make anything finer. False means the maximum is what the mill has stated or seen, not a
  proven limit. It says nothing about ``count_min_ne`` or ``ply_options``.
* ``notes`` is kept verbatim. Descriptive text columns (``*_zh``, ``*_en``) and ``source``
  are required.
* ``product_type`` (yarn) must be ``yarn`` or ``sewing_thread``.
* Identifiers (``id``; ``key`` for the general table) must be non-empty and unique per file.
"""

from __future__ import annotations

import csv
import math
import re
from pathlib import Path
from typing import Any, ClassVar, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator

__all__ = [
    "CapabilityLoadError",
    "YarnCapability",
    "FabricCapability",
    "GeneralCapability",
    "CAPABILITIES_DIR",
    "load_capabilities",
    "load_yarn_capabilities",
    "load_fabric_capabilities",
    "load_general_capabilities",
]

#: Bundled capability tables, resolved from the installed package (not the repo layout).
CAPABILITIES_DIR = Path(__file__).resolve().parent / "data" / "capabilities"

_TRUE = {"true", "yes", "y", "1"}
_FALSE = {"false", "no", "n", "0"}
_NUMBER_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")
_INT_RE = re.compile(r"^\d+$")


class CapabilityLoadError(ValueError):
    """A capability file is missing, malformed, or contains an invalid value."""


# ---------------------------------------------------------------------------- parsing helpers


def _blank_to_none(value: Any) -> Any:
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def _parse_number(value: Any) -> Any:
    value = _blank_to_none(value)
    if isinstance(value, str):
        if not _NUMBER_RE.match(value):
            raise ValueError(f"not a plain decimal number: {value!r}")
        return float(value)
    return value


def _parse_bool(value: Any) -> Any:
    value = _blank_to_none(value)
    if isinstance(value, str):
        lowered = value.lower()
        if lowered in _TRUE:
            return True
        if lowered in _FALSE:
            return False
        raise ValueError(f"must be one of {sorted(_TRUE | _FALSE)} or empty")
    return value


def _check_range(lo: float | None, hi: float | None, name: str) -> None:
    for bound in (lo, hi):
        if bound is not None and not math.isfinite(bound):
            raise ValueError(f"{name}: bounds must be finite")
    if lo is not None and hi is not None and lo > hi:
        raise ValueError(f"{name}: min ({lo}) > max ({hi})")


# ---------------------------------------------------------------------------- models


class _CapabilityRow(BaseModel):
    """Shared behaviour. Subclasses declare the exact columns as fields."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Column holding the per-file unique identifier.
    id_column: ClassVar[str] = "id"
    #: Numeric columns (empty -> None, plain decimals only).
    numeric_columns: ClassVar[tuple[str, ...]] = ()
    #: (min column, max column) pairs checked for min <= max.
    range_columns: ClassVar[tuple[tuple[str, str], ...]] = ()

    @classmethod
    def columns(cls) -> list[str]:
        return list(cls.model_fields)

    @model_validator(mode="before")
    @classmethod
    def _normalise(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = {k: _blank_to_none(v) for k, v in data.items()}
        if cls.id_column in out and out[cls.id_column] is None:
            raise ValueError(f"{cls.id_column} must not be empty")
        parsers = {col: _parse_number for col in cls.numeric_columns}
        parsers["confirmed_by_tech"] = _parse_bool
        for col, parse in parsers.items():
            if col in out:
                try:
                    out[col] = parse(out[col])
                except ValueError as exc:
                    raise ValueError(f"{col}: {exc}") from None
        return out

    @model_validator(mode="after")
    def _check(self) -> _CapabilityRow:
        ident = getattr(self, self.id_column)
        if ident is None or not str(ident).strip():
            raise ValueError(f"{self.id_column} must not be empty")
        for lo_col, hi_col in self.range_columns:
            _check_range(getattr(self, lo_col), getattr(self, hi_col), f"{lo_col}/{hi_col}")
        return self

    @property
    def identifier(self) -> str:
        return getattr(self, self.id_column)


class YarnCapability(_CapabilityRow):
    """One row of ``capabilities_yarn.csv``."""

    numeric_columns: ClassVar[tuple[str, ...]] = ("count_min_ne", "count_max_ne")
    range_columns: ClassVar[tuple[tuple[str, str], ...]] = (("count_min_ne", "count_max_ne"),)

    id: str
    series_zh: str
    series_en: str
    material_zh: str
    material_en: str
    product_type: Literal["yarn", "sewing_thread"]
    count_min_ne: float | None
    count_max_ne: float | None
    ply_options: tuple[int, ...] | None
    source: str
    confirmed_by_tech: bool | None
    count_max_is_hard_limit: bool = False
    notes: str | None

    @field_validator("count_max_is_hard_limit", mode="before")
    @classmethod
    def _parse_count_max_is_hard_limit(cls, value: Any) -> Any:
        """Same spellings as ``confirmed_by_tech``; empty -> False (the default)."""
        try:
            value = _parse_bool(value)
        except ValueError as exc:
            raise ValueError(f"count_max_is_hard_limit: {exc}") from None
        return False if value is None else value

    @field_validator("ply_options", mode="before")
    @classmethod
    def _split_ply_options(cls, value: Any) -> Any:
        """``"1;2;3"`` -> ``(1, 2, 3)``. Empty -> None ("not stated")."""
        value = _blank_to_none(value)
        if not isinstance(value, str):
            return value
        parts = [p.strip() for p in value.split(";")]
        if any(not _INT_RE.match(p) for p in parts):
            raise ValueError("ply_options must be integers separated by ';' (e.g. '1;2;3')")
        plies = tuple(int(p) for p in parts)
        if any(p < 1 for p in plies):
            raise ValueError("ply_options values must be >= 1")
        if len(set(plies)) != len(plies):
            raise ValueError("ply_options contains duplicates")
        return plies

    @model_validator(mode="after")
    def _count_max_hard_limit_needs_max(self) -> YarnCapability:
        if self.count_max_is_hard_limit and self.count_max_ne is None:
            raise ValueError("count_max_is_hard_limit is true but count_max_ne is empty")
        return self

    @property
    def count_range_ne(self) -> tuple[float | None, float | None]:
        return (self.count_min_ne, self.count_max_ne)


class FabricCapability(_CapabilityRow):
    """One row of ``capabilities_fabric.csv``."""

    numeric_columns: ClassVar[tuple[str, ...]] = ("weight_min_gsm", "weight_max_gsm")
    range_columns: ClassVar[tuple[tuple[str, str], ...]] = (("weight_min_gsm", "weight_max_gsm"),)

    id: str
    application_zh: str
    application_en: str
    product_zh: str
    product_en: str
    composition_zh: str
    composition_en: str
    weight_min_gsm: float | None
    weight_max_gsm: float | None
    source: str
    confirmed_by_tech: bool | None
    notes: str | None


class GeneralCapability(_CapabilityRow):
    """One row of ``capabilities_general.csv``. ``key`` is unique; ``value`` is kept as text."""

    id_column: ClassVar[str] = "key"

    key: str
    value: str | None
    unit: str | None
    source: str
    confirmed_by_tech: bool | None
    notes: str | None


# ---------------------------------------------------------------------------- loading

DEFAULT_FILES: dict[type[_CapabilityRow], str] = {
    YarnCapability: "capabilities_yarn.csv",
    FabricCapability: "capabilities_fabric.csv",
    GeneralCapability: "capabilities_general.csv",
}


T = TypeVar("T", bound=_CapabilityRow)


def load_capabilities(path: str | Path, model: type[T]) -> list[T]:
    """Load one capability CSV into ``model`` rows. Raises :class:`CapabilityLoadError`."""
    path = Path(path)
    source = path.name
    if not path.is_file():
        raise CapabilityLoadError(f"capability file not found: {path}")

    expected = model.columns()
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        try:
            header = [h.strip() for h in next(reader)]
        except StopIteration:
            raise CapabilityLoadError(f"{source}: file is empty") from None

        dupes = sorted({h for h in header if header.count(h) > 1})
        missing = [c for c in expected if c not in header]
        unexpected = [h for h in header if h not in expected]
        if dupes or missing or unexpected:
            problems = []
            if missing:
                problems.append(f"missing column(s) {missing}")
            if unexpected:
                problems.append(f"unexpected column(s) {unexpected}")
            if dupes:
                problems.append(f"duplicate column(s) {dupes}")
            raise CapabilityLoadError(
                f"{source}: {'; '.join(problems)}. Expected exactly {expected}."
            )

        rows: list[T] = []
        seen: dict[str, int] = {}
        for line_no, cells in enumerate(reader, start=2):
            if not any(c.strip() for c in cells):
                continue  # skip fully blank lines
            if len(cells) != len(header):
                raise CapabilityLoadError(
                    f"{source} line {line_no}: expected {len(header)} cells, got {len(cells)}"
                )
            try:
                row = model.model_validate(dict(zip(header, cells, strict=True)))
            except (ValueError, ValidationError) as exc:
                raise CapabilityLoadError(f"{source} line {line_no}: {exc}") from exc
            ident = row.identifier
            if ident in seen:
                raise CapabilityLoadError(
                    f"{source} line {line_no}: duplicate {model.id_column} {ident!r} "
                    f"(first seen on line {seen[ident]})"
                )
            seen[ident] = line_no
            rows.append(row)
    return rows


def _path(model: type[_CapabilityRow], path: str | Path | None) -> Path:
    return Path(path) if path is not None else CAPABILITIES_DIR / DEFAULT_FILES[model]


def load_yarn_capabilities(path: str | Path | None = None) -> list[YarnCapability]:
    return load_capabilities(_path(YarnCapability, path), YarnCapability)


def load_fabric_capabilities(path: str | Path | None = None) -> list[FabricCapability]:
    return load_capabilities(_path(FabricCapability, path), FabricCapability)


def load_general_capabilities(path: str | Path | None = None) -> list[GeneralCapability]:
    return load_capabilities(_path(GeneralCapability, path), GeneralCapability)
