import os
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from utils.models import SpeechAssessment, User, UserState


class SELTestTextInputTests(IsolatedAsyncioTestCase):
    async def _verify_service_sel_posttest_text_flow(self, service_number: int, research_flag: str):
        with patch.dict(os.environ, {
            "OPENAI_API_KEY": "test-key",
            "LINE_CHANNEL_SECRET": "test-secret",
            "LINE_CHANNEL_ACCESS_TOKEN": "test-token",
            "DOMAIN": "example.invalid",
            "SEL_RESEARCH_ENABLED": research_flag,
        }):
            import config
            import handlers
            from utils import file_utils, message_utils

            self.addAsyncCleanup(config.client.close)
            self.addAsyncCleanup(config.async_api_client.close)

            user = User(id="test", dep="test", name="test", class_time=1, history={})
            state = UserState(category="sel4", sub=3)
            source = SimpleNamespace(user_id="student")
            test_config = {
                **file_utils.config,
                "rag_mode": True,
                "service_number": service_number,
                "sel_test_language_neutral_scoring_enabled": True,
                "display_feedback": True,
                "response": [],
                "rich_menu_ids": {"posttest2": "rm-posttest2"},
            }
            parsed_assessment = SpeechAssessment(
                score=8,
                transcript="",
                chi_suggestion="你清楚描述了自己的情緒來源與調整做法。",
                eng_suggestion="You clearly described the emotion source and your adjustment.",
                better_ans="should be cleared",
            )
            parse = AsyncMock(return_value=SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(parsed=parsed_assessment))]
            ))
            model_client = SimpleNamespace(beta=SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(parse=parse)),
            ))

            with (
                patch.dict(file_utils.config, test_config, clear=True),
                patch.object(file_utils, "user_data", {"student": user}),
                patch.object(file_utils, "user_state", {"student": state}),
                patch.object(handlers, "handle_rich_menu", AsyncMock()),
                patch.object(handlers, "check_user_login", AsyncMock(return_value=True)),
                patch.object(handlers, "isEnabled", return_value=True),
                patch.object(handlers, "show_loading", AsyncMock()),
                patch.object(handlers, "send_message", AsyncMock()) as send_card,
                patch.object(handlers, "send_text_message", AsyncMock()) as send_text,
                patch.object(handlers, "handle_fallback_guide", AsyncMock()) as fallback_guide,
                patch.object(handlers, "save_user_data", AsyncMock()) as save_data,
                patch.object(handlers, "client", model_client),
                patch.object(handlers.rich_menu_manager, "link_rich_menu_to_user", AsyncMock()),
            ):
                # 1. Switch to posttest2 -> maps to posttest-sel and resets stale sub to -1.
                switch_event = SimpleNamespace(
                    source=source,
                    postback=SimpleNamespace(data="action=switch&to=posttest2"),
                )
                await handlers.handle_postback(switch_event)
                self.assertEqual(state.category, "posttest-sel")
                self.assertEqual(state.sub, -1)

                # 2. Typing before selecting Q1-Q5 prompts selection instead of grading or fallback guide.
                early_text = SimpleNamespace(
                    source=source,
                    message=SimpleNamespace(id="early-1", text="我還沒選題"),
                )
                await handlers.handle_text_message(early_text)
                self.assertIn("Q1–Q5", send_text.await_args.args[1])
                parse.assert_not_awaited()
                fallback_guide.assert_not_awaited()

                # 3. Tap Q1 -> sends card mentioning text or voice, without menu follow-up session.
                q1_event = SimpleNamespace(
                    source=source,
                    webhook_event_id="click-posttest-q1",
                    postback=SimpleNamespace(data="action=record&sub=0"),
                )
                await handlers.handle_postback(q1_event)
                self.assertEqual(state.sub, 0)
                self.assertEqual(user.sel_menu_sessions, {})
                card = send_card.await_args.args[1]
                instruction_text = card.contents.contents[-1].body.contents[0].text
                self.assertIn("打字", instruction_text)
                self.assertIn("type a message", instruction_text)

                # 4. Send text answer -> graded once with language-neutral rubric and stored in history.
                answer_text = "玩桌遊快輸時我有點緊張，但我深呼吸後先聽隊友的建議再決定。"
                answer_event = SimpleNamespace(
                    source=source,
                    message=SimpleNamespace(id="ans-1", text=answer_text),
                )
                await handlers.handle_text_message(answer_event)
                parse.assert_awaited_once()
                self.assertEqual(parse.await_args.kwargs["temperature"], 0)
                self.assertIn(answer_text, parse.await_args.kwargs["messages"][1]["content"])
                self.assertIn("posttest-sel-0", user.history)
                saved = user.history["posttest-sel-0"][0]
                self.assertEqual(saved.score, 8)
                self.assertEqual(saved.transcript, answer_text)
                self.assertEqual(saved.better_ans, "")
                save_data.assert_awaited_once()
                fallback_guide.assert_not_awaited()

                # 5. Posttest progress bubble reads posttest-sel history.
                progress = await message_utils.posttest_progress_message("student")
                posttest2_bubble_text = str(progress.contents.contents[1].to_dict())
                self.assertIn("1/5", posttest2_bubble_text)

    async def test_service4_posttest_sel_supports_text_input(self):
        await self._verify_service_sel_posttest_text_flow(service_number=4, research_flag="0")

    async def test_service5_posttest_sel_supports_text_input(self):
        await self._verify_service_sel_posttest_text_flow(service_number=5, research_flag="1")

    async def test_service4_sel_unit_supports_single_turn_text_input(self):
        with patch.dict(os.environ, {
            "OPENAI_API_KEY": "test-key",
            "LINE_CHANNEL_SECRET": "test-secret",
            "LINE_CHANNEL_ACCESS_TOKEN": "test-token",
            "DOMAIN": "example.invalid",
            "SEL_RESEARCH_ENABLED": "0",
        }):
            import config
            import handlers
            from utils import file_utils

            self.addAsyncCleanup(config.client.close)
            self.addAsyncCleanup(config.async_api_client.close)

            user = User(id="test", dep="test", name="test", class_time=1, history={})
            state = UserState(category="sel3", sub=-1, sel_language="chi")
            source = SimpleNamespace(user_id="student")
            test_config = {
                **file_utils.config,
                "rag_mode": True,
                "service_number": 4,
                "display_feedback": True,
                "response": [],
            }
            parsed_assessment = SpeechAssessment(
                score=7,
                transcript="",
                chi_suggestion="你清楚說明了自己重新整理資訊的步驟。",
                eng_suggestion="should be cleared in chi mode",
                better_ans="should be cleared in SEL mode",
            )
            parse = AsyncMock(return_value=SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(parsed=parsed_assessment))]
            ))
            model_client = SimpleNamespace(beta=SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(parse=parse)),
            ))

            with (
                patch.dict(file_utils.config, test_config, clear=True),
                patch.object(file_utils, "user_data", {"student": user}),
                patch.object(file_utils, "user_state", {"student": state}),
                patch.object(handlers, "handle_rich_menu", AsyncMock()),
                patch.object(handlers, "check_user_login", AsyncMock(return_value=True)),
                patch.object(handlers, "isEnabled", return_value=True),
                patch.object(handlers, "show_loading", AsyncMock()),
                patch.object(handlers, "send_message", AsyncMock()) as send_card,
                patch.object(handlers, "send_text_message", AsyncMock()) as send_text,
                patch.object(handlers, "handle_fallback_guide", AsyncMock()) as fallback_guide,
                patch.object(handlers, "save_user_data", AsyncMock()) as save_data,
                patch.object(handlers, "client", model_client),
            ):
                # Tap Q2 in sel3
                q2_event = SimpleNamespace(
                    source=source,
                    webhook_event_id="click-sel3-q2",
                    postback=SimpleNamespace(data="action=record&sub=1"),
                )
                await handlers.handle_postback(q2_event)
                self.assertEqual(state.sub, 1)
                self.assertEqual(user.sel_menu_sessions, {})
                card = send_card.await_args.args[1]
                instruction_text = card.contents.contents[-1].body.contents[0].text
                self.assertIn("直接打字", instruction_text)
                self.assertNotIn("再問你一次", instruction_text)

                # Send Chinese text answer -> graded once without follow-up
                answer_text = "我先把重點列成三點，再請對方確認我有沒有理解錯。"
                await handlers.handle_text_message(SimpleNamespace(
                    source=source,
                    message=SimpleNamespace(id="sel3-ans-1", text=answer_text),
                ))
                parse.assert_awaited_once()
                self.assertIn("sel3-1", user.history)
                saved = user.history["sel3-1"][0]
                self.assertEqual(saved.score, 7)
                self.assertEqual(saved.transcript, answer_text)
                self.assertEqual(saved.better_ans, "")
                self.assertEqual(saved.eng_suggestion, "")
                save_data.assert_awaited_once()
                fallback_guide.assert_not_awaited()
                send_text.assert_not_awaited()

    async def test_other_services_keep_text_input_disabled_for_sel_tests(self):
        with patch.dict(os.environ, {
            "OPENAI_API_KEY": "test-key",
            "LINE_CHANNEL_SECRET": "test-secret",
            "LINE_CHANNEL_ACCESS_TOKEN": "test-token",
        }):
            import config
            from utils import file_utils

            self.addAsyncCleanup(config.client.close)
            self.addAsyncCleanup(config.async_api_client.close)
            with patch.dict(file_utils.config, {**file_utils.config, "service_number": 1}, clear=True):
                self.assertFalse(file_utils.is_sel_test_text_input_enabled("posttest-sel"))
                self.assertFalse(file_utils.is_sel_test_text_input_enabled("pretest-sel"))
                self.assertFalse(file_utils.is_sel_unit_text_input_enabled("sel3"))
            with patch.dict(file_utils.config, {**file_utils.config, "service_number": 4}, clear=True):
                self.assertTrue(file_utils.is_sel_test_text_input_enabled("posttest-sel"))
                self.assertTrue(file_utils.is_sel_test_text_input_enabled("pretest-sel"))
                self.assertTrue(file_utils.is_sel_unit_text_input_enabled("sel3"))
                self.assertFalse(file_utils.is_sel_test_text_input_enabled("ex1"))
                self.assertFalse(file_utils.is_sel_unit_text_input_enabled("ex1"))
