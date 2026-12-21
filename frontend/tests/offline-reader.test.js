import assert from "node:assert/strict";
import { createHash, webcrypto } from "node:crypto";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

const html = readFileSync(new URL("../../docs/operations/reader.html", import.meta.url), "utf8");
const code = html.match(/<script id="protocol">([\s\S]*?)<\/script>/)[1];
const { labels, loadPacket, checkNotes, buildRating } = runInNewContext(
  code + "\n({labels,loadPacket,checkNotes,buildRating})", { TextDecoder, crypto:webcrypto },
);
const sample = "a".repeat(32);
const dimensions = Object.fromEntries(Object.keys(labels).slice(1).map(key => [key, null]));
const template = {
  sample_id:sample, protocol_version:"r8_full_book_quality_acceptance_v1",
  schema_version:"r8_full_book_human_rating_v1", read_complete:false,
  independent_reader_attested:false, overall_score:null, dimensions,
  blocking_findings:[], reviewer_id:"", notes:"",
};

function packet(rating=template) {
  const files = {
    "rating_template.json": JSON.stringify(rating),
    "chapters/000001.txt": "她打开窗。\r\n雨落了下来。",
    "chapters/000002.txt": "次日放晴。",
    "chapter_index.md": "1. 云  （文件：chapters/000001.txt）\n2. 雨  （文件：chapters/000002.txt）",
    "instructions.md": "独立阅读",
  };
  files["packet_manifest.json"] = JSON.stringify({
    packet_version:"r8_full_book_blind_packet_v1", protocol_version:template.protocol_version,
    sample_id:sample, chapter_count:2,
    files:Object.fromEntries(Object.entries(files).map(([key,value])=>[
      key, createHash("sha256").update(value).digest("hex"),
    ])),
  });
  return Object.entries(files).map(([key,value])=>({
    webkitRelativePath:"test/"+key, size:Buffer.byteLength(value),
    arrayBuffer:async()=>new TextEncoder().encode(value),
  }));
}

test("offline reader checks every chapter and accepts only a blank matching template", async()=>{
  const source = packet();
  const book = await loadPacket(source);
  assert.equal(book.sample,sample);
  assert.equal(book.chapters.length,2);
  assert.equal(book.chapters[1].title,"雨");
  assert.equal(book.chapters[0].text,"她打开窗。\r\n雨落了下来。");
  await assert.rejects(loadPacket(source.slice(1)));
  await assert.rejects(loadPacket([...source,source[0]]));
  source[2].arrayBuffer=async()=>new TextEncoder().encode("改动后");
  await assert.rejects(loadPacket(source),/不一致/);
  for (const drift of [{sample_id:"0".repeat(32)}, {overall_score:88}, {read_complete:true},
                       {independent_reader_attested:true}, {dimensions:{...dimensions,prose:75}}]) {
    await assert.rejects(loadPacket(packet({...template,...drift})),/评分模板/);
  }
});

test("private reading notes cannot carry ratings or attestations into another reading session",async()=>{
  const book=await loadPacket(packet());
  assert.match(book.manifestHash,/^[a-f0-9]{64}$/);
  const draft={format:"r8_reader_notes_v1",sample,manifestHash:book.manifestHash,chapter:2,
    findings:[{chapter_number:1,excerpt:"雨落",reader_reason:""}],notes:"待读完后核对"};
  assert.deepEqual(checkNotes(book,JSON.parse(JSON.stringify(draft))),draft);
  assert.throws(()=>buildRating(book,draft),/独立阅读/);
  for (const change of [{sample:"0".repeat(32)}, {manifestHash:"0".repeat(64)}, {chapter:3},
    {chapter:0}, {chapter:1.5}, {notes:"a".repeat(8001)}, {read_complete:true}, {scores:{}},
    {independent_reader_attested:true}, {findings:Array(101).fill(draft.findings[0])},
    {findings:[{...draft.findings[0],chapter_number:0}]}, {findings:[{...draft.findings[0],overall_score:90}]}]){
    assert.throws(()=>checkNotes(book,{...draft,...change}));
  }
});

test("reader requires explicit attestations, all scores and verbatim chapter-specific findings",async()=>{
  const book = await loadPacket(packet());
  const input = {
    reviewer_id:"test-only", read_complete:true, independent_reader_attested:true,
    scores:Object.fromEntries(Object.keys(labels).map(k=>[k,52.5])), notes:"测试",
    findings:[{chapter_number:1,excerpt:"打开窗。\n雨落",reader_reason:"测试用例"}],
  };
  const rating = buildRating(book,input);
  assert.equal(rating.overall_score,52.5);
  assert.equal(Object.keys(rating.dimensions).length,7);
  assert.equal(rating.blocking_findings[0].excerpt,"打开窗。\r\n雨落");
  assert.equal(rating.sample_id,sample);
  assert.equal(rating.release_decision,undefined);
  for(const change of [{read_complete:false}, {independent_reader_attested:false},
    {reviewer_id:" "}, {scores:{...input.scores,pacing:NaN}}, {scores:{...input.scores,overall_score:102}}]){
    assert.throws(()=>buildRating(book,{...input,...change}));
  }
  for(const change of [{chapter_number:2}, {reader_reason:" "}, {excerpt:"不存在的引文"}]){
    assert.throws(()=>buildRating(book,{...input,findings:[{...input.findings[0],...change}]}));
  }
});
