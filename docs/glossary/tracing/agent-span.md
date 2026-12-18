**Agent span**:
The `invoke_agent` span of one agent or sub-agent. Its id and start time are saved in the agent's version step; its effects name it as their parent, and it is emitted once, when the agent finishes.
_Avoid_: open span (no span stays open across a pause)
