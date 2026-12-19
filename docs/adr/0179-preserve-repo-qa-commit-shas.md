# 0179 · Preserve commit SHAs in Repo Q&A citations

Implements #354.

- Treat a complete 40-digit hexadecimal token as an identifier in the Australian mobile and tax file number detectors. Reason: digit runs inside full Git SHAs can match these detectors and corrupt the evidence or its GitHub link. Secret detectors and the other personal-data detectors still scan the entire text.
