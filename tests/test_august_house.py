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


if __name__ == "__main__":
    unittest.main()
