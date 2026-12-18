# 0150 · JSON-safe request validation errors

Status: proposed for Mi's review in #285, 2026-12-18

- Encode non-finite floats in HTTP 422 validation details as strings (`"nan"`, `"inf"`, `"-inf"`). Reason: JSON has no numeric representation for these values, and clients can still see which value failed validation.

Open edges: none.
