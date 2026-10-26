"""Skills: the open Agent Skills format (a folder with SKILL.md), loaded by our own small library.

Design copied from Deep Agents' SkillsMiddleware, re-done for a durable, framework-free core:
  level 1  name + description of each allowed skill go into the system prompt
  level 2  the model reads the full SKILL.md through a read_skill tool when a task matches
  level 3  supporting files (references/, scripts/) are read only when SKILL.md points to them

What we add for durability and safety:
  - a snapshot at the start of each agent run: every skill's files are stored by content hash, and
    the run keeps (name, description, sha). A paused run that resumes after someone edits a skill
    still reads the version it started with.
  - sources are ordered; a later source overrides an earlier one with the same skill name
  - an untrusted source can never shadow a trusted skill of the same name; untrusted skills are
    labelled as such in the model's view
  - a skill can never grant tools: "allowed-tools" in the frontmatter is recorded, not obeyed
Plain sqlite3 + PyYAML. No agent framework.
"""
import hashlib
import json
import os
import re
import sqlite3

import yaml

NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
MAX_FILE_BYTES = 1_000_000


class SkillError(ValueError):
    pass


def parse_skill_md(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        raise SkillError("SKILL.md must start with YAML frontmatter")
    _, front, body = text.split("---", 2)
    try:
        meta = yaml.safe_load(front) or {}
    except yaml.YAMLError as e:
        raise SkillError(f"invalid YAML frontmatter: {e}".splitlines()[0])
    return meta, body.lstrip("\n")


def validate(meta: dict, folder_name: str):
    name, desc = meta.get("name", ""), meta.get("description", "")
    if not (1 <= len(name) <= 64 and NAME_RE.match(name)):
        raise SkillError(f"invalid skill name {name!r}: 1-64 lowercase letters, digits, single hyphens")
    if name != folder_name:
        raise SkillError(f"skill name {name!r} must match its folder {folder_name!r}")
    if not (1 <= len(desc) <= 1024):
        raise SkillError(f"skill {name}: description must be 1-1024 characters")


class SkillLibrary:
    def __init__(self, sources: list[tuple[str, bool]], store_path: str):
        """sources: [(folder containing skill folders, trusted)], in increasing precedence."""
        self.sources = sources
        self.db = sqlite3.connect(store_path, isolation_level=None)
        self.db.execute("create table if not exists blobs (sha text primary key, files text)")

    def _scan(self):
        found = {}
        for root, trusted in self.sources:
            if not os.path.isdir(root):
                continue
            for folder in sorted(os.listdir(root)):
                path = os.path.join(root, folder, "SKILL.md")
                if os.path.isfile(path):
                    if folder in found and found[folder][1] and not trusted:
                        continue                                             # no shadowing a trusted skill
                    found[folder] = (os.path.join(root, folder), trusted)    # otherwise later source wins
        return found

    def snapshot(self, allowed: list[str]) -> list[dict]:
        """Freeze the allowed skills: store their files by hash, return the catalogue for the run."""
        catalogue = []
        found = self._scan()
        for name in allowed:
            if name not in found:
                raise SkillError(f"skill {name!r} not found in any source")
            folder, trusted = found[name]
            files = {}
            for dirpath, _, names in os.walk(folder):
                for n in sorted(names):
                    full = os.path.join(dirpath, n)
                    if os.path.getsize(full) <= MAX_FILE_BYTES:
                        files[os.path.relpath(full, folder)] = open(full, encoding="utf-8").read()
            meta, _ = parse_skill_md(files["SKILL.md"])
            validate(meta, os.path.basename(folder))
            blob = json.dumps(files, sort_keys=True)
            sha = hashlib.sha256(blob.encode()).hexdigest()[:16]
            self.db.execute("insert or ignore into blobs values (?,?)", (sha, blob))
            catalogue.append({"name": name, "description": meta["description"], "sha": sha,
                              "trusted": trusted, "declared_tools": str(meta.get("allowed-tools", "")).split()})
        return catalogue

    def read(self, sha: str, file: str = "SKILL.md") -> str:
        row = self.db.execute("select files from blobs where sha=?", (sha,)).fetchone()
        if not row:
            raise SkillError(f"no stored skill version {sha}")
        files = json.loads(row[0])
        if file not in files:
            raise SkillError(f"file {file!r} not in skill; available: {sorted(files)}")
        return parse_skill_md(files[file])[1] if file == "SKILL.md" else files[file]


class SkillTools:
    """The two host tools that expose skills through the ToolPort."""
    def __init__(self, library: SkillLibrary, log=lambda *_: None):
        self.lib, self.log = library, log

    async def run(self, call, idempotency_key):
        from step8.core.types import ToolFailure
        try:
            if call.name == "skills_snapshot":
                self.log("tool skills_snapshot")
                return self.lib.snapshot(call.args["names"])
            if call.name == "read_skill":
                if "sha" not in call.args:
                    raise SkillError(f"skill {call.args.get('name')!r} is not available to this agent")
                self.log(f"tool read_skill:{call.args['name']}")
                return self.lib.read(call.args["sha"], call.args.get("file", "SKILL.md"))
        except SkillError as e:
            raise ToolFailure("invalid_args", str(e))
        raise KeyError(call.name)


class RoutedTools:
    """One ToolPort over several: route by tool name."""
    def __init__(self, routes: dict, default):
        self.routes, self.default = routes, default

    async def run(self, call, key):
        return await self.routes.get(call.name, self.default).run(call, key)
