from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock


class R8EditionResumeHelperTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.novel_id = "b388444a-2639-4b1f-9485-e3c3cda8b23b"
        self.user_id = "isolated-owner"

    def load_runner(self):
        from scripts import r8_edition_resume

        return r8_edition_resume

    def test_pydantic_workflow_result_keeps_termination_and_state_proposal(self):
        from app.workflows.schemas import ChapterWorkflowResult
        runner = self.load_runner()
        result = ChapterWorkflowResult.model_construct(
            metadata={"termination_reason": "specialist_review_scope_requires_human_review"},
            final_content="原正文", review_report=None,
        )
        payload = runner.workflow_result_payload(result)
        self.assertEqual(payload["final_content"], "原正文")
        reason = payload["metadata"]["termination_reason"]
        self.assertEqual(runner.nonretryable_workflow_blocker({"termination_reason": reason}), reason)
        self.assertIsNone(runner.nonretryable_workflow_blocker({"termination_reason": "max_revision_rounds"}))
        self.assertEqual(runner.workflow_result_payload(None), {})
        with self.assertRaisesRegex(RuntimeError, "structured"):
            runner.workflow_result_payload("invalid")

    def test_review_prompt_requires_contiguous_current_candidate_quotes(self):
        from app.agents.review_agent import ReviewAgent
        prompt = ReviewAgent._system_prompt()
        self.assertIn("exact contiguous excerpt", prompt)
        self.assertIn("CURRENT candidate", prompt)
        self.assertIn("ellipses", prompt)

    def test_workflow_advance_only_observes_a_concurrent_pause_of_the_same_step(self):
        from app.orchestrator.storage import NovelOrchestrationConflictError

        runner = self.load_runner()
        key = (self.novel_id, "bound-run")
        old = SimpleNamespace(novel_id=key[0], orchestration_id=key[1], user_id=self.user_id,
                              revision=5, status="waiting_for_workflow", workflow={"authorization_revision": 1},
                              metadata={"bound": True}, events=[SimpleNamespace(event_type="workflow_queued")],
                              current_sequence_no=2, accepted_chapters=1, steps=["accepted", "running"])
        event = SimpleNamespace(event_type="orchestration_paused", chapter_sequence_no=2,
                                payload={"paused_from_status": old.status})
        pause = {**vars(old), "revision": 6, "status": "paused", "paused_from_status": old.status,
                 "events": [*old.events, event]}
        service = Mock()
        service.advance.return_value = SimpleNamespace(status="ready")
        self.assertEqual(runner.advance_after_workflow(service, old, user_id=self.user_id).status, "ready")
        service.get.assert_not_called()
        service.advance.side_effect = NovelOrchestrationConflictError("stale revision")
        service.reset_mock()
        service.get.return_value = SimpleNamespace(**pause)
        observed = runner.advance_after_workflow(service, old, user_id=self.user_id)
        service.advance.assert_called_once_with(*key, expected_revision=5, user_id=self.user_id)
        service.get.assert_called_once_with(*key)
        self.assertEqual(observed.status, "paused")
        self.assertEqual(observed.accepted_chapters, 1)
        self.assertIn("orchestration_paused", runner.edition_freeze_blockers(observed.status, None))
        for change in (dict(status="ready"), dict(revision=7), dict(steps=["accepted", "changed"]),
                       dict(user_id="other"), dict(accepted_chapters=2), dict(current_sequence_no=3),
                       dict(workflow={"authorization_revision": 2}), dict(paused_from_status="ready"),
                       dict(metadata={}), dict(events=[]), dict(events=[event]),
                       dict(events=[*old.events, SimpleNamespace(**{**vars(event), "payload": {}})]),
                       dict(events=[*old.events, SimpleNamespace(event_type="authorization_revoked")])):
            with self.subTest(change=change):
                service.get.return_value = SimpleNamespace(**{**pause, **change})
                with self.assertRaisesRegex(NovelOrchestrationConflictError, "stale revision"):
                    runner.advance_after_workflow(service, old, user_id=self.user_id)
        service.resume.assert_not_called()

    def test_record_upsert_is_idempotent_and_detects_existing_duplicates(self) -> None:
        runner = self.load_runner()
        records: list[dict] = []
        first = {"sequence_no": 1, "accepted_revision": 4}
        runner.append_once(records, first, ("sequence_no",))
        runner.append_once(records, {**first, "accepted_revision": 4}, ("sequence_no",))
        self.assertEqual(records, [first])
        runner.append_once(
            records,
            {"sequence_no": 1, "accepted_revision": 5},
            ("sequence_no",),
        )
        self.assertEqual(records, [{"sequence_no": 1, "accepted_revision": 5}])
        records.append(first)
        with self.assertRaisesRegex(RuntimeError, "duplicate records"):
            runner.append_once(records, first, ("sequence_no",))

    def test_orchestration_snapshot_must_match_before_resume(self) -> None:
        runner = self.load_runner()
        workflow = {"provider": "deepseek", "model": "deepseek-flash"}
        queue = {"timeout_seconds": 1800}
        arc = SimpleNamespace(arc_id="arc-1", revision=3)
        chapter = SimpleNamespace(
            chapter_number=1,
            chapter_plan_id="plan-1",
            revision=8,
            arc_id="arc-1",
        )
        step = SimpleNamespace(
            sequence_no=1,
            chapter_number=1,
            chapter_plan_id="plan-1",
            chapter_plan_revision=8,
            arc_id="arc-1",
            arc_revision=3,
        )
        detail = SimpleNamespace(
            novel_id=self.novel_id,
            user_id=self.user_id,
            selection={
                "arc_ids": [],
                "start_chapter_number": None,
                "end_chapter_number": None,
                "novel_plan_revision": 2,
            },
            workflow=workflow,
            queue=queue,
            steps=[step],
            status="waiting_for_acceptance",
        )
        runner.assert_orchestration_binding(
            detail,
            novel_id=self.novel_id,
            user_id=self.user_id,
            chapters=[chapter],
            arcs=[arc],
            plan_revision=2,
            workflow=workflow,
            queue=queue,
            start_chapter_number=None,
            end_chapter_number=None,
            resuming=True,
        )
        detail.steps[0].chapter_plan_revision = 9
        with self.assertRaisesRegex(RuntimeError, "chapter snapshot"):
            runner.assert_orchestration_binding(
                detail,
                novel_id=self.novel_id,
                user_id=self.user_id,
                chapters=[chapter],
                arcs=[arc],
                plan_revision=2,
                workflow=workflow,
                queue=queue,
                start_chapter_number=None,
                end_chapter_number=None,
                resuming=True,
            )
        detail.steps[0].chapter_plan_revision = 8
        detail.status = "failed"
        with self.assertRaisesRegex(RuntimeError, "refusing automatic resume"):
            runner.assert_orchestration_binding(
                detail,
                novel_id=self.novel_id,
                user_id=self.user_id,
                chapters=[chapter],
                arcs=[arc],
                plan_revision=2,
                workflow=workflow,
                queue=queue,
                start_chapter_number=None,
                end_chapter_number=None,
                resuming=True,
            )
        # A human/API explicit retry returns the orchestration to an active
        # state; only then may the saved Edition checkpoint resume.
        detail.status = "waiting_for_workflow"
        runner.assert_orchestration_binding(
            detail,
            novel_id=self.novel_id,
            user_id=self.user_id,
            chapters=[chapter],
            arcs=[arc],
            plan_revision=2,
            workflow=workflow,
            queue=queue,
            start_chapter_number=None,
            end_chapter_number=None,
            resuming=True,
        )
        detail.status = "paused"
        with self.assertRaisesRegex(RuntimeError, "refusing automatic resume"):
            runner.assert_orchestration_binding(
                detail,
                novel_id=self.novel_id,
                user_id=self.user_id,
                chapters=[chapter],
                arcs=[arc],
                plan_revision=2,
                workflow=workflow,
                queue=queue,
                start_chapter_number=None,
                end_chapter_number=None,
                resuming=True,
            )

    def test_export_replay_reuses_identical_bytes_and_preserves_conflicts(self) -> None:
        runner = self.load_runner()
        export = self.root / "sample.epub"
        runner.write_export_once(export, b"edition-bytes")
        runner.write_export_once(export, b"edition-bytes")
        self.assertEqual(export.read_bytes(), b"edition-bytes")
        with self.assertRaisesRegex(RuntimeError, "differs from regenerated"):
            runner.write_export_once(export, b"different-edition")
        self.assertEqual(export.read_bytes(), b"edition-bytes")

    def test_auto_acceptance_requires_exact_candidate_and_authorization_audit(self) -> None:
        runner = self.load_runner()
        payload = {
            "accepted_revision": 4,
            "authorization_id": "r8-run-approval",
            "authorization_revision": 2,
            "authorization_expires_at": "2026-12-31T00:00:00+00:00",
            "acceptance_mode": "authorized_auto",
        }
        step = SimpleNamespace(
            sequence_no=1,
            status="accepted",
            accepted_revision=4,
            candidate_revision=4,
            workflow_run_id="workflow-1",
        )
        event = SimpleNamespace(
            event_type="chapter_auto_accepted",
            chapter_sequence_no=1,
            payload=payload,
        )
        detail = SimpleNamespace(
            steps=[step],
            events=[event],
            workflow=SimpleNamespace(
                production_mode="authorized_auto",
                authorization_id="r8-run-approval",
                authorization_revision=2,
                authorization_expires_at=SimpleNamespace(
                    isoformat=lambda: "2026-12-31T00:00:00+00:00"
                ),
            ),
        )

        result = runner.require_authorized_auto_acceptance(
            detail,
            sequence_no=1,
            candidate_revision=4,
            workflow_run_id="workflow-1",
            authorization_id="r8-run-approval",
            authorization_revision=2,
            authorization_expires_at="2026-12-31T00:00:00+00:00",
        )

        self.assertEqual(result, payload)
        # A same-prose recovery preserves the previous accepted revision's
        # audit. Only duplicates of the current revision are ambiguous.
        detail.events.insert(0, SimpleNamespace(
            event_type="chapter_auto_accepted", chapter_sequence_no=1,
            payload={**payload, "accepted_revision": 3, "workflow_run_id": "previous-run"},
        ))
        self.assertEqual(runner.require_authorized_auto_acceptance(
            detail, sequence_no=1, candidate_revision=4, workflow_run_id="workflow-1",
            authorization_id="r8-run-approval", authorization_revision=2,
            authorization_expires_at="2026-12-31T00:00:00+00:00",
        ), payload)
        payload["workflow_run_id"] = "wrong-run"
        with self.assertRaisesRegex(RuntimeError, "does not match"):
            runner.require_authorized_auto_acceptance(
                detail, sequence_no=1, candidate_revision=4, workflow_run_id="workflow-1",
                authorization_id="r8-run-approval", authorization_revision=2,
                authorization_expires_at="2026-12-31T00:00:00+00:00",
            )
        payload.pop("workflow_run_id")
        with self.assertRaisesRegex(RuntimeError, "does not match"):
            runner.require_authorized_auto_acceptance(
                detail,
                sequence_no=1,
                candidate_revision=4,
                workflow_run_id="workflow-1",
                authorization_id="different-approval",
                authorization_revision=2,
                authorization_expires_at="2026-12-31T00:00:00+00:00",
            )

    def test_auto_acceptance_blocker_is_not_converted_to_success(self) -> None:
        runner = self.load_runner()
        step = SimpleNamespace(
            sequence_no=3,
            status="candidate_ready",
            accepted_revision=None,
            candidate_revision=7,
            workflow_run_id="workflow-3",
        )
        blocked = SimpleNamespace(
            event_type="auto_acceptance_blocked",
            chapter_sequence_no=3,
            payload={"blockers": ["committee_decision_not_pass"]},
        )
        detail = SimpleNamespace(
            steps=[step],
            events=[blocked],
            workflow=SimpleNamespace(
                production_mode="authorized_auto",
                authorization_id="r8-run-approval",
                authorization_revision=1,
                authorization_expires_at=SimpleNamespace(
                    isoformat=lambda: "2026-12-31T00:00:00+00:00"
                ),
            ),
        )

        with self.assertRaisesRegex(
            RuntimeError,
            "committee_decision_not_pass",
        ):
            runner.require_authorized_auto_acceptance(
                detail,
                sequence_no=3,
                candidate_revision=7,
                workflow_run_id="workflow-3",
                authorization_id="r8-run-approval",
                authorization_revision=1,
                authorization_expires_at="2026-12-31T00:00:00+00:00",
            )

    def test_auto_acceptance_rejects_supervised_acceptance_and_duplicate_events(self) -> None:
        runner = self.load_runner()
        step = SimpleNamespace(
            sequence_no=2,
            status="accepted",
            accepted_revision=5,
            candidate_revision=5,
            workflow_run_id="workflow-2",
        )
        event = SimpleNamespace(
            event_type="chapter_auto_accepted",
            chapter_sequence_no=2,
            payload={
                "accepted_revision": 5,
                "authorization_id": "r8-run-approval",
                "authorization_revision": 2,
                "authorization_expires_at": "2026-12-31T00:00:00+00:00",
                "acceptance_mode": "authorized_auto",
            },
        )
        detail = SimpleNamespace(
            steps=[step],
            events=[event],
            workflow=SimpleNamespace(
                production_mode="supervised",
                authorization_id="r8-run-approval",
                authorization_revision=2,
                authorization_expires_at=SimpleNamespace(
                    isoformat=lambda: "2026-12-31T00:00:00+00:00"
                ),
            ),
        )
        arguments = {
            "sequence_no": 2,
            "candidate_revision": 5,
            "workflow_run_id": "workflow-2",
            "authorization_id": "r8-run-approval",
            "authorization_revision": 2,
            "authorization_expires_at": "2026-12-31T00:00:00+00:00",
        }
        with self.assertRaisesRegex(RuntimeError, "does not match"):
            runner.require_authorized_auto_acceptance(detail, **arguments)

        detail.workflow.production_mode = "authorized_auto"
        detail.events.append(event)
        with self.assertRaisesRegex(RuntimeError, "exactly one"):
            runner.require_authorized_auto_acceptance(detail, **arguments)

    def test_production_authorization_requires_explicit_bounded_future_expiry(self) -> None:
        runner = self.load_runner()
        now = datetime(2026, 12, 3, tzinfo=timezone.utc)
        expiry = now + timedelta(days=7)
        parsed = runner.validate_isolated_production_authorization(
            "r8-fantasy-run-approval",
            1,
            expiry.isoformat(),
            now=now,
        )
        self.assertEqual(parsed, expiry)
        with self.assertRaisesRegex(RuntimeError, "timezone"):
            runner.validate_isolated_production_authorization(
                "r8-fantasy-run-approval",
                1,
                "2026-12-10T00:00:00",
                now=now,
            )
        with self.assertRaisesRegex(RuntimeError, "expired"):
            runner.validate_isolated_production_authorization(
                "r8-fantasy-run-approval",
                1,
                (now - timedelta(seconds=1)).isoformat(),
                now=now,
            )
        with self.assertRaisesRegex(RuntimeError, "lifetime"):
            runner.validate_isolated_production_authorization(
                "r8-fantasy-run-approval",
                1,
                (now + timedelta(days=31)).isoformat(),
                now=now,
            )

    def test_production_authorization_rejects_invalid_revision_and_lifetime(self) -> None:
        runner = self.load_runner()
        now = datetime(2026, 12, 3, tzinfo=timezone.utc)
        with self.assertRaisesRegex(RuntimeError, "revision"):
            runner.validate_isolated_production_authorization(
                "r8-fantasy-run-approval",
                0,
                (now + timedelta(days=1)).isoformat(),
                now=now,
            )
        with self.assertRaisesRegex(RuntimeError, "1-256"):
            runner.validate_isolated_production_authorization(
                "x" * 257,
                1,
                (now + timedelta(days=1)).isoformat(),
                now=now,
            )
        with self.assertRaisesRegex(ValueError, "maximum authorization lifetime"):
            runner.validate_isolated_production_authorization(
                "r8-fantasy-run-approval",
                1,
                (now + timedelta(days=1)).isoformat(),
                now=now,
                maximum_lifetime_seconds=0,
            )

    def test_only_successful_or_no_change_projection_states_allow_continuation(self) -> None:
        runner = self.load_runner()
        self.assertEqual(
            runner.accepted_projection_blockers("completed", "completed"),
            [],
        )
        self.assertEqual(
            runner.accepted_projection_blockers("no_change", "completed"),
            [],
        )
        self.assertEqual(
            runner.accepted_projection_blockers(None, "completed"),
            ["story_state_projection_missing"],
        )
        self.assertEqual(
            runner.accepted_projection_blockers("no_change", "failed"),
            ["fact_projection_failed"],
        )

    def test_edition_freeze_is_blocked_by_final_projection_failure(self) -> None:
        runner = self.load_runner()
        # The final accepted chapter can make the orchestration terminal even
        # while its accepted-only projections remain incomplete.
        self.assertEqual(
            runner.edition_freeze_blockers("completed", "blocked"),
            ["runner_blocked"],
        )
        self.assertEqual(
            runner.edition_freeze_blockers("completed", None),
            [],
        )
        self.assertEqual(
            runner.edition_freeze_blockers("waiting_for_workflow", None),
            ["orchestration_waiting_for_workflow"],
        )

    def test_provider_402_checkpoint_is_resumable_and_does_not_consume_quality_attempt(self) -> None:
        runner = self.load_runner()
        summary = {
            "provider_insufficient_balance": True,
            "termination_reason": "provider_insufficient_balance",
            "quality_gate_passed": False,
            "resumable": True,
            "latest_content_length": 2400,
        }
        checkpoint = runner.provider_recovery_checkpoint(
            summary,
            sequence_no=4,
            chapter_number=4,
            workflow_run_id="workflow-402",
        )
        self.assertEqual(
            checkpoint,
            {
                "status": "waiting_for_provider_recovery",
                "sequence_no": 4,
                "chapter_number": 4,
                "workflow_run_id": "workflow-402",
                "termination_reason": "provider_insufficient_balance",
                "draft_retained": True,
                "draft_characters": 2400,
                "quality_gate_passed": False,
            },
        )
        self.assertIsNone(
            runner.provider_recovery_checkpoint(
                {**summary, "quality_gate_passed": True},
                sequence_no=4,
                chapter_number=4,
                workflow_run_id="workflow-402",
            )
        )
        evidence = {}
        runner.mark_provider_recovery_pending(
            evidence,
            checkpoint,
            error="DeepSeek HTTP 402: Insufficient Balance",
        )
        self.assertEqual(
            evidence["checkpoint_status"], "waiting_for_provider_recovery"
        )
        self.assertEqual(evidence["pending_provider_recovery"], checkpoint)
        self.assertEqual(
            evidence["terminal_error"], "DeepSeek HTTP 402: Insufficient Balance"
        )
        self.assertNotIn("result", evidence)
        self.assertNotIn("finished_at", evidence)
        for terminal_evidence in (
            {"result": "blocked", "finished_at": None},
            {"result": None, "finished_at": "2026-12-04T00:00:00+00:00"},
        ):
            with self.subTest(terminal_evidence=terminal_evidence), self.assertRaisesRegex(
                RuntimeError, "terminal Edition evidence"
            ):
                runner.mark_provider_recovery_pending(
                    terminal_evidence,
                    checkpoint,
                )
        for status in ("failed", "paused"):
            with self.subTest(status=status), self.assertRaisesRegex(
                RuntimeError, "explicit orchestration retry"
            ):
                runner.consume_provider_recovery_checkpoint_after_retry(
                    {
                        "checkpoint_status": "waiting_for_provider_recovery",
                        "pending_provider_recovery": checkpoint,
                    },
                    orchestration_status=status,
                    sequence_no=4,
                    chapter_number=4,
                    workflow_run_id="workflow-402",
                )
        waiting_evidence = {
            "checkpoint_status": "waiting_for_provider_recovery",
            "pending_provider_recovery": checkpoint,
        }
        before = dict(waiting_evidence)
        with self.assertRaisesRegex(RuntimeError, "new Workflow run"):
            runner.consume_provider_recovery_checkpoint_after_retry(
                waiting_evidence,
                orchestration_status="waiting_for_workflow",
                sequence_no=4,
                chapter_number=4,
                workflow_run_id="workflow-402",
            )
        self.assertEqual(waiting_evidence, before)
        self.assertTrue(
            runner.consume_provider_recovery_checkpoint_after_retry(
                waiting_evidence,
                orchestration_status="waiting_for_workflow",
                sequence_no=4,
                chapter_number=4,
                workflow_run_id="workflow-retry-child",
            )
        )
        self.assertEqual(waiting_evidence, {"checkpoint_status": "running"})
        self.assertFalse(
            runner.consume_provider_recovery_checkpoint_after_retry(
                waiting_evidence,
                orchestration_status="waiting_for_workflow",
                sequence_no=4,
                chapter_number=4,
                workflow_run_id="workflow-retry-child",
            )
        )
        runs = [
            {"chapter_number": 4, "provider_insufficient_balance": True},
            {"chapter_number": 4, "provider_insufficient_balance": False},
            {"chapter_number": 5, "provider_insufficient_balance": False},
        ]
        self.assertEqual(runner.chapter_generation_attempt_count(runs, 4), 1)


if __name__ == "__main__":
    unittest.main()
