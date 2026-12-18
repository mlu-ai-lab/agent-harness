"""Same-seed comparisons isolate the planted changes from the baseline noise."""

import pytest

from scripts.news_data import CAUSES, generate
from tests.m3 import DIMENSIONS, metric_value, read_csv


@pytest.mark.parametrize("kind", list(CAUSES))
def test_planting_preserves_the_baseline_outside_the_affected_rows(tmp_path, kind):
    baseline_dir, planted_dir = tmp_path / "baseline", tmp_path / "planted"
    generate(91, None, baseline_dir)
    truth = generate(91, kind, planted_dir)
    affected_slice = truth["slice"]
    for baseline, planted in zip(
        read_csv(baseline_dir / "traffic.csv"),
        read_csv(planted_dir / "traffic.csv"),
        strict=True,
    ):
        for column in ("date", *DIMENSIONS):
            assert planted[column] == baseline[column]
        affected = baseline["date"] >= truth["start"] and (
            affected_slice is None
            or baseline[affected_slice["dimension"]] == affected_slice["value"]
        )
        if affected:
            metric = truth["metric"]
            assert metric_value([planted], metric) < metric_value([baseline], metric)
        else:
            assert planted == baseline

    assert (planted_dir / "subscribers.csv").read_bytes() == (
        baseline_dir / "subscribers.csv"
    ).read_bytes()


def test_ratio_drop_leaves_clicks_and_sessions_unchanged(tmp_path):
    baseline_dir, planted_dir = tmp_path / "baseline", tmp_path / "planted"
    generate(23, None, baseline_dir)
    truth = generate(23, "lower_ctr", planted_dir)
    assert truth["metric"] == "clicks/impressions"
    for baseline, planted in zip(
        read_csv(baseline_dir / "traffic.csv"),
        read_csv(planted_dir / "traffic.csv"),
        strict=True,
    ):
        assert planted["clicks"] == baseline["clicks"]
        assert planted["sessions"] == baseline["sessions"]
