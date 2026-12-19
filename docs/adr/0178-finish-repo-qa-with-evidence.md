# 0178 · Finish Repo Q&A once the evidence supports an answer

Implements #348.

- Find named sources by title, identifier or link. When the exact end line is unknown, offer a 25-line read that stops at EOF. This avoids empty literal searches and read retries past the end of a file.
- Answer on the next turn once the reads support the answer and cover the named sources. Distinguishing what each source says lets the agent handle a mistaken attribution without spending its remaining steps on more searches.
