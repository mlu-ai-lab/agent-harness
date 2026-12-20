"""Print Xcode distribution errors without exposing signing credentials."""

import base64
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote

SECRET_NAMES = (
    "APPLE_TEAM_ID",
    "APP_STORE_CONNECT_KEY_ID",
    "APP_STORE_CONNECT_ISSUER_ID",
    "APP_STORE_CONNECT_API_KEY",
    "DOPPLER_TOKEN",
)
ERROR_LINE = re.compile(
    r"\berror\s*(?::|domain\b|\[)|\bitms-\d+\b|"
    r"\bNSLocalized(?:Description|FailureReason)\b|"
    r"\b(?:export|upload|validation)\s+failed\b|"
    r"\baltool\b.*\b(?:error|failed|unable|could not)\b",
    re.IGNORECASE,
)
PEM = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
    re.IGNORECASE | re.DOTALL,
)
AUTHORIZATION = re.compile(
    r"\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+|"
    r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b",
    re.IGNORECASE,
)
CONTROL = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f]")


def diagnostic_lines(paths: list[Path]) -> list[str]:
    variants: set[str] = set()
    for name in SECRET_NAMES:
        value = os.environ.get(name, "").replace("\r\n", "\n")
        for part in {value, value.strip(), *value.splitlines()} - {""}:
            variants.update(
                (
                    part,
                    json.dumps(part)[1:-1],
                    quote(part, safe=""),
                    base64.b64encode(part.encode()).decode(),
                )
            )
    secrets = (
        re.compile(
            "|".join(
                re.escape(part) for part in sorted(variants, key=len, reverse=True)
            ),
            re.IGNORECASE,
        )
        if variants
        else None
    )
    errors: dict[str, None] = {}
    for path in paths:
        try:
            output = path.read_text(errors="replace")
        except OSError:
            continue
        output = PEM.sub("[redacted]", CONTROL.sub("", output))
        output = AUTHORIZATION.sub("[redacted]", output)
        if secrets is not None:
            output = secrets.sub("[redacted]", output)
        for line in output.splitlines():
            if ERROR_LINE.search(line):
                errors[line.strip()] = None
    return list(errors)


if __name__ == "__main__":
    log, temporary = map(Path, sys.argv[1:])
    lines = diagnostic_lines(
        [log, *sorted(temporary.glob("*.xcdistributionlogs/*.log"))]
    )
    for diagnostic in lines:
        print(f"Xcode: {diagnostic}")
    if not lines:
        print("Xcode produced no matching export or upload error lines.")
