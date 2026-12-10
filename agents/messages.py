"""Our transcript format (P6, ADR 0021): `Msg` with typed parts.

Every part has a `type` literal and `Part` is the union discriminated on it.
Pydantic AI messages exist only inside the model adapter (ports/model.py); stored
runs hold these types, so they outlive framework releases. Brains and their
helpers read messages; the kernel carries them as opaque JSON (invariant 15).
"""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, JsonValue


class Citation(BaseModel):
    source_id: str
    quote: str | None = None
    start: int | None = None
    end: int | None = None


class TextPart(BaseModel):
    type: Literal["text"] = "text"
    text: str
    citations: list[Citation] = Field(default_factory=list)


class ImagePart(BaseModel):
    type: Literal["image"] = "image"
    media_type: str
    data: str | None = None  # base64; exactly one of data and url
    url: str | None = None


class DocumentPart(BaseModel):
    type: Literal["document"] = "document"
    media_type: str
    data: str | None = None  # base64; exactly one of data and url
    url: str | None = None
    title: str | None = None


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


class Msg(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    parts: list[Part]
    provider_raw: JsonValue = None  # raw provider blocks, kept losslessly
