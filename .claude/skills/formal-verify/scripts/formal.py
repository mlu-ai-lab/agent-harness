"""Install TLC and check the formal models in this skill (`just formal`).

    formal.py install              download the pinned JRE and tla2tools.jar (once)
    formal.py check                every check and mutant in the model manifests
    formal.py tlc CHECK [PROP...]  TLC on one check, full output with traces
    formal.py export CHECK DIR     write the spec and a .cfg for CHECK to DIR
    formal.py stale                covered files whose parts differ from models/coverage/
    formal.py sync [FILE...]       record the covered files' hashes in models/coverage/,
                                   and start covering each FILE

Tools go to $FORMAL_HOME (default ~/.cache/agent-harness/formal), outside every
worktree. `check` exits 0 only when every result matches the model manifests.
TLC's Java heap defaults to 2g. Set FORMAL_TLC_HEAP to override it.
"""

import ast
import hashlib
import itertools
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
MODELS = SKILL / "models"
REPO = SKILL.parents[2]
HOME = Path(
    os.environ.get("FORMAL_HOME", Path.home() / ".cache" / "agent-harness" / "formal")
)

TLA_JAR = (
    "https://github.com/tlaplus/tlaplus/releases/download/v1.8.0/tla2tools.jar",
    "b6cd3c359d6b9f5ee8af6699fb8e0e87606cbbff644954fbe79fd8f4b68da6f7",
)
JRE = "jdk-21.0.13.1+2"  # Eclipse Temurin 21 JRE
JRE_URL = (
    "https://github.com/adoptium/temurin21-binaries/releases/download/"
    "jdk-21.0.13.1%2B2/OpenJDK21U-jre_{arch}_{os}_hotspot_21.0.13.1_2.tar.gz"
)
JRE_SHA256 = {
    (
        "linux",
        "x64",
    ): "18f44fab9065217f3ba61d0eef8a7b5f3c3713aa7293001b0d4ac10ede3850f0",
    (
        "linux",
        "aarch64",
    ): "52bc58323d9266538a6361a3cf8365fc1186dd9510d7f33f623681c4aabb7e72",
    ("mac", "x64"): "10cee6ba4cd83fd4613a3f0bb3ef9dddd68c68d5f3ccfcc7e456707c9e1eafe0",
    (
        "mac",
        "aarch64",
    ): "848feb1906c7de79de4f8391636042193fbd46eff86e26299506c4656f62c260",
}


def _download(url: str, sha256: str, dest: Path) -> None:
    print(f"downloading {url}", file=sys.stderr)
    with urllib.request.urlopen(url) as response, dest.open("wb") as out:
        shutil.copyfileobj(response, out)
    digest = hashlib.sha256(dest.read_bytes()).hexdigest()
    if digest != sha256:
        sys.exit(f"sha256 mismatch for {url}: got {digest}, pinned {sha256}")


def install() -> tuple[Path, Path]:
    """The pinned java and tla2tools.jar, each downloaded the first time."""
    system = {"Linux": "linux", "Darwin": "mac"}.get(platform.system())
    arch = {"x86_64": "x64", "amd64": "x64", "arm64": "aarch64", "aarch64": "aarch64"}
    machine = arch.get(platform.machine().lower())
    if system is None or machine is None:
        sys.exit(f"no pinned JRE for {platform.system()} {platform.machine()}")
    HOME.mkdir(parents=True, exist_ok=True)
    jar = HOME / f"tla2tools-1.8.0-{TLA_JAR[1][:12]}.jar"
    if not jar.exists():
        with tempfile.TemporaryDirectory(dir=HOME) as tmp:
            part = Path(tmp) / jar.name
            _download(*TLA_JAR, part)
            part.rename(jar)
    jre = HOME / f"{JRE}-jre-{system}-{machine}"
    if not jre.exists():
        with tempfile.TemporaryDirectory(dir=HOME) as tmp:
            archive = Path(tmp) / "jre.tar.gz"
            url = JRE_URL.format(arch=machine, os=system)
            _download(url, JRE_SHA256[system, machine], archive)
            with tarfile.open(archive) as tar:
                tar.extractall(tmp, filter="data")
            (Path(tmp) / f"{JRE}-jre").rename(jre)
    java = jre / ("Contents/Home/bin/java" if system == "mac" else "bin/java")
    return java, jar


def _config(check: dict, temporal: list[str], props: list[str]) -> str:
    def value(v: object) -> str:
        return ("TRUE" if v else "FALSE") if isinstance(v, bool) else str(v)

    lines = ["CONSTANTS"]
    lines += [f"    {k} = {value(v)}" for k, v in check["constants"].items()]
    lines.append("SPECIFICATION Spec")
    lines += [f"INVARIANT {p}" for p in props if p not in temporal]
    lines += [f"PROPERTY {p}" for p in props if p in temporal]
    return "\n".join(lines) + "\n"


