# 0128 · Fetch the GA4 sample only in nightly

Status: accepted, 2026-12-18 (#218, ADR 0111)

- Keep the event rows on the runner. Reason: the [BigQuery public-dataset guide](https://docs.cloud.google.com/bigquery/public-data) describes query access and the [GA4 guide](https://developers.google.com/analytics/bigquery/web-ecommerce-demo-dataset) licenses the page and example code, with no verified grant to redistribute the linked dataset.
- Use the pinned `google-cloud-bigquery` extra in `ports/bigquery.py` to fetch a fixed projection from the public dataset. Reason: the SDK handles the temporary BigQuery query job and the agent can keep using its DuckDB `sql` tool over a small CSV.
- Use the personal project supplied via the `GA4_BIGQUERY_CREDENTIALS` nightly repository secret. Reason: the public demo needs an authenticated query job independent of any company credential.
- Report the first fetch's observed count and SHA-256 for review and publish subsequent downloads only when they match the manifest. Reason: the checked-in metadata can freeze the bytes once a credentialed fetch has observed them.

Open edge: [#268](https://github.com/mlu-ai/agent-harness/issues/268) provisions the personal credential and pins the first verified result. #229 owns the live data-agent question.
