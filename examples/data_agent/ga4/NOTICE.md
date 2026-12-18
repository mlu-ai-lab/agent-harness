# Google Analytics 4 sample

The source is Google's obfuscated merchandise-store dataset,
`bigquery-public-data.ga4_obfuscated_sample_ecommerce`.

[BigQuery public datasets](https://docs.cloud.google.com/bigquery/public-data)
and the [GA4 sample guide](https://developers.google.com/analytics/bigquery/web-ecommerce-demo-dataset)
describe access and querying. The guide's CC BY 4.0 and Apache 2.0 notices
cover its documentation and code samples. The
[BigQuery listing](https://console.cloud.google.com/bigquery?d=ga4_obfuscated_sample_ecommerce&p=bigquery-public-data&page=table&t=events_20210131)
requires sign-in. We could not verify a redistribution grant for the event
rows, so ADR 0111 uses a nightly download and Git tracks only the manifest.

The date range is inclusive. The manifest's row count is the required sample
size. A null checksum means the first credentialed fetch is pending. The GA4 nightly workflow
reports the observed row count and checksum in the job summary for review.
Verified downloads remain on the runner for the duration of the job.
