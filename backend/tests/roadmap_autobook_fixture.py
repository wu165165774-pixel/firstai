"""Synthetic SQLite sources for Roadmap unit tests, under the test's temporary root."""
from contextlib import closing
import json
import sqlite3

from app.orchestrator.storage import NovelOrchestrationStorage
from app.story_state.schemas import ChapterStateDelta, StoryStatePlan
from app.story_state.storage import STORY_STATE_SCHEMA_SQL, StoryStateStorage
from scripts.audit_blueprint_plan_deepseek import _load_candidate
from scripts.r8_autobook import digest, review_prompt_hash
from scripts.r8_blueprint_evidence import save_edition_evidence


def _plan(path, brief, model, count):
    def generated(candidate):
        return json.dumps(dict(provider="deepseek", model=model, candidate=candidate))

    arc = dict(volume_number=1, arc_number=1, target_chapter_start=1, target_chapter_end=count)
    chapters = [dict(chapter_number=n, volume_number=1, arc_number=1) for n in range(1, count + 1)]
    director = dict(source_candidate_revision=1, mainline_goal="查明真相", core_conflict="证词冲突",
                    central_question="登记人是谁？", climax_chapter_start=count, climax_chapter_end=count,
                    stage_directives=[dict(story_stage="setup", target_chapter_start=1,
                                           target_chapter_end=count, mainline_objective="找到登记人",
                                           core_conflict_pressure="证词冲突", emotional_target="释然",
                                           rhythm_sequence=["build"])])
    compilation = dict(run_id="test", candidate_revision=1, chapter_count=count,
                       arc_count=1, arcs=[arc], chapters=chapters, global_director=director)
    arc_id = "blueprint:test:c1:v1:a1"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE blueprint_runs(run_id, novel_id, status, revision,
                   full_book_acceptance_complete, candidate_revision, coverage_json, book_brief_json,
                   story_bible_result_json, novel_plan_result_json, source_project_revision,
                   source_story_bible_revision, source_novel_plan_revision)""")
        db.execute("INSERT INTO blueprint_runs VALUES('test','novel-1','accepted',7,1,1,?,?,?,?,1,1,1)",
                   (json.dumps(dict(requirements=[], covered_count=0, conflict_count=0, unresolved_count=0)),
                    json.dumps(brief), generated({}), generated({})))
        db.execute("""CREATE TABLE blueprint_full_book_compilations(run_id, compilation_revision,
                   source_candidate_revision, compilation_json, snapshot_digest)""")
        db.execute("INSERT INTO blueprint_full_book_compilations VALUES('test',1,1,?,?)",
                   (json.dumps(compilation), digest(compilation)))
        columns = ("run_id, compilation_revision, source_candidate_revision, candidate_revision, "
                   "volume_number, arc_number, status, result_json")
        db.execute(f"CREATE TABLE blueprint_arc_candidates({columns},target_chapter_start,target_chapter_end)")
        db.execute("INSERT INTO blueprint_arc_candidates VALUES('test',1,1,1,1,1,'ready',?,1,?)",
                   (generated(arc), count))
        db.execute(f"CREATE TABLE blueprint_chapter_candidates({columns},chapter_number,arc_candidate_revision,candidate_arc_id)")
        for chapter in chapters:
            n = chapter["chapter_number"]
            candidate = dict(chapter_number=n, arc_id=arc_id, title=f"登记表{n}", summary=f"他把第{n}张登记表递给她。")
            db.execute("INSERT INTO blueprint_chapter_candidates VALUES('test',1,1,1,1,1,'ready',?,?,1,?)",
                       (generated(candidate), n, arc_id))
    return _load_candidate(path, "test", accepted_revision=7, include_story_sources=True,
                           required_model=model)[0]


def _bind_story_state(root, run, chapters):
    path = root / "novels.db"
    run["run_binding"]["storage_paths"]["NOVELFORGE_NOVEL_DB_PATH"] = str(path)
    plan = StoryStatePlan.model_validate(dict(
        novel_id=run["novel_id"], plan_revision=1,
        source=dict(source_type="full_book_blueprint", source_id="test", source_revision=1),
        threads=[dict(thread_id="THREAD-MAINLINE", thread_type="mainline", title="全书主线", objective="查明真相", importance=1.0,
                      open_chapter=1, resolution_chapter_start=len(chapters), resolution_chapter_end=len(chapters))],
    ))
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE manuscript_chapters(
                      manuscript_chapter_id, novel_id, chapter_number)""")
        db.execute("""CREATE TABLE manuscript_revisions(novel_id, manuscript_chapter_id, revision,
                      content, content_hash, source_workflow_run_id, source_workflow_version_id,
                      candidate_facts_json)""")
        db.executescript(STORY_STATE_SCHEMA_SQL)
        db.execute("""INSERT INTO story_state_plans VALUES
                   ('plan',?,1,'full_book_blueprint','test',1,?,?,1,'now')""",
                   (plan.novel_id, digest(plan.model_dump(mode="json")), plan.model_dump_json()))
        for c, item in zip(chapters, run["accepted_chapters"], strict=True):
            n = c.chapter_number
            identity = (plan.novel_id, c.manuscript_chapter_id, c.manuscript_revision)
            db.execute("INSERT INTO manuscript_chapters VALUES(?,?,?)",
                       (c.manuscript_chapter_id, plan.novel_id, n))
            db.execute("INSERT INTO manuscript_revisions VALUES(?,?,?,?,?,?,?,?)",
                       (*identity, c.content, c.content_hash, c.source_workflow_run_id,
                        c.source_workflow_version_id, "[]"))
            delta_id = None
            if n in (1, len(chapters)):
                delta_id = f"delta-{n}"
                item["story_state_projection_status"] = "completed"
                delta = ChapterStateDelta.model_validate(dict(
                    delta_id=delta_id, novel_id=plan.novel_id, chapter_number=n,
                    manuscript_chapter_id=c.manuscript_chapter_id, manuscript_revision=c.manuscript_revision,
                    source=dict(source_type="accepted_manuscript", source_id=c.manuscript_chapter_id,
                                source_revision=c.manuscript_revision, chapter_number=n),
                    thread_changes=[dict(thread_id="THREAD-MAINLINE", progress_summary="推进主线",
                                         before="planned" if n == 1 else "introduced",
                                         after="introduced" if n == 1 else "resolved",
                                         evidence=dict(excerpt=c.content[:10], reason="引用正文",
                                                       start_offset=0, end_offset=10))],
                ))
                db.execute("""INSERT INTO chapter_state_deltas VALUES
                           (?,?,?,?,?,?,?,'validated',NULL,'now','now')""",
                           (delta_id, *identity, n, StoryStateStorage._delta_digest(delta), delta.model_dump_json()))
            db.execute("""INSERT INTO manuscript_story_state_projections
                       (projection_id,novel_id,manuscript_chapter_id,manuscript_revision,chapter_number,
                        status,delta_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,'now','now')""",
                       (f"projection-{n}", *identity, n, item["story_state_projection_status"], delta_id))
        rows = db.execute("SELECT * FROM chapter_state_deltas ORDER BY chapter_number").fetchall()
        snapshot = StoryStateStorage._build_snapshot(plan.novel_id, len(chapters), rows)
        db.execute("INSERT INTO novel_state_snapshots VALUES('frozen',?,?,?,?,?,1,'now')",
                   (plan.novel_id, len(chapters), len(chapters), snapshot.source_digest, snapshot.model_dump_json()))