def _write(check: dict, temporal: list[str], props: list[str], out: Path, spec: str):
    out.mkdir(parents=True, exist_ok=True)
    name = check["spec"]
    (out / f"{name}.tla").write_text(spec)
    cfg = out / f"{name}.cfg"
    cfg.write_text(_config(check, temporal, props))
    return out / f"{name}.tla", cfg


def tlc(check: dict, temporal: list[str], props: list[str], spec: str) -> str:
    """TLC's full output for `props` on `check`, with `spec` as the module text."""
    java, jar = install()
    heap = os.environ.get("FORMAL_TLC_HEAP", "2g")
    with tempfile.TemporaryDirectory() as tmp:
        tla, cfg = _write(check, temporal, props, Path(tmp), spec)
        run = subprocess.run(
            [
                *(
                    str(java),
                    f"-Xmx{heap}",
                    "-XX:+UseParallelGC",
                    "-cp",
                    str(jar),
                    "tlc2.TLC",
                ),
                *("-workers", "1", "-cleanup", "-config", cfg.name, tla.name),
            ],
            cwd=tmp,
            capture_output=True,
            text=True,
            check=False,
        )
    return run.stdout + run.stderr


def verdict(output: str) -> tuple[str, str]:
    """("holds", states) | ("breaks", property) | ("error", output)."""
    if "Model checking completed. No error has been found." in output:
        found = re.search(
            r"^[\d,]+ states generated, ([\d,]+) distinct states found,",
            output,
            flags=re.MULTILINE,
        )
        return "holds", found.group(1) if found else "?"
    broken = re.search(
        r"Error: (?:Invariant|Action property|Temporal property) (\w+) is violated",
        output,
    )
    if broken:
        return "breaks", broken.group(1)
    return "error", output


def _states(output: str) -> list[tuple[str, dict[str, str]]]:
    """TLC's trace as (action, {variable: value text}) per state."""
    trace = []
    for block in re.split(r"^State \d+: ", output, flags=re.M)[1:]:
        action = re.match(r"<(\w+(?:\(\d+\))?)", block)
        values: dict[str, str] = {}
        name = None
        for line in block.splitlines()[1:]:
            if not line.strip():
                break
            if found := re.match(r"/\\ (\w+) = (.*)", line):
                name, values[found[1]] = found[1], found[2]
            elif name:
                values[name] += " " + line.strip()
        trace.append((action[1] if action else "?", values))
    return trace


def path(output: str) -> str:
    """The counterexample as its actions, each tool call with what it returned."""
    trace = _states(output)
    steps = []
    for (_, before), (action, after) in itertools.pairwise(trace):
        send = re.fullmatch(r"Send\((\d+)\)", action)
        if send and "pc" in after and "sent" in after:
            e = int(send[1]) - 1
            pcs = re.findall(r'"(\w+)"', after["pc"])
            kinds = re.findall(r'kind \|-> "(\w+)"', after["pending"])
            reached = "reached" if after["sent"] != before["sent"] else "not reached"
            got = "retried" if pcs[e] == "send" else kinds[e]
            action += f"[{reached}, {got}]"
        steps.append(action)
    return " → ".join(steps)


def _load() -> dict:
    checks: list[dict] = []
    mutants: list[dict] = []
    temporal: dict[str, list[str]] = {}
    for path in sorted(MODELS.glob("*.toml")):
        manifest = tomllib.loads(path.read_text())
        checks.extend(manifest["check"])
        mutants.extend(manifest.get("mutant", []))
        temporal.update(manifest.get("temporal", {}))
    if not checks:
        raise ValueError(f"no checks in {MODELS}")
    return {"check": checks, "mutant": mutants, "temporal": temporal}


def _spec(name: str) -> str:
    return (MODELS / f"{name}.tla").read_text()


def _mutate(spec: str, mutant: dict) -> str | None:
    """The spec with the mutant's edits, or None when an edit's old text isn't there once."""
    for old, new in mutant["edits"]:
        if spec.count(old) != 1:
            return None
        spec = spec.replace(old, new)
    return spec


COVERAGE = "coverage"  # models/coverage/<covered file>.toml, one per covered file
_HEADER = """\
# sha256 of each part of {name}, as last confirmed against the models.
# Written by `just formal sync` (SKILL.md, Keep it in step); never edit by hand.
# One part per top-level statement, class header, class statement and line of a
# long import; every line of the file is in one part. Sorted, a blank line
# between parts: branches that change different parts merge cleanly (ADR {adr}).
"""
_ADR = "0123"


