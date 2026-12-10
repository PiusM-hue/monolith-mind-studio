"""PIPELINE v3 — 3-Pillar Multi-Source 4K Clipping Factory + AI Creative Director Quality Gate."""

from __future__ import annotations

import argparse
import json
import tempfile
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from august_house.broll import fetch_stock_broll_clip
from august_house.campaigns import CampaignSpec, PendingSubmissionsStore
from august_house.config import StudioConfig
from august_house.curator import BRollCue, VALID_MOODS, ViralClipPlan, curate_viral_clips
from august_house.editor import render_vertical_clip, resolve_music_track
from august_house.inspector import InspectionResult, inspect_rendered_clip
from august_house.publisher import (
    compute_schedule_slots_utc,
    schedule_clip_to_buffer,
    send_telegram_text,
    send_telegram_video,
)
from august_house.reframe import analyze_face_reframe
from august_house.scout import (
    SourceVideo,
    discover_campaign_and_growth_videos,
    discover_pillar_videos,
    download_4k_clip_slice,
    fetch_video_metadata_and_transcript,
)
from august_house.state import StudioState
from august_house.transcribe import (
    slice_words_for_clip,
    snap_clip_end_to_sentence,
    snap_clip_start_to_sentence,
    snap_teaser_to_phrase,
)


def _merge_no_face_broll_cues(
    plan_cues: tuple[BRollCue, ...],
    no_face_windows: tuple[tuple[float, float], ...],
    duration_sec: float,
) -> list[BRollCue]:
    """Cover ugly no-face whiteboard/slide windows with HD stock B-roll when possible."""
    cues = [c for c in plan_cues if 4.5 <= c.offset_sec <= duration_sec - 4.5]
    fallback_queries = ("luxury city skyline night", "modern office laptop", "stock market chart")
    for idx, (w_start, w_end) in enumerate(no_face_windows):
        if len(cues) >= 3:
            break
        if w_start < 4.5 or w_start > duration_sec - 5.0:
            continue
        if any(abs(w_start - c.offset_sec) < 6.0 for c in cues):
            continue
        dur = max(2.0, min(3.0, w_end - w_start))
        cues.append(BRollCue(offset_sec=round(w_start, 1), duration_sec=round(dur, 1), query=fallback_queries[idx % len(fallback_queries)]))
    cues.sort(key=lambda c: c.offset_sec)
    return cues[:3]