def bind_automatic_run(root, run, chapters, scores):
    _bind_story_state(root, run, chapters)
    count = len(chapters)
    model = run["workflow"]["effective_model"]
    start, end = "2025-12-30T00:00:00+00:00", "2026-01-02T00:00:00+00:00"
    database = root / "blueprint_runs_20251230T000000.db"
    brief = run["brief"]
    payload = _plan(database, brief, model, count)
    scope = dict(schema_version=1, profile="custom", planning_id="test-plan", edition_id="test-book",
                 expires_at=end, workspace=str(root), model=model, brief=brief, input_sha256=digest(brief),
                 blueprint_db_name=database.name, policy="all_chapters_grounded_v1")
    save_edition_evidence(root / "authorization.json", dict(scope), create_only=True)
    reply = json.dumps(dict(overall_status="pass", summary="测试用例", findings=[], unresolved_requirements=[],
                            chapter_checks=[dict(chapter_number=c["chapter_number"],
                                                 excerpt=c["candidate"]["summary"], reason="核对登记表")
                                            for c in payload["chapter_candidates"]]))
    review = dict(planning_id="test-plan", run_revision=6, input_sha256=digest(payload), input_payload=payload,
                  system_prompt_sha256=review_prompt_hash(scope),
                  model_call=dict(provider="deepseek", model=model, request_model=model,
                                  raw_content=reply, raw_content_sha256=digest(reply.encode())))
    plan = dict(profile="custom", novel_id=run["novel_id"], user_id=run["user_id"], run_id="test",
                model_configuration=dict(provider="deepseek", requested_model=model),
                source_brief_sha256=digest(brief), autobook_contract_sha256=digest(scope),
                events=[], arc_batches=[], chapter_batches=[], finished_at=start,
                blueprint_db_name=database.name, planning_review=review,
                validation=dict(acceptance_allowed=True, requires_unresolved_confirmation=False,
                                candidate_revision=1, compilation_revision=1, expected_chapter_count=count,
                                expected_arc_count=1),
                full_book_acceptance=dict(status="accepted", revision=7, authoritative_persisted=True,
                                          full_book_acceptance_complete=True, accepted_chapter_plan_count=count,
                                          accepted_story_arc_count=1))
    path = root / "blueprint.json"
    save_edition_evidence(path, plan, create_only=True)
    sha = digest(path.read_bytes())
    key = "r8-auto-" + digest(scope)
    run["blueprint_source"].update(evidence_path=str(path), evidence_sha256=sha, brief_sha256=digest(brief),
                                   accepted_run_id="test", accepted_run_revision=7)
    auth = dict(authorization_id="test-book", authorization_revision=1, authorization_expires_at=end)
    bounds = dict(start_chapter_number=None, end_chapter_number=None, max_accepted_chapters=0,
                  max_chapter_attempts=3, production_mode="authorized_auto")
    run["workflow"].update(**auth, **bounds)
    production = dict(**bounds, profile="custom", novel_id=run["novel_id"], blueprint_run_id="test",
                      blueprint_evidence_sha256=sha, idempotency_key=key, authorization_revision=1,
                      minimum_overall_score=80, minimum_dimension_score=70, provider="deepseek")
    binding = run["run_binding"]
    binding["storage_paths"]["NOVELFORGE_BLUEPRINT_DB_PATH"] = str(database)
    binding.update(blueprint_evidence_sha256=sha, blueprint_run_id="test", blueprint_revision=7,
                   brief_sha256=digest(brief), accepted_blueprint_model=model, story_bible_model=model,
                   novel_plan_model=model, novel_id=run["novel_id"], user_id=run["user_id"], project_revision=1,
                   story_bible_revision=1, novel_plan_revision=1, workflow=run["workflow"])
    run.update(schema_version=2, profile="custom", idempotency_key=key, run_binding_sha256=digest(binding),
               production_authorization=dict(**auth, issued_at=start, scope=production),
               orchestration_id="test", orchestration_terminal=dict(status="completed", revision=42),
               checkpoint_status="completed", events=[], chapter_runs=[])
    storage = NovelOrchestrationStorage(str(root / "workflow_runs.db"))
    policy = dict(**auth, production_mode="authorized_auto")
    with storage._connect() as db:
        db.execute("""INSERT INTO novel_orchestrations (
                   orchestration_id,novel_id,user_id,status,revision,total_chapters,accepted_chapters,
                   workflow_policy_json,queue_policy_json,idempotency_key,created_at,updated_at)
                   VALUES('test','novel-1','owner','completed',42,?,?,?,'{}',?,?,?)""",
                   (count, count, json.dumps(policy), key, start, start))
        for c, item in zip(chapters, run["accepted_chapters"], strict=True):
            n, wid = c.chapter_number, c.source_workflow_run_id
            item.update(sequence_no=n, candidate_revision=2, authorization_accepted_revision=2,
                        authorization_id="test-book", authorization_revision=1)
            db.execute("""INSERT INTO novel_orchestration_steps VALUES
                       ('test',?,?,1,?,?,'arc-1',1,'accepted',?,1,?,2,2,NULL,?,?)""",
                       (n, c.chapter_plan_id, n, c.title, wid, c.manuscript_chapter_id, start, start))
            event = dict(**auth, accepted_revision=2, acceptance_mode="authorized_auto", workflow_run_id=wid,
                         chapter_plan_id=c.chapter_plan_id, chapter_plan_revision=1, story_arc_id=c.arc_id,
                         story_arc_revision=1, quality_vector=scores, quality_overall=scores["overall"])
            for i, kind, value in ((2*n-1, "chapter_workflow_queued", dict(workflow_run_id=wid)),
                                   (2*n, "chapter_auto_accepted", event)):
                db.execute("INSERT INTO novel_orchestration_events VALUES(?,'test',?,?,?,?,?)",
                           (f"event{i}", i, kind, n, json.dumps(value), start))
        db.commit()
    run["checkpoint_sha256"] = digest(run)
