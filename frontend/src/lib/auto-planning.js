export function nextArcNumber(arcs, volumeNumber) {
  return (
    (arcs || []).reduce(
      (maximum, arc) =>
        Number(arc.volume_number) === Number(volumeNumber)
          ? Math.max(maximum, Number(arc.arc_number) || 0)
          : maximum,
      0,
    ) + 1
  );
}

export function nextChapterNumber(chapterPlans) {
  return (
    (chapterPlans || []).reduce(
      (maximum, chapter) =>
        Math.max(maximum, Number(chapter.chapter_number) || 0),
      0,
    ) + 1
  );
}

export function planningRange(startChapter, chapterCount) {
  const start = Number(startChapter);
  const count = Number(chapterCount);
  if (!Number.isInteger(start) || start < 1) {
    throw new Error("起始章节必须是大于等于 1 的整数");
  }
  if (!Number.isInteger(count) || count < 1 || count > 200) {
    throw new Error("本轮章节数必须是 1 到 200 之间的整数");
  }
  return { start, count, end: start + count - 1 };
}

export function planningCompletion({
  acceptedArc,
  acceptedChapters,
  range,
  targetWordCount,
  startProduction = false,
}) {
  if (!acceptedArc?.arc_id) {
    throw new Error("缺少已接受的 Story Arc，不能完成自动规划");
  }
  if (!Number.isInteger(Number(acceptedArc.revision))) {
    throw new Error("缺少已接受的 Story Arc 修订号");
  }
  const chapters = [...(acceptedChapters || [])].sort(
    (left, right) => Number(left.chapter_number) - Number(right.chapter_number),
  );
  if (!range || chapters.length !== Number(range.count)) {
    throw new Error("已接受的 Chapter Plan 数量与本轮范围不一致");
  }
  for (let index = 0; index < chapters.length; index += 1) {
    const chapter = chapters[index];
    const expectedNumber = Number(range.start) + index;
    if (
      !chapter.chapter_plan_id ||
      !Number.isInteger(Number(chapter.revision)) ||
      chapter.arc_id !== acceptedArc.arc_id ||
      Number(chapter.chapter_number) !== expectedNumber
    ) {
      throw new Error("已接受的 Chapter Plan 坐标与本轮故事弧不一致");
    }
  }
  const words = Number(targetWordCount);
  if (!Number.isInteger(words) || words < 500) {
    throw new Error("每章目标字数必须是大于等于 500 的整数");
  }
  return {
    startProduction: Boolean(startProduction),
    arcId: acceptedArc.arc_id,
    arcRevision: Number(acceptedArc.revision),
    chapterPlanIds: chapters.map((chapter) => chapter.chapter_plan_id),
    chapterPlanRevisions: chapters.map((chapter) => Number(chapter.revision)),
    startChapterNumber: Number(range.start),
    endChapterNumber: Number(range.end),
    targetWordCount: words,
  };
}

export function buildStoryArcInstruction({
  volumeNumber,
  arcNumber,
  startChapter,
  endChapter,
}) {
  return [
    `根据已经确认的 Novel Plan，生成第 ${volumeNumber} 卷第 ${arcNumber} 条故事弧。`,
    `本故事弧固定覆盖第 ${startChapter} 章到第 ${endChapter} 章。`,
    "要求：",
    "1. 建立明确的阶段目标、核心冲突、失败代价、开场状态和结束状态。",
    "2. 转折点必须具有因果关系，并能够拆解为后续逐章行动。",
    "3. 安排需要铺垫和回收的剧情线、人物推进与阶段性高潮。",
    "4. 结尾既完成本故事弧的阶段任务，又为下一故事弧留下可执行悬念。",
    "5. 不得改变已确认的世界规则、人物身份、Novel Plan 主线和结局方向。",
    "6. target_chapter_start 和 target_chapter_end 必须与指定章节范围一致。",
  ].join("\n");
}

export function buildChapterInstruction({
  chapterNumber,
  startChapter,
  endChapter,
  targetWordCount,
}) {
  const position =
    chapterNumber === startChapter
      ? "本故事弧开篇章"
      : chapterNumber === endChapter
        ? "本故事弧阶段高潮与收束章"
        : "本故事弧推进章";
  return [
    `根据已确认的 Novel Plan、当前 Story Arc 和已有章节规划，生成第 ${chapterNumber} 章章节规划。`,
    `本章定位：${position}；目标正文约 ${targetWordCount} 字。`,
    "要求：",
    "1. 严格承接上一章的结束状态；如果是故事弧首章，则建立本弧的初始行动目标。",
    "2. 明确章节目标、冲突、揭示、开场状态、结束状态和章末钩子。",
    "3. 安排 3 到 6 个具有明确叙事作用和因果关系的场景节拍。",
    "4. 每个场景必须推进情节、人物关系、线索或风险，避免重复说明设定。",
    "5. 保持 POV 知识边界，不得让人物无依据知道世界真相。",
    "6. 不得违反已确认的人物身份、世界规则、时间线和前序章节结果。",
    chapterNumber === endChapter
      ? "7. 回收本故事弧的重要铺垫并形成阶段高潮，但不得提前解决整本小说的核心冲突。"
      : "7. 至少推进一条线索，并留下能够驱动下一章行动的具体钩子。",
  ].join("\n");
}
