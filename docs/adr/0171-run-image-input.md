# 0171 · Attach images to the initial user message

Implements #346.

- Run starts accept text or a JSON user message with text and image parts. Reason: the durable start, worker request and recording can carry the same parts without changing the kernel's text interface.
- Check image signatures and media types for inline input, limit a turn to four images and 5 MiB of inline data, and pass HTTPS URLs to the model adapter as URLs. Reason: local and HTTP inline inputs share validation, with remote downloads subject to the provider adapter's rules.
- Keep the whole structured input in recordings alongside the existing text column and send legacy input observers the text alone. Reason: replay needs the original parts, while text callers, older rows and trace callbacks retain their behavior.
