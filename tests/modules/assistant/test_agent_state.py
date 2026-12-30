"""The phases of the agent and the way feedback goes back to the planner."""

from __future__ import annotations

import pytest

from src.integrations.llm.base import Message
from src.modules.assistant.agent_state import AgentState, Phase


def _state() -> AgentState[str]:
    return AgentState(start="hi", said="hi", messages=[Message(role="user", content="hi")])


def test_feedback_goes_back_to_the_planner() -> None:
    state = _state()
    state.messages.append(Message(role="assistant", content="draft"))
    state.move(Phase.REVIEWING)
    state.send_back("reviewer", ["Made up."])
    assert state.phase is Phase.PLANNING
    assert state.messages[-1] == Message(role="user", content="<rejected>\n- Made up.\n</rejected>")
    assert state.earlier_remarks == ["Made up."]


def test_a_failed_fixed_check_is_no_remark_of_the_reviewer() -> None:
    state = _state()
    state.send_back("code", ["No quote."])
    assert state.phase is Phase.PLANNING
    assert state.earlier_remarks == []
    assert len(state.messages) == 1, "two user messages never follow each other"


def test_nothing_happens_after_the_end() -> None:
    state = _state()
    state.move(Phase.DONE)
    with pytest.raises(ValueError, match="cannot go from done"):
        state.move(Phase.PLANNING)
