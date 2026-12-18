from collections.abc import Callable
from copy import deepcopy

from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from jsonschema.validators import validator_for
from pydantic import JsonValue
from referencing import Registry

from kernel.ports import ArgsValidator


class JsonSchemaValidator(ArgsValidator):
    """Validates against the schema's `$schema` draft, else Draft 2020-12 (K7)."""

    def validate(
        self, schema: dict[str, JsonValue], args: dict[str, JsonValue]
    ) -> list[str]:
        validator = validator_for(schema, default=Draft202012Validator)(schema)
        return _issues(validator, args)

    def compile_local(
        self, schema: dict[str, JsonValue]
    ) -> Callable[[JsonValue], list[str]]:
        """Compile a standalone schema without file or network reference retrieval."""
        schema = deepcopy(schema)
        cls = validator_for(schema, default=Draft202012Validator)
        cls.check_schema(schema)
        validator = cls(schema, registry=Registry())

        def validate(value: JsonValue) -> list[str]:
            return _issues(validator, value)

        return validate


def _issues(validator: Validator, value: JsonValue) -> list[str]:
    return [
        f"{error.json_path}: {error.message}" for error in validator.iter_errors(value)
    ]
