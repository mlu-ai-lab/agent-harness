# 0195 · Bound HTTP request bodies

Implements #385.

- Default the request body cap to 8 MiB and read a positive byte override from `HARNESS_MAX_REQUEST_BODY_BYTES` at app creation. Reason: 5 MiB of inline images expands to about 6.67 MiB in base64 before adding JSON and text.
- Reject an oversized declared length before reading, and count actual body bytes as ASGI delivers them to readers. Reason: JSON decoding and webhook signature verification must both receive only bounded input, including requests with no declared length.
- Keep the limiter inside the audit middleware. Reason: a request refused with HTTP 413 still gets its audit line.
