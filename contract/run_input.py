"""Initial user messages at the CLI and HTTP boundaries."""

import base64
from pathlib import Path
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from contract.messages import ImagePart, Msg, TextPart

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGES = 4
SIZE_ERROR = "inline images must fit within 5 MiB total"
_IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
_SIGNATURES = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"),
}

# Plain JSON travels through the checkpoint. Text starts keep their original shape.
type RunTask = str | dict[str, JsonValue]


class RunImage(ImagePart):
    """Validate new user attachments without tightening saved transcript models."""

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _encoded_limit(cls, value: object) -> object:
        if isinstance(value, dict):
            data = value.get("data")
            if isinstance(data, str) and len(data) > 4 * ((MAX_IMAGE_BYTES + 2) // 3):
                raise ValueError(SIZE_ERROR)
        return value

    @property
    def inline_bytes(self) -> int:
        if self.data is None:
            return 0
        return len(self.data) // 4 * 3 - (len(self.data) - len(self.data.rstrip("=")))

    @model_validator(mode="after")
    def _image(self) -> Self:
        if self.media_type not in _IMAGE_TYPES.values():
            raise ValueError("supported image types are PNG, JPEG, WebP and GIF")
        if self.data is None:
            assert self.url is not None  # ImagePart validates the source first
            url = urlsplit(self.url)
            if (
                len(self.url) > 4096
                or url.scheme != "https"
                or not url.hostname
                or url.username is not None
                or any(ch.isspace() or ord(ch) < 32 for ch in self.url)
            ):
                raise ValueError(
                    "image URL must be HTTPS without credentials (max 4096 characters)"
                )
        else:
            if self.inline_bytes > MAX_IMAGE_BYTES:
                raise ValueError(SIZE_ERROR)
            header = base64.b64decode(self.data[:16])
            matches = (
                header.startswith(b"RIFF") and header[8:12] == b"WEBP"
                if self.media_type == "image/webp"
                else header.startswith(_SIGNATURES[self.media_type])
            )
            if not matches:
                raise ValueError(
                    f"image contents do not match {self.media_type.upper()}"
                )
        return self


class UserMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user"] = "user"
    parts: list[Annotated[TextPart | RunImage, Field(discriminator="type")]] = Field(
        min_length=1
    )

    @model_validator(mode="after")
    def _attachments(self) -> Self:
        images = [part for part in self.parts if isinstance(part, RunImage)]
        if len(images) > MAX_IMAGES:
            raise ValueError(f"attach at most {MAX_IMAGES} images")
        if sum(image.inline_bytes for image in images) > MAX_IMAGE_BYTES:
            raise ValueError(SIZE_ERROR)
        if any(isinstance(part, TextPart) and part.citations for part in self.parts):
            raise ValueError("only assistant text has citations")
        return self


def attach_images(text: str, paths: tuple[Path, ...]) -> RunTask:
    if not paths:
        return text
    if len(paths) > MAX_IMAGES:
        raise ValueError(f"attach at most {MAX_IMAGES} images")
    parts: list[TextPart | RunImage] = [TextPart(text=text)]
    remaining = MAX_IMAGE_BYTES
    for path in paths:
        media_type = _IMAGE_TYPES.get(path.suffix.lower())
        if media_type is None:
            raise ValueError(
                f"{path}: supported image types are PNG, JPEG, WebP and GIF"
            )
        with path.open("rb") as image:
            data = image.read(remaining + 1)
        if len(data) > remaining:
            raise ValueError(f"{path}: {SIZE_ERROR}")
        remaining -= len(data)
        parts.append(
            RunImage(media_type=media_type, data=base64.b64encode(data).decode())
        )
    return UserMessage(parts=parts).model_dump(mode="json")


def user_task(task: RunTask) -> RunTask:
    """The user message inside a run admission with pinned frontend tools."""
    if isinstance(task, dict) and "client_tools" in task:
        value = task["task"]
        assert isinstance(value, (str, dict))
        return value
    return task


def task_text(task: RunTask) -> str:
    task = user_task(task)
    if isinstance(task, str):
        return task
    return "\n".join(
        part.text
        for part in Msg.model_validate(task).parts
        if isinstance(part, TextPart)
    )
