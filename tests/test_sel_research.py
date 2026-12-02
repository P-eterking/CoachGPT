import json
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock

from pydantic import ValidationError

from utils.models import QuestionCategory, User
from utils.sel_research import (
    FollowupDecision,
    MenuFollowupDecision,
    MenuSELSession,
    ResearchRating,
    ResearchSession,
    detect_rubric_language,
    load_bank,
    next_research_step,
)


class ResearchBankTests(TestCase):
    def test_schedule_matches_expected_dimensions(self):
        bank = load_bank()
        self.assertEqual(set(bank.weeks), set(range(4, 16)))
        self.assertEqual([level.score for level in bank.rubric], list(range(1, 11)))
        self.assertEqual(
            set(bank.rubric[0].model_dump(by_alias=True)),
            {"score", "社會情緒覺察", "反思與推理", "人際回應與策略", "表達與組織"},
        )
        self.assertEqual([level.score for level in bank.english_rubric], list(range(1, 11)))
        self.assertEqual(
            set(bank.english_rubric[0].model_dump(by_alias=True)),
            {"score", "情緒／觀點／問題覺察", "反思與推理", "人際回應與策略", "英語表達", "整體表現描述"},
        )
        for first, second in ((5, 15), (8, 10)):
            self.assertEqual(bank.weeks[first], bank.weeks[second])
        self.assertEqual(bank.weeks[6].game, "同感 2.0")
        self.assertEqual(bank.weeks[6].dimension, "社會覺察")
        self.assertEqual(bank.weeks[13].game, "同感 2.0")
        self.assertEqual(bank.weeks[13].dimension, "自我管理")
        self.assertEqual(bank.weeks[14].dimension, "自我管理")

    def test_legacy_user_loads_without_research_record(self):
        student = User(id="test", dep="test", name="test", class_time=1, history={})
        self.assertEqual(student.sel_research_sessions, {})
        self.assertEqual(student.sel_teacher_sessions, {})

    def test_sel4_uses_the_loaded_banks_metadata(self):
        classroom = QuestionCategory.model_validate_json(Path("category/sel4.json").read_text())
        self.assertEqual(classroom.sel_unit.name_chi, "同感 2.0")
        self.assertTrue(classroom.sel_unit.use_question_rubric_in_chinese)

    def test_teacher_rating_range_is_one_to_ten(self):
        for score in (0, 11):
            with self.assertRaises(ValidationError):
                ResearchRating(score=score, evidence=[], suggestion="耐心等待。")
        self.assertEqual(ResearchRating(score=10, evidence=[], suggestion="耐心等待。").score, 10)


class ResearchInterviewTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.bank = load_bank()
        item = self.bank.weeks[13]
        self.session = ResearchSession(week=13, game=item.game, dimension=item.dimension, question=item.question)
        self.parse = AsyncMock()
        self.client = SimpleNamespace(
            beta=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(parse=self.parse)))
        )

    def replies(self, *results):
        self.parse.side_effect = [
            SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(parsed=result))])
            for result in results
        ]

    async def test_only_final_turn_is_scored_and_uses_both_answers(self):
        self.replies(
            FollowupDecision(action="ask_b"),
            ResearchRating(score=4, evidence=["先停一下再開口", "比較不緊張"], suggestion="下次也可以先停一下。"),
        )
        pending = await next_research_step(self.client, self.bank, self.session, "我先停一下再開口。", "11")
        self.assertEqual(pending.followup_question, self.bank.weeks[13].followups["B"].question)
        self.assertEqual(pending.status, "pending")
        self.assertIsNone(pending.result)
        self.assertEqual(self.parse.await_count, 1)

        # Simulate a fresh process loading a saved pending turn.
        pending = ResearchSession.model_validate_json(pending.model_dump_json())
        complete = await next_research_step(self.client, self.bank, pending, "後來比較不緊張。", "12")
        self.assertEqual(complete.status, "scored")
        self.assertEqual(complete.result.score, 4)
        self.assertEqual(self.parse.await_count, 2)
        request = self.parse.call_args.kwargs
        self.assertIs(request["response_format"], ResearchRating)
        payload = json.loads(request["messages"][1]["content"])
        self.assertEqual(payload["primary"], "我先停一下再開口。")
        self.assertEqual(payload["followup"], "後來比較不緊張。")
        self.assertNotIn("previousAttempts", payload)
        self.assertEqual([level["score"] for level in payload["rubric"]], list(range(1, 11)))
        self.assertIn("整體等級", request["messages"][0]["content"])

    async def test_a_uses_the_prescribed_question(self):
        self.replies(FollowupDecision(action="ask_a"))
        pending = await next_research_step(self.client, self.bank, self.session, "大家選的情緒不一樣。", "21")
        self.assertEqual(pending.followup_question, self.bank.weeks[13].followups["A"].question)
        self.assertIsNone(pending.result)

    async def test_valid_one_is_saved_as_scored(self):
        self.replies(
            FollowupDecision(action="complete"),
            ResearchRating(score=1, evidence=["大家選的情緒不一樣"], suggestion="下次可回顧當時的做法。"),
        )
        complete = await next_research_step(self.client, self.bank, self.session, "大家選的情緒不一樣。", "31")
        self.assertEqual(complete.result.score, 1)
        self.assertEqual(complete.status, "scored")
        self.assertIsNone(complete.missing_reason)

    async def test_no_experience_and_unintelligible_are_missing(self):
        self.replies(FollowupDecision(action="no_experience"))
        missing = await next_research_step(self.client, self.bank, self.session, "我沒遇過。", "41")
        self.assertIsNone(missing.result)
        self.assertEqual(missing.status, "insufficient")
        self.assertEqual(missing.missing_reason, "no_experience")

        empty = await next_research_step(self.client, self.bank, self.session, "", "42")
        self.assertEqual(empty.missing_reason, "unintelligible")
        self.assertEqual(self.parse.await_count, 1)

    async def test_invalid_followup_does_not_erase_primary(self):
        self.replies(
            FollowupDecision(action="ask_b"),
            ResearchRating(score=2, evidence=["深呼吸"], suggestion="回想後來有什麼變化。"),
        )
        pending = await next_research_step(self.client, self.bank, self.session, "我深呼吸。", "51")
        result = await next_research_step(self.client, self.bank, pending, "", "52")
        self.assertEqual(result.result.score, 2)
        self.assertIsNone(result.followup)

    async def test_unquoted_evidence_prevents_scoring(self):
        self.replies(
            FollowupDecision(action="complete"),
            ResearchRating(score=4, evidence=["先深呼吸"], suggestion="繼續練習。"),
        )
        with self.assertRaisesRegex(ValueError, "證據必須取自"):
            await next_research_step(self.client, self.bank, self.session, "我先停一下再開口。", "61")
        self.assertIsNone(self.session.result)

    def test_detect_rubric_language_uses_chinese_if_cjk_else_english(self):
        self.assertEqual(detect_rubric_language("我先停一下再開口。"), "zh")
        self.assertEqual(detect_rubric_language("After playing Feelinks 2.0, 我覺得很緊張。"), "zh")
        self.assertEqual(detect_rubric_language("I felt nervous, so I paused and listened."), "en")
        self.assertEqual(detect_rubric_language("I paused.", "It helped me calm down."), "en")

    async def test_english_input_uses_english_rubric_and_reply_language(self):
        menu_session = MenuSELSession(
            category="sel4",
            sub=0,
            question="After playing Feelinks 2.0, what did you discover about your own feelings?",
            language="zh",
        )
        self.replies(
            MenuFollowupDecision(action="ask", question="What made you feel that way?"),
            ResearchRating(
                score=8,
                evidence=["I noticed I got anxious", "listening to my teammate helped"],
                suggestion="Try asking teammates how they feel before deciding.",
            ),
        )
        pending = await next_research_step(
            self.client, self.bank, menu_session, "I noticed I got anxious during the round.", "71"
        )
        followup_payload = json.loads(self.parse.call_args.kwargs["messages"][1]["content"])
        self.assertEqual(followup_payload["reply_language"], "en")
        self.assertEqual(pending.followup_question, "What made you feel that way?")

        complete = await next_research_step(
            self.client, self.bank, pending, "Actually, listening to my teammate helped me calm down.", "72"
        )
        self.assertEqual(complete.status, "scored")
        self.assertEqual(complete.rubric_language, "en")
        self.assertEqual(complete.result.score, 8)
        request = self.parse.call_args.kwargs
        self.assertIn("英文版規準", request["messages"][0]["content"])
        payload = json.loads(request["messages"][1]["content"])
        self.assertEqual(payload["rubric_language"], "en")
        self.assertEqual([level["score"] for level in payload["rubric"]], list(range(1, 11)))
        self.assertIn("英語表達", payload["rubric"][0])
        self.assertIn("整體表現描述", payload["rubric"][0])

    async def test_chinese_input_uses_chinese_rubric(self):
        self.replies(
            FollowupDecision(action="complete"),
            ResearchRating(score=7, evidence=["我發現自己有點緊張"], suggestion="下次可以先深呼吸。"),
        )
        complete = await next_research_step(
            self.client, self.bank, self.session, "玩 Feelinks 時，我發現自己有點緊張。", "81"
        )
        self.assertEqual(complete.status, "scored")
        self.assertEqual(complete.rubric_language, "zh")
        request = self.parse.call_args.kwargs
        self.assertIn("中文版規準", request["messages"][0]["content"])
        payload = json.loads(request["messages"][1]["content"])
        self.assertEqual(payload["rubric_language"], "zh")
        self.assertIn("表達與組織", payload["rubric"][0])
        self.assertNotIn("英語表達", payload["rubric"][0])
