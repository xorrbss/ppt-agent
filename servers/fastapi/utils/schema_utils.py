from copy import deepcopy
from typing import Any, List

from jsonschema.validators import validator_for
from openai import NOT_GIVEN

from utils.dict_utils import (
    get_dict_paths_with_key,
    get_dict_at_path,
    has_more_than_n_keys,
)

supported_string_formats = [
    "date-time",
    "time",
    "date",
    "duration",
    "email",
    "hostname",
    "ipv4",
    "ipv6",
    "uuid",
]


def remove_fields_from_schema(schema: dict, fields_to_remove: List[str]):
    schema = deepcopy(schema)
    properties_paths = get_dict_paths_with_key(schema, "properties")
    for path in properties_paths:
        parent_obj = get_dict_at_path(schema, path)
        if "properties" in parent_obj and isinstance(parent_obj["properties"], dict):
            for field in fields_to_remove:
                if field in parent_obj["properties"]:
                    del parent_obj["properties"][field]

    required_paths = get_dict_paths_with_key(schema, "required")
    for path in required_paths:
        parent_obj = get_dict_at_path(schema, path)
        if "required" in parent_obj and isinstance(parent_obj["required"], list):
            parent_obj["required"] = [
                field
                for field in parent_obj["required"]
                if field not in fields_to_remove
            ]

    return schema


def add_field_in_schema(schema: dict, field: dict, required: bool = False) -> dict:

    if not isinstance(field, dict) or len(field) != 1:
        raise ValueError(
            "`field` must be a dict with exactly one entry: {name: schema_dict}"
        )

    field_name, field_schema = next(iter(field.items()))
    if not isinstance(field_name, str):
        raise TypeError("Field name must be a string")
    if not isinstance(field_schema, dict):
        raise TypeError("Field schema must be a dictionary")

    updated_schema: dict = deepcopy(schema)

    root_properties = updated_schema.get("properties")
    if not isinstance(root_properties, dict):
        updated_schema["properties"] = {}
        root_properties = updated_schema["properties"]

    root_properties[field_name] = field_schema

    # Update root-level required based on the flag
    existing_required = updated_schema.get("required")
    if not isinstance(existing_required, list):
        existing_required = []

    if required:
        if field_name not in existing_required:
            existing_required.append(field_name)
    else:
        if field_name in existing_required:
            existing_required = [name for name in existing_required if name != field_name]

    if existing_required:
        updated_schema["required"] = existing_required
    else:
        updated_schema.pop("required", None)

    return updated_schema


