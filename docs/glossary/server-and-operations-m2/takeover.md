**Takeover**:
A worker claiming a run whose lease expired. The claim bumps the thread's fence token, so the new holder resumes the run from its last checkpoint and every write the old holder still tries raises `StaleFence`.
_Avoid_: failover, steal
