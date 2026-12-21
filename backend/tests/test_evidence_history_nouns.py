import unittest

from app.workflows.chapter_workflow import ChapterWorkflow


class EvidenceHistoryNounTests(unittest.TestCase):
    def test_history_in_an_application_is_not_a_present_mutation(self):
        for content in (
            '填到表单末尾，她看见一栏印着“历史修改记录调取理由”。',
            '她把历史修改记录的申请理由留空。',
            '她阅读修改记录调取申请，尚未提交。',
        ):
            with self.subTest(content=content):
                self.assertEqual(ChapterWorkflow._immutable_evidence_contract_violations(content), [])

    def test_history_noun_cannot_hide_real_mutation_in_same_clause(self):
        for content in (
            '她修改记录。', '她翻阅历史修改记录并触碰铜铃。',
            '她填写修改记录调取申请并移动证物。',
        ):
            with self.subTest(content=content):
                self.assertTrue(ChapterWorkflow._immutable_evidence_contract_violations(content))
