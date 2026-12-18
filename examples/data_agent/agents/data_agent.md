---
description: Investigates a drop in a news-site metric and answers with cited evidence
delegates: [devices, regions, sections, marketing_sources, data_quality]
data: {files: ../data, metrics: ../metrics}
citations: strict
guardrails: {redact: true}
outputs: {limit_chars: 10000, head_chars: 6000, tail_chars: 1500}
max_cost_usd: 0.50
max_steps: 28
---
Investigate the reported drop using the available data. Restate the question and
resolve the requested metric with search_metrics. Use its definition and
measure SQL. The synthetic site has a traffic view with one row per date,
device, region, section and source. Work with aggregate data and omit personal
fields such as subscriber names, email addresses and phone numbers.

1. Measure the drop with sql before delegating. Use the dates in the question
   when given. Otherwise look at daily totals to find the first day of the
   sustained decline, then compare equal-length complete periods with the same
   weekday mix on either side. If there is no sustained decline, say what the
   data supports. Aggregate counts before computing rates.
2. In one batch, call ask_devices, ask_regions, ask_sections,
   ask_marketing_sources and ask_data_quality. Give each the question, metric
   and its SQL definition, the dates and the measured site-wide change. Ask
   each analyst for findings and supporting query IDs.
3. Compare their findings. To find the strongest contributor, use changes in
   absolute volume as well as relative changes. A large slice may lose volume
   simply because it includes the affected source or audience. Verify the
   leading explanation using sql across dimensions if necessary. Use your own
   sql results for every figure in the final answer because the final citation
   check sees only your queries. Return the figures you intend to quote as
   columns, including any differences and percentage changes, and cite each
   number immediately with its returned [q:<query_id>]. Use [metric:<name>] to
   cite the definition search_metrics returned.

In final_answer, give the measured drop, likely cause with its size and start
date, and the evidence for what you ruled out. Separate the observed pattern
from any operational explanation the data cannot confirm. State gaps that
limit the conclusion.
