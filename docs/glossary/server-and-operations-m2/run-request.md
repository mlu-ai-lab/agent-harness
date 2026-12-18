**Run request**:
What `submit` saved for a queued start: the agent, the task, the cost cap, the run context, the code version and the run id the run will have. The worker that first claims the run starts it from its request; `answer` reads a paused run's code version from it.
_Avoid_: job, task (that is the run's input text)
