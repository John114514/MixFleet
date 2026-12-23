"""Tiny dependency-free JSON Schema (draft-07 subset) validator for contract schemas.

Supported keywords: type, const, enum, minimum, maximum, minLength, maxLength,
pattern, minItems, maxItems, items, required, properties,
additionalProperties (bool or schema), oneOf, anyOf, local ``$ref`` (#/$defs/...).
Deliberately small so both desktop (stdlib only) and contract tests can use it
without adding a third-party dependency.
"""
from __future__ import annotations

import re
from typing import Any


def _is_type(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    return False


def _resolve_ref(ref: str, root: dict[str, Any]) -> Any:
    if not ref.startswith("#/"):
        raise ValueError(f"only local refs are supported: {ref}")
    target: Any = root
    for raw_part in ref[2:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        target = target[part]
    return target


def validate(instance: Any, schema: Any, *, root: dict[str, Any] | None = None, path: str = "$") -> list[str]:
    """Return a list of human-readable validation errors (empty list == valid)."""
    if root is None and isinstance(schema, dict):
        root = schema
    if not isinstance(schema, dict):
        return []
    if "$ref" in schema:
        ref = schema["$ref"]
        try:
            target = _resolve_ref(ref, root or {})
        except (KeyError, ValueError) as exc:
            return [f"{path}: bad $ref {ref!r}: {exc}"]
        merged = dict(target)
        for key, value in schema.items():
            if key != "$ref":
                merged[key] = value
        return validate(instance, merged, root=root, path=path)

    errors: list[str] = []

    if "type" in schema:
        wanted = schema["type"]
        options = wanted if isinstance(wanted, list) else [wanted]
        if not any(_is_type(instance, t) for t in options):
            errors.append(f"{path}: expected type {'|'.join(options)}, got {type(instance).__name__}")
            return errors

    if "const" in schema and instance != schema["const"]:
        errors.append(f"{path}: expected const {schema['const']!r}, got {instance!r}")
    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: value {instance!r} not in enum {schema['enum']!r}")

    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(f"{path}: string shorter than {schema['minLength']}")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errors.append(f"{path}: string longer than {schema['maxLength']}")
        if "pattern" in schema and re.search(schema["pattern"], instance) is None:
            errors.append(f"{path}: string does not match pattern {schema['pattern']!r}")

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(f"{path}: {instance} < minimum {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(f"{path}: {instance} > maximum {schema['maximum']}")

    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{path}: array shorter than {schema['minItems']}")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errors.append(f"{path}: array longer than {schema['maxItems']}")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for i, item in enumerate(instance):
                errors.extend(validate(item, item_schema, root=root, path=f"{path}[{i}]"))

    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                errors.append(f"{path}: missing required property {key!r}")
        props = schema.get("properties", {})
        additional = schema.get("additionalProperties", True)
        for key, value in instance.items():
            child_path = f"{path}.{key}"
            if key in props:
                errors.extend(validate(value, props[key], root=root, path=child_path))
            elif additional is False:
                errors.append(f"{path}: unexpected property {key!r}")
            elif isinstance(additional, dict):
                errors.extend(validate(value, additional, root=root, path=child_path))

    if "oneOf" in schema:
        matches = [s for s in schema["oneOf"] if not validate(instance, s, root=root, path=path)]
        if len(matches) != 1:
            errors.append(f"{path}: expected exactly one oneOf branch to match, matched {len(matches)}")
    if "anyOf" in schema:
        if not any(not validate(instance, s, root=root, path=path) for s in schema["anyOf"]):
            errors.append(f"{path}: no anyOf branch matched")

    return errors
