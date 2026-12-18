**Feedback**:
A rating (a number; thumbs up is 1, down 0), labels and an optional comment one user gives on one run, kept per tenant beside earlier ones and never changing the run. With tracing on, it also reaches the run's trace as Langfuse scores: `rating`, and one per label with value 1 (E4, ADR 0141).
_Avoid_: score (that is what Langfuse keeps, or what a scorer returns), eval
