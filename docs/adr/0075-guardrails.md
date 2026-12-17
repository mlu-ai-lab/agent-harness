# 0075 · Guardrails: redaction, prompt-injection defence and a policy hook, all borrowed

Status: proposed for Mi's review in the building-blocks spec PR, 2026-12-17 (building-blocks grilling)

- Harness detectors redact secrets and personal data from tool results, in the redact-result stage, which has been empty since M0 (#165). Reason: F6 planned Harness's detectors, and the stage was waiting for them.
- The same redaction runs on trace content before export. Content in traces stays opt-in. Reason: ADR 0047 made content opt-in until redaction existed.
- Harness `PromptInjectionDefender` checks tool results in the redact-result stage. Structural containment stays the guarantee (invariant 12). Reason: a detector catches common injections cheaply, but only structure can promise anything.
- A policy check hook runs in the guardrails stage, before approval: allow, block or ask for approval. Reason: K7's `check` already has the shape, so an agent author can add rules without a new mechanism.

Open edges: none beyond #165.
