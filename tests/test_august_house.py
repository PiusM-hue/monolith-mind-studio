"""Unit tests for August House AI Clipping Studio."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from august_house.broll import _pick_best_pixabay_mp4, _pick_best_portrait_mp4
from august_house.curator import ViralClipPlan, sanitize_clip_plans
from august_house.editor import build_ass_subtitles, wrap_hook_banner
from august_house.publisher import compute_schedule_slots_utc
from august_house.reframe import ReframePlan, ReframeSegment
from august_house.scout import TranscriptSegment, parse_vtt_transcript
from august_house.state import StudioState
from august_house.transcribe import WordToken, snap_clip_end_to_sentence


class TestAugustHouse(unittest.TestCase):
    def test_vtt_parser_handles_youtube_rolling_captions(self) -> None:
        sample = """WEBVTT

00:00:01.000 --> 00:00:03.500
AI agents will replace

00:00:03.500 --> 00:00:06.000
AI agents will replace boring workflows fast.
"""
        segs = parse_vtt_transcript(sample)
        self.assertEqual(len(segs), 2)
        self.assertEqual(segs[0].text, "AI agents will replace")
        self.assertEqual(segs[1].text, "boring workflows fast.")

    def test_curator_sanitizer_filters_overlaps_and_bounds(self) -> None:
        raw = [
            {"start_sec": 10, "end_sec": 55, "viral_score": 95, "hook_banner": "big ai shift", "hashtags": ["#AI", "Tech!"]},
            {"start_sec": 40, "end_sec": 85, "viral_score": 90, "hook_banner": "overlapping clip"},
            {"start_sec": 120, "end_sec": 210, "viral_score": 88, "hook_banner": "too long gets clamped"},
            {"start_sec": 300, "end_sec": 310, "viral_score": 80, "hook_banner": "too short dropped"},
        ]
        plans = sanitize_clip_plans(raw, video_duration=600, min_sec=35, max_sec=58, max_clips=3)
        self.assertEqual(len(plans), 2)
        self.assertEqual(plans[0].hook_banner, "BIG AI SHIFT")
        self.assertEqual(plans[0].hashtags, ("AI", "Tech"))
        # Second clip clamped from 90s -> 58s
        self.assertAlmostEqual(plans[1].end_sec - plans[1].start_sec, 58.0)

    def test_ass_subtitle_builder_includes_banner_power_colors_and_cta(self) -> None:
        plan = ViralClipPlan(
            index=1,
            start_sec=10.0,
            end_sec=50.0,
            viral_score=91,
            hook_banner="THE UNGLAMOROUS BUSINESSES THAT PRINT MONEY",
            youtube_title="Why Builders Win",
            tiktok_caption="Agree?",
            facebook_caption="Watch this.",
            hashtags=("AI", "Wealth"),
            why_viral="Strong hook",
            power_words_gold=("SYSTEMS",),
            power_words_green=("WEALTH",),
            power_words_red=("BROKE",),
            end_cta="READ THAT AGAIN.",
        )
        segs = [
            TranscriptSegment(start=10.5, end=14.5, text="Most people stay broke instead of building systems"),
            TranscriptSegment(start=15.0, end=19.0, text="Real wealth comes from the distribution"),
        ]
        wrapped = wrap_hook_banner(plan.hook_banner, max_chars_per_line=20)
        self.assertIn(r"\N", wrapped)
        ass = build_ass_subtitles(segments=segs, clip=plan)
        self.assertIn("READ THAT AGAIN.", ass)
        self.assertIn("&H0076E600&}WEALTH", ass)
        self.assertIn("&H00303BFF&}BROKE", ass)
        self.assertIn("&H0000D7FF&}SYSTEMS", ass)
        # Never highlight stop-word "THE"
        self.assertNotIn("&H0000D7FF&}THE{", ass)

    def test_pexels_portrait_picker_prefers_1080p_vertical(self) -> None:
        videos = [
            {
                "video_files": [
                    {"file_type": "video/mp4", "width": 1920, "height": 1080, "link": "https://example.com/landscape.mp4"},
                    {"file_type": "video/mp4", "width": 720, "height": 1280, "link": "https://example.com/720p.mp4"},
                    {"file_type": "video/mp4", "width": 1080, "height": 1920, "link": "https://example.com/1080p.mp4"},
                ]
            }
        ]
        self.assertEqual(_pick_best_portrait_mp4(videos), "https://example.com/1080p.mp4")

    def test_pixabay_picker_prefers_portrait_then_hd(self) -> None:
        hits = [
            {
                "videos": {
                    "medium": {"width": 1280, "height": 720, "url": "https://pixabay.example/hd_land.mp4"},
                }
            },
            {
                "videos": {
                    "medium": {"width": 720, "height": 1280, "url": "https://pixabay.example/hd_port.mp4"},
                }
            },
        ]
        self.assertEqual(_pick_best_pixabay_mp4(hits), "https://pixabay.example/hd_port.mp4")
        self.assertEqual(_pick_best_pixabay_mp4([hits[0]]), "https://pixabay.example/hd_land.mp4")

    def test_schedule_slots_roll_cleanly_to_next_day(self) -> None:
        now = datetime(2026, 12, 8, 18, 0, tzinfo=timezone.utc)
        slots = compute_schedule_slots_utc(("13:00", "17:00", "21:00"), 3, now_utc=now)
        self.assertEqual(len(slots), 3)
        self.assertEqual(slots[0], datetime(2026, 12, 8, 21, 0, tzinfo=timezone.utc))
        self.assertEqual(slots[1], datetime(2026, 12, 9, 13, 0, tzinfo=timezone.utc))
        self.assertEqual(slots[2], datetime(2026, 12, 9, 17, 0, tzinfo=timezone.utc))

    def test_state_prevents_duplicate_videos(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            st = StudioState(Path(tmp) / "state.json")
            self.assertFalse(st.is_processed("abc123"))
            st.mark_processed(video_id="abc123", title="Test", channel="YC", url="https://youtu.be/abc123", clips_created=3)
            reloaded = StudioState(Path(tmp) / "state.json")
            self.assertTrue(reloaded.is_processed("abc123"))

    def test_sentence_snap_prevents_mid_sentence_cutoff(self) -> None:
        words = [
            WordToken(0.2, 0.5, "Build"),
            WordToken(0.5, 0.9, "leverage."),
            WordToken(32.0, 33.0, "Systems"),
            WordToken(33.0, 34.2, "scale"),
            WordToken(34.2, 35.4, "wealth."),
            WordToken(36.0, 37.5, "And"),
            WordToken(37.5, 38.5, "now"),
        ]
        snapped, opening, final_sent = snap_clip_end_to_sentence(
            words, target_dur=36.5, max_source_dur=45.0, min_dur=26.0, max_dur=58.0, outro_beat=0.55
        )
        self.assertAlmostEqual(snapped, 35.95, places=2)
        self.assertEqual(final_sent, "Systems scale wealth.")
        self.assertIn("Build leverage.", opening)

    def test_reframe_expression_centers_shifted_speaker(self) -> None:
        plan = ReframePlan(
            segments=(
                ReframeSegment(0.0, 10.0, 0.5, True),
                ReframeSegment(10.0, 20.0, 0.72, True),
            ),
            face_present_ratio=1.0,
            no_face_windows=(),
        )
        expr = plan.build_crop_x_expr(1080)
        self.assertIn("if(lt(t,10.00)", expr)
        self.assertIn("0.720", expr)

    def test_campaigns_config_and_pending_submission_matcher(self) -> None:
        from august_house.campaigns import PendingSubmissionsStore, load_campaigns_config

        yt_id, enabled = load_campaigns_config(Path("config/campaigns.json"))
        self.assertEqual(yt_id, "UCcOuEOEsESEsKFxrUY-dKUA")
        self.assertEqual(len(enabled), 1)
        self.assertEqual(enabled[0].id, "onchain_capital")
        self.assertEqual(enabled[0].daily_slots, 2)

        with tempfile.TemporaryDirectory() as tmp:
            store = PendingSubmissionsStore(Path(tmp) / "pending.json")
            store.add_pending(
                campaign=enabled[0],
                youtube_title="Why Global Banks Now Move $300B Onchain",
                scheduled_utc="2026-12-11T13:00:00+00:00",
                source_video_id="vid123",
            )
            idx, match = store.match_pending_campaign("Why Global Banks Now Move $300B Onchain #Shorts")
            self.assertIsNotNone(idx)
            self.assertIsNotNone(match)
            assert match is not None
            self.assertEqual(match["campaign_id"], "onchain_capital")
            store.mark_notified("yt_short_999", matched_pending_idx=idx)
            self.assertTrue(store.is_notified("yt_short_999"))
            self.assertEqual(store.match_pending_campaign("Why Global Banks Now Move $300B Onchain"), (None, None))

    def test_narrator_persona_selection_follows_mentality_playbook(self) -> None:
        from august_house.narrator import select_narrator_persona

        self.assertEqual(select_narrator_persona("female_editorial", "dark_tension"), "female_editorial")
        self.assertEqual(select_narrator_persona("male_authority", "future_tech"), "male_authority")
        self.assertEqual(select_narrator_persona("", "future_tech"), "female_editorial")
        self.assertEqual(select_narrator_persona("", "modern_pulse"), "female_editorial")
        self.assertEqual(select_narrator_persona("", "dark_tension"), "male_authority")
        self.assertEqual(select_narrator_persona("", "executive_piano"), "male_authority")

    def test_curator_v4_sanitizes_dual_hook_modes_and_disables_random_midclip_teaser(self) -> None:
        raw = [
            {
                "start_sec": 120.0,
                "end_sec": 162.0,
                "viral_score": 96,
                "hook_mode": "narrator_intro",
                "narrator_voice": "female_editorial",
                "narrator_script": "Listen to how Onchain Capital breaks down why traditional exchanges act like monopolies.",
                "story_beginning": "Narrator opens curiosity loop.",
                "story_middle": "Guest explains settlement monopoly.",
                "story_ending": "Guest lands on open finance inevitability.",
                "hook_banner": "LEGAL EXCHANGE MONOPOLIES",
                "teaser_offset_sec": 20.0,
                "teaser_duration_sec": 2.5,
            },
            {
                "start_sec": 240.0,
                "end_sec": 285.0,
                "viral_score": 91,
                "hook_mode": "native_hook",
                "narrator_voice": "male_authority",
                "narrator_script": "Watch this breakdown of automated trading infrastructure.",
                "hook_banner": "AUTOMATED FINANCE SCALE",
            },
        ]
        plans = sanitize_clip_plans(raw, video_duration=600, min_sec=30, max_sec=58, max_clips=3)
        self.assertEqual(len(plans), 2)
        self.assertEqual(plans[0].hook_mode, "narrator_intro")
        self.assertEqual(plans[0].narrator_voice, "female_editorial")
        self.assertEqual(plans[0].teaser_duration_sec, 0.0)
        self.assertEqual(plans[1].hook_mode, "native_hook")
        self.assertEqual(plans[1].teaser_duration_sec, 0.0)
        self.assertTrue(plans[0].story_beginning)

    def test_ass_subtitles_v4_narrator_intro_leaves_clean_breath_gap_before_speaker(self) -> None:
        plan = ViralClipPlan(
            index=1,
            start_sec=10.0,
            end_sec=45.0,
            viral_score=94,
            hook_banner="WHY EXCHANGES LOSE",
            youtube_title="Why Exchanges Lose",
            tiktok_caption="Agree?",
            facebook_caption="Watch.",
            hashtags=("Finance",),
            why_viral="Hook",
            hook_mode="narrator_intro",
        )
        narr_words = [
            WordToken(0.05, 0.45, "Listen"),
            WordToken(0.45, 0.90, "closely."),
        ]
        spk_words = [
            WordToken(0.05, 0.45, "Traditional"),
            WordToken(0.45, 0.95, "rails"),
        ]
        ass = build_ass_subtitles(
            segments=[],
            clip=plan,
            whisper_words=spk_words,
            narrator_words=narr_words,
            narrator_speech_dur=1.0,
            narrator_intro_dur=1.25,
            clip_duration=35.0,
        )
        # Narrator line runs inside [0.00, 1.00], silent gap [1.00, 1.25], speaker starts at >= 0:00:01.30
        self.assertIn("0:00:00.05", ass)
        self.assertIn("0:00:01.30", ass)
        self.assertIn("TRADITIONAL", ass)

    def test_inspector_v4_rejects_8_out_of_10_and_requires_9_plus(self) -> None:
        from august_house.inspector import evaluate_audit_payload

        eight_payload = {
            "score": 8,
            "passed": True,
            "framing_ok": True,
            "ending_complete": True,
            "would_rewatch": True,
            "hook_eyes_closed_ok": True,
            "handoff_and_voice_ok": True,
            "story_arc_complete": True,
            "critique": "Decent 8/10.",
        }
        res8 = evaluate_audit_payload(eight_payload, min_pass_score=9)
        self.assertFalse(res8.passed)
        self.assertEqual(res8.score, 8)

        nine_payload = dict(eight_payload, score=9, critique="Elite 9/10.")
        res9 = evaluate_audit_payload(nine_payload, min_pass_score=9)
        self.assertTrue(res9.passed)
        self.assertEqual(res9.score, 9)

        weak_hook_payload = dict(nine_payload, hook_eyes_closed_ok=False)
        res_fail = evaluate_audit_payload(weak_hook_payload, min_pass_score=9)
        self.assertFalse(res_fail.passed)
        self.assertLessEqual(res_fail.score, 7)

    def test_buffer_formats_twitter_under_280_chars(self) -> None:
        from august_house.publisher import format_text_for_service

        long_caption = "Discipline beats motivation every single morning when nobody is watching. " * 4
        out = format_text_for_service(
            "twitter",
            tiktok_text=long_caption + " #Mindset",
            fb_text="fb",
            tags=["Mindset", "Discipline", "MonolithMind"],
            caption=long_caption,
        )
        self.assertLessEqual(len(out), 280)
        self.assertTrue(out.endswith("…"))

        short_out = format_text_for_service(
            "twitter",
            tiktok_text="Short caption #Mindset #Discipline",
            fb_text="fb",
            tags=["Mindset", "Discipline"],
            caption="Short caption.",
        )
        self.assertLessEqual(len(short_out), 280)
        self.assertIn("#Mindset", short_out)
        self.assertIn("#Discipline", short_out)

    def test_buffer_partial_and_limit_reached_errors_are_not_swallowed(self) -> None:
        from unittest.mock import patch
        from august_house.config import StudioConfig
        from august_house.publisher import schedule_clip_to_buffer

        plan = ViralClipPlan(
            index=1,
            start_sec=10.0,
            end_sec=50.0,
            viral_score=95,
            hook_banner="DISCIPLINE WINS",
            youtube_title="Discipline Wins",
            tiktok_caption="Stay locked in.",
            facebook_caption="Stay locked in.",
            hashtags=("Mindset", "Discipline"),
            why_viral="Strong hook",
        )
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = Path(tmp) / "clip.mp4"
            mp4.write_bytes(b"fake-mp4-data")
            cfg = StudioConfig(
                studio_name="Monolith Mind",
                niche="Mindset",
                clips_per_day=2,
                min_clip_seconds=30,
                max_clip_seconds=58,
                gemini_api_key="k",
                gemini_model="m",
                pixabay_api_key="",
                pexels_api_key="",
                assets_dir=Path("assets"),
                sources_config_path=Path("config/sources.json"),
                state_path=Path(tmp) / "state.json",
                output_dir=Path(tmp) / "renders",
                video_width=1080,
                video_height=1920,
                burn_watermark=True,
                watermark_text="MONOLITH MIND",
                buffer_api_key="buf_token",
                buffer_channel_ids=("ch_yt", "ch_x"),
                post_slots_utc=("05:00", "13:00"),
                telegram_bot_token="",
                telegram_chat_id="",
            )
            fake_channels = [
                {"id": "ch_yt", "name": "Blox Chaos TV", "service": "youtube", "organizationId": "org1"},
                {"id": "ch_x", "name": "Madandi_Pius", "service": "twitter", "organizationId": "org1"},
            ]
            responses = [
                {"data": {"createPost": {"__typename": "PostActionSuccess", "post": {"id": "p1", "status": "scheduled"}}}},
                {"data": {"createPost": {"__typename": "LimitReachedError", "message": "Queue limit of 10 posts reached"}}},
            ]
            with (
                patch("august_house.publisher.fetch_buffer_channels", return_value=fake_channels),
                patch("august_house.publisher._buffer_tus_upload", return_value="asset_1"),
                patch("august_house.publisher._buffer_graphql", side_effect=responses),
            ):
                res = schedule_clip_to_buffer(
                    cfg=cfg,
                    clip=plan,
                    mp4_path=mp4,
                    scheduled_utc=datetime(2026, 12, 25, 13, 0, tzinfo=timezone.utc),
                )
            self.assertEqual(res["status"], "PARTIAL_BUFFER_ERROR")
            self.assertEqual(res["succeeded_count"], 1)
            self.assertEqual(res["target_count"], 2)
            self.assertEqual(len(res["errors"]), 1)
            self.assertIn("LimitReachedError", res["errors"][0])
            self.assertIn("Queue limit of 10 posts reached", res["errors"][0])

    def test_buffer_missing_channel_ids_fails_without_tus_upload(self) -> None:
        from unittest.mock import patch
        from august_house.config import StudioConfig
        from august_house.publisher import schedule_clip_to_buffer

        plan = ViralClipPlan(
            index=1,
            start_sec=10.0,
            end_sec=50.0,
            viral_score=95,
            hook_banner="DISCIPLINE WINS",
            youtube_title="Discipline Wins",
            tiktok_caption="Stay locked in.",
            facebook_caption="Stay locked in.",
            hashtags=("Mindset",),
            why_viral="Strong hook",
        )
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = Path(tmp) / "clip.mp4"
            mp4.write_bytes(b"fake-mp4-data")
            cfg = StudioConfig(
                studio_name="Monolith Mind",
                niche="Mindset",
                clips_per_day=2,
                min_clip_seconds=30,
                max_clip_seconds=58,
                gemini_api_key="k",
                gemini_model="m",
                pixabay_api_key="",
                pexels_api_key="",
                assets_dir=Path("assets"),
                sources_config_path=Path("config/sources.json"),
                state_path=Path(tmp) / "state.json",
                output_dir=Path(tmp) / "renders",
                video_width=1080,
                video_height=1920,
                burn_watermark=True,
                watermark_text="MONOLITH MIND",
                buffer_api_key="buf_token",
                buffer_channel_ids=("stale_channel_id",),
                post_slots_utc=("05:00", "13:00"),
                telegram_bot_token="",
                telegram_chat_id="",
            )
            fake_channels = [
                {"id": "real_yt", "name": "Blox Chaos TV", "service": "youtube", "organizationId": "org1"},
            ]
            with (
                patch("august_house.publisher.fetch_buffer_channels", return_value=fake_channels),
                patch("august_house.publisher._buffer_tus_upload") as mock_tus,
            ):
                res = schedule_clip_to_buffer(
                    cfg=cfg,
                    clip=plan,
                    mp4_path=mp4,
                    scheduled_utc=datetime(2026, 12, 25, 13, 0, tzinfo=timezone.utc),
                )
            mock_tus.assert_not_called()
            self.assertEqual(res["status"], "BUFFER_ERROR")
            self.assertIn("stale_channel_id", res["errors"][0])

    def test_telegram_validates_ok_flag_and_falls_back_to_send_document(self) -> None:
        import io
        from unittest.mock import MagicMock, patch
        from august_house.config import StudioConfig
        from august_house.publisher import send_telegram_text, send_telegram_video

        with tempfile.TemporaryDirectory() as tmp:
            mp4 = Path(tmp) / "clip.mp4"
            mp4.write_bytes(b"fake-video-bytes")
            cfg = StudioConfig(
                studio_name="Monolith Mind",
                niche="Mindset",
                clips_per_day=2,
                min_clip_seconds=30,
                max_clip_seconds=58,
                gemini_api_key="k",
                gemini_model="m",
                pixabay_api_key="",
                pexels_api_key="",
                assets_dir=Path("assets"),
                sources_config_path=Path("config/sources.json"),
                state_path=Path(tmp) / "state.json",
                output_dir=Path(tmp) / "renders",
                video_width=1080,
                video_height=1920,
                burn_watermark=True,
                watermark_text="MONOLITH MIND",
                buffer_api_key="",
                buffer_channel_ids=(),
                post_slots_utc=("05:00", "13:00"),
                telegram_bot_token="123:ABC",
                telegram_chat_id="999",
            )

            bad_resp = MagicMock()
            bad_resp.__enter__.return_value = io.BytesIO(b'{"ok": false, "error_code": 400, "description": "Bad Request: chat not found"}')
            with patch("urllib.request.urlopen", return_value=bad_resp):
                with self.assertRaises(RuntimeError) as ctx:
                    send_telegram_text(cfg, "hello")
                self.assertIn("chat not found", str(ctx.exception))

            doc_resp = MagicMock()
            doc_resp.__enter__.return_value = io.BytesIO(
                b'{"ok": true, "result": {"message_id": 77, "chat": {"id": 999, "type": "private", "username": "pius"}}}'
            )
            fail_video_resp = MagicMock()
            fail_video_resp.__enter__.return_value = io.BytesIO(b'{"ok": false, "error_code": 400, "description": "wrong video"}')
            with patch("urllib.request.urlopen", side_effect=[fail_video_resp, doc_resp]) as mock_open:
                parsed = send_telegram_video(cfg, mp4, "Test caption")
            self.assertIsNotNone(parsed)
            self.assertEqual(parsed["result"]["message_id"], 77)
            self.assertEqual(mock_open.call_count, 2)
            self.assertIn("/sendDocument", mock_open.call_args_list[1].args[0].full_url)

    def test_pipeline_fails_loudly_and_skips_marking_processed_on_buffer_error(self) -> None:
        from unittest.mock import patch
        from august_house.config import StudioConfig
        from august_house.pipeline import run_daily_batch
        from august_house.scout import SourceVideo

        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            cfg = StudioConfig(
                studio_name="Monolith Mind",
                niche="Mindset",
                clips_per_day=1,
                min_clip_seconds=30,
                max_clip_seconds=58,
                gemini_api_key="k",
                gemini_model="m",
                pixabay_api_key="",
                pexels_api_key="",
                assets_dir=Path("assets"),
                sources_config_path=Path("config/sources.json"),
                state_path=state_file,
                output_dir=Path(tmp) / "renders",
                video_width=1080,
                video_height=1920,
                burn_watermark=True,
                watermark_text="MONOLITH MIND",
                buffer_api_key="buf_token",
                buffer_channel_ids=("ch_yt",),
                post_slots_utc=("05:00",),
                telegram_bot_token="123:ABC",
                telegram_chat_id="999",
            )
            fake_pool = [[SourceVideo("vid_fail", "Test Ep", "Test Ch", "https://youtu.be/vid_fail", 600, 1000, "wealth_mindset")]]
            fake_rec = {
                "pillar": "wealth_mindset",
                "source_video": {"video_id": "vid_fail", "title": "Test Ep", "channel": "Test Ch", "url": "https://youtu.be/vid_fail", "resolution": "2560x1440"},
                "clip": {"index": 1, "youtube_title": "Test Clip", "hook_mode": "native_hook"},
                "inspection": {"score": 9, "passed": True},
                "publish": {"status": "BUFFER_ERROR", "errors": ["Blox Chaos TV (youtube): LimitReachedError: Queue full"]},
            }
            sent_messages: list[str] = []
            with (
                patch("august_house.pipeline.StudioConfig.load", return_value=cfg),
                patch("august_house.pipeline.discover_slot_video_pools", return_value=(fake_pool, {})),
                patch("august_house.pipeline._produce_verified_clip_across_pool", return_value=fake_rec),
                patch("august_house.pipeline.send_telegram_text", side_effect=lambda _c, msg: sent_messages.append(msg)),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    run_daily_batch(dry_run=False, send_videos_to_telegram=True)
            self.assertIn("LimitReachedError", str(ctx.exception))
            self.assertEqual(len(sent_messages), 1)
            self.assertIn("ERRORS:", sent_messages[0])
            self.assertIn("LimitReachedError", sent_messages[0])
            # Failed Buffer publish must NOT burn the source video in processed state
            st = StudioState(state_file)
            self.assertFalse(st.is_processed("vid_fail"))


if __name__ == "__main__":
    unittest.main()
