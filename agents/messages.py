"""The message types (P6), re-exported from contract/messages.py (ADR 0066).

The public interface names this module, so `from agents.messages import Msg`
keeps working; code below the agent layer imports contract.messages.
"""

from contract.messages import (
    Citation,
    DocumentPart,
    ImagePart,
    Msg,
    Part,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolResultPart,
)

__all__ = [
    "Citation",
    "DocumentPart",
    "ImagePart",
    "Msg",
    "Part",
    "TextPart",
    "ThinkingPart",
    "ToolCallPart",
    "ToolResultPart",
]