# From OpenAI
def ensure_strict_json_schema(
    json_schema: object,
    *,
    path: tuple[str, ...],
    root: dict[str, object],
) -> dict[str, Any]:
    """Mutates the given JSON schema to ensure it conforms to the `strict` standard
    that the API expects.
    """
    if not isinstance(json_schema, dict):
        raise TypeError(f"Expected {json_schema} to be a dictionary; path={path}")

    defs = json_schema.get("$defs")
    if isinstance(defs, dict):
        for def_name, def_schema in defs.items():
            ensure_strict_json_schema(
                def_schema, path=(*path, "$defs", def_name), root=root
            )

    definitions = json_schema.get("definitions")
    if isinstance(definitions, dict):
        for definition_name, definition_schema in definitions.items():
            ensure_strict_json_schema(
                definition_schema,
                path=(*path, "definitions", definition_name),
                root=root,
            )

    typ = json_schema.get("type")
    if typ == "object" and "additionalProperties" not in json_schema:
        json_schema["additionalProperties"] = False

    # object types
    # { 'type': 'object', 'properties': { 'a':  {...} } }
    properties = json_schema.get("properties")
    if isinstance(properties, dict):
        json_schema["required"] = [prop for prop in properties.keys()]
        json_schema["properties"] = {
            key: ensure_strict_json_schema(
                prop_schema, path=(*path, "properties", key), root=root
            )
            for key, prop_schema in properties.items()
        }

    # arrays
    # { 'type': 'array', 'items': {...} }
    # OpenAI requires array schemas to have "items". Zod tuples may emit prefixItems only.
    items = json_schema.get("items")
    if isinstance(items, dict):
        json_schema["items"] = ensure_strict_json_schema(
            items, path=(*path, "items"), root=root
        )
    elif typ == "array":
        prefix_items = json_schema.get("prefixItems")
        if (
            isinstance(prefix_items, list)
            and len(prefix_items) > 0
            and isinstance(prefix_items[0], dict)
        ):
            json_schema["items"] = ensure_strict_json_schema(
                prefix_items[0], path=(*path, "items"), root=root
            )
            json_schema.pop("prefixItems", None)
        else:
            json_schema["items"] = {"type": "string"}

    # unions
    any_of = json_schema.get("anyOf")
    if isinstance(any_of, list):
        json_schema["anyOf"] = [
            ensure_strict_json_schema(variant, path=(*path, "anyOf", str(i)), root=root)
            for i, variant in enumerate(any_of)
        ]

    # intersections
    all_of = json_schema.get("allOf")
    if isinstance(all_of, list):
        if len(all_of) == 1:
            json_schema.update(
                ensure_strict_json_schema(
                    all_of[0], path=(*path, "allOf", "0"), root=root
                )
            )
            json_schema.pop("allOf")
        else:
            json_schema["allOf"] = [
                ensure_strict_json_schema(
                    entry, path=(*path, "allOf", str(i)), root=root
                )
                for i, entry in enumerate(all_of)
            ]

    # string
    if typ == "string":
        if "format" in json_schema:
            if json_schema["format"] not in supported_string_formats:
                del json_schema["format"]

    # strip `None` defaults as there's no meaningful distinction here
    # the schema will still be `nullable` and the model will default
    # to using `None` anyway
    if json_schema.get("default", NOT_GIVEN) is None:
        json_schema.pop("default")

    # we can't use `$ref`s if there are also other properties defined, e.g.
    # `{"$ref": "...", "description": "my description"}`
    #
    # so we unravel the ref
    # `{"type": "string", "description": "my description"}`
    ref = json_schema.get("$ref")
    if ref and has_more_than_n_keys(json_schema, 1):
        assert isinstance(ref, str), f"Received non-string $ref - {ref}"

        resolved = resolve_ref(root=root, ref=ref)
        if not isinstance(resolved, dict):
            raise ValueError(
                f"Expected `$ref: {ref}` to resolved to a dictionary but got {resolved}"
            )

        # properties from the json schema take priority over the ones on the `$ref`
        json_schema.update({**resolved, **json_schema})
        json_schema.pop("$ref")
        # Since the schema expanded from `$ref` might not have `additionalProperties: false` applied,
        # we call `_ensure_strict_json_schema` again to fix the inlined schema and ensure it's valid.
        return ensure_strict_json_schema(json_schema, path=path, root=root)

    return json_schema


def resolve_ref(*, root: dict[str, object], ref: str) -> object:
    if not ref.startswith("#/"):
        raise ValueError(f"Unexpected $ref format {ref!r}; Does not start with #/")

    path = ref[2:].split("/")
    resolved = root
    for key in path:
        value = resolved[key]
        assert isinstance(
            value, dict
        ), f"encountered non-dictionary entry while resolving {ref} - {resolved}"
        resolved = value

    return resolved


