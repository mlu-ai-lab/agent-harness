"""Strict citations (F10, ADRs 0115 and 0138), shared by the brain and scorer."""

import json
import re
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, time
from decimal import MAX_EMAX, MIN_EMIN, ROUND_HALF_UP, Context, Decimal
from typing import Literal, Self
from unicodedata import category, normalize

from pydantic import BaseModel, Field, JsonValue, ValidationError

from contract.data import Citation, MetricDefinition, QueryResult
from contract.evals import Score
from contract.records import RunRecord


class CitationProblem(BaseModel):
    number: str  # as written in the answer
    position: int  # its character offset in the answer
    reason: Literal["uncited", "unknown_query", "no_match"]
    ref: str | None = None


# First capture broad candidates, then validate their spelling. A malformed
# literal must not be split into independently citable or exempt fragments.
_MARKER = r"\[(?P<ref>(?:q|metric):[A-Za-z0-9_][A-Za-z0-9_.-]*)\]"
_AFTER_NUMBER = re.compile(r"[ \t]*" + _MARKER)
_MARKER_START = re.compile(r"[ \t]*\[(?:q|metric):")
_BULLET = re.compile(r"^([ \t]*)[+-](?=[ \t])", re.MULTILINE)
_MONTHS: dict[str, int] = {
    name: i
    for i, month in enumerate(
        (
            "january",
            "february",
            "march",
            "april",
            "may",
            "june",
            "july",
            "august",
            "september",
            "october",
            "november",
            "december",
        ),
        start=1,
    )
    for name in (month, month[:3])
}
_MONTH = "(?i:" + "|".join(_MONTHS) + ")"
_CLOCK = r"[0-9]{1,2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?"
_ZONE = r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
_ISO_DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
_ISO = rf"{_ISO_DATE}(?:[T ]{_CLOCK}(?:{_ZONE})?)?"
_DAY_FIRST = rf"[0-9]{{1,2}} {_MONTH} [0-9]{{4}}"
_MONTH_FIRST = rf"{_MONTH} (?:[0-9]{{1,2}},? )?[0-9]{{4}}"
_TIME = rf"{_CLOCK}(?:[ ]?(?i:am|pm)|{_ZONE})?"
_UNIT_WORD = r"(?i:(?:hundred|thousand|million|billion|trillion)s?|[kmbt]|percent(?:age)?|per cent)\b"
_DECORATION = r"[+\-\u2212±~≈$]"
_NUMBER = (
    r"(?:(?<!\w)(?i:minus|negative|plus|positive)[ \t]+)?"
    rf"(?:{_DECORATION}[ \t]*){{0,3}}"
    r"(?:0[xXbBoO][0-9a-zA-Z_]+|\.?[0-9](?:[0-9.,:/\u2044_'\u2019 \u00a0\u202f\-–]*[0-9])?"
    r"(?:[eE][+\-\u2212]?[0-9]+)?)(?:[^\W\d_]+)?"
    rf"(?:[ \t]+{_UNIT_WORD})?(?:[ \t]*[%‰‱٪$]+)?"
)
_TOKENS = re.compile(
    r"(?P<calendar>(?<![\w+\-\u2212.$/])"
    rf"(?>{_ISO}|{_DAY_FIRST}|{_MONTH_FIRST}|{_TIME})"
    rf"(?![\w$/+\-\u2212:]|[.,][0-9]|[ \t]*(?:[%‰‱٪$]|{_UNIT_WORD})))"
    rf"|{_MARKER}|{_NUMBER}"
)
_VALID_NUMBER = re.compile(
    r"(?P<prefix>(?:[+\-\u2212][ \t]*\$?[ \t]*|\$[ \t]*[+\-\u2212]?[ \t]*)?)"
    r"(?P<digits>(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?|\.[0-9]+)"
    r"(?P<suffix>[ \t]*[%$])?"
)
_AFTER_MARKER = re.compile(
    rf"[\w%‰‱٪$]|[.\-–\u2212/][0-9]"
    rf"|[ \t]*(?:[%‰‱٪$]|{_UNIT_WORD}|[+\-\u2212–\u00d7*/^:][ \t]*\.?[0-9])"
)
_METRIC_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?")


@dataclass(frozen=True)
class _Number:
    spelling: str
    position: int
    literal: Decimal | None
    ref: str | None
    exempt: bool = False
    misplaced: bool = False


def _number_syntax(text: str) -> str:
    """Keep offsets while reducing currency signs and exposing Unicode numerals."""
    if text.isascii():
        return text

    def expose(char: str) -> str:
        if char.isascii():
            return char
        kind = category(char)
        if kind == "Sc":
            return "$"
        if kind == "Cf":
            return " "
        if char.isnumeric():
            return "0"
        if kind == "Pd" and char != "-":
            return "\u2212"
        equivalent = normalize("NFKC", char)
        if len(equivalent) == 1 and equivalent in "+-%.,/()":
            return equivalent
        return char

    return "".join(map(expose, text))


