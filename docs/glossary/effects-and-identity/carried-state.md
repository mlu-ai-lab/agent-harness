**Carried state**:
The root agent's name, who its run acted for, and its brain's final state, kept for a thread when a run on it ends done. The thread's next run of the same agent for the same actor starts from it, through its brain's `continue_thread`. A run that ends any other way (stopped, failed, raised) leaves none. On LangGraph it is part of the entrypoint's output; PlainHost keeps it in memory.
_Avoid_: memory (that is the memory building block, F3), history