def _name(node: ast.stmt) -> str:
    """A part's name: what the statement defines, imports or is."""
    match node:
        case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
            return node.name
        case (
            ast.Assign(targets=[ast.Name(id=name), *_])
            | ast.AnnAssign(target=ast.Name(id=name))
        ):
            return name
        case ast.Import(names=names):
            return "import " + ", ".join(a.name for a in names)
        case ast.ImportFrom(module=module, level=level):
            return "from " + "." * level + (module or "")
        case ast.Expr(value=ast.Constant(value=str())):
            return "<doc>"
    return f"<{type(node).__name__.lower()}>"


def _first(node: ast.stmt) -> int:
    """The statement's first line, 0-based, its decorators included."""
    decorators = getattr(node, "decorator_list", [])
    return min([node.lineno, *(d.lineno for d in decorators)]) - 1


def parts(source: str) -> list[tuple[str, str]]:
    """The file as (name, text) parts in order; their texts join back to `source`.

    Each statement's part starts after the one before it ends, so comments and
    blank lines go with the statement below them. A class is its header (up to
    its first statement) then each statement in its body as `Class.name`; an
    import over several lines is its first line then each line of names. Python
    that doesn't parse, and any other file, is one part.
    """
    lines = re.findall(r".*?(?:\r\n|\r|\n)|.+\Z", source, re.DOTALL)
    try:
        tree = ast.parse(source)
    except SyntaxError, ValueError:
        tree = None
    if tree is None or not tree.body:
        return [("<file>", source)]
    spans: list[list] = []  # [name, first line, end line (exclusive)]

    def walk(body: list[ast.stmt], prefix: str, begin: int) -> None:
        for node in body:
            first, end = _first(node), node.end_lineno or node.lineno
            if spans and first < begin:  # shares a line with the statement before
                spans[-1][2] = max(spans[-1][2], end)
                begin = spans[-1][2]
                continue
            name = prefix + _name(node)
            inner = node.body if isinstance(node, ast.ClassDef) else []
            if inner and _first(inner[0]) > node.lineno - 1:
                spans.append([name, begin, _first(inner[0])])
                walk(inner, name + ".", _first(inner[0]))
                begin = spans[-1][2]
                continue
            if isinstance(node, ast.ImportFrom) and end > node.lineno:
                # One part per line of names, so adding a name to a long import
                # touches its own line here (the closing line goes with the last).
                rows: dict[int, list[str]] = {}
                for a in node.names:
                    if a.lineno > node.lineno:
                        alias = a.name + (f" as {a.asname}" if a.asname else "")
                        rows.setdefault(a.lineno - 1, []).append(alias)
                cuts = [begin, *rows, end]
                keys = [name, *(f"{name} import {', '.join(n)}" for n in rows.values())]
                spans.extend(
                    [k, lo, hi] for k, lo, hi in zip(keys, cuts, cuts[1:], strict=False)
                )
                begin = end
                continue
            spans.append([name, begin, end])
            begin = end

    walk(tree.body, "", 0)
    spans[-1][2] = len(lines)
    seen: dict[str, int] = {}
    named = []
    for name, first, end in spans:
        seen[name] = seen.get(name, 0) + 1
        unique = name if seen[name] == 1 else f"{name}#{seen[name]}"
        named.append((unique, "".join(lines[first:end])))
    assert "".join(text for _, text in named) == source
    return named


def digests(source: str) -> dict[str, str]:
    """Each part's sha256, by name."""
    return {
        name: hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()
        for name, text in parts(source)
    }


def _record(name: str) -> Path:
    return MODELS / COVERAGE / f"{name}.toml"


def covered() -> list[str]:
    """The covered files: one hash file each under models/coverage/."""
    root = MODELS / COVERAGE
    return sorted(
        p.relative_to(root).as_posix().removesuffix(".toml")
        for p in root.rglob("*.toml")
    )


def _current(name: str) -> dict[str, str] | None:
    """The covered file's parts' hashes in the working tree; None when it is missing."""
    path = REPO / name
    if not path.is_file():
        return None
    return digests(path.read_bytes().decode("utf-8", "surrogateescape"))


def stale() -> list[str]:
    """Each covered file that differs from its hashes, with the parts that moved."""
    found = []
    for name in covered():
        now = _current(name)
        if now is None:
            found.append(f"{name} (missing)")
            continue
        was = tomllib.loads(_record(name).read_text())
        moved = sorted(k for k in was.keys() | now.keys() if was.get(k) != now.get(k))
        if moved:
            found.append(f"{name} ({', '.join(moved)})")
    return found


