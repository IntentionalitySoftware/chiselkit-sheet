"""The JSON Schema subset docs/contracts/m10.md §8 allows in dist/contract.json.

Values come from the caller Worker's bridge: a Uint8Array arrives as
{"$bytes": "<base64>"} and is the schema type "bytes". Anything outside the
subset (an unknown keyword or type) is an error, so a contract cannot pass by
using keywords this validator would silently ignore."""

import re

KEYWORDS = {"type", "properties", "required", "additionalProperties", "items", "prefixItems", "enum", "const",
            "pattern", "minimum", "maximum", "minLength", "maxLength", "minItems", "maxItems", "anyOf", "oneOf",
            "$ref", "$defs", "description", "title"}
TYPES = {"object", "array", "string", "integer", "number", "boolean", "null", "bytes"}


class SchemaError(Exception):
    pass


def is_bytes(value):
    return isinstance(value, dict) and value.keys() == {"$bytes"} and isinstance(value["$bytes"], str)


def kind(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "integer" if value.is_integer() else "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if is_bytes(value):
        return "bytes"
    if isinstance(value, dict):
        return "object"
    raise SchemaError(f"not a JSON value: {type(value).__name__}")


def utf16_length(text):
    return len(text.encode("utf-16-le")) // 2


def check_schema(schema, root, path="#"):
    """Raise SchemaError if `schema` uses anything outside the subset."""
    if schema is True or schema is False:
        return
    if not isinstance(schema, dict):
        raise SchemaError(f"{path}: a schema must be an object or a boolean")
    unknown = set(schema) - KEYWORDS
    if unknown:
        raise SchemaError(f"{path}: keywords outside the subset: {sorted(unknown)}")
    if "$defs" in schema and path != "#":
        raise SchemaError(f"{path}: $defs only at the top level")
    types = schema.get("type")
    if types is not None:
        for t in types if isinstance(types, list) else [types]:
            if t not in TYPES:
                raise SchemaError(f"{path}: unknown type {t!r}")
    if "$ref" in schema:
        name = resolve_name(schema["$ref"], path)
        if name not in root.get("$defs", {}):
            raise SchemaError(f"{path}: dangling $ref {schema['$ref']}")
    if "pattern" in schema:
        re.compile(schema["pattern"])
    for key in ("properties", "$defs"):
        for name, sub in schema.get(key, {}).items():
            check_schema(sub, root, f"{path}/{key}/{name}")
    for key in ("items", "additionalProperties"):
        if key in schema:
            check_schema(schema[key], root, f"{path}/{key}")
    for key in ("prefixItems", "anyOf", "oneOf"):
        for i, sub in enumerate(schema.get(key, [])):
            check_schema(sub, root, f"{path}/{key}/{i}")


def resolve_name(ref, path):
    if not isinstance(ref, str) or not ref.startswith("#/$defs/"):
        raise SchemaError(f"{path}: only #/$defs/<name> references are allowed, got {ref!r}")
    return ref[len("#/$defs/"):]


def errors(value, schema, root=None, path="$"):
    """Every way `value` fails `schema` (empty if it validates)."""
    root = schema if root is None else root
    if schema is True:
        return []
    if schema is False:
        return [f"{path}: no value is allowed here"]
    if "$ref" in schema:
        return errors(value, root["$defs"][resolve_name(schema["$ref"], path)], root, path)
    try:
        actual = kind(value)
    except SchemaError as error:
        return [f"{path}: {error}"]
    out = []
    types = schema.get("type")
    if types is not None:
        allowed = set(types if isinstance(types, list) else [types])
        if actual not in allowed and not (actual == "integer" and "number" in allowed):
            return [f"{path}: {actual} is not {sorted(allowed)}"]
    if "const" in schema and not same(value, schema["const"]):
        out.append(f"{path}: not the constant {schema['const']!r}")
    if "enum" in schema and not any(same(value, option) for option in schema["enum"]):
        out.append(f"{path}: not one of {schema['enum']!r}"[:200])
    if actual == "string":
        if "pattern" in schema and not re.search(schema["pattern"], value):
            out.append(f"{path}: does not match {schema['pattern']!r}")
        if "minLength" in schema and utf16_length(value) < schema["minLength"]:
            out.append(f"{path}: shorter than {schema['minLength']}")
        if "maxLength" in schema and utf16_length(value) > schema["maxLength"]:
            out.append(f"{path}: longer than {schema['maxLength']}")
    if actual in ("integer", "number"):
        if "minimum" in schema and value < schema["minimum"]:
            out.append(f"{path}: below {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            out.append(f"{path}: above {schema['maximum']}")
    if actual == "array":
        if "minItems" in schema and len(value) < schema["minItems"]:
            out.append(f"{path}: fewer than {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            out.append(f"{path}: more than {schema['maxItems']} items")
        prefix = schema.get("prefixItems", [])
        for i, item in enumerate(value):
            sub = prefix[i] if i < len(prefix) else schema.get("items", True)
            out += errors(item, sub, root, f"{path}[{i}]")
            if len(out) > 20:
                return out
    if actual == "object":
        properties = schema.get("properties", {})
        for name in schema.get("required", []):
            if name not in value:
                out.append(f"{path}: missing {name!r}")
        extra = schema.get("additionalProperties", True)
        for name, item in value.items():
            if name in properties:
                out += errors(item, properties[name], root, f"{path}.{name}")
            else:
                out += errors(item, extra, root, f"{path}.{name}")
            if len(out) > 20:
                return out
    if "anyOf" in schema and not any(not errors(value, sub, root, path) for sub in schema["anyOf"]):
        out.append(f"{path}: matches none of anyOf")
    if "oneOf" in schema:
        matches = sum(1 for sub in schema["oneOf"] if not errors(value, sub, root, path))
        if matches != 1:
            out.append(f"{path}: matches {matches} of oneOf, expected exactly 1")
    return out


def same(a, b):
    return kind(a) == kind(b) and a == b if not (isinstance(a, (int, float)) and isinstance(b, (int, float))
                                                and not isinstance(a, bool) and not isinstance(b, bool)) else a == b


def strict_objects(schema, root, path="#", seen=None):
    """Paths of object schemas in an output that do not set additionalProperties: false."""
    seen = set() if seen is None else seen
    if not isinstance(schema, dict):
        return []
    if "$ref" in schema:
        name = resolve_name(schema["$ref"], path)
        if name in seen:
            return []
        seen.add(name)
        return strict_objects(root["$defs"][name], root, f"#/$defs/{name}", seen)
    out = []
    types = schema.get("type")
    types = set(types if isinstance(types, list) else [types] if types else [])
    if ("object" in types or "properties" in schema) and schema.get("additionalProperties", True) is not False:
        out.append(path)
    for name, sub in schema.get("properties", {}).items():
        out += strict_objects(sub, root, f"{path}/properties/{name}", seen)
    if isinstance(schema.get("items"), dict):
        out += strict_objects(schema["items"], root, f"{path}/items", seen)
    for key in ("prefixItems", "anyOf", "oneOf"):
        for i, sub in enumerate(schema.get(key, [])):
            out += strict_objects(sub, root, f"{path}/{key}/{i}", seen)
    return out
