"""The message types (P6) live in contract/ (ADR 0066); agents.messages re-exports them."""

import agents.messages
import contract.messages

NAMES = (
    "Msg",
    "Part",
    "TextPart",
    "Citation",
    "ToolCallPart",
    "ToolResultPart",
    "ThinkingPart",
    "ImagePart",
    "DocumentPart",
)


def test_agents_messages_hands_out_the_contract_types():
    for name in NAMES:
        assert getattr(agents.messages, name) is getattr(contract.messages, name)
    assert set(agents.messages.__all__) == set(NAMES)


def test_a_message_built_through_either_module_is_the_same_type():
    msg = agents.messages.Msg(
        role="user", parts=[contract.messages.TextPart(text="hi")]
    )
    assert isinstance(msg, contract.messages.Msg)
    assert contract.messages.Msg.model_validate(msg.model_dump(mode="json")) == msg
