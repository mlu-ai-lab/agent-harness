"""Our transcript format (P6, ADR 0021): `Msg` with typed parts.

Every part has a `type` literal and `Part` is the union discriminated on it.
Pydantic AI messages exist only inside the model adapter (ports/model.py); stored
runs hold these types, so they outlive framework releases. Brains and their
helpers read messages; the kernel carries them as opaque JSON (invariant 15).
They sit in contract/, below ports/ and features/, so adapters read them without
importing the agent layer; agents/messages.py re-exports them (ADR 0066).

Validation keeps every message expressible in the provider format, so the round
trip through Pydantic AI (ports/model.py) loses nothing:

- An image or document holds exactly one of `data` (canonical base64) and `url`;
  an image's media type is `image/*` and a document's isn't.
- A citation's `start` and `end` (positions in its text part) come together.
- Each role holds only the parts a provider takes from it: `system` text, `user`
  text, images and documents, `assistant` text, thinking and tool calls, `tool`
  tool results. Citations are only on assistant text. Only an assistant message
  may be empty (a provider can answer with nothing).
"""

import base64
import binascii
from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, JsonValue, model_validator


class Citation(BaseModel):
    source_id: str = Field(min_length=1)
    quote: str | None = None
    start: int | None = Field(default=None, ge=0)  # positions in the text part
    end: int | None = None

    @model_validator(mode="after")
    def _range(self) -> Self:
        if (self.start is None) != (self.end is None):
            raise ValueError("a citation has both start and end, or neither")
        if self.start is not None and self.end is not None and self.end <= self.start:
            raise ValueError("a citation's end comes after its start")
        return self


class TextPart(BaseModel):
    type: Literal["text"] = "text"
    text: str
    citations: list[Citation] = Field(default_factory=list)


def _check_file(part: ImagePart | DocumentPart) -> None:
    if (part.data is None) == (part.url is None):
        raise ValueError("exactly one of data and url")
    if part.data is not None:
        try:
            decoded = base64.b64decode(part.data, validate=True)
        except binascii.Error as exc:
            raise ValueError(f"data is not base64: {exc}") from None
        if base64.b64encode(decoded).decode() != part.data:
            raise ValueError("data is not canonical base64")
    if part.media_type.startswith("image/") != isinstance(part, ImagePart):
        raise ValueError("an image has an image/* media type; a document doesn't")


class ImagePart(BaseModel):
    type: Literal["image"] = "image"
    media_type: str = Field(min_length=1)
    data: str | None = None  # canonical base64; exactly one of data and url
    url: str | None = None

    @model_validator(mode="after")
    def _source(self) -> Self:
        _check_file(self)
        return self


class DocumentPart(BaseModel):
    type: Literal["document"] = "document"
    media_type: str = Field(min_length=1)
    data: str | None = None  # canonical base64; exactly one of data and url
    url: str | None = None
    title: str | None = None

    @model_validator(mode="after")
    def _source(self) -> Self:
        _check_file(self)
        return self


class ToolCallPart(BaseModel):
    type: Literal["tool_call"] = "tool_call"
    id: str  # the model's call id, kept as data (K1)
    name: str
    args: dict[str, JsonValue]


class ToolResultPart(BaseModel):
    type: Literal["tool_result"] = "tool_result"
    call_id: str
    parts: list[
        Annotated[TextPart | ImagePart | DocumentPart, Field(discriminator="type")]
    ]
    is_error: bool = False


class ThinkingPart(BaseModel):
    type: Literal["thinking"] = "thinking"
    text: str
    signature: str | None = None  # the provider's signature, byte for byte
    provider: str | None = None


type Part = Annotated[
    TextPart | ToolCallPart | ToolResultPart | ThinkingPart | ImagePart | DocumentPart,
    Field(discriminator="type"),
]


ALLOWED = {
    "system": {"text"},
    "user": {"text", "image", "document"},
    "assistant": {"text", "thinking", "tool_call"},
    "tool": {"tool_result"},
}


class Msg(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    parts: list[Part]
    provider_raw: JsonValue = None  # raw provider blocks, kept losslessly

    @model_validator(mode="after")
    def _fits_the_provider_format(self) -> Self:
        if not self.parts and self.role != "assistant":
            raise ValueError(f"a {self.role} message needs a part")
        for part in self.parts:
            if part.type not in ALLOWED[self.role]:
                raise ValueError(f"a {self.role} message can't hold a {part.type} part")
            inner = part.parts if isinstance(part, ToolResultPart) else [part]
            if self.role != "assistant" and any(
                isinstance(p, TextPart) and p.citations for p in inner
            ):
                raise ValueError("only assistant text has citations")
        return self