def ensure_array_schemas_have_items(schema: dict) -> dict[str, Any]:
    """
    Recursively ensure every JSON schema node with type="array" has an "items" key.
    Codex Responses API requires array schemas to specify items. Mutates a deep copy.
    """
    result = deepcopy(schema)

    def _is_array_schema_type(type_value: Any) -> bool:
        if type_value == "array":
            return True
        if isinstance(type_value, list):
            return "array" in type_value
        return False

    def _ensure(node: Any) -> Any:
        if isinstance(node, dict):
            if _is_array_schema_type(node.get("type")) and "items" not in node:
                node["items"] = {"type": "string"}
            for key, value in list(node.items()):
                node[key] = _ensure(value)
        elif isinstance(node, list):
            for idx, value in enumerate(node):
                node[idx] = _ensure(value)
        return node

    return _ensure(result)


def prepare_schema_for_validation(
    schema: dict,
    strict: bool = False,
) -> dict[str, Any]:
    prepared_schema = deepcopy(schema)
    if strict:
        prepared_schema = ensure_strict_json_schema(
            prepared_schema,
            path=(),
            root=prepared_schema,
        )
    return ensure_array_schemas_have_items(prepared_schema)


def format_json_path(path: List[Any]) -> str:
    if not path:
        return "$"

    formatted = "$"
    for part in path:
        if isinstance(part, int):
            formatted += f"[{part}]"
        else:
            formatted += f".{part}"
    return formatted


def _sorted_validation_errors(schema: dict, instance: Any, strict: bool) -> list:
    prepared_schema = prepare_schema_for_validation(schema, strict=strict)
    validator_cls = validator_for(prepared_schema)
    validator_cls.check_schema(prepared_schema)
    validator = validator_cls(prepared_schema)
    return sorted(
        validator.iter_errors(instance),
        key=lambda error: (format_json_path(list(error.path)), error.message),
    )


def get_schema_validation_errors(
    schema: dict,
    instance: Any,
    strict: bool = False,
) -> List[str]:
    """Validation errors in jsonschema's words, which quote the failing value.

    For the model's feedback message only; a log line takes
    ``describe_schema_validation_errors``.
    """
    return [
        f"{format_json_path(list(error.path))}: {error.message}"
        for error in _sorted_validation_errors(schema, instance, strict)
    ]


def _observed_shape(value: Any) -> str:
    if isinstance(value, list):
        return f"{len(value)} items"
    if isinstance(value, str):
        return f"{len(value)} chars"
    if isinstance(value, dict):
        return f"object with {len(value)} keys"
    return type(value).__name__


#: Keywords whose schema bound is printed. Everything else (enum, const, the
#: combiners) is named without its bound: those bounds can be long or, for an
#: enum built from source text, carry content.
_PRINTED_BOUND_KEYWORDS = frozenset({
    "minItems", "maxItems", "minLength", "maxLength", "minProperties",
    "maxProperties", "minimum", "maximum", "exclusiveMinimum",
    "exclusiveMaximum", "multipleOf", "type", "format", "uniqueItems",
})


def describe_schema_validation_errors(
    schema: dict,
    instance: Any,
    strict: bool = False,
) -> List[str]:
    """The same validation errors without any of the instance's content.

    Each names the JSON path, the failed keyword with its schema bound, and the
    shape of the value found (an item, character or key count, or a type name),
    e.g. ``$.sections[2].key_points: minItems=3 (got 2 items)``. Safe to log:
    no text the model wrote appears in it.
    """
    described = []
    for error in _sorted_validation_errors(schema, instance, strict):
        keyword = str(error.validator)
        text = f"{format_json_path(list(error.path))}: {keyword}"
        if keyword == "required" and isinstance(error.instance, dict):
            missing = [name for name in error.validator_value if name not in error.instance]
            text += f" (missing {missing})"
        elif keyword == "additionalProperties" and isinstance(error.instance, dict):
            allowed = set((error.schema or {}).get("properties") or {})
            extra = sum(1 for name in error.instance if name not in allowed)
            text += f" (got {extra} unexpected keys)"
        else:
            if keyword in _PRINTED_BOUND_KEYWORDS:
                text += f"={error.validator_value}"
            text += f" (got {_observed_shape(error.instance)})"
        described.append(text)
    return described
