"""G7 (M3, #229): the data agent's eval suite (E3, ADR 0111, ADR 0112).

`evals/data_agent/` holds at least 20 cases as YAML in `cases/`, each a `Case`
with a task, an expected cause and labels, tags and a frozen environment (a
generator seed and cause whose checksum matches, or a recorded run); 20% to 30%
are tagged `held-out`; `scorers.py` sits beside them. Nothing in `evals/` or the
data agent's folder holds company data: only `example.com` addresses, and the
GA4 public sample's own identifiers.
"""

import re

import pytest
import yaml

from contract.evals import HELD_OUT, Case
from tests.m3 import ROOT

pytestmark = pytest.mark.xfail(strict=True, reason="#229")

SUITE = ROOT / "evals" / "data_agent"
EMAIL = re.compile(r"[\w.+-]+@([\w-]+\.)+[a-z]{2,}", re.IGNORECASE)
URL_HOSTS = re.compile(r"https?://([\w.-]+)")
# Hosts a public case or fixture may name: the dataset's and the tools' docs.
PUBLIC_HOSTS = {
    "example.com",
    "console.cloud.google.com",
    "developers.google.com",
    "support.google.com",
    "docs.getdbt.com",
    "github.com",
}


def cases():
    found = sorted((SUITE / "cases").glob("*.y*ml"))
    return [Case.model_validate(yaml.safe_load(p.read_text())) for p in found]


def test_G7_at_least_20_cases_each_with_a_frozen_environment():
    loaded = cases()
    assert len(loaded) >= 20
    assert len({c.case_id for c in loaded}) == len(loaded)
    for case in loaded:
        assert case.task.strip()
        assert isinstance(case.expected, dict) and "cause" in case.expected, (
            case.case_id
        )
        assert case.tags, case.case_id
        env = case.environment
        generated = (
            env.generator == "news_data" and env.seed is not None and env.checksum
        )
        assert generated or env.recording, case.case_id


def test_G7_each_generated_environment_matches_its_checksum(tmp_path):
    from scripts.news_data import checksum, generate

    generated = [c for c in cases() if c.environment.generator == "news_data"]
    assert generated  # most cases plant a cause in fresh synthetic data
    for case in generated:
        env = case.environment
        if env.generator != "news_data":
            continue
        folder = tmp_path / case.case_id
        generate(env.seed, env.cause, folder)
        assert checksum(folder) == env.checksum, case.case_id


def test_G7_a_quarter_are_held_out():
    loaded = cases()
    held = sum(HELD_OUT in c.tags for c in loaded)
    assert 0.2 <= held / len(loaded) <= 0.3, (held, len(loaded))


def test_G7_the_scorers_sit_beside_the_cases():
    assert (SUITE / "scorers.py").is_file()


def test_G7_no_company_data_in_the_suite_or_the_data_agent():
    folders = [SUITE, ROOT / "examples" / "data_agent"]
    for folder in folders:
        assert folder.is_dir(), folder
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            if path.suffix in {".parquet", ".duckdb"}:
                continue  # binary GA4 slice: its manifest names its columns
            text = path.read_text(errors="replace")
            for match in EMAIL.finditer(text):
                assert match.group(0).lower().endswith("@example.com"), (
                    path,
                    match.group(0),
                )
            for host in URL_HOSTS.findall(text):
                assert host in PUBLIC_HOSTS or host.endswith(".example.com"), (
                    path,
                    host,
                )
