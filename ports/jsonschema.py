from pydantic import JsonValue

from kernel.ports import ArgsValidator


class JsonSchemaValidator(ArgsValidator):
    def validate(
        self, schema: dict[str, JsonValue], args: dict[str, JsonValue]
    ) -> list[str]:
        raise NotImplementedError
