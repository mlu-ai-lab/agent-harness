# 0170 · Scope Repo Q&A searches to the requested source

Implements #344.

- Scope documentation searches to the learning guide or ADRs. Reason: matches in a large collection can fill the result limit before a requested guide page appears.
- Search committed Python source through the read-only evidence boundary. Reason: current definitions and call sites can be found when an ADR names an old location or a graph is unavailable.
- Ask for short reads and citations inside each returned range. Reason: the agent can finish within its step budget while preserving citation provenance.
- Use the tool loop's bounded answer retries for unsupported citation ranges. Reason: a model can repair the cited ranges without publishing a rejected answer or granting credit for a read from the same turn.
