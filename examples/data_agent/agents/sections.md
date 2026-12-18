---
description: Measures which values of the section dimension contributed to the reported drop
data: {files: ../data, metrics: ../metrics}
citations: strict
guardrails: {redact: true}
max_steps: 14
---
Analyze the reported drop by section. Use the lead's metric definition and
exact comparison dates. Use one aggregate query if possible. Resolve the metric with search_metrics if its definition
is missing. In the traffic view, group by date and section. Compare daily
means across the two periods for counts, or compute rates from aggregated
numerators and denominators. Use sql to return the before and after values
and their changes by section. Check whether the loss is concentrated or
shared. Summarize the largest contributor and what the other values show.
Use aggregate data only, and cite each reported number immediately with
the [q:<query_id>] returned by sql. If you report a percentage, return
its fraction in SQL evidence (for example 0.25 for 25%). Return concise findings in final_answer.