def _is_calendar(spelling: str) -> bool:
    try:
        if re.match(_ISO_DATE, spelling):
            date.fromisoformat(spelling[:10])
            if len(spelling) > 10:
                time.fromisoformat(spelling[11:])
        elif ":" in spelling:
            meridiem = spelling[-2:].lower() in {"am", "pm"}
            clock = spelling[:-2].rstrip(" ") if meridiem else spelling
            hour, tail = clock.split(":", 1)
            if meridiem and not 1 <= int(hour) <= 12:
                return False
            time.fromisoformat(f"{hour.zfill(2)}:{tail}")
        else:
            first, second, *rest = spelling.lower().replace(",", "").split()
            if first in _MONTHS and rest:
                date(int(rest[0]), _MONTHS[first], int(second))
            elif first in _MONTHS:
                date(int(second), _MONTHS[first], 1)
            else:
                date(int(rest[0]), _MONTHS[second], int(first))
    except ValueError, KeyError:
        return False
    return True


def _decimal(spelling: str) -> Decimal | None:
    # Preserve non-ASCII numerals for validation. The scanner's substitutions
    # only ensure that they are reported as unsupported.
    formatted = "".join("$" if category(c) == "Sc" else c for c in spelling)
    found = _VALID_NUMBER.fullmatch(formatted)
    if found is None:
        return None
    prefix, digits, suffix = found.groups()
    suffix = (suffix or "").strip()
    if suffix and "$" in prefix:
        return None
    sign = "-" if "-" in prefix or "\u2212" in prefix else ""
    amount = Decimal(sign + digits.replace(",", ""))
    if suffix == "%":
        parts = amount.as_tuple()
        return Decimal((parts.sign, parts.digits, int(parts.exponent) - 2))
    return amount


def _numbers(text: str) -> Iterator[_Number]:
    syntax = _number_syntax(_BULLET.sub(r"\1 ", text))
    consumed = 0
    for token in _TOKENS.finditer(syntax):
        start, end = token.span()
        if start < consumed:
            continue
        if token["ref"] is not None:
            # A standalone metric id can cite a definition without a number.
            # A loose query marker cannot stand in for an adjacent citation.
            yield _Number(text[start:end], start, None, text[start + 1 : end - 1])
            continue
        marker = _AFTER_NUMBER.match(text, end)
        ref = marker["ref"] if marker else None
        consumed = marker.end() if marker else end
        spelling = text[start:end]
        if token["calendar"] is not None:
            # A calendar token must be valid as a whole, with its original digits.
            exempt = spelling.isascii() and _is_calendar(spelling)
            literal = None
        else:
            exempt = False
            literal = _decimal(spelling)
        preceding = start
        while preceding > 0 and syntax[preceding - 1] in " \t":
            preceding -= 1
        before = syntax[preceding - 1 : preceding]
        ambiguous_sign = (start > 0 and syntax[start - 1] in "+-\u2212±~≈$") or (
            before == "(" and "$" in syntax[start:end]
        )
        misplaced = ambiguous_sign or (
            _AFTER_MARKER.match(syntax, consumed) is not None
            if marker is not None
            else _MARKER_START.match(text, end) is not None
        )
        yield _Number(spelling, start, literal, ref, exempt, misplaced)


def _task_literal(text: str, number: _Number) -> bool:
    end = number.position + len(number.spelling)
    return (
        number.literal is not None
        and not number.misplaced
        and (number.position == 0 or not _word_char(text[number.position - 1]))
        and (end == len(text) or not _word_char(text[end]))
    )


def _word_char(char: str) -> bool:
    return char.isalnum() or char == "_"


class _QueryNumbers(BaseModel):
    citation: Citation
    cells: list[int | float]

    @classmethod
    def from_result(cls, result: QueryResult) -> Self:
        return cls(
            citation=Citation(
                ref=f"q:{result.query_id}", tables=result.tables, at=result.at
            ),
            cells=list(
                dict.fromkeys(
                    cell
                    for row in result.rows
                    for cell in row
                    if type(cell) is int
                    or (type(cell) is float and abs(cell) < float("inf"))
                )
            ),
        )


def _matches(amount: Decimal, query: _QueryNumbers) -> bool:
    # An explicit context keeps decimal settings elsewhere in the process from
    # affecting a verdict. One spare digit permits a rounded carry.
    context = Context(
        prec=len(amount.as_tuple().digits) + 1,
        rounding=ROUND_HALF_UP,
        Emin=MIN_EMIN,
        Emax=MAX_EMAX,
        clamp=0,
        traps=[],
    )
    return any(
        context.quantize(Decimal(cell if type(cell) is int else str(cell)), amount)
        == amount
        for cell in query.cells
    )


@dataclass
class CitationReport:
    checked: int = 0
    problems: list[CitationProblem] = field(default_factory=list)
    sources: dict[str, Citation] = field(default_factory=dict)

    def problems_text(self) -> str:
        return json.dumps(
            [p.model_dump(exclude_none=True) for p in self.problems], ensure_ascii=False
        )


