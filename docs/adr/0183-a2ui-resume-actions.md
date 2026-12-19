# 0183 · Accept A2UI card actions on run resume

Status: decided by Mi, 19 December 2026 (#256). Closes the third open edge of ADR 0110.

- Accept a renderer's A2UI v0.9 action message on the existing run resume route. Reason: every client can send the same message.
- Match the surface to the run and request id and translate the resolved context to ordinary answer fields. Reason: the server can reuse the paused-run and authenticated caller checks and let the host validate the answer and its binding.
- Use non-blank free text in preference to the picker selection. Reason: a card can have a recommended option selected before the user types another answer.
