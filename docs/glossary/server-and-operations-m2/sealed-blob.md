**Sealed blob**:
What an MCP token row holds: the tokens or client record encrypted with AES-GCM under the tenant token key, bound to the row's server, user, tenant and kind. The store never sees plain text.
