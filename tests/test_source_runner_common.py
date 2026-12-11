import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from autotrader_run import run_autotrader
from identity_lifecycle import IDENTITY_LIFECYCLE_SCHEMA_VERSION
from kijiji_run import run_kijiji
from source_runner_common import (
    assess_source_output,
    build_source_evidence_and_identity,
    collector_quality_report,
    collector_status_name,
    empty_identity,
    restore_config_if_mutated,
    resolve_config_path,
)


class SourceRunnerCommonTests(unittest.TestCase):
    def test_empty_identity_preserves_schema_and_zeroed_fields(self):
        identity = empty_identity(IDENTITY_LIFECYCLE_SCHEMA_VERSION)

        self.assertEqual(
            identity["identity_lifecycle_schema_version"],
            IDENTITY_LIFECYCLE_SCHEMA_VERSION,
        )
        self.assertEqual(identity["observed_current_count"], 0)
        self.assertEqual(identity["artifacts"], {})

    def test_assess_source_output_classifies_fresh_valid_output(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "latest.csv"
            output.write_text(
                "listing_id,url,source,price,mileage,location,distance_km\n"
                "one,https://example.test/one,autotrader,100,10,Red Deer,1\n",
                encoding="utf-8",
            )
            result = assess_source_output(
                output,
                before_signature=None,
                started_ns=0,
                returncode=0,
                timed_out=False,
            )

        fresh, validation, observed, current, stale, failures = result
        self.assertTrue(fresh)
        self.assertTrue(validation["schema_valid"])
        self.assertEqual((observed, current, stale), (1, 1, 0))
        self.assertEqual(failures, [])

    def test_assess_source_output_preserves_stale_and_timeout_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "latest.csv"
            output.write_text(
                "listing_id,url,source,price,mileage,location,distance_km\n"
                "one,https://example.test/one,kijiji,100,10,Red Deer,1\n",
                encoding="utf-8",
            )
            signature = (output.stat().st_mtime_ns, output.stat().st_size)
            result = assess_source_output(
                output,
                before_signature=signature,
                started_ns=output.stat().st_mtime_ns + 1,
                returncode=None,
                timed_out=True,
            )

        fresh, _, observed, current, stale, failures = result
        self.assertFalse(fresh)
        self.assertEqual((observed, current, stale), (1, 0, 1))
        self.assertEqual(failures, ["collector_timed_out", "no_fresh_output"])

    def test_collector_status_precedence(self):
        self.assertEqual(collector_status_name(True, 1, []), "timed_out")
        self.assertEqual(collector_status_name(False, 1, []), "failed")
        self.assertEqual(
            collector_status_name(False, 0, ["warning"]), "degraded"
        )
        self.assertEqual(collector_status_name(False, 0, []), "success")

    def test_restore_config_if_mutated_restores_original_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.json"
            original = b'{"approved": true}\n'
            config.write_bytes(b'{"approved": false}\n')
            failures = []

            isolated = restore_config_if_mutated(Path(directory), config, original, failures)

            self.assertFalse(isolated)
            self.assertEqual(config.read_bytes(), original)
            self.assertEqual(failures, ["approved_config_mutated"])


    def test_resolve_config_path_accepts_paths_inside_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "configs" / "vehicle.json"
            config.parent.mkdir()
            config.write_text("{}", encoding="utf-8")

            self.assertEqual(
                resolve_config_path(root, Path("configs/vehicle.json")),
                config.resolve(),
            )
            self.assertEqual(
                resolve_config_path(root, config),
                config.resolve(),
            )

    def test_resolve_config_path_rejects_parent_traversal_before_file_access(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repository"
            root.mkdir()
            outside = Path(directory) / "outside.json"
            outside.write_text('{"outside": true}', encoding="utf-8")

            with (
                patch.object(
                    Path, "read_bytes", side_effect=AssertionError("outside file read")
                ),
                self.assertRaisesRegex(ValueError, "within the repository root"),
            ):
                resolve_config_path(root, Path("../outside.json"))

    def test_resolve_config_path_rejects_absolute_path_outside_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repository"
            root.mkdir()
            outside = Path(directory) / "outside.json"
            outside.write_text("{}", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "within the repository root"):
                resolve_config_path(root, outside)

    def test_resolve_config_path_rejects_symlink_outside_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repository"
            root.mkdir()
            outside = Path(directory) / "outside.json"
            outside.write_text("{}", encoding="utf-8")
            link = root / "vehicle.json"
            link.symlink_to(outside)

            with self.assertRaisesRegex(ValueError, "within the repository root"):
                resolve_config_path(root, link)

    def test_restore_config_if_mutated_accepts_stable_in_repository_alias(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repository"
            root.mkdir()
            target = root / "approved.json"
            target.write_bytes(b'{"approved": true}')
            alias = root / "current.json"
            alias.symlink_to(target)
            failures = []

            isolated = restore_config_if_mutated(
                root,
                alias,
                b'{"approved": true}',
                failures,
                expected_config_path=target.resolve(),
            )

            self.assertTrue(isolated)
            self.assertEqual(target.read_bytes(), b'{"approved": true}')
            self.assertEqual(failures, [])

    def test_restore_config_if_mutated_rejects_symlink_without_writing_outside(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repository"
            root.mkdir()
            outside = Path(directory) / "outside.json"
            outside.write_bytes(b'{"outside": false}')
            config = root / "vehicle.json"
            config.symlink_to(outside)
            failures = []

            with patch.object(
                Path, "write_bytes", side_effect=AssertionError("outside file write")
            ):
                isolated = restore_config_if_mutated(
                    root, config, b'{"approved": true}', failures
                )

            self.assertFalse(isolated)
            self.assertTrue(config.is_symlink())
            self.assertEqual(outside.read_bytes(), b'{"outside": false}')
            self.assertEqual(failures, ["approved_config_path_rejected"])

    def test_config_path_replacement_completes_runner_rollback_and_status(self):
        config = {
            "schema_version": 2,
            "vehicle_key": "test_vehicle",
            "make": "Test",
            "model": "Vehicle",
            "criteria": {
                "min_year": 2000, "max_year": 2030,
                "max_price_cad": 100000, "fuel": "Gas", "engine": "",
            },
            "origin": {
                "home_city": "Red Deer, AB",
                "home_coords": [52.2681, -113.8112],
                "max_distance_km": 800,
            },
            "sources": {
                "autotrader": {
                    "make": "test", "model": "vehicle",
                    "search_locations": ["Calgary, AB"],
                },
                "kijiji": {
                    "make": "Test", "model": "Vehicle",
                    "search_locations": ["Edmonton, AB"],
                },
            },
        }
        evidence = {
            "reconciled": True,
            "pagination_complete": True,
            "accepted_records": 1,
            "fetched_records": 1,
            "normalized_records": 1,
            "rejected_records": 0,
            "parse_failures": 0,
            "fetched_record_scope": "test",
            "source_fetch_completeness": "complete",
            "artifacts": {"accepted": "accepted.jsonl"},
            "source_adapter_artifacts": {},
        }
        identity = {
            "observed_current_count": 1,
            "tracked_listing_count": 1,
            "new_listing_count": 1,
            "reappeared_listing_count": 0,
            "missing_listing_count": 0,
            "retired_listing_count": 0,
            "transition_event_count": 1,
            "artifacts": {
                "state": "identity/state_latest.json",
                "current": "identity/current_latest.jsonl",
                "events": "identity/events_latest.jsonl",
                "summary": "identity/summary_latest.json",
            },
        }
        validation = {"row_count": 1, "schema_valid": True}
        quality = {
            "data_quality_status": "ok",
            "quality_warning_rows": 0,
            "quality_warning_count": 0,
            "quality_warning_summary": {},
        }

        def make_status_persister(captured_status):
            def persist_status(path, value):
                captured_status["status"] = value
                Path(path).write_text(json.dumps(value), encoding="utf-8")

            return persist_status

        replacement_targets = ("outside", "retargeted", "dangling")
        for runner, module_name, source in (
            (run_autotrader, "autotrader_run", "autotrader"),
            (run_kijiji, "kijiji_run", "kijiji"),
        ):
            for replacement in replacement_targets:
                with self.subTest(source=source, replacement=replacement), tempfile.TemporaryDirectory() as directory:
                    base = Path(directory)
                    root = base / "repository"
                    root.mkdir()
                    config_path = root / "config.json"
                    config_path.write_text(json.dumps(config), encoding="utf-8")
                    if replacement == "retargeted":
                        target = root / "alternate.json"
                        target.write_text('{"different": true}', encoding="utf-8")
                    elif replacement == "dangling":
                        target = base / "missing-outside.json"
                    else:
                        target = base / "outside.json"
                        target.write_text('{"outside": true}', encoding="utf-8")
                    target_before = target.read_bytes() if target.exists() else None
                    status_path = root / "status.json"
                    output_path = root / "output.csv"
                    identity_before = {"prior_identity": "snapshot"}
                    captured = {}

                    def replace_config_with_symlink(
                        *args, _config_path=config_path, _target=target, **kwargs
                    ):
                        _config_path.unlink()
                        _config_path.symlink_to(_target)
                        return SimpleNamespace(returncode=0, stdout="", stderr="")

                    persist_status = make_status_persister(captured)

                    with (
                        patch.dict(os.environ, {"COLLECTION_SCOPE": "full"}, clear=False),
                        patch(
                            "collector_execution.subprocess.run",
                            side_effect=replace_config_with_symlink,
                        ),
                        patch(f"{module_name}.file_signature", return_value=(1, 1)),
                        patch("source_runner_common.file_signature", return_value=(2, 2)),
                        patch("source_runner_common.validate_csv", return_value=validation),
                        patch(f"{module_name}.expected_output_path", return_value=output_path),
                        patch(f"{module_name}.source_status_path", return_value=status_path),
                        patch(f"{module_name}.snapshot_artifacts", return_value=identity_before),
                        patch(
                            f"{module_name}.build_{source}_canonical_evidence",
                            return_value=evidence,
                        ),
                        patch(
                            f"{module_name}.update_source_identity_lifecycle",
                            return_value=identity,
                        ),
                        patch(f"{module_name}.restore_artifacts") as restore_identity,
                        patch(
                            f"{module_name}.validate_invocation_archive_output",
                            return_value="archive.csv",
                        ),
                        patch("source_runner_common.analyze_csv_quality", return_value=quality),
                        patch(f"{module_name}.write_json", side_effect=persist_status),
                    ):
                        status = runner(
                            root=root, config_path=config_path,
                            command=["fake"], run_id="run-1",
                        )

                    self.assertEqual(status["execution_status"], "degraded")
                    self.assertEqual(
                        status["failure_reasons"], ["approved_config_path_rejected"]
                    )
                    self.assertFalse(status["config_isolated"])
                    self.assertEqual(status["identity_lifecycle_status"], "not_updated")
                    restore_identity.assert_called_once_with(identity_before)
                    self.assertEqual(captured["status"], status)
                    self.assertTrue(status_path.is_file())
                    self.assertTrue(config_path.is_symlink())
                    self.assertEqual(
                        target.read_bytes() if target.exists() else None,
                        target_before,
                    )


    def test_quality_report_skips_stale_and_unavailable_data(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "latest.csv"
            output.write_text("placeholder", encoding="utf-8")
            stale = collector_quality_report(output, "kijiji", False, False, 1)
            not_evaluated = collector_quality_report(
                output, "autotrader", False, False, 0
            )

        self.assertEqual(
            stale["data_quality_status"], "not_evaluated_stale_output"
        )
        self.assertEqual(not_evaluated["data_quality_status"], "not_evaluated")
        self.assertEqual(stale["quality_warning_count"], 0)

    def test_quality_report_passes_source_to_quality_analyzer(self):
        with patch(
            "source_runner_common.analyze_csv_quality",
            return_value={"source": "kijiji"},
        ) as analyze:
            result = collector_quality_report(
                Path("latest.csv"), "kijiji", True, True, 0
            )

        analyze.assert_called_once_with(Path("latest.csv"), "kijiji")
        self.assertEqual(result, {"source": "kijiji"})



class SourceEvidenceAndIdentityTests(unittest.TestCase):
    ACTIVE_RUN = "run-123"
    COMPLETED_AT = "2026-12-10T12:00:00Z"

    def setUp(self):
        self.root = Path("/repository")
        self.config = {"vehicle_key": "test_vehicle"}

    @staticmethod
    def _identity():
        return {
            "observed_current_count": 1,
            "tracked_listing_count": 1,
            "new_listing_count": 1,
            "reappeared_listing_count": 0,
            "missing_listing_count": 0,
            "retired_listing_count": 0,
            "transition_event_count": 1,
            "artifacts": {
                "state": "identity/state_latest.json",
                "current": "identity/current_latest.jsonl",
                "events": "identity/events_latest.jsonl",
                "summary": "identity/summary_latest.json",
            },
        }

    def _run_case(
        self,
        source,
        evidence,
        *,
        builder_error=None,
        identity_error=None,
        current_rows=1,
    ):
        events = []
        empty_evidence = {"empty_evidence_for": source}
        empty_factory = Mock(
            side_effect=lambda: (events.append("empty_evidence"), empty_evidence)[1]
        )

        def build_evidence(**kwargs):
            events.append("evidence_builder")
            if builder_error is not None:
                raise builder_error
            return evidence

        def update_identity(**kwargs):
            events.append("identity_updater")
            if identity_error is not None:
                raise identity_error
            return self._identity()

        evidence_builder = Mock(side_effect=build_evidence)
        identity_updater = Mock(side_effect=update_identity)
        failures = []
        result = build_source_evidence_and_identity(
            root=self.root,
            config=self.config,
            source=source,
            active_run=self.ACTIVE_RUN,
            completed_at=self.COMPLETED_AT,
            fresh=True,
            validation={"schema_valid": True},
            current_rows=current_rows,
            failures=failures,
            empty_evidence_factory=empty_factory,
            evidence_builder=evidence_builder,
            identity_updater=identity_updater,
            identity_schema_version=IDENTITY_LIFECYCLE_SCHEMA_VERSION,
        )
        return (
            result,
            failures,
            empty_evidence,
            empty_factory,
            evidence_builder,
            identity_updater,
            events,
        )

    @staticmethod
    def _valid_evidence():
        return {
            "reconciled": True,
            "pagination_complete": True,
            "accepted_records": 1,
            "artifacts": {"accepted": "evidence/accepted.jsonl"},
            "source_adapter_artifacts": {"records": "evidence/adapter-records.jsonl"},
        }

    def test_evidence_builder_exception_preserves_failure_and_skips_identity(self):
        for source in ("autotrader", "kijiji"):
            with self.subTest(source=source):
                (
                    (evidence, evidence_error, identity, identity_error),
                    failures, empty_evidence, empty_factory, builder, updater, events,
                ) = self._run_case(
                    source, self._valid_evidence(),
                    builder_error=RuntimeError("evidence unavailable"),
                )
                self.assertEqual(evidence, empty_evidence)
                self.assertEqual(evidence_error, "RuntimeError: evidence unavailable")
                self.assertEqual(identity["observed_current_count"], 0)
                self.assertEqual(identity["artifacts"], {})
                self.assertIsNone(identity_error)
                self.assertEqual(failures, ["canonical_evidence_failed"])
                empty_factory.assert_called_once_with()
                builder.assert_called_once_with(
                    root=self.root, config=self.config, run_id=self.ACTIVE_RUN,
                    completed_at_utc=self.COMPLETED_AT,
                )
                updater.assert_not_called()
                self.assertEqual(events, ["empty_evidence", "evidence_builder"])

    def test_reconciliation_failure_skips_identity_and_preserves_failure_order(self):
        for source in ("autotrader", "kijiji"):
            with self.subTest(source=source):
                evidence = self._valid_evidence()
                evidence["reconciled"] = False
                (
                    (returned, evidence_error, identity, identity_error),
                    failures, _, _, builder, updater, events,
                ) = self._run_case(source, evidence)
                self.assertIs(returned, evidence)
                self.assertIsNone(evidence_error)
                self.assertIsNone(identity_error)
                self.assertEqual(failures, ["evidence_reconciliation_failed"])
                self.assertEqual(identity["observed_current_count"], 0)
                builder.assert_called_once()
                updater.assert_not_called()
                self.assertEqual(events, ["empty_evidence", "evidence_builder"])

    def test_pagination_failure_skips_identity_and_preserves_failure_order(self):
        for source in ("autotrader", "kijiji"):
            with self.subTest(source=source):
                evidence = self._valid_evidence()
                evidence["pagination_complete"] = False
                (
                    (_, evidence_error, identity, identity_error),
                    failures, _, _, builder, updater, events,
                ) = self._run_case(source, evidence)
                self.assertIsNone(evidence_error)
                self.assertIsNone(identity_error)
                self.assertEqual(failures, ["pagination_incomplete"])
                self.assertEqual(identity["observed_current_count"], 0)
                builder.assert_called_once()
                updater.assert_not_called()
                self.assertEqual(events, ["empty_evidence", "evidence_builder"])

    def test_accepted_count_mismatch_skips_identity_and_preserves_failure_order(self):
        for source in ("autotrader", "kijiji"):
            with self.subTest(source=source):
                evidence = self._valid_evidence()
                evidence["accepted_records"] = 2
                (
                    (_, evidence_error, identity, identity_error),
                    failures, _, _, builder, updater, events,
                ) = self._run_case(source, evidence, current_rows=1)
                self.assertIsNone(evidence_error)
                self.assertIsNone(identity_error)
                self.assertEqual(failures, ["accepted_output_count_mismatch"])
                self.assertEqual(identity["observed_current_count"], 0)
                builder.assert_called_once()
                updater.assert_not_called()
                self.assertEqual(events, ["empty_evidence", "evidence_builder"])

    def test_identity_update_exception_is_recorded_after_valid_evidence(self):
        for source in ("autotrader", "kijiji"):
            with self.subTest(source=source):
                (
                    (evidence, evidence_error, identity, identity_error),
                    failures, _, _, builder, updater, events,
                ) = self._run_case(
                    source, self._valid_evidence(),
                    identity_error=OSError("identity storage unavailable"),
                )
                self.assertEqual(evidence, self._valid_evidence())
                self.assertIsNone(evidence_error)
                self.assertEqual(identity["observed_current_count"], 0)
                self.assertEqual(identity["artifacts"], {})
                self.assertEqual(identity_error, "OSError: identity storage unavailable")
                self.assertEqual(failures, ["identity_lifecycle_failed"])
                builder.assert_called_once()
                updater.assert_called_once_with(
                    root=self.root, config=self.config, source=source,
                    run_id=self.ACTIVE_RUN, observed_at_utc=self.COMPLETED_AT,
                    accepted_artifact="evidence/accepted.jsonl",
                    adapter_records_artifact="evidence/adapter-records.jsonl",
                )
                self.assertEqual(
                    events, ["empty_evidence", "evidence_builder", "identity_updater"]
                )

    def test_successful_lifecycle_update_preserves_source_and_artifact_arguments(self):
        for source in ("autotrader", "kijiji"):
            with self.subTest(source=source):
                (
                    (evidence, evidence_error, identity, identity_error),
                    failures, _, _, builder, updater, events,
                ) = self._run_case(source, self._valid_evidence())
                self.assertEqual(evidence, self._valid_evidence())
                self.assertIsNone(evidence_error)
                self.assertEqual(identity, self._identity())
                self.assertIsNone(identity_error)
                self.assertEqual(failures, [])
                builder.assert_called_once_with(
                    root=self.root, config=self.config, run_id=self.ACTIVE_RUN,
                    completed_at_utc=self.COMPLETED_AT,
                )
                updater.assert_called_once_with(
                    root=self.root, config=self.config, source=source,
                    run_id=self.ACTIVE_RUN, observed_at_utc=self.COMPLETED_AT,
                    accepted_artifact="evidence/accepted.jsonl",
                    adapter_records_artifact="evidence/adapter-records.jsonl",
                )
                self.assertEqual(
                    events, ["empty_evidence", "evidence_builder", "identity_updater"]
                )


    def test_all_evidence_failures_keep_original_append_order(self):
        for source in ("autotrader", "kijiji"):
            with self.subTest(source=source):
                evidence = self._valid_evidence()
                evidence.update(
                    reconciled=False,
                    pagination_complete=False,
                    accepted_records=0,
                )
                (
                    (_, evidence_error, identity, identity_error),
                    failures, _, _, builder, updater, events,
                ) = self._run_case(source, evidence, current_rows=1)
                self.assertIsNone(evidence_error)
                self.assertIsNone(identity_error)
                self.assertEqual(
                    failures,
                    [
                        "evidence_reconciliation_failed",
                        "pagination_incomplete",
                        "no_accepted_records",
                        "accepted_output_count_mismatch",
                    ],
                )
                self.assertEqual(identity["observed_current_count"], 0)
                builder.assert_called_once()
                updater.assert_not_called()
                self.assertEqual(events, ["empty_evidence", "evidence_builder"])

    def test_preexisting_failure_prevents_identity_update(self):
        for source in ("autotrader", "kijiji"):
            with self.subTest(source=source):
                evidence = self._valid_evidence()
                events = []
                empty = {"empty_evidence_for": source}
                factory = Mock(side_effect=lambda events=events, empty=empty: (events.append("empty"), empty)[1])
                builder = Mock(
                    side_effect=lambda events=events, evidence=evidence, **kwargs: (
                        events.append("builder"),
                        evidence,
                    )[1]
                )
                updater = Mock()
                failures = ["collector_command_failed"]
                result = build_source_evidence_and_identity(
                    root=self.root,
                    config=self.config,
                    source=source,
                    active_run=self.ACTIVE_RUN,
                    completed_at=self.COMPLETED_AT,
                    fresh=True,
                    validation={"schema_valid": True},
                    current_rows=1,
                    failures=failures,
                    empty_evidence_factory=factory,
                    evidence_builder=builder,
                    identity_updater=updater,
                    identity_schema_version=IDENTITY_LIFECYCLE_SCHEMA_VERSION,
                )
                self.assertEqual(failures, ["collector_command_failed"])
                self.assertIs(result[0], evidence)
                self.assertEqual(result[2]["observed_current_count"], 0)
                updater.assert_not_called()
                self.assertEqual(events, ["empty", "builder"])


if __name__ == "__main__":
    unittest.main()
