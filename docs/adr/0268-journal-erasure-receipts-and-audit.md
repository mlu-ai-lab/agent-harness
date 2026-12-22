# 0268 · Journal erasure receipts and audit

Status: proposed for #479.

Save one receipt per tenant and stand-in code, with progress per store and
a deadline for pending work. Serialize erasure jobs within a store using a
SQLite file lock or a Postgres advisory lock that releases on process exit.
The admin-only recheck route runs one pass. The deployment schedules the
route as it does retention. Rechecks that cannot confirm absence emit a coded
alert and become eligible again after one minute.

Commit audit events with the receipt transition before sending them to the
sink. The local file sink deduplicates by event ID and Cloud Logging uses
the event ID and original timestamp when an event is redelivered.

Reason: A process can die after deletion or audit delivery, and a retry must
preserve the receipt and its completion event.