def _produce_verified_clip_for_video(
    *,
    cfg: StudioConfig,
    source_meta: SourceVideo,
    slot_index: int,
    slot_utc: datetime,
    batch_dir: Path,
    used_moods: set[str],
    dry_run: bool,
    send_videos_to_telegram: bool,
    campaign: CampaignSpec | None = None,
    max_candidates: int = 3,
) -> dict[str, Any]:
    """Curate top candidates from a source video, render in 4K v3, and pass AI Creative Director audit."""
    meta, segments, all_words = fetch_video_metadata_and_transcript(source_meta.url, pillar=source_meta.pillar)
    print(
        f"\n[PILLAR:{meta.pillar.upper()}] '{meta.title}' ({meta.channel}, {meta.view_count:,} views, "
        f"{len(segments)} segs, {len(all_words)} ms-words)"
    )

    plans = curate_viral_clips(cfg, meta, segments)
    best_record: dict[str, Any] | None = None
    best_score = -1

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
        tmp_path = Path(tmp_dir)
        broll_cache = tmp_path / "broll"

        for cand_i, raw_plan in enumerate(plans[:max_candidates], start=1):
            # Ensure distinct music mood across the 3 daily clips
            mood = raw_plan.mood
            if mood in used_moods:
                mood = next((m for m in VALID_MOODS if m not in used_moods), VALID_MOODS[slot_index % len(VALID_MOODS)])
            # Snap clip start cleanly to the beginning of a complete sentence (zero mid-sentence openings!)
            snapped_start = snap_clip_start_to_sentence(all_words, raw_plan.start_sec)
            plan = replace(raw_plan, index=slot_index, start_sec=snapped_start, mood=mood)

            print(
                f"  [CAND #{cand_i}] [{plan.start_sec:.0f}s->{plan.end_sec:.0f}s | Score={plan.viral_score} | mood={plan.mood}] "
                f"{plan.hook_banner}"
            )

            slice_base = tmp_path / f"slice_4k_{meta.video_id}_{cand_i}.mp4"
            print("    -> Pulling 1440p/4K sync-locked HLS streams...")
            dl = download_4k_clip_slice(
                url=meta.url,
                start_sec=plan.start_sec,
                end_sec=plan.end_sec,
                output_path=slice_base,
                pad_after_sec=10.0,
            )
            src_res = dl.resolution
            slice_mb = (dl.video_path.stat().st_size + dl.audio_path.stat().st_size) / (1024 * 1024)
            print(
                f"    -> Downloaded streams: {src_res[0]}x{src_res[1]} ({slice_mb:.1f} MB | "
                f"v_trim={dl.video_trim_sec:.2f}s, a_trim={dl.audio_trim_sec:.2f}s)"
            )

            # 1. Millisecond word timestamps (YouTube json3) + complete-sentence ending snap
            planned_dur = max(25.0, plan.end_sec - plan.start_sec)
            words = slice_words_for_clip(all_words, clip_start_sec=plan.start_sec, max_window_sec=planned_dur + 10.0)
            snapped_dur, opening_line, final_sentence = snap_clip_end_to_sentence(
                words,
                target_dur=planned_dur,
                max_source_dur=planned_dur + 9.5,
                min_dur=max(24.0, cfg.min_clip_seconds - 4.0),
                max_dur=float(cfg.max_clip_seconds),
            )
            print(f"    -> Word-sync: {len(words)} ms-words | Snapped duration: {snapped_dur:.1f}s")
            print(f"       Opening: \"{opening_line[:85]}\"")
            print(f"       Final:   \"{final_sentence[:85]}\"")

            # 1b. Snap 2.5s Climax Teaser cold open cleanly to exact word/phrase boundaries
            t_off, t_dur, teaser_words, teaser_text = snap_teaser_to_phrase(
                words,
                raw_offset_sec=plan.teaser_offset_sec,
                raw_dur_sec=plan.teaser_duration_sec,
                clip_dur=snapped_dur,
            )
            print(f"       Teaser ({t_dur:.1f}s @ +{t_off:.1f}s): \"{teaser_text}\"")

            # 2. OpenCV face-centered auto-reframe (aligned to exact video_trim_sec!)
            reframe = analyze_face_reframe(
                dl.video_path,
                duration_sec=snapped_dur,
                start_offset_sec=dl.video_trim_sec,
            )
            print(
                f"    -> Face-tracking: {len(reframe.segments)} shots | face_present={reframe.face_present_ratio:.0%} | "
                f"no_face_windows={len(reframe.no_face_windows)}"
            )

            # 3. Fetch 2-3 HD stock B-roll cutaways
            final_cues = _merge_no_face_broll_cues(plan.broll_cues, reframe.no_face_windows, snapped_dur)
            broll_files: list[tuple[BRollCue, Path]] = []
            if (cfg.pixabay_api_key or cfg.pexels_api_key) and final_cues:
                for cue in final_cues:
                    bpath = fetch_stock_broll_clip(
                        query=cue.query,
                        cache_dir=broll_cache,
                        pixabay_api_key=cfg.pixabay_api_key,
                        pexels_api_key=cfg.pexels_api_key,
                    )
                    if bpath is not None:
                        broll_files.append((cue, bpath))
                print(f"    -> B-Roll: fetched {len(broll_files)}/{len(final_cues)} HD cutaways")

            # 4. Render v3.5 4K-supersampled MP4 (2.5s climax teaser + 2-tier card + karaoke + normalized music!)
            cand_mp4 = batch_dir / f"clip_{slot_index}_{meta.pillar}_{meta.video_id}_c{cand_i}.mp4"
            print("    -> Rendering v3.5 MP4 (2.5s teaser + 2-tier card + face-track + normalized music)...")
            render_vertical_clip(
                cfg=cfg,
                source_video_path=dl.video_path,
                audio_source_path=dl.audio_path,
                video_trim_sec=dl.video_trim_sec,
                audio_trim_sec=dl.audio_trim_sec,
                segments=segments,
                clip=plan,
                output_mp4=cand_mp4,
                broll_files=broll_files,
                whisper_words=words,
                teaser_words=teaser_words,
                teaser_offset_sec=t_off,
                teaser_dur_sec=t_dur,
                reframe_plan=reframe,
                clip_duration=snapped_dur,
                source_is_presliced=True,
            )
            size_mb = cand_mp4.stat().st_size / (1024 * 1024)
            music_path = resolve_music_track((cfg.assets_dir / "audio").resolve(), plan.mood)
            music_name = music_path.name if music_path else "none"

            # 5. Built-in AI Creative Director Quality Gate (Gemini Vision inspects 5 keyframes + lines!)
            audit: InspectionResult = inspect_rendered_clip(
                cfg=cfg,
                mp4_path=cand_mp4,
                duration_sec=snapped_dur + t_dur,
                opening_line=opening_line,
                final_sentence=final_sentence,
                source_resolution=src_res,
                broll_count=len(broll_files),
                music_track=music_name,
                face_present_ratio=reframe.face_present_ratio,
                pillar=meta.pillar,
                teaser_text=teaser_text,
            )
            verdict = "PASS" if audit.passed else "REJECT"
            print(
                f"    -> [AI CREATIVE DIRECTOR] {verdict} ({audit.score}/10 | framing={audit.framing_ok} | "
                f"ending={audit.ending_complete} | rewatch={audit.would_rewatch}): {audit.critique}"
            )

            rec = {
                "pillar": meta.pillar,
                "source_video": {
                    "video_id": meta.video_id,
                    "title": meta.title,
                    "channel": meta.channel,
                    "url": meta.url,
                    "resolution": f"{src_res[0]}x{src_res[1]}",
                },
                "clip": plan.to_dict(),
                "duration_sec": snapped_dur,
                "opening_line": opening_line,
                "final_sentence": final_sentence,
                "music_track": music_name,
                "broll_count": len(broll_files),
                "face_present_ratio": reframe.face_present_ratio,
                "inspection": audit.to_dict(),
                "mp4_path": str(cand_mp4),
                "size_mb": round(size_mb, 2),
            }

            if audit.score > best_score:
                best_score = audit.score
                best_record = rec

            if audit.passed:
                break

    assert best_record is not None
    final_mp4 = Path(best_record["mp4_path"])
    # Rename winning candidate to clean canonical name
    canonical_mp4 = batch_dir / f"clip_{slot_index}_{meta.pillar}_{meta.video_id}.mp4"
    if final_mp4 != canonical_mp4:
        if canonical_mp4.is_file():
            canonical_mp4.unlink()
        final_mp4.rename(canonical_mp4)
        best_record["mp4_path"] = str(canonical_mp4)

    used_moods.add(best_record["clip"]["mood"])
    win_plan = ViralClipPlan(
        index=slot_index,
        start_sec=best_record["clip"]["start_sec"],
        end_sec=best_record["clip"]["end_sec"],
        viral_score=best_record["clip"]["viral_score"],
        hook_banner=best_record["clip"]["hook_banner"],
        youtube_title=best_record["clip"]["youtube_title"],
        tiktok_caption=best_record["clip"]["tiktok_caption"],
        facebook_caption=best_record["clip"]["facebook_caption"],
        hashtags=tuple(best_record["clip"]["hashtags"]),
        why_viral=best_record["clip"]["why_viral"],
        mood=best_record["clip"]["mood"],
        end_cta=best_record["clip"]["end_cta"],
    )

    pub_res = schedule_clip_to_buffer(
        cfg=cfg,
        clip=win_plan,
        mp4_path=canonical_mp4,
        scheduled_utc=slot_utc,
        dry_run=dry_run,
        description_footer=campaign.mandatory_description_footer if campaign else "",
        extra_hashtags=campaign.required_hashtags if campaign else (),
    )
    best_record["publish"] = pub_res
    if campaign is not None:
        best_record["campaign"] = {
            "id": campaign.id,
            "name": campaign.name,
            "cpm_usd": campaign.cpm_usd,
            "submit_url": campaign.submit_url,
            "submit_window_minutes": campaign.submit_window_minutes,
        }
    print(f"  [LOCKED #{slot_index}] {canonical_mp4.name} ({best_record['size_mb']:.1f} MB) -> {pub_res['status']} ({slot_utc.strftime('%H:%M UTC')})")

    if send_videos_to_telegram:
        tags = " ".join(f"#{t}" for t in win_plan.hashtags)
        ins = best_record["inspection"]
        camp_line = (
            f"PAID CAMPAIGN: {campaign.name} (${campaign.cpm_usd:.2f}/1K)\nSubmit: {campaign.submit_url}\n"
            if campaign
            else ""
        )
        cap = (
            f"[{cfg.studio_name} v3 | {meta.pillar.upper()}] Clip #{slot_index}\n"
            f"{camp_line}"
            f"Source: {meta.channel} ({best_record['source_video']['resolution']})\n"
            f"AI Director: {ins['score']}/10 ({'PASS' if ins['passed'] else 'BEST'})\n"
            f"Music: {best_record['music_track']} | B-Roll: {best_record['broll_count']}\n"
            f"YT: {win_plan.youtube_title}\n"
            f"{tags}"
        )
        send_telegram_video(cfg, canonical_mp4, cap)

    return best_record


