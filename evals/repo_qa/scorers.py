"""Score citation provenance and required source coverage from a completed run."""

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from contract.evals import Score
from contract.records import RunRecord
from examples.repo_qa.brain import RepoAnswer, SourceCitation, SourceRead


class Sources(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    files: list[str] = Field(min_length=1)
    adrs: list[str] = Field(min_length=1)


def _matches(record: RunRecord) -> list[tuple[SourceCitation, bool]]:
    try:
        answer = RepoAnswer.model_validate(record.answer)
    except ValidationError:
        return []

    reads = []
    for effect in record.effects:
        if (
            effect.kind != "tool:read_source"
            or not effect.path.startswith("tool:")
            or "/" in effect.path
        ):
            continue
        try:
            read = SourceRead.model_validate(effect.result)
        except ValidationError:
            continue  # failures and withheld results carry no source lines
        if 0 < len(read.lines) == read.end - read.start + 1:
            reads.append(read)

    return [
        (citation, any(read.covers(citation) for read in reads))
        for claim in answer.claims
        for citation in claim.citations
    ]


class CitationGrounding:
    name = "citation_grounding"
    version = "1"

    async def score(self, record: RunRecord, expected: JsonValue) -> Score:
        matches = _matches(record)
        backed = sum(matched for _, matched in matches)
        return Score(
            value=backed / len(matches) if matches else 0,
            passed=bool(matches) and backed == len(matches),
            reason=(
                f"{backed}/{len(matches)} citations match recorded source lines"
                if matches
                else "No cited claims in the answer"
            ),
            grader=self.name,
            grader_version=self.version,
        )


class SourceCoverage:
    name = "source_coverage"
    version = "1"

    async def score(self, record: RunRecord, expected: JsonValue) -> Score:
        sources = Sources.model_validate(expected)
        required = set(sources.files + sources.adrs)
        cited = {citation.path for citation, matched in _matches(record) if matched}
        missing = required - cited
        return Score(
            value=len(required & cited) / len(required),
            passed=not missing,
            reason=(
                "Missing grounded citations for " + ", ".join(sorted(missing))
                if missing
                else "All required files and ADRs have grounded citations"
            ),
            grader=self.name,
            grader_version=self.version,
        )


SCORERS = (CitationGrounding(), SourceCoverage())
