# 0259 · Save masked eval cases with their record

Status: accepted for R1.4 (#465).

The admin can save a finished run recorded in real-data mode as a tenant-local
eval case with an independent masked run record for offline scoring. Use the run
ID as the case ID. The run's answer is the initial expected value. Omit the
runner identity and trace reference. Retention can delete the original run
and its replay artifacts. Erasure removes saved cases that contain the code.

Reason: An eval case can outlive the original run without gaining access to live sources or the runner's identity.
