import assert from "node:assert/strict";
import test from "node:test";

import {
  buildChapterInstruction,
  buildStoryArcInstruction,
  nextArcNumber,
  nextChapterNumber,
  planningCompletion,
  planningRange,
} from "../src/lib/auto-planning.js";

test("auto planning selects the next stable coordinates", () => {
  assert.equal(
    nextArcNumber(
      [
        { volume_number: 1, arc_number: 1 },
        { volume_number: 1, arc_number: 3 },
        { volume_number: 2, arc_number: 8 },
      ],
      1,
    ),
    4,
  );
  assert.equal(
    nextChapterNumber([{ chapter_number: 2 }, { chapter_number: 7 }]),
    8,
  );
});

test("auto planning range is deterministic and bounded", () => {
  assert.deepEqual(planningRange(4, 3), { start: 4, count: 3, end: 6 });
  assert.throws(() => planningRange(0, 3), /起始章节/);
  assert.throws(() => planningRange(1, 201), /1 到 200/);
});

test("auto planning instructions preserve requested coordinates", () => {
  const arcInstruction = buildStoryArcInstruction({
    volumeNumber: 2,
    arcNumber: 4,
    startChapter: 8,
    endChapter: 12,
  });
  assert.match(arcInstruction, /第 2 卷第 4 条故事弧/);
  assert.match(arcInstruction, /第 8 章到第 12 章/);

  const chapterInstruction = buildChapterInstruction({
    chapterNumber: 12,
    startChapter: 8,
    endChapter: 12,
    targetWordCount: 3500,
  });
  assert.match(chapterInstruction, /第 12 章/);
  assert.match(chapterInstruction, /3500 字/);
  assert.match(chapterInstruction, /阶段高潮与收束章/);
});

test("auto planning completion scopes production to accepted chapters", () => {
  assert.deepEqual(
    planningCompletion({
      acceptedArc: { arc_id: "arc-7", revision: 3 },
      acceptedChapters: [
        { chapter_plan_id: "cp-9", chapter_number: 9, arc_id: "arc-7", revision: 2 },
        { chapter_plan_id: "cp-8", chapter_number: 8, arc_id: "arc-7", revision: 1 },
      ],
      range: { start: 8, end: 9, count: 2 },
      targetWordCount: 3200,
      startProduction: true,
    }),
    {
      startProduction: true,
      arcId: "arc-7",
      arcRevision: 3,
      chapterPlanIds: ["cp-8", "cp-9"],
      chapterPlanRevisions: [1, 2],
      startChapterNumber: 8,
      endChapterNumber: 9,
      targetWordCount: 3200,
    },
  );
});

test("auto planning completion rejects mismatched accepted coordinates", () => {
  assert.throws(
    () =>
      planningCompletion({
        acceptedArc: { arc_id: "arc-7", revision: 1 },
        acceptedChapters: [
          { chapter_plan_id: "cp-8", chapter_number: 8, arc_id: "arc-other", revision: 1 },
        ],
        range: { start: 8, end: 8, count: 1 },
        targetWordCount: 3000,
      }),
    /坐标与本轮故事弧不一致/,
  );
});
