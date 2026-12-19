"""Read the public GA4 sample through the optional BigQuery Python client."""

import json
from collections.abc import Iterator
from importlib import import_module

from contract.extras import extra_imports

DATASET = "bigquery-public-data.ga4_obfuscated_sample_ecommerce"
COLUMNS = ("event_date", "event_name", "device_category")

# The manifest pins the serialized projection. Ordering
# ties have identical output values, including across different event tables.
_QUERY = f"""
WITH projected AS (
    SELECT event_date, event_name, device.category AS device_category
    FROM `{DATASET}.events_*`
    WHERE _TABLE_SUFFIX BETWEEN @start AND @end
)
SELECT event_date, event_name, device_category
FROM projected
ORDER BY FARM_FINGERPRINT(TO_JSON_STRING(projected)), TO_JSON_STRING(projected)
LIMIT @row_count
"""


def ga4_rows(
    credentials_json: str, start: str, end: str, row_count: int
) -> Iterator[tuple[str | None, ...]]:
    """Read at most row_count events from inclusive YYYYMMDD table suffixes."""
    credentials = json.loads(credentials_json)
    project = credentials.get("project_id")
    if not project:
        raise ValueError("GA4 BigQuery credential must specify its personal project_id")
    with extra_imports("ga4"):
        bigquery = import_module("google.cloud.bigquery")
    config = bigquery.QueryJobConfig(
        maximum_bytes_billed=2**30,
        query_parameters=[
            bigquery.ScalarQueryParameter("start", "STRING", start),
            bigquery.ScalarQueryParameter("end", "STRING", end),
            bigquery.ScalarQueryParameter("row_count", "INT64", row_count),
        ],
    )
    with bigquery.Client.from_service_account_info(
        credentials, project=project, location="US"
    ) as client:
        job = client.query(_QUERY, job_config=config, timeout=60)
        for row in job.result(timeout=120):
            yield tuple(row[column] for column in COLUMNS)