def sync(add: list[str] | tuple[str, ...] = ()) -> list[str]:
    """Record every covered file's hashes, and start covering `add`; returns those that moved.

    Run it only after confirming every model action still matches its code
    (SKILL.md, Keep it in step), in the same commit as the code change.
    """
    changed = stale()
    new = sorted(set(add) - set(covered()))
    for name in sorted({*covered(), *new}):
        now = _current(name)
        if now is None:
            sys.exit(
                f"{name}: no such file; delete {_record(name)} to stop covering it"
            )
        lines = [f"{json.dumps(k)} = {json.dumps(now[k])}\n" for k in sorted(now)]
        _record(name).parent.mkdir(parents=True, exist_ok=True)
        _record(name).write_text(
            _HEADER.format(name=name, adr=_ADR) + "\n" + "\n".join(lines)
        )
    return changed + [f"{name} (new)" for name in new]


def check() -> int:
    config = _load()
    checks = {c["name"]: c for c in config["check"]}
    temporal = config.get("temporal", {})
    failures = 0

    def report(ok: bool, label: str, detail: str) -> None:
        nonlocal failures
        failures += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {label}: {detail}")

    for c in config["check"]:
        tmp = temporal.get(c["spec"], [])
        out = tlc(c, tmp, c["holds"], _spec(c["spec"]))
        state, info = verdict(out)
        if state == "holds":
            report(True, c["name"], f"{', '.join(c['holds'])} hold ({info} states)")
        elif state == "breaks":
            report(False, c["name"], f"{info} breaks: {path(out)}")
            print(f"     full trace: just formal tlc {c['name']} {info}")
        else:
            report(False, c["name"], f"TLC did not finish:\n{info}")
        for prop in c.get("breaks", []):
            out = tlc(c, tmp, [prop], _spec(c["spec"]))
            state, info = verdict(out)
            ok = state == "breaks" and info == prop
            detail = (
                f"{prop} breaks (open finding): {path(out)}"
                if ok
                else (
                    f"{prop} was expected to break; got {state} {info[:2000]}. "
                    "If the code was fixed, move it to `holds` and update SKILL.md, Findings."
                )
            )
            report(ok, c["name"], detail)
        if c.get("finding"):
            print(f"     {c['finding']}")

    for m in config.get("mutant", []):
        c = checks[m["check"]]
        mutated = _mutate(_spec(c["spec"]), m)
        if mutated is None:
            report(
                False,
                f"mutant {m['name']}",
                "an edit's old text is not in the spec once; rewrite the mutant for the new code",
            )
            continue
        out = tlc(c, temporal.get(c["spec"], []), [m["breaks"]], mutated)
        state, info = verdict(out)
        ok = state == "breaks" and info == m["breaks"]
        detail = (
            f"caught, {m['breaks']} breaks: {path(out)}"
            if ok
            else (
                f"NOT caught: expected {m['breaks']} to break, got {state} {info[:2000]}"
            )
        )
        report(ok, f"mutant {m['name']}", detail)

    changed = stale()
    report(
        not changed,
        "coverage",
        "every covered file matches its hashes in models/coverage/"
        if not changed
        else f"changed since the models were last confirmed: {'; '.join(changed)}\n"
        "     A pass says nothing about those changes. Check the models against them,"
        " then run `just formal sync` (SKILL.md, Keep it in step).",
    )
    print(
        f"\n{'all results match the model manifests' if not failures else f'{failures} result(s) differ'}"
    )
    return 1 if failures else 0


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "check"
    if cmd == "install":
        java, jar = install()
        print(f"java: {java}\njar:  {jar}")
        return 0
    if cmd == "check":
        return check()
    if cmd == "stale":
        changed = stale()
        print(
            "\n".join(changed)
            or "every covered file matches its hashes in models/coverage/"
        )
        return 1 if changed else 0
    if cmd == "sync":
        changed = sync(argv[1:])
        print("\n".join(f"synced {name}" for name in changed) or "nothing to sync")
        return 0
    if cmd in ("tlc", "export") and len(argv) >= 2:
        config = _load()
        c = next((c for c in config["check"] if c["name"] == argv[1]), None)
        if c is None:
            sys.exit(f"no check named {argv[1]}")
        tmp = config.get("temporal", {}).get(c["spec"], [])
        if cmd == "export":
            if len(argv) != 3:
                sys.exit("usage: formal.py export CHECK DIR")
            props = c["holds"] + c.get("breaks", [])
            written = list(_write(c, tmp, props, Path(argv[2]), _spec(c["spec"])))
            view = MODELS / f"{c['spec']}.view.mjs"
            if view.exists():
                written.append(Path(shutil.copy(view, argv[2])))
            print("\n".join(map(str, written)))
            return 0
        props = argv[2:] or c["holds"] + c.get("breaks", [])
        out = tlc(c, tmp, props, _spec(c["spec"]))
        print(out)
        return 0 if verdict(out)[0] == "holds" else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
