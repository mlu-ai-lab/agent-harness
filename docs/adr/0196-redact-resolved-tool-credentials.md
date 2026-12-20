# 0196 · Redact resolved tool credentials before persistence

Track exact values returned by `ToolContext.secret` in private per-call state. Redact matching text in the JSON result or failure at the tool boundary before the ledger and the rest of the runtime see it. Reason: the tool or its upstream may echo opaque credentials that optional pattern detectors cannot recognize.

Keep successful tool calls successful and preserve failure classification and retry information. The filter covers exact text matches, including JSON property names. It does not cover transformed secrets or logs produced inside a tool or its client.
