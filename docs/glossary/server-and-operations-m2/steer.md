**Steer**:
New input sent to a running run that joins after its current step: the batch in flight finishes, then the model sees the message on its next call.
_Avoid_: interrupt (a steer never stops a step half-way)
