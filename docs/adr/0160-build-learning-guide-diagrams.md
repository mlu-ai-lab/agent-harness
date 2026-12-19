# 0160 · Build the learning guide diagrams from the checkout

Implements the docs site decision in #328, 2026-12-19.

- Render the checked-in Archify specification with the pinned release and cite current files. Reason: the guided view stays available and its older line ranges cannot point at unrelated code after a move.
- Publish Graphify's structural graph for tracked Python and Markdown, grouped by repository area, as HTML and JSON with commit-pinned source links. Reason: developers and the Q&A bot can follow the same source evidence without a model or credentials in the build.
