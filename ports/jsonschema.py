from jsonschema import Draft202012Validator
from jsonschema.validators import validator_for
from pydantic import JsonValue

from kernel.ports import ArgsValidator


class JsonSchemaValidator(ArgsValidator):
    """Validates against the schema's `$schema` draft, else Draft 2020-12 (K7)."""

    def validate(
        self, schema: dict[str, JsonValue], args: dict[str, JsonValue]
    ) -> list[str]:
        validator = validator_for(schema, default=Draft202012Validator)(schema)
        return [
            f"{error.json_path}: {error.message}"
            for error in validator.iter_errors(args)
        ]
