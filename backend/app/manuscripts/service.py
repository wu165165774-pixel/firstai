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

    def _validate_book_revision_source(
        self,
        novel_id: str,
        metadata: dict[str, Any],
    ) -> None:
        if metadata.get("generation_target") != "book_revision":
            return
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
                "Book revision branch/task binding is unavailable before import."
            ) from exc
        task = next(
            (item for item in execution.tasks if item.task_id == task_id),
            None,
        )
        if task is None or task.status != "ready":
            raise ManuscriptConflictError(
                "Book revision task is missing or blocked before Manuscript import."
            )
        mismatched_binding = [
            key
            for key, value in task.workflow_metadata.items()
            if metadata.get(key) != value
        ]
        if mismatched_binding:
            raise ManuscriptConflictError(
                "Book revision Workflow metadata no longer matches its task."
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
                "Book revision planning source changed or became stale before Manuscript import."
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
                "Book revision accepted Manuscript revision/hash changed before import."
            )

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
        self._validate_book_revision_source(novel_id, metadata)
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
        }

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
        return self.storage.accept_revision(
            novel_id,
            manuscript_chapter_id,
            revision,
            expected_manuscript_revision=(
                payload.expected_manuscript_revision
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
