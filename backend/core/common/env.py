"""Typed accessors for environment-variable configuration.

Several modules used to parse the same environment variables with slightly
different ad-hoc rules.  These helpers give the common spellings one meaning:

* truthy: ``1``, ``true``, ``yes``, ``on``
* falsy:  ``0``, ``false``, ``no``, ``off``
* matching is case-insensitive and surrounding whitespace is ignored

For boolean variables the value is interpreted as follows: an unset/blank
variable (or one of the truthy/falsy spellings) behaves as expected, and any
other value falls back to ``default`` so callers keep their previous
"anything that is not explicitly off stays on" behaviour when they pass
``default=True``.

The numeric helpers fall back to ``default`` for missing or malformed values
and apply the optional ``lo``/``hi`` clamp to parsed values.
"""
from __future__ import annotations

import os
from typing import Optional

_TRUE_VALUES = frozenset(("1", "true", "yes", "on"))
_FALSE_VALUES = frozenset(("0", "false", "no", "off"))


def _raw(name: str) -> Optional[str]:
    """Return the stripped raw value of *name*, or None when unset."""
    value = os.environ.get(name)
    if value is None:
        return None
    return value.strip()


def env_bool(name: str, default: bool = False) -> bool:
    """Return the boolean value of environment variable *name*."""
    raw = _raw(name)
    if not raw:
        return default
    lowered = raw.lower()
    if lowered in _TRUE_VALUES:
        return True
    if lowered in _FALSE_VALUES:
        return False
    return default


def env_int(name: str, default: int, lo: Optional[int] = None,
            hi: Optional[int] = None) -> int:
    """Return the integer value of *name*, clamped to [lo, hi]."""
    raw = _raw(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    if lo is not None and value < lo:
        value = lo
    if hi is not None and value > hi:
        value = hi
    return value


def env_float(name: str, default: float, lo: Optional[float] = None,
              hi: Optional[float] = None) -> float:
    """Return the float value of *name*, clamped to [lo, hi]."""
    raw = _raw(name)
    if not raw:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if lo is not None and value < lo:
        value = lo
    if hi is not None and value > hi:
        value = hi
    return value


def env_str(name: str, default: str = "") -> str:
    """Return the stripped string value of *name*, or *default* when unset."""
    raw = _raw(name)
    if not raw:
        return default
    return raw