def run_daily_batch(
    *,
    video_url: str | None = None,
    dry_run: bool = False,
    send_videos_to_telegram: bool = False,
) -> dict[str, Any]:
    cfg = StudioConfig.load()
    state = StudioState(cfg.state_path)
    campaigns_path = Path("config/campaigns.json")
    pending_store = PendingSubmissionsStore(Path("state/pending_submissions.json"))
    campaign_map: dict[str, CampaignSpec] = {}

    print(f"\n=== {cfg.studio_name} v3 :: 3-Pillar 4K Autonomous Clipping Studio ({cfg.niche}) ===")

    if video_url:
        targets = [
            SourceVideo(
                video_id="manual",
                title="Explicit URL",
                channel="Custom",
                url=video_url,
                duration_sec=0,
                view_count=0,
                pillar="custom",
            )
        ]
    elif campaigns_path.is_file():
        targets, campaign_map = discover_campaign_and_growth_videos(
            cfg.sources_config_path,
            campaigns_path,
            state,
            total_count=cfg.clips_per_day,
        )
        paid_n = sum(1 for t in targets if t.campaign_id)
        growth_n = len(targets) - paid_n
        print(f"[SCOUT] Selected {len(targets)} fresh videos ({paid_n} Paid Content Rewards + {growth_n} Growth):")
        for t in targets:
            tag = f"PAID:{t.campaign_id.upper()}" if t.campaign_id else f"GROWTH:{t.pillar.upper()}"
            print(f"  - [{tag}] '{t.title}' ({t.channel}, {t.view_count:,} views)")
    else:
        targets = discover_pillar_videos(cfg.sources_config_path, state, count=cfg.clips_per_day)
        print(f"[SCOUT] Selected {len(targets)} fresh videos across distinct pillars:")
        for t in targets:
            print(f"  - [{t.pillar.upper()}] '{t.title}' ({t.channel}, {t.view_count:,} views)")

    day_stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    batch_dir = cfg.output_dir / f"{day_stamp}_v3_batch"
    batch_dir.mkdir(parents=True, exist_ok=True)
    slots = compute_schedule_slots_utc(cfg.post_slots_utc, len(targets))

    rendered_items: list[dict[str, Any]] = []
    pillar_errors: list[str] = []
    used_moods: set[str] = set()
    for idx, (src, slot_utc) in enumerate(zip(targets, slots), start=1):
        camp = campaign_map.get(src.campaign_id) if src.campaign_id else None
        try:
            rec = _produce_verified_clip_for_video(
                cfg=cfg,
                source_meta=src,
                slot_index=idx,
                slot_utc=slot_utc,
                batch_dir=batch_dir,
                used_moods=used_moods,
                dry_run=dry_run,
                send_videos_to_telegram=send_videos_to_telegram,
                campaign=camp,
            )
            rendered_items.append(rec)
            if not dry_run:
                sv = rec["source_video"]
                state.mark_processed(
                    video_id=sv["video_id"],
                    title=sv["title"],
                    channel=sv["channel"],
                    url=sv["url"],
                    clips_created=1,
                )
                if camp is not None and rec["publish"].get("status") == "SCHEDULED_BUFFER":
                    pending_store.add_pending(
                        campaign=camp,
                        youtube_title=rec["clip"]["youtube_title"],
                        scheduled_utc=slot_utc.isoformat(),
                        source_video_id=sv["video_id"],
                    )
        except Exception as err:
            err_msg = f"Pillar {src.pillar} ({src.channel}): {err}"
            pillar_errors.append(err_msg)
            print(f"  [ERROR] {err_msg}")

    if not rendered_items:
        joined = "\n".join(pillar_errors).lower()
        cookies_expired = any(
            k in joined for k in ("sign in to confirm", "not a bot", "cookies", "login required", "authentication")
        )
        if cookies_expired:
            alert = (
                f"[{cfg.studio_name}] ACTION NEEDED: YouTube Cookies Expired!\n\n"
                "YouTube rotated your session cookies, so today's 3 clips could not download.\n\n"
                "Quick 60-second fix:\n"
                "1. Open Chrome Incognito -> sign into youtube.com (spare account)\n"
                "2. Click Get cookies.txt LOCALLY -> Copy -> close Incognito (don't Sign Out)\n"
                "3. Update YOUTUBE_COOKIES_TXT at:\n"
                "https://github.com/PiusM-hue/monolith-mind-studio/settings/secrets/actions"
            )
        else:
            snippet = "\n".join(f"- {e[:160]}" for e in pillar_errors[:3])
            alert = f"[{cfg.studio_name}] Daily Batch Failed (0 clips rendered):\n{snippet}"
        try:
            send_telegram_text(cfg, alert)
        except Exception as tg_err:
            print(f"  [WARN] Could not send Telegram failure alert: {tg_err}")
        raise RuntimeError("No v3 clips succeeded in this batch.")

    manifest = {
        "studio": cfg.studio_name,
        "engine_version": "v3",
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "clips": rendered_items,
    }
    (batch_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    lines = [
        f"[{cfg.studio_name} v3] 3-Pillar 4K Batch Complete!",
        f"Rendered: {len(rendered_items)} inspected vertical clips",
    ]
    for item in rendered_items:
        c = item["clip"]
        ins = item["inspection"]
        sv = item["source_video"]
        st = item["publish"]["status"]
        lines.append(
            f"• #{c['index']} [{item['pillar'].upper()}] {sv['channel']} ({sv['resolution']}) "
            f"| AI Director {ins['score']}/10 | {c['youtube_title']} [{st}]"
        )
    summary_text = "\n".join(lines)
    print("\n" + summary_text)
    send_telegram_text(cfg, summary_text)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="August House v3 — Autonomous 3-Pillar 4K Clipping Studio")
    parser.add_argument("--url", default=None, help="Optional specific YouTube URL instead of 3-pillar auto-discovery")
    parser.add_argument("--dry-run", action="store_true", help="Render clips locally without posting to Buffer")
    parser.add_argument(
        "--send-telegram-videos",
        action="store_true",
        help="Also upload rendered preview MP4 clips directly to Telegram",
    )
    parser.add_argument(
        "--send-file",
        default=None,
        help="Upload an already-rendered MP4 file directly to Telegram and exit",
    )
    args = parser.parse_args()
    if args.send_file:
        cfg = StudioConfig.load()
        target = Path(args.send_file)
        cap = f"[{cfg.studio_name} v3 | BUSINESS_SCALE] Clip #2 (2560x1440 Sync-Locked)\nAlex Hormozi — Why Hard Hurdles Make You Rich\n#Business #Wealth #Scale #Mindset"
        send_telegram_video(cfg, target, cap)
        print(f"[TELEGRAM] Sent {target.name} ({target.stat().st_size / (1024 * 1024):.1f} MB)")
        return
    run_daily_batch(
        video_url=args.url,
        dry_run=args.dry_run,
        send_videos_to_telegram=args.send_telegram_videos,
    )


if __name__ == "__main__":
    main()
