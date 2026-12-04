"""Finite, typed parameter domains with explicit conditional activation."""

from __future__ import annotations

import json
import math
import random


def _key(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _value(value, kind, name):
    if kind == "int" and type(value) is not int:
        raise ValueError(f"{name} requires integer choices")
    if kind == "float":
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(f"{name} requires finite numeric choices")
        return float(value)
    if kind == "bool" and type(value) is not bool:
        raise ValueError(f"{name} requires boolean choices")
    if kind == "enum" and not isinstance(value, str):
        raise ValueError(f"{name} requires string enum choices")
    return value


def validate_space(space):
    """Return a validated independent copy, preserving declared choice order."""
    if not isinstance(space, dict):
        raise ValueError("parameter_space must be an object")
    normalized = {}
    for name, field in space.items():
        if not isinstance(name, str) or not name or not isinstance(field, dict):
            raise ValueError("Parameters require nonempty names and typed definitions")
        if set(field) - {"type", "values", "when"}:
            raise ValueError(f"Unknown parameter fields for {name}")
        kind = field.get("type")
        if kind not in {"int", "float", "bool", "enum"}:
            raise ValueError(f"Unsupported parameter type for {name}")
        choices = field.get("values")
        if not isinstance(choices, list) or not choices:
            raise ValueError(f"{name} requires a nonempty finite choices list")
        choices = [_value(value, kind, name) for value in choices]
        if len({_key(value) for value in choices}) != len(choices):
            raise ValueError(f"Duplicate choices for {name}")
        when = field.get("when", {})
        if not isinstance(when, dict):
            raise ValueError(f"Invalid activation conditions for {name}")
        normalized[name] = {"type": kind, "values": choices, "when": when}
    for name, field in normalized.items():
        conditions = {}
        for dependency, choices in field["when"].items():
            if dependency not in normalized or dependency == name:
                raise ValueError(f"Unknown or self-referencing condition for {name}")
            if not isinstance(choices, list) or not choices:
                raise ValueError(f"Activation condition for {name} requires choices")
            parent = normalized[dependency]
            choices = [_value(value, parent["type"], dependency) for value in choices]
            if any(_key(value) not in {_key(x) for x in parent["values"]} for value in choices):
                raise ValueError(f"Activation choice for {name} is outside its dependency domain")
            conditions[dependency] = choices
        field["when"] = conditions
    _order(normalized)
    return normalized


def _order(space):
    ordered = []
    remaining = set(space)
    while remaining:
        ready = sorted(name for name in remaining if set(space[name]["when"]) <= set(ordered))
        if not ready:
            raise ValueError("Conditional parameter dependencies contain a cycle")
        ordered.extend(ready)
        remaining.difference_update(ready)
    return ordered


def configurations(space, *, fixed=None, seed=0):
    """Enumerate canonical active configurations without silently truncating a pool."""
    space = validate_space(space)
    fixed = {} if fixed is None else dict(fixed)
    if type(seed) is not int or seed < 0:
        raise ValueError("Search seed must be a nonnegative integer")
    if set(space) & set(fixed):
        raise ValueError("A fixed parameter cannot also have a search domain")
    _key(fixed)
    rows = [fixed]
    for name in _order(space):
        field = space[name]
        expanded = []
        for row in rows:
            active = all(dependency in row and _key(row[dependency]) in {_key(x) for x in values}
                         for dependency, values in field["when"].items())
            if active:
                expanded.extend({**row, name: value} for value in field["values"])
            else:
                expanded.append(row)
        rows = expanded
    random.Random(seed).shuffle(rows)
    return rows


def candidate_pool(manifest, *, seed=0):
    """A frozen version exposes either a typed domain or an explicit finite pool."""
    explicit = manifest.get("configurations")
    if explicit is not None:
        if manifest.get("parameter_space"):
            raise ValueError("Use configurations or parameter_space, not both")
        if not isinstance(explicit, list) or not explicit or any(not isinstance(row, dict) for row in explicit):
            raise ValueError("configurations requires a nonempty list of configuration objects")
        copied = json.loads(_key(explicit))
        if len({_key(row) for row in copied}) != len(copied):
            raise ValueError("Duplicate configurations")
        return copied
    fixed = dict(manifest.get("configuration", {}))
    space = manifest.get("parameter_space", {})
    for name in space:
        fixed.pop(name, None)
    return configurations(space, fixed=fixed, seed=seed)
