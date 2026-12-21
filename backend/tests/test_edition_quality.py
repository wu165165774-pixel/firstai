from __future__ import annotations

import hashlib
import json
import sqlite3
import unittest
from types import SimpleNamespace

from app.consistency.schemas import ConsistencyConflict, ConsistencyFactCandidate
from app.release_engineering.edition_quality import (
    _load_accepted_candidate_facts,
    _only_filtered_unsupported_evidence_conflicts,
)


def _fact(fact_id: str, evidence: str) -> dict:
    return {
        "fact_id": fact_id,
        "fact_type": "event",
        "subject_entity_id": "character-1",
        "value": f"event {fact_id}",
        "evidence": evidence,
        "chapter_number": 2,
    }


def _review_raw(facts: list[dict]) -> str:
    score = {
        "continuity": 90,
        "character_consistency": 90,
        "world_consistency": 90,
        "plot_logic": 90,
        "prose_quality": 90,
        "pacing": 90,
        "overall": 90,
    }
    return json.dumps({
        "approved": True,
        "summary": "Reviewed source text.",
        "scores": score,
        "issues": [],
        "candidate_facts": facts,
    })


def _unsupported_conflict(fact_id: str, evidence: str) -> ConsistencyConflict:
    return ConsistencyConflict(
        conflict_id="CONFLICT-test",
        conflict_type="unsupported_evidence",
        severity="major",
        status="confirmed",
        blocking=False,
        message="Candidate fact evidence is not present in the text.",
        expected="A verbatim excerpt from the supplied content",
        generated=evidence,
        recommendation="Remove the candidate fact or cite an exact excerpt.",
        candidate_fact_id=fact_id,
        evidence=[{
            "source_type": "generated_text",
            "source_id": fact_id,
            "excerpt": evidence,
        }],
    )


class EditionQualityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.body = "正文记载了有效事件。"
        self.accepted_fact = ConsistencyFactCandidate.model_validate(
            _fact("FACT-001", "正文记载了有效事件。"),
        )
        self.bad_quote = "正文中不存在的逐字引文。"
        self.dropped_fact = _fact("FACT-002", self.bad_quote)
        self.chapter = SimpleNamespace(chapter_number=2, content=self.body)
        self.result = SimpleNamespace(
            review_raw=_review_raw([self.accepted_fact.model_dump(mode="json"), self.dropped_fact]),
            review_report=SimpleNamespace(candidate_facts=[self.accepted_fact]),
            consistency_conflicts=[_unsupported_conflict("FACT-002", self.bad_quote)],
        )

    def test_only_dropped_nonblocking_unsupported_evidence_is_ignored(self) -> None:
        self.assertTrue(_only_filtered_unsupported_evidence_conflicts(self.result, self.chapter))

    def test_blocking_conflict_still_blocks(self) -> None:
        self.result.consistency_conflicts[0] = self.result.consistency_conflicts[0].model_copy(
            update={"blocking": True},
        )
        self.assertFalse(_only_filtered_unsupported_evidence_conflicts(self.result, self.chapter))

    def test_fact_still_in_final_review_is_not_ignored(self) -> None:
        rejected_fact = ConsistencyFactCandidate.model_validate(self.dropped_fact)
        self.result.review_report.candidate_facts.append(rejected_fact)
        self.assertFalse(_only_filtered_unsupported_evidence_conflicts(self.result, self.chapter))

    def test_wrong_conflict_type_or_unknown_raw_fact_still_blocks(self) -> None:
        self.result.consistency_conflicts[0] = self.result.consistency_conflicts[0].model_copy(
            update={"conflict_type": "identity_mismatch"},
        )
        self.assertFalse(_only_filtered_unsupported_evidence_conflicts(self.result, self.chapter))
        self.result.consistency_conflicts[0] = _unsupported_conflict("FACT-003", self.bad_quote)
        self.assertFalse(_only_filtered_unsupported_evidence_conflicts(self.result, self.chapter))

    def test_quote_present_in_frozen_body_is_not_ignored(self) -> None:
        chapter = SimpleNamespace(chapter_number=2, content=self.body + self.bad_quote)
        self.assertFalse(_only_filtered_unsupported_evidence_conflicts(self.result, chapter))

    def test_accepted_fact_snapshot_must_match_review_and_source_version(self) -> None:
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.executescript("""
            CREATE TABLE manuscript_chapters (
                manuscript_chapter_id TEXT, novel_id TEXT, chapter_number INTEGER
            );
            CREATE TABLE manuscript_revisions (
                manuscript_chapter_id TEXT, novel_id TEXT, revision INTEGER,
                content TEXT, content_hash TEXT, source_workflow_run_id TEXT,
                source_workflow_version_id TEXT, candidate_facts_json TEXT
            );
        """)
        content_hash = hashlib.sha256(self.body.encode("utf-8")).hexdigest()
        facts = [self.accepted_fact.model_dump(mode="json")]
        connection.execute(
            "INSERT INTO manuscript_chapters VALUES (?, ?, ?)",
            ("chapter-id", "novel-id", 2),
        )
        connection.execute(
            "INSERT INTO manuscript_revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("chapter-id", "novel-id", 4, self.body, content_hash, "run-id", "version-id",
             json.dumps(facts)),
        )
        chapter = SimpleNamespace(
            manuscript_chapter_id="chapter-id", manuscript_revision=4,
            chapter_number=2, content=self.body, content_hash=content_hash,
            source_workflow_run_id="run-id", source_workflow_version_id="version-id",
        )
        result = SimpleNamespace(review_report=SimpleNamespace(candidate_facts=[self.accepted_fact]))

        def unique_keys(pairs):
            output = {}
            for key, value in pairs:
                if key in output:
                    raise ValueError(f"Duplicate key: {key}")
                output[key] = value
            return output

        self.assertEqual(
            _load_accepted_candidate_facts(connection, "novel-id", chapter, result, unique_keys),
            facts,
        )
        connection.execute(
            "UPDATE manuscript_revisions SET candidate_facts_json='[]' WHERE revision=4",
        )
        with self.assertRaisesRegex(ValueError, "Accepted facts differ"):
            _load_accepted_candidate_facts(connection, "novel-id", chapter, result, unique_keys)
        connection.close()


if __name__ == "__main__":
    unittest.main()
