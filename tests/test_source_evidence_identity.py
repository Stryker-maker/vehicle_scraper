from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from source_runner_common import build_source_evidence_and_identity


class SourceEvidenceIdentityTests(unittest.TestCase):
    SOURCES = ("autotrader", "kijiji")

    @staticmethod
    def _valid_evidence(**overrides):
        evidence = {
            "reconciled": True,
            "pagination_complete": True,
            "accepted_records": 2,
            "artifacts": {"accepted": "accepted.jsonl"},
            "source_adapter_artifacts": {"records": "records.jsonl"},
        }
        evidence.update(overrides)
        return evidence

    def _run(
        self,
        source,
        evidence=None,
        *,
        evidence_error=None,
        identity_error=None,
        failures=None,
        current_rows=2,
    ):
        root = Path("/repository")
        config = {"vehicle_key": "test_vehicle"}
        failure_list = [] if failures is None else failures
        empty_evidence = {"empty_for": source}
        empty_factory = Mock(return_value=empty_evidence)
        identity = {
            "observed_current_count": current_rows,
            "tracked_listing_count": current_rows,
            "new_listing_count": current_rows,
            "artifacts": {
                "state": "identity/state_latest.json",
                "current": "identity/current_latest.jsonl",
                "events": "identity/events_latest.jsonl",
                "summary": "identity/summary_latest.json",
            },
        }
        events = []
        evidence_calls = []
        identity_calls = []

        def build(**kwargs):
            events.append("evidence")
            evidence_calls.append(kwargs)
            if evidence_error is not None:
                raise evidence_error
            return self._valid_evidence() if evidence is None else evidence

        def update(**kwargs):
            events.append("identity")
            identity_calls.append(kwargs)
            if identity_error is not None:
                raise identity_error
            return identity

        result = build_source_evidence_and_identity(
            root=root,
            config=config,
            source=source,
            active_run="run-123",
            completed_at="2026-12-10T12:00:00Z",
            fresh=True,
            validation={"schema_valid": True},
            current_rows=current_rows,
            failures=failure_list,
            empty_evidence_factory=empty_factory,
            evidence_builder=build,
            identity_updater=update,
            identity_schema_version=8,
        )
        return (
            result,
            failure_list,
            events,
            evidence_calls,
            identity_calls,
            empty_factory,
        )

    def test_evidence_builder_exception_prevents_identity_update(self):
        for source in self.SOURCES:
            with self.subTest(source=source):
                error = RuntimeError("evidence failed")
                (result, failures, events, evidence_calls, identity_calls,
                 empty_factory) = self._run(source, evidence_error=error)
                _evidence, evidence_error, identity, identity_error = result
                self.assertEqual(_evidence, {"empty_for": source})
                self.assertEqual(evidence_error, "RuntimeError: evidence failed")
                self.assertEqual(identity["identity_lifecycle_schema_version"], 8)
                self.assertIsNone(identity_error)
                self.assertEqual(failures, ["canonical_evidence_failed"])
                self.assertEqual(events, ["evidence"])
                self.assertEqual(len(evidence_calls), 1)
                self.assertEqual(identity_calls, [])
                empty_factory.assert_called_once_with()

    def test_reconciliation_failure_prevents_identity_update(self):
        for source in self.SOURCES:
            with self.subTest(source=source):
                evidence = self._valid_evidence(reconciled=False)
                (result, failures, events, _, identity_calls, _) = self._run(
                    source, evidence
                )
                self.assertIs(result[0], evidence)
                self.assertIsNone(result[1])
                self.assertEqual(failures, ["evidence_reconciliation_failed"])
                self.assertEqual(events, ["evidence"])
                self.assertEqual(identity_calls, [])

    def test_pagination_failure_prevents_identity_update(self):
        for source in self.SOURCES:
            with self.subTest(source=source):
                evidence = self._valid_evidence(pagination_complete=False)
                (result, failures, events, _, identity_calls, _) = self._run(
                    source, evidence
                )
                self.assertIs(result[0], evidence)
                self.assertIsNone(result[1])
                self.assertEqual(failures, ["pagination_incomplete"])
                self.assertEqual(events, ["evidence"])
                self.assertEqual(identity_calls, [])

    def test_accepted_count_mismatch_prevents_identity_update(self):
        for source in self.SOURCES:
            with self.subTest(source=source):
                evidence = self._valid_evidence(accepted_records=3)
                (_result, failures, events, _, identity_calls, _) = self._run(
                    source, evidence
                )
                self.assertEqual(failures, ["accepted_output_count_mismatch"])
                self.assertEqual(events, ["evidence"])
                self.assertEqual(identity_calls, [])

    def test_all_evidence_failures_keep_the_original_order(self):
        for source in self.SOURCES:
            with self.subTest(source=source):
                evidence = self._valid_evidence(
                    reconciled=False, pagination_complete=False, accepted_records=0
                )
                (_result, failures, events, _, identity_calls, _) = self._run(
                    source, evidence, current_rows=1
                )
                self.assertEqual(
                    failures,
                    [
                        "evidence_reconciliation_failed",
                        "pagination_incomplete",
                        "no_accepted_records",
                        "accepted_output_count_mismatch",
                    ],
                )
                self.assertEqual(events, ["evidence"])
                self.assertEqual(identity_calls, [])

    def test_identity_update_exception_is_reported_after_evidence(self):
        for source in self.SOURCES:
            with self.subTest(source=source):
                (result, failures, events, _, identity_calls, _) = self._run(
                    source, identity_error=RuntimeError("identity failed")
                )
                _evidence, evidence_error, identity, identity_error = result
                self.assertIsNone(evidence_error)
                self.assertTrue(_evidence["reconciled"])
                self.assertEqual(identity["identity_lifecycle_schema_version"], 8)
                self.assertEqual(identity_error, "RuntimeError: identity failed")
                self.assertEqual(failures, ["identity_lifecycle_failed"])
                self.assertEqual(events, ["evidence", "identity"])
                self.assertEqual(identity_calls[0]["source"], source)

    def test_success_updates_identity_after_evidence_with_expected_artifacts(self):
        for source in self.SOURCES:
            with self.subTest(source=source):
                (result, failures, events, evidence_calls, identity_calls,
                 _) = self._run(source)
                _evidence, evidence_error, identity, identity_error = result
                self.assertIsNone(evidence_error)
                self.assertIsNone(identity_error)
                self.assertEqual(identity["observed_current_count"], 2)
                self.assertEqual(
                    identity["artifacts"],
                    {
                        "state": "identity/state_latest.json",
                        "current": "identity/current_latest.jsonl",
                        "events": "identity/events_latest.jsonl",
                        "summary": "identity/summary_latest.json",
                    },
                )
                self.assertEqual(failures, [])
                self.assertEqual(events, ["evidence", "identity"])
                self.assertEqual(evidence_calls[0]["run_id"], "run-123")
                self.assertEqual(
                    identity_calls[0],
                    {
                        "root": Path("/repository"),
                        "config": {"vehicle_key": "test_vehicle"},
                        "source": source,
                        "run_id": "run-123",
                        "observed_at_utc": "2026-12-10T12:00:00Z",
                        "accepted_artifact": "accepted.jsonl",
                        "adapter_records_artifact": "records.jsonl",
                    },
                )

    def test_existing_failures_suppress_identity_update(self):
        for source in self.SOURCES:
            with self.subTest(source=source):
                initial = ["collector_command_failed"]
                (_result, failures, events, _, identity_calls, _) = self._run(
                    source, failures=initial
                )
                self.assertEqual(failures, ["collector_command_failed"])
                self.assertEqual(events, ["evidence"])
                self.assertEqual(identity_calls, [])


if __name__ == "__main__":
    unittest.main()