def _inspect(
    answer: str,
    queries: Mapping[str, _QueryNumbers],
    task: str,
    metrics: Mapping[str, MetricDefinition | None],
) -> CitationReport:
    copied = {n.spelling for n in _numbers(task) if _task_literal(task, n)}
    report = CitationReport()
    for number in _numbers(answer):
        ref = number.ref
        if ref is None and (
            (number.exempt and not number.misplaced)
            or (number.spelling in copied and _task_literal(answer, number))
        ):
            continue
        reason, source = _verify_number(number, queries, metrics)
        if reason is not None or number.spelling != f"[{ref}]":
            report.checked += 1
        if reason is not None:
            report.problems.append(
                CitationProblem(
                    number=number.spelling,
                    position=number.position,
                    reason=reason,
                    ref=ref,
                )
            )
        elif source is not None:
            report.sources.setdefault(source.ref, source)
    return report


def _verify_number(
    number: _Number,
    queries: Mapping[str, _QueryNumbers],
    metrics: Mapping[str, MetricDefinition | None],
) -> tuple[Literal["uncited", "unknown_query", "no_match"] | None, Citation | None]:
    ref = number.ref
    if ref is None:
        return "uncited", None
    kind, name = ref.split(":", 1)
    if kind == "metric":
        if name not in metrics:
            return "unknown_query", None
        definition = metrics[name]
        evidence = _METRIC_NUMBER.findall(name)
        if definition is not None:
            for value in (
                definition.label,
                definition.description,
                definition.expression,
            ):
                evidence.extend(
                    n.spelling for n in _numbers(value) if n.literal is not None
                )
        if not number.misplaced and (
            number.spelling == f"[{ref}]"
            or (number.literal is not None and number.spelling in evidence)
        ):
            return None, Citation(
                ref=ref, tables=[definition.table] if definition else []
            )
        return "no_match", None
    query = queries.get(name)
    if query is None:
        return "unknown_query", None
    if (
        number.misplaced
        or number.literal is None
        or not _matches(number.literal, query)
    ):
        return "no_match", None
    return None, query.citation


def check_citations(
    answer: str,
    queries: Mapping[str, QueryResult],
    *,
    task: str,
    metrics: Collection[str] = (),
) -> list[CitationProblem]:
    """Find unsupported, uncited and mismatched numbers with their text offsets."""
    numbers = {
        query_id: _QueryNumbers.from_result(query)
        for query_id, query in queries.items()
        if query_id == query.query_id
    }
    return _inspect(answer, numbers, task, dict.fromkeys(metrics)).problems


class CitationEvidence(BaseModel):
    """The settled SQL and metric results of one agent in one run."""

    queries: dict[str, _QueryNumbers] = Field(default_factory=dict)
    metrics: dict[str, MetricDefinition] = Field(default_factory=dict)

    def add_result(self, tool: str, value: JsonValue) -> None:
        """Capture a result using the same JSON object or text JSON seen by tools."""
        if tool not in {"sql", "search_metrics"}:
            return
        if isinstance(value, str):
            try:
                value = json.loads(value)
                # Python's JSON decoder also accepts non-finite numbers, which
                # cannot be saved in a tool-loop state.
                json.dumps(value, allow_nan=False)
            except ValueError, RecursionError:
                return
        if tool == "sql":
            try:
                query = QueryResult.model_validate(value, strict=True)
            except ValidationError:
                return
            if all(len(row) == len(query.columns) for row in query.rows):
                self.queries[query.query_id] = _QueryNumbers.from_result(query)
        elif isinstance(value, list):
            for result in value:
                try:
                    definition = MetricDefinition.model_validate(result, strict=True)
                except ValidationError:
                    continue
                if definition.metric_id == f"metric:{definition.name}":
                    self.metrics[definition.name] = definition

    def inspect(self, answer: JsonValue, *, task: str) -> CitationReport:
        rendered = (
            answer
            if isinstance(answer, str)
            else json.dumps(answer, ensure_ascii=False)
        )
        return _inspect(rendered, self.queries, task, self.metrics)


class CitationGrader:
    """An E5 scorer over the answer and the root agent's recorded tool results."""

    name = "citations"
    version = "1"

    async def score(self, record: RunRecord, expected: JsonValue) -> Score:
        if record.answer is None:
            return Score(
                value=0.0,
                passed=False,
                reason="Run produced no answer.",
                grader=self.name,
                grader_version=self.version,
            )
        evidence = CitationEvidence()
        for effect in record.effects:
            if (
                effect.path.startswith("tool:")
                and "/" not in effect.path
                and effect.kind.startswith("tool:")
            ):
                evidence.add_result(effect.kind.removeprefix("tool:"), effect.result)
        task = record.input if isinstance(record.input, str) else ""
        report = evidence.inspect(record.answer, task=task)
        bad = len(report.problems)
        return Score(
            value=(report.checked - bad) / report.checked if report.checked else 1.0,
            passed=bad == 0,
            reason=report.problems_text() if bad else "All checked citations matched.",
            grader=self.name,
            grader_version=self.version,
        )
