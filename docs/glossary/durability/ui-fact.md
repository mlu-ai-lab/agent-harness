**UI fact**:
What the kernel tells the event sink about one thing that happened, in its own terms: one fact per AG-UI event, named by the event's type, carrying run data (effect paths, tool calls, results, approval requests, segments). `ports/agui.py` turns each fact into the AG-UI event the outbox stores.
_Avoid_: event (the AG-UI event made from a fact), message
