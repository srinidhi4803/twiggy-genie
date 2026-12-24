from backend.genie.providers.base import ModelError


def provider_schema(schema: dict) -> dict:
    definitions = schema.get("$defs", {})

    def expand(value, ancestors=()):
        if isinstance(value, list):
            return [expand(item, ancestors) for item in value]

        if not isinstance(value, dict):
            return value

        if "$ref" in value:
            reference = value["$ref"]

            if not reference.startswith("#/$defs/"):
                raise ModelError(
                    "UNSUPPORTED_SCHEMA",
                    "External schema references are not supported",
                )

            name = reference.removeprefix("#/$defs/")

            if name not in definitions or name in ancestors:
                raise ModelError(
                    "INVALID_SCHEMA_REFERENCE",
                    "Tool schema contains an invalid reference",
                )

            target = expand(
                definitions[name],
                (*ancestors, name),
            )

            siblings = {key: item for key, item in value.items() if key != "$ref"}

            return {**target, **expand(siblings, ancestors)}

        return {
            key: expand(item, ancestors)
            for key, item in value.items()
            if key not in {"$defs", "$schema", "title", "default"}
        }

    return expand(schema)


GROQ_STRICT_JSON_MODELS = frozenset(
    {
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
    }
)


def strict_provider_schema(schema: dict) -> dict:
    def close_objects(value):
        if isinstance(value, list):
            return [close_objects(item) for item in value]

        if not isinstance(value, dict):
            return value

        result = {key: close_objects(item) for key, item in value.items()}

        if result.get("type") == "object":
            result["required"] = list(result.get("properties", {}))
            result["additionalProperties"] = False

        return result

    return close_objects(provider_schema(schema))
