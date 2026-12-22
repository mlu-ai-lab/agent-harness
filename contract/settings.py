"""Owner defaults for the shipped harness, read at composition time."""

import json
import os
import tomllib
from pathlib import Path
from typing import Annotated

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    TypeAdapter,
)

from contract.erasure import RECHECK_DELAY
from contract.real_data import DestinationKind, origin
from contract.retention import DEFAULT_DAYS, RETENTION_DAYS, parse_windows
from contract.spend import SpendLimit

PositiveInt = Annotated[int, Field(gt=0)]
NonnegativeInt = Annotated[int, Field(ge=0)]
PositiveNumber = Annotated[FiniteFloat, Field(gt=0)]


class HarnessSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    # None leaves the agent file's or brain's own default in effect.
    model: str | None = Field(None, min_length=1)
    max_steps: PositiveInt | None = None
    max_cost_usd: PositiveNumber | None = None
    timeout_s: PositiveNumber | None = None
    answer_retries: NonnegativeInt | None = None
    text_nudges: NonnegativeInt | None = None
    sandbox_idle_ttl_s: PositiveNumber | None = None
    workspace_max_bytes: PositiveInt | None = None
    compaction_threshold_tokens: PositiveInt | None = None
    compaction_keep_tokens: PositiveInt | None = None
    guardrails_redact: bool | None = None
    memory_recall_limit: Annotated[int, Field(ge=1, le=20)] | None = None

    run_step_budget: PositiveInt = 500
    max_output_tokens: PositiveInt = 4096
    reasoning_max_output_tokens: PositiveInt = 8192
    max_request_body_bytes: PositiveInt = 8 * 1024 * 1024
    worker_max_attempts: PositiveInt = 3
    real_data: bool = False
    real_data_retention_days: PositiveNumber = DEFAULT_DAYS
    erasure_recheck_delay_s: PositiveNumber = RECHECK_DELAY
    destination_allowlist: dict[
        DestinationKind, tuple[Annotated[str, AfterValidator(origin)], ...]
    ] = Field(default_factory=dict)
    mcp_safe_tools: dict[str, frozenset[str]] = Field(default_factory=dict)
    spend: list[SpendLimit] = Field(default_factory=list)
    retention_days: dict[str, Annotated[FiniteFloat, Field(strict=True, gt=0)]] = Field(
        default_factory=dict
    )


# These original environment settings keep their existing readers, formats and
# scope (including the shell-only spend override).
_LEGACY_ENV = {"max_request_body_bytes", "retention_days", "spend"}


def load_settings() -> HarnessSettings:
    configured = os.environ.get("HARNESS_CONFIG")
    path = Path(configured) if configured is not None else Path("harness.toml")
    try:
        with path.open("rb") as stream:
            values = tomllib.load(stream)
    except FileNotFoundError as error:
        if configured is not None:
            raise ValueError(f"HARNESS_CONFIG file does not exist: {path}") from error
        values = {}
    except OSError as error:
        raise ValueError(f"Cannot read harness settings: {error}") from error
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"{path}: {error}") from error

    for name in HarnessSettings.model_fields.keys() - _LEGACY_ENV:
        key = f"HARNESS_{name.upper()}"
        if (raw := os.environ.get(key)) is not None:
            if name in {"mcp_safe_tools", "destination_allowlist"}:
                try:
                    values[name] = json.loads(raw)
                except json.JSONDecodeError as error:
                    raise ValueError(f"{key} must be a JSON object") from error
            else:
                values[name] = raw
    return HarnessSettings(**values)


def request_body_limit() -> int:
    key = "HARNESS_MAX_REQUEST_BODY_BYTES"
    configured = os.environ.get(key)
    if configured is None:
        return load_settings().max_request_body_bytes
    try:
        limit = int(configured)
        if limit > 0:
            return limit
    except ValueError:
        pass
    raise ValueError(f"{key} must be a positive integer")


def retention_windows() -> dict[str, float]:
    raw = os.environ.get(RETENTION_DAYS)
    return load_settings().retention_days if raw is None else parse_windows(raw)


def cli_spend_limits() -> list[SpendLimit]:
    raw = os.environ.get("HARNESS_SPEND")
    return (
        load_settings().spend
        if raw is None
        else TypeAdapter(list[SpendLimit]).validate_json(raw)
    )
