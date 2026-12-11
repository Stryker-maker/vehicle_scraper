from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from phase1_common import analyze_csv_quality, file_signature, validate_csv


def empty_identity(schema_version: int) -> dict[str, Any]:
    return {
        "identity_lifecycle_schema_version": schema_version,
        "observed_current_count": 0,
        "tracked_listing_count": 0,
        "new_listing_count": 0,
        "reappeared_listing_count": 0,
        "active_listing_count": 0,
        "current_reappeared_listing_count": 0,
        "missing_listing_count": 0,
        "retired_listing_count": 0,
        "transition_event_count": 0,
        "artifacts": {},
    }


def _append_evidence_failures(
    evidence: dict[str, Any], current_rows: int, failures: list[str]
) -> None:
    if evidence.get("reconciled") is not True:
        failures.append("evidence_reconciliation_failed")
    if evidence.get("pagination_complete") is not True:
        failures.append("pagination_incomplete")
    if int(evidence.get("accepted_records", 0)) < 1:
        failures.append("no_accepted_records")
    if int(evidence.get("accepted_records", 0)) != current_rows:
        failures.append("accepted_output_count_mismatch")


def _update_identity_if_eligible(
    *,
    identity: dict[str, Any],
    identity_updater: Callable[..., dict[str, Any]],
    root: Path,
    config: dict[str, Any],
    source: str,
    active_run: str,
    completed_at: str,
    evidence: dict[str, Any],
    current_rows: int,
    failures: list[str],
) -> tuple[dict[str, Any], str | None]:
    if failures:
        return identity, None
    try:
        identity = identity_updater(
            root=root,
            config=config,
            source=source,
            run_id=active_run,
            observed_at_utc=completed_at,
            accepted_artifact=str(evidence["artifacts"]["accepted"]),
            adapter_records_artifact=str(
                evidence.get("source_adapter_artifacts", {}).get("records") or ""
            ) or None,
        )
    except Exception as exc:
        failures.append("identity_lifecycle_failed")
        return identity, f"{type(exc).__name__}: {exc}"
    if int(identity.get("observed_current_count", -1)) != current_rows:
        failures.append("identity_current_count_mismatch")
    return identity, None


def build_source_evidence_and_identity(
    *,
    root: Path,
    config: dict[str, Any],
    source: str,
    active_run: str,
    completed_at: str,
    fresh: bool,
    validation: dict[str, Any],
    current_rows: int,
    failures: list[str],
    empty_evidence_factory: Callable[[], dict[str, Any]],
    evidence_builder: Callable[..., dict[str, Any]],
    identity_updater: Callable[..., dict[str, Any]],
    identity_schema_version: int,
) -> tuple[dict[str, Any], str | None, dict[str, Any], str | None]:
    evidence = empty_evidence_factory()
    evidence_error: str | None = None
    identity = empty_identity(identity_schema_version)
    identity_error: str | None = None
    if fresh and validation["schema_valid"]:
        try:
            evidence = evidence_builder(
                root=root,
                config=config,
                run_id=active_run,
                completed_at_utc=completed_at,
            )
        except Exception as exc:
            evidence_error = f"{type(exc).__name__}: {exc}"
            failures.append("canonical_evidence_failed")
        else:
            _append_evidence_failures(evidence, current_rows, failures)
            identity, identity_error = _update_identity_if_eligible(
                identity=identity,
                identity_updater=identity_updater,
                root=root,
                config=config,
                source=source,
                active_run=active_run,
                completed_at=completed_at,
                evidence=evidence,
                current_rows=current_rows,
                failures=failures,
            )
    return evidence, evidence_error, identity, identity_error


def assess_source_output(
    output_path: Path,
    *,
    before_signature: tuple[int, int] | None,
    started_ns: int,
    returncode: int | None,
    timed_out: bool,
) -> tuple[bool, dict[str, Any], int, int, int, list[str]]:
    after_signature = file_signature(output_path)
    fresh = bool(
        after_signature
        and (
            before_signature is None
            or after_signature != before_signature
            or after_signature[0] >= started_ns
        )
    )
    validation = validate_csv(output_path)
    observed_rows = int(validation["row_count"])
    current_rows = observed_rows if fresh else 0
    stale_rows = observed_rows if output_path.exists() and not fresh else 0
    failures: list[str] = []
    if timed_out:
        failures.append("collector_timed_out")
    elif returncode != 0:
        failures.append("collector_command_failed")
    if not fresh:
        failures.append("no_fresh_output")
    if fresh and not validation["schema_valid"]:
        failures.append("invalid_output_schema")
    if fresh and current_rows < 1:
        failures.append("empty_output")
    return fresh, validation, observed_rows, current_rows, stale_rows, failures


def collector_status_name(
    timed_out: bool, returncode: int | None, failures: list[str]
) -> str:
    if timed_out:
        return "timed_out"
    if returncode not in (0, None):
        return "failed"
    return "degraded" if failures else "success"


def resolve_config_path(root: Path, config_path: Path) -> Path:
    """Resolve a configuration path and reject paths outside the repository root."""
    resolved_root = root.resolve(strict=True)
    candidate = config_path if config_path.is_absolute() else resolved_root / config_path
    resolved_path = candidate.resolve(strict=True)
    try:
        resolved_path.relative_to(resolved_root)
    except ValueError:
        raise ValueError(
            "Configuration path must resolve within the repository root"
        ) from None
    return resolved_path


def restore_config_if_mutated(
    root: Path,
    config_path: Path,
    original_config: bytes,
    failures: list[str],
    *,
    expected_config_path: Path | None = None,
) -> bool:
    try:
        safe_config_path = resolve_config_path(root, config_path)
    except (OSError, RuntimeError, ValueError):
        failures.append("approved_config_path_rejected")
        return False
    if (
        expected_config_path is not None
        and safe_config_path != expected_config_path
    ):
        failures.append("approved_config_path_rejected")
        return False
    config_isolated = safe_config_path.read_bytes() == original_config
    if not config_isolated:
        safe_config_path.write_bytes(original_config)
        failures.append("approved_config_mutated")
    return config_isolated


def collector_quality_report(
    output_path: Path,
    source: str,
    fresh: bool,
    schema_valid: bool,
    stale_rows: int,
) -> dict[str, Any]:
    if fresh and schema_valid:
        return analyze_csv_quality(output_path, source)
    status = "not_evaluated_stale_output" if stale_rows else "not_evaluated"
    return {
        "data_quality_status": status,
        "quality_warning_rows": 0,
        "quality_warning_count": 0,
        "quality_warning_summary": {},
    }
