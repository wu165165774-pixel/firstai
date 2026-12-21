from __future__ import annotations

import hashlib

from typing import Any

from app.fact_projection.schemas import FactProjectionSummary
from app.novels.service import NovelProjectService
from app.novels.storage import NovelProjectStorage
from app.workflows.storage import WorkflowRunStorage

from .schemas import (
    ManuscriptAcceptRequest,
    ManuscriptAcceptResult,
    ManuscriptChapter,
    ManuscriptChapterDetail,
    ManuscriptImportRequest,
    ManuscriptImportResult,
    ManuscriptRevision,
)
from .storage import (
    ManuscriptConflictError,
    ManuscriptNotFoundError,
    ManuscriptStorage,
)


class ManuscriptService:
    def __init__(
        self,
        storage: ManuscriptStorage | None = None,
        workflow_storage: WorkflowRunStorage | None = None,
        novel_service: NovelProjectService | None = None,
    ) -> None:
        self.storage = storage or ManuscriptStorage()
        self.workflow_storage = workflow_storage or WorkflowRunStorage()
        self.novel_service = novel_service or NovelProjectService(
            NovelProjectStorage(self.storage.db_path)
        )

    def _check_revision_run(
        self,
        novel_id: str,
        run: dict[str, Any],
    ) -> dict[str, Any] | None:
        request = run.get("request") or {}
        binding = request.get("metadata") or {}
        metadata = (run.get("result") or {}).get("metadata") or {}
        if "book_revision" not in (
            binding.get("generation_target"), metadata.get("generation_target")
        ):
            return None
        required = (
            "book_revision_source_project_revision",
            "book_revision_source_story_bible_revision",
            "book_revision_source_novel_plan_revision",
            "book_revision_source_story_arc_id",
            "book_revision_source_story_arc_revision",
            "book_revision_source_chapter_plan_id",
            "book_revision_source_chapter_plan_revision",
            "source_manuscript_chapter_id",
            "source_accepted_revision",
            "source_content_hash",
        )
        missing = [key for key in required if metadata.get(key) is None]
        if missing:
            raise ManuscriptConflictError(
                "Book revision Workflow is missing source metadata: "
                + ", ".join(missing)
            )
        branch_id = str(metadata.get("book_revision_branch_id") or "")
        task_id = str(metadata.get("book_revision_task_id") or "")
        if not branch_id or not task_id:
            raise ManuscriptConflictError(
                "Book revision Workflow is missing branch/task binding."
            )
        try:
            from app.book_review.branch_service import BookRevisionBranchService
            from app.book_review.branch_storage import BookRevisionBranchStorage

            execution = BookRevisionBranchService(
                novel_service=self.novel_service,
                manuscript_service=self,
                storage=BookRevisionBranchStorage(self.storage.db_path),
            ).execution_plan(novel_id, branch_id)
        except Exception as exc:
            raise ManuscriptConflictError(
                "Book revision branch/task binding is unavailable."
            ) from exc
        task = next(
            (item for item in execution.tasks if item.task_id == task_id),
            None,
        )
        if task is None or task.status != "ready":
            raise ManuscriptConflictError(
                "Book revision task is missing or blocked for this Manuscript."
            )
        mismatched_binding = [
            key
            for key, value in task.workflow_metadata.items()
            if metadata.get(key) != value or binding.get(key) != value
        ]
        if (
            mismatched_binding
            or not task.matches_editorial_scope(binding)
            or request.get("chapter_plan_id") != task.chapter_plan_id
            or request.get("chapter_plan_revision") != task.chapter_plan_revision
            or metadata.get("chapter_number") != task.chapter_number
            or metadata.get("chapter_plan_id") != task.chapter_plan_id
            or metadata.get("chapter_plan_revision") != task.chapter_plan_revision
        ):
            raise ManuscriptConflictError(
                "Book revision Workflow request, result or destination no longer matches its task."
            )
        try:
            project = self.novel_service.get_project(novel_id)
            bible = self.novel_service.get_story_bible(novel_id)
            plan = self.novel_service.get_novel_plan(novel_id)
            arc = self.novel_service.get_story_arc(
                novel_id,
                str(metadata["book_revision_source_story_arc_id"]),
            )
            chapter = self.novel_service.get_chapter_plan(
                novel_id,
                str(metadata["book_revision_source_chapter_plan_id"]),
            )
        except Exception as exc:
            raise ManuscriptConflictError(
                "Book revision planning source is unavailable."
            ) from exc
        expected = {
            "book_revision_source_project_revision": project.revision,
            "book_revision_source_story_bible_revision": bible.revision,
            "book_revision_source_novel_plan_revision": plan.revision,
            "book_revision_source_story_arc_id": arc.arc_id,
            "book_revision_source_story_arc_revision": arc.revision,
            "book_revision_source_chapter_plan_id": chapter.chapter_plan_id,
            "book_revision_source_chapter_plan_revision": chapter.revision,
        }
        changed = [key for key, value in expected.items() if metadata.get(key) != value]
        if changed or plan.is_stale or arc.is_stale or chapter.is_stale:
            raise ManuscriptConflictError(
                "Book revision planning source changed or became stale."
            )
        try:
            detail = self.get_chapter(novel_id, str(metadata["source_manuscript_chapter_id"]))
        except ManuscriptNotFoundError as exc:
            raise ManuscriptConflictError(
                "Book revision accepted Manuscript source is unavailable."
            ) from exc
        accepted = detail.accepted
        if (
            accepted is None
            or accepted.revision != int(metadata["source_accepted_revision"])
            or accepted.content_hash != str(metadata["source_content_hash"])
            or detail.chapter.chapter_plan_id != chapter.chapter_plan_id
        ):
            raise ManuscriptConflictError(
                "Book revision accepted Manuscript revision/hash changed."
            )
        from app.workflows.book_passages import BookPassages, PASSAGES

        if PASSAGES in binding or PASSAGES in metadata:
            from app.workflows.continuity_sources import quoted_count_conflict, visible_operation_conflict
            from app.workflows.grounding import ChapterWorkflowGroundingService
            from app.workflows.schemas import ChapterWorkflowRequest

            try:
                if (binding[PASSAGES] != metadata[PASSAGES] or request["instruction"] != task.instruction
                        or not metadata.get("book_revision_source_validated")):
                    raise ValueError("Changed book edit binding.")
                prior = self.storage.list_accepted_before(
                    novel_id, chapter.chapter_number, limit=ChapterWorkflowGroundingService.ADJACENT_PREVIOUS_LIMIT,
                )
                effective = ChapterWorkflowRequest.model_validate(request)
                if "chapter_boundary_contract" in chapter.metadata:
                    effective.metadata["chapter_boundary_contract"] = chapter.metadata["chapter_boundary_contract"]
                edit = BookPassages.bind(
                    effective, accepted.content, chapter.target_word_count,
                    tuple((row["chapter_number"], row["content"]) for row in prior),
                    get_run=self.workflow_storage.get_run,
                )
                edit.replay(run)
                if quoted_count_conflict(run["latest_content"]):
                    raise ValueError("Inaccurate quotation length in a book edit.")
                if visible_operation_conflict((beat.summary for beat in chapter.scene_beats), run["latest_content"]):
                    raise ValueError("Visible device operation contradicts the accepted plan.")
            except (KeyError, AttributeError, TypeError, ValueError) as exc:
                raise ManuscriptConflictError(f"Book passage evidence conflict: {exc}") from exc
        if "chapter_word_count_out_of_range" in task.finding_codes:
            from app.chapter_length import book_revision_window, character_count
            from app.scene_engine import ChapterBoundaryContract

            try:
                planned = chapter.metadata.get("chapter_boundary_contract")
                supplied = binding.get("chapter_boundary_contract")
                bounds = ChapterBoundaryContract.model_validate(
                    planned if planned is not None else supplied or {}
                )
                if supplied is not None and ChapterBoundaryContract.model_validate(supplied) != bounds:
                    raise ValueError("Request conflicts with the approved chapter boundary.")
                minimum, maximum = book_revision_window(chapter.target_word_count, bounds.model_dump())
                text = run["result"]["final_content"]
                if (not isinstance(text, str) or run.get("latest_content") != text
                        or not minimum <= character_count(text) <= maximum):
                    raise ValueError("Candidate content does not match the length window.")
            except (KeyError, ValueError, TypeError) as exc:
                raise ManuscriptConflictError(f"Book revision length conflict: {exc}") from exc
        if (task.workflow_metadata.get("book_revision_compact_output_contract")
                and set(task.finding_codes) == {"chapter_word_count_out_of_range"}):
            from app.workflows.book_scene_source import accepted_length_floor, verify_book_reduction
            from app.workflows.schemas import ChapterWorkflowResult

            try:
                source = self.workflow_storage.get_run(accepted.source_workflow_run_id)
                floor = accepted_length_floor(source, accepted)
                verify_book_reduction(floor, ChapterWorkflowResult.model_validate(run["result"]))
            except (KeyError, ValueError, TypeError) as exc:
                raise ManuscriptConflictError(f"Book revision quality evidence conflict: {exc}") from exc
        return metadata

    @staticmethod
    def _verify_edition_scores(run: dict[str, Any], revision: ManuscriptRevision | None = None) -> None:
        """Replay the final R8 scorecard before import, acceptance and checkpoint recovery."""
        result = run.get("result") or {}
        metadata = result.get("metadata") or {}
        request_metadata = (run.get("request") or {}).get("metadata") or {}
        if not (request_metadata.get("r8_evidence") or metadata.get("r8_evidence")
                or "book_revision_passages" in request_metadata or "book_revision_passages" in metadata):
            return
        from app.workflows.chapter_workflow import ChapterWorkflow
        from app.workflows.committee import ReviewCommittee, ReviewCommitteeReport
        from app.workflows.schemas import ReviewReport

        try:
            raw = result["review_raw"]
            report = ReviewReport.model_validate(result["review_report"])
            committee = ReviewCommitteeReport.model_validate(result["committee_report"])
            parsed, _ = ChapterWorkflow._parse_review_salvaging_candidate_facts(
                raw, chapter_number=metadata.get("chapter_number"), live=True,
            )
            reviews = [s for s in result["workflow_steps"] if s.get("stage") == "review"
                       and s.get("success") and s.get("content") == raw]
            if (not reviews or reviews[-1].get("finish_reason") != "stop"
                    or not result.get("quality_gate_passed") or result.get("quality_gate_reasons")
                    or not report.approved or not parsed.approved or parsed.scores_inferred or report.scores_inferred
                    or report.scores_normalized
                    or parsed.scores != report.scores or report.scores.model_dump() != result["quality_scores"]
                    or result["quality_score_history"][-1:] != [result["quality_scores"]]
                    or result["review_raw_history"][-1:] != [raw]
                    or result["review_history"][-1:] != [result["review_report"]]
                    or result["committee_history"][-1:] != [result["committee_report"]]
                    or reviews[-1]["metadata"]["committee_report"] != result["committee_report"]
                    or committee.decision != "pass" or committee.hard_gate_failures or committee.quality_regressions
                    or committee.critic_failures
                    or ReviewCommittee.quality_vector(report, committee.critic_scores) != committee.quality_vector
                    or (revision is not None and revision.quality_scores != result["quality_scores"])):
                raise ValueError("Final edition review score mismatch.")
        except (KeyError, AttributeError, ValueError, TypeError) as exc:
            raise ManuscriptConflictError("Cannot verify edition review scores.") from exc

    @staticmethod
    def _verify_registry_review(run: dict[str, Any]) -> None:
        """Verify registry claims against the final scorecard, including old pending candidates."""
        result = run.get("result") or {}
        metadata = result.get("metadata") or {}
        if (run.get("workflow_type") not in {"chapter_production", "state_reassessment"}
                or not metadata.get("story_state_validation_enabled")):
            return
        stored = (result.get("review_report") or {}).get("story_state_proposal") or {}
        fields = ("foreshadow", "question", "thread")
        if not any(stored.get(kind + "_changes") for kind in fields):
            return
        from app.workflows.chapter_workflow import ChapterWorkflow

        try:
            raw = result["review_raw"]
            if not raw or (result.get("review_raw_history") or [])[-1:] != [raw]:
                raise ValueError("Final raw review is missing or has changed.")
            final, _ = ChapterWorkflow._parse_review_salvaging_candidate_facts(
                raw, chapter_number=metadata["chapter_number"],
            )
            if not final.approved or final.story_state_proposal is None:
                raise ValueError("Final review did not approve the proposed transitions.")
            for kind in fields:
                group, key = kind + "_changes", kind + "_id"
                evidence = {
                    (getattr(item, key), item.after, item.evidence.excerpt)
                    for item in getattr(final.story_state_proposal, group)
                    if item.evidence.excerpt.strip() and item.evidence.excerpt in result["final_content"]
                }
                for item in stored.get(group, []):
                    if (item[key], item["after"], item["evidence"]["excerpt"]) not in evidence:
                        raise ValueError("Registry conclusion or citation is not in the final review.")
        except (AttributeError, KeyError, ValueError, TypeError) as exc:
            raise ManuscriptConflictError("Cannot verify registry evidence from the final review.") from exc

    @staticmethod
    def _verify_source_edit(run: dict[str, Any], get_run) -> None:
        from app.workflows.continuity_repair import SOURCE_EDIT

        request = (run.get("request") or {}).get("metadata") or {}
        meta = (run.get("result") or {}).get("metadata") or {}
        proof = request.get("reviewed_redraft") or {}
        recorded = meta.get("reviewed_redraft") or {}
        if not any(isinstance(p, dict) and p.get("action") == SOURCE_EDIT for p in (proof, recorded)):
            return
        from app.orchestrator.redraft import SourceEditDecision

        try:
            if get_run is None or proof != recorded:
                raise ValueError("Inconsistent source edit evidence.")
            decision = SourceEditDecision.model_validate(proof)
            decision.replay(get_run(decision.rejected_run_id), run)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise ManuscriptConflictError("Cannot verify source correction and score baseline.") from exc

    @classmethod
    def verify_revision_review(cls, run: dict[str, Any], revision: ManuscriptRevision, *, get_run=None) -> None:
        cls._verify_source_edit(run, get_run)
        cls._verify_edition_scores(run, revision)
        cls._verify_registry_review(run)
        if (run["result"].get("metadata") or {}).get("story_state_validation_enabled"):
            submitted = (run["result"].get("review_report") or {}).get("story_state_proposal")
            imported = revision.story_state_proposal
            if (imported.model_dump(mode="json") if imported else None) != submitted:
                raise ManuscriptConflictError("Candidate state proposal changed after import.")

    def _workflow_candidate(
        self,
        novel_id: str,
        run: dict[str, Any],
    ) -> dict[str, Any]:
        if run["novel_id"] != novel_id:
            raise ManuscriptConflictError(
                "Workflow Run belongs to a different Novel Project."
            )
        if (
            run["execution_status"] != "succeeded"
            or not run["quality_gate_passed"]
            or run["workflow_status"] != "completed"
        ):
            raise ManuscriptConflictError(
                "Only a completed, quality-gate-passed Workflow Run "
                "can be imported as a manuscript candidate."
            )

        request = run.get("request") or {}
        result = run.get("result") or {}
        metadata = result.get("metadata") or {}
        self._verify_source_edit(run, self.workflow_storage.get_run)
        self._verify_edition_scores(run)
        self._verify_registry_review(run)
        self._check_revision_run(novel_id, run)
        from app.workflows.dialogue_revision import DIALOGUE

        proof = (request.get("metadata") or {}).get("reviewed_redraft") or {}
        if isinstance(proof, dict) and proof.get("action") == DIALOGUE:
            from app.workflows.length_edit import LengthEditSource
            from app.workflows.schemas import ChapterWorkflowRequest

            try:
                if run["root_run_id"] != proof["root_run_id"]:
                    raise ValueError("Dialogue root changed.")
                get_run = self.workflow_storage.get_run
                source = LengthEditSource.load(get_run(run["parent_run_id"]),
                                               ChapterWorkflowRequest.model_validate(request), get_run=get_run)
                source.verify_dialogue_result(run)
            except (KeyError, ValueError, TypeError) as exc:
                raise ManuscriptConflictError("Dialogue revision or review evidence changed.") from exc
        if run.get("workflow_type") == "state_reassessment":
            self._validate_state_reassessment_source(run)
        chapter_plan_id = request.get("chapter_plan_id")
        chapter_plan_revision = request.get("chapter_plan_revision")
        if not chapter_plan_id or chapter_plan_revision is None:
            raise ManuscriptConflictError(
                "Workflow Run has no Chapter Plan binding."
            )
        if (
            metadata.get("grounding_mode") != "chapter_plan"
            or not metadata.get("planning_freshness_validated")
        ):
            raise ManuscriptConflictError(
                "Workflow Run has no validated Chapter Plan grounding."
            )
        if (
            metadata.get("chapter_plan_id") != chapter_plan_id
            or int(metadata.get("chapter_plan_revision", 0))
            != int(chapter_plan_revision)
        ):
            raise ManuscriptConflictError(
                "Workflow Run grounding does not match its persisted "
                "Chapter Plan binding."
            )

        required_metadata = (
            "source_project_revision",
            "source_story_bible_revision",
            "novel_plan_revision",
            "story_arc_id",
            "story_arc_revision",
        )
        missing = [
            key
            for key in required_metadata
            if metadata.get(key) is None
        ]
        if missing:
            raise ManuscriptConflictError(
                "Workflow Run grounding is missing source metadata: "
                + ", ".join(missing)
            )

        final_content = str(result.get("final_content") or "")
        if not final_content.strip():
            raise ManuscriptConflictError(
                "Workflow Run has no non-empty final content."
            )
        final_hash = hashlib.sha256(
            final_content.encode("utf-8")
        ).hexdigest()
        workflow_versions = list(run.get("versions") or [])
        if not workflow_versions:
            raise ManuscriptConflictError(
                "Workflow Run has no persisted chapter versions."
            )
        final_index = None
        for index in range(len(workflow_versions) - 1, -1, -1):
            if workflow_versions[index].get("content_hash") == final_hash:
                final_index = index
                break
        if final_index is None:
            raise ManuscriptConflictError(
                "Workflow final content does not match a persisted "
                "Workflow Chapter Version."
            )

        quality_scores = result.get("quality_scores") or {}
        review_report = result.get("review_report") or {}
        unresolved_conflicts = [
            item
            for item in (result.get("consistency_conflicts") or [])
            if item.get("blocking", True) and item.get("status") == "confirmed"
        ]
        if unresolved_conflicts:
            raise ManuscriptConflictError(
                "Workflow Run contains unresolved blocking consistency conflicts."
            )
        candidate_facts = review_report.get("candidate_facts") or []
        story_state_proposal = review_report.get("story_state_proposal")
        for fact in candidate_facts:
            fact_chapter = fact.get("chapter_number")
            if (
                fact_chapter is not None
                and int(fact_chapter) != int(metadata["chapter_number"])
            ):
                raise ManuscriptConflictError(
                    "Workflow candidate fact chapter does not match its "
                    "grounded Chapter Plan coordinate."
                )
        versions = []
        for index, version in enumerate(workflow_versions):
            source_stage = version.get("source_stage")
            if source_stage not in {"draft", "rewrite", "checkpoint"}:
                raise ManuscriptConflictError(
                    f"Unsupported Workflow version stage: {source_stage}"
                )
            approved = index == final_index
            versions.append(
                {
                    "version_id": version["version_id"],
                    "source_stage": source_stage,
                    "round_index": int(version["round_index"]),
                    "content": version["content"],
                    "content_hash": version["content_hash"],
                    "review_status": (
                        "approved" if approved else "superseded"
                    ),
                    "quality_scores": (
                        quality_scores if approved else {}
                    ),
                    "review_summary": (
                        str(review_report.get("summary") or "")
                        if approved
                        else ""
                    ),
                    "candidate_facts": (
                        candidate_facts if approved else []
                    ),
                    "story_state_proposal": (
                        story_state_proposal if approved else None
                    ),
                }
            )

        return {
            "novel_id": novel_id,
            "workflow_run_id": run["run_id"],
            "accepted_dependency_sources": metadata.get("accepted_dependency_sources"),
            "chapter_plan_id": str(chapter_plan_id),
            "source_chapter_plan_revision": int(chapter_plan_revision),
            "source_project_revision": int(
                metadata["source_project_revision"]
            ),
            "source_story_bible_revision": int(
                metadata["source_story_bible_revision"]
            ),
            "source_novel_plan_revision": int(
                metadata["novel_plan_revision"]
            ),
            "source_story_arc_id": str(metadata["story_arc_id"]),
            "source_story_arc_revision": int(
                metadata["story_arc_revision"]
            ),
            "versions": versions,
            "state_reassessment_source": (
                request.get("metadata", {}).get("state_reassessment")
                if run.get("workflow_type") == "state_reassessment" else None
            ),
        }

    def _validate_state_reassessment_source(self, run: dict[str, Any]) -> None:
        from app.workflows.grounding import ChapterWorkflowGroundingService
        from app.workflows.state_reassessment import validate_reassessment_sources

        validate_reassessment_sources(
            run, manuscript_storage=self.storage,
            grounding_service=ChapterWorkflowGroundingService(self.novel_service, self.storage),
        )
        binding = run["request"]["metadata"]["state_reassessment"]["request"]
        detail = self.storage.get_chapter(run["novel_id"], binding["manuscript_chapter_id"])
        if detail.chapter.latest_source_workflow_run_id != run["run_id"] and (
            detail.chapter.latest_revision != binding["manuscript_revision"]
            or detail.chapter.revision != binding["expected_manuscript_revision"]
        ):
            raise ManuscriptConflictError("State reassessment source changed before candidate import.")

    def import_workflow_candidate(
        self,
        novel_id: str,
        payload: ManuscriptImportRequest,
    ) -> ManuscriptImportResult:
        try:
            run = self.workflow_storage.get_run(payload.workflow_run_id)
        except KeyError as exc:
            raise ManuscriptNotFoundError(str(exc)) from exc
        candidate = self._workflow_candidate(novel_id, run)
        return self.storage.import_workflow_candidate(
            candidate,
            expected_manuscript_revision=(
                payload.expected_manuscript_revision
            ),
        )

    def accept_revision(
        self,
        novel_id: str,
        manuscript_chapter_id: str,
        revision: int,
        payload: ManuscriptAcceptRequest,
    ) -> ManuscriptAcceptResult:
        # Validate optional Story State transitions before the authoritative
        # Manuscript acceptance write. Projection remains asynchronous, but a
        # proposal outside its planned chapter window must never leave an
        # accepted revision with a permanently failed projection job.
        detail = self.get_chapter(novel_id, manuscript_chapter_id)
        # Bind this read to the same CAS used inside the write transaction,
        # including an idempotent replay racing with another acceptance.
        if detail.chapter.revision != payload.expected_manuscript_revision:
            raise ManuscriptConflictError(
                f"Manuscript Chapter revision conflict: expected={payload.expected_manuscript_revision}, "
                f"current={detail.chapter.revision}."
            )
        if detail.chapter.accepted_revision == revision:
            return self.storage.accept_revision(
                novel_id,
                manuscript_chapter_id,
                revision,
                expected_manuscript_revision=(
                    payload.expected_manuscript_revision
                ),
            )
        candidate = self.get_revision(
            novel_id,
            manuscript_chapter_id,
            revision,
        )
        if candidate.story_state_proposal is not None:
            try:
                from app.story_state.service import StoryStateService
                from app.story_state.storage import StoryStateStorage

                StoryStateService(
                    storage=StoryStateStorage(self.storage.db_path),
                    manuscript_storage=self.storage,
                    novel_service=self.novel_service,
                ).validate_proposal(
                    novel_id,
                    content=candidate.content,
                    chapter_number=detail.chapter.chapter_number,
                    proposal=candidate.story_state_proposal,
                    candidate_facts=candidate.candidate_facts,
                )
            except Exception as exc:
                raise ManuscriptConflictError(
                    "Story State proposal is invalid before Manuscript "
                    f"acceptance: {exc}"
                ) from exc
        try:
            source_run = self.workflow_storage.get_run(candidate.source_workflow_run_id)
        except KeyError as exc:
            raise ManuscriptConflictError(
                "Manuscript candidate source Workflow is unavailable."
            ) from exc
        if candidate.review_status != "approved":
            raise ManuscriptConflictError("Only an approved reviewed candidate can be accepted.")
        if (
            source_run.get("novel_id") != novel_id
            or source_run.get("run_id") != candidate.source_workflow_run_id
            or source_run.get("execution_status") != "succeeded"
            or source_run.get("workflow_status") != "completed"
            or not source_run.get("quality_gate_passed")
            or (source_run.get("result") or {}).get("final_content") != candidate.content
        ):
            raise ManuscriptConflictError("Manuscript candidate source Workflow changed.")
        self.verify_revision_review(source_run, candidate, get_run=self.workflow_storage.get_run)
        revision_source = self._check_revision_run(novel_id, source_run)
        if revision_source and (
            detail.accepted is None or manuscript_chapter_id != revision_source["source_manuscript_chapter_id"]
            or detail.accepted.revision != revision_source["source_accepted_revision"]
            or detail.accepted.content_hash != revision_source["source_content_hash"]
        ):
            raise ManuscriptConflictError("Book revision baseline changed before acceptance.")
        if source_run.get("workflow_type") == "state_reassessment":
            self._validate_state_reassessment_source(source_run)
            if candidate.revision != detail.chapter.latest_revision:
                raise ManuscriptConflictError("Only the latest state reassessment candidate can be accepted.")
        return self.storage.accept_revision(
            novel_id,
            manuscript_chapter_id,
            revision,
            expected_manuscript_revision=(
                payload.expected_manuscript_revision
            ),
            state_reassessment_source=(
                source_run["request"]["metadata"]["state_reassessment"]
                if source_run.get("workflow_type") == "state_reassessment" else None
            ),
            accepted_dependency_sources=(source_run["result"].get("metadata") or {}).get(
                "accepted_dependency_sources"
            ),
        )

    def list_chapters(
        self,
        novel_id: str,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> list[ManuscriptChapter]:
        return self.storage.list_chapters(
            novel_id,
            limit=limit,
            offset=offset,
        )

    def get_chapter(
        self,
        novel_id: str,
        manuscript_chapter_id: str,
    ) -> ManuscriptChapterDetail:
        return self.storage.get_chapter(
            novel_id,
            manuscript_chapter_id,
        )

    def list_revisions(
        self,
        novel_id: str,
        manuscript_chapter_id: str,
        *,
        limit: int = 100,
    ) -> list[ManuscriptRevision]:
        return self.storage.list_revisions(
            novel_id,
            manuscript_chapter_id,
            limit=limit,
        )

    def get_revision(
        self,
        novel_id: str,
        manuscript_chapter_id: str,
        revision: int,
    ) -> ManuscriptRevision:
        return self.storage.get_revision(
            novel_id,
            manuscript_chapter_id,
            revision,
        )

    def get_fact_projection(
        self,
        novel_id: str,
        manuscript_chapter_id: str,
        revision: int,
    ) -> FactProjectionSummary:
        return self.storage.get_fact_projection(
            novel_id,
            manuscript_chapter_id,
            revision,
        )

    def has_incomplete_fact_projections(
        self,
        manuscript_chapter_id: str,
    ) -> bool:
        return self.storage.has_incomplete_fact_projections(
            manuscript_chapter_id
        )
