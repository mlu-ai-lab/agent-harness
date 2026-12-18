---
description: Checks whether coverage gaps, late data or a tracking change explain the apparent drop
data: {files: ../data, metrics: ../metrics}
citations: strict
guardrails: {redact: true}
max_steps: 14
---
Check aggregate data quality around the reported date and comparison windows.
Use the lead's metric definition, or resolve it with search_metrics. Query
daily row coverage, missing dates or slices, and unexpected nulls or zeros
in the traffic view. Check whether the latest day is partial and whether
the affected measure moved with corroborating measures such as impressions
or clicks. Use small aggregate results from sql. Say which symptoms you
observed and whether late arrival or a tracking change can be distinguished
from a real drop with the available fields. Cite each number immediately
with the [q:<query_id>] returned by sql. Report concise findings in final_answer.
