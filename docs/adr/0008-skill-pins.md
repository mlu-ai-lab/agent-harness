# 0007 · Skill pins carry their files; read_skill resolves the pin by run scope

Status: proposed for Mi's review in #7, 2026-12-09

- A `SkillPin` holds every UTF-8 file of the skill folder as text, and `version` is the SHA-256 of the sorted (path, content) pairs with ADR 0004's length framing. Reason: a run reads only what it pinned, with no blob store beside the pin store, and the hash is a content hash, not a timestamp.
- `SkillLibrary.read` recomputes the hash and raises `SkillError` when the files no longer match `version`. Reason: a pin edited in the store or carried in tampered state must never be served as the pinned version.
- Symlinks and non-UTF-8 files are never pinned. Reason: a skill (possibly from an untrusted source) must not pull files from outside its folder into the model's reach.
- The host's pin step pins at `<agent path>/pin` before `brain.start`. A host with an agent that has skills and no `Pinner` fails closed at construction. Reason: C3 and invariant 10.
- `Pinner(library, store)` attaches its store to the library, and `read_skill` (in `SkillsExtension.wrap_tools`) resolves the calling agent's pin from the tool call's run scope: same thread and run, path `<agent path>/pin`. Reason: A1 says `read_skill` resolves the run's pin itself, and `SkillsExtension(library)` and `ToolContext` carry no pins, so the store has to come with the library that the scenario shares with the `Pinner`.
- `READ_SKILL` is the tool spec a brain with skills adds to its tools, so the allowlist and validation treat it like any other read tool. Reason: the kernel stays unaware of skills (ADR 0002).
- `read_skill` for a skill or file that isn't pinned returns text that lists what exists. A tampered pin or a missing pin is a `permanent` tool error. Reason: the model can recover from the first and not from the second.
- A snapshot raises `SkillError` for a skill that is missing or invalid. It does not fall back to another source. Reason: a falling-back pin would hide a broken skill behind an older copy.
- `allowed-tools` stays in the pinned `SKILL.md` and no code reads it. Reason: F1 records it and never obeys it, and invariant 12 says nothing a skill says can grant a tool.
