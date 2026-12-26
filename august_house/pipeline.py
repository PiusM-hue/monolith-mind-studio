"""PIPELINE v4 — 3-Act Storytelling, Dual-Voice Neural Narrator & Strict 9/10+ Video Auditor."""

from __future__ import annotations

import argparse
import json
import tempfile
import time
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
from august_house.narrator import NarratorTrack, synthesize_narrator_intro
from august_house.publisher import (
    compute_schedule_slots_utc,
    schedule_clip_to_buffer,
    send_telegram_text,
    send_telegram_video,
)
from august_house.reframe import analyze_face_reframe
from august_house.scout import (
    SourceVideo,
    discover_slot_video_pools,
    download_4k_clip_slice,
    fetch_video_metadata_and_transcript,
)
from august_house.state import StudioState
from august_house.transcribe import (
    WordToken,
    slice_words_for_clip,
    snap_clip_end_to_sentence,
    snap_clip_start_to_sentence,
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


def _extract_middle_excerpt(words: list[WordToken]) -> str:
    if len(words) < 8:
        return ""
    mid_lo = int(len(words) * 0.25)
    mid_hi = min(len(words), int(len(words) * 0.75))
    return " ".join(w.word for w in words[mid_lo:mid_hi][:45])


def _render_and_audit_candidate(
    *,
    cfg: StudioConfig,
    meta: SourceVideo,
    plan: ViralClipPlan,
    hook_mode: str,
    slot_index: int,
    cand_i: int,
    tag_suffix: str,
    batch_dir: Path,
    tmp_path: Path,
    broll_cache: Path,
    segments: list[Any],
    all_words: list[WordToken],
    dl: Any,
    campaign: CampaignSpec | None,
    min_pass_score: int,
) -> dict[str, Any]:
    """Render one candidate in a chosen hook mode (native_hook or narrator_intro) and audit on 9/10+ bar."""
    narrator_track: NarratorTrack | None = None
    intro_dur = 0.0
    if hook_mode == "narrator_intro":
        script = (plan.narrator_script or "").strip()
        if len(script.split()) < 4:
            script = f"Listen to what {meta.channel} reveals about {plan.hook_banner.lower()}."
        narr_mp3 = tmp_path / f"narr_{meta.video_id}_c{cand_i}{tag_suffix}.mp3"
        narrator_track = synthesize_narrator_intro(
            script,
            persona=plan.narrator_voice,
            out_path=narr_mp3,
            handoff_pause_sec=0.25,
        )
        intro_dur = narrator_track.total_intro_sec
        print(
            f"    -> [NARRATOR:{narrator_track.voice_persona}] {narrator_track.speech_duration_sec:.2f}s + "
            f"{narrator_track.handoff_pause_sec:.2f}s breath = {intro_dur:.2f}s | \"{narrator_track.script}\""
        )

    plan_for_mode = replace(
        plan,
        hook_mode=hook_mode,
        narrator_voice=(narrator_track.voice_persona if narrator_track else plan.narrator_voice),
        narrator_script=(narrator_track.script if narrator_track else plan.narrator_script),
    )

    planned_dur = max(25.0, plan_for_mode.end_sec - plan_for_mode.start_sec)
    words = slice_words_for_clip(all_words, clip_start_sec=plan_for_mode.start_sec, max_window_sec=planned_dur + 10.0)
    max_body_dur = max(24.0, min(float(cfg.max_clip_seconds) - intro_dur - 0.35, float(cfg.max_clip_seconds)))
    min_body_dur = min(max(22.0, cfg.min_clip_seconds - 4.0), max(22.0, max_body_dur - 2.0))
    snapped_dur, opening_line, final_sentence = snap_clip_end_to_sentence(
        words,
        target_dur=min(planned_dur, max_body_dur),
        max_source_dur=planned_dur + 9.5,
        min_dur=min_body_dur,
        max_dur=max_body_dur,
    )
    middle_excerpt = _extract_middle_excerpt(words)
    print(f"    -> Word-sync: {len(words)} ms-words | Body: {snapped_dur:.1f}s | Total: {snapped_dur + intro_dur:.1f}s")
    print(f"       Opening: \"{opening_line[:85]}\"")
    print(f"       Final:   \"{final_sentence[:85]}\"")

    reframe_includes_intro = bool(intro_dur > 0.2 and dl.preroll_sec >= intro_dur - 0.05)
    if reframe_includes_intro:
        reframe_start = max(0.0, dl.video_trim_sec - intro_dur)
        reframe_dur = intro_dur + snapped_dur
    else:
        reframe_start = dl.video_trim_sec
        reframe_dur = snapped_dur

    reframe = analyze_face_reframe(
        dl.video_path,
        duration_sec=reframe_dur,
        start_offset_sec=reframe_start,
    )
    print(
        f"    -> Face-tracking: {len(reframe.segments)} shots | face_present={reframe.face_present_ratio:.0%} | "
        f"no_face_windows={len(reframe.no_face_windows)}"
    )

    final_cues = _merge_no_face_broll_cues(plan_for_mode.broll_cues, reframe.no_face_windows, snapped_dur)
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

    cand_mp4 = batch_dir / f"clip_{slot_index}_{meta.pillar}_{meta.video_id}_c{cand_i}{tag_suffix}.mp4"
    print(f"    -> Rendering v4 MP4 ({hook_mode} + face-track + normalized music)...")
    render_vertical_clip(
        cfg=cfg,
        source_video_path=dl.video_path,
        audio_source_path=dl.audio_path,
        video_trim_sec=dl.video_trim_sec,
        audio_trim_sec=dl.audio_trim_sec,
        segments=segments,
        clip=plan_for_mode,
        output_mp4=cand_mp4,
        broll_files=broll_files,
        whisper_words=words,
        teaser_words=None,
        teaser_offset_sec=0.0,
        teaser_dur_sec=0.0,
        narrator_track=narrator_track,
        preroll_sec=dl.preroll_sec,
        reframe_includes_intro=reframe_includes_intro,
        reframe_plan=reframe,
        clip_duration=snapped_dur,
        source_is_presliced=True,
    )
    size_mb = cand_mp4.stat().st_size / (1024 * 1024)
    music_path = resolve_music_track((cfg.assets_dir / "audio").resolve(), plan_for_mode.mood)
    music_name = music_path.name if music_path else "none"

    audit: InspectionResult = inspect_rendered_clip(
        cfg=cfg,
        mp4_path=cand_mp4,
        duration_sec=snapped_dur + intro_dur,
        opening_line=opening_line,
        final_sentence=final_sentence,
        source_resolution=dl.resolution,
        broll_count=len(broll_files),
        music_track=music_name,
        face_present_ratio=reframe.face_present_ratio,
        pillar=meta.pillar,
        hook_mode=hook_mode,
        narrator_voice=(narrator_track.voice_persona if narrator_track else ""),
        narrator_script=(narrator_track.script if narrator_track else ""),
        intro_dur_sec=intro_dur,
        handoff_gap_sec=(narrator_track.handoff_pause_sec if narrator_track else 0.0),
        middle_excerpt=middle_excerpt,
        is_paid_campaign=(campaign is not None),
        min_pass_score=min_pass_score,
    )
    verdict = "PASS" if audit.passed else "REJECT"
    print(
        f"    -> [AI VIDEO AUDITOR] {verdict} ({audit.score}/10 | hook3s={audit.hook_eyes_closed_ok} | "
        f"handoff={audit.handoff_and_voice_ok} | arc={audit.story_arc_complete} | "
        f"framing={audit.framing_ok} | ending={audit.ending_complete}): {audit.critique}"
    )

    return {
        "pillar": meta.pillar,
        "source_video": {
            "video_id": meta.video_id,
            "title": meta.title,
            "channel": meta.channel,
            "url": meta.url,
            "resolution": f"{dl.resolution[0]}x{dl.resolution[1]}",
        },
        "clip": plan_for_mode.to_dict(),
        "duration_sec": snapped_dur,
        "intro_dur_sec": intro_dur,
        "total_duration_sec": round(snapped_dur + intro_dur, 2),
        "opening_line": opening_line,
        "final_sentence": final_sentence,
        "music_track": music_name,
        "broll_count": len(broll_files),
        "face_present_ratio": reframe.face_present_ratio,
        "inspection": audit.to_dict(),
        "mp4_path": str(cand_mp4),
        "size_mb": round(size_mb, 2),
    }


def _produce_verified_clip_across_pool(
    *,
    cfg: StudioConfig,
    source_pool: list[SourceVideo],
    claimed_video_ids: set[str],
    slot_index: int,
    slot_utc: datetime,
    batch_dir: Path,
    used_moods: set[str],
    dry_run: bool,
    send_videos_to_telegram: bool,
    campaign: CampaignSpec | None = None,
    max_candidates: int = 5,
    hook_mode_override: str = "auto",
    min_pass_score: int = 9,
) -> dict[str, Any]:
    """Chase candidates and backup episodes relentlessly until the AI Auditor certifies a 9/10 or 10/10 hit."""
    slot_t0 = time.monotonic()
    best_record: dict[str, Any] | None = None
    best_key = (-1, -1, -1)
    episode_errors: list[str] = []
    tried_any = False

    for ep_idx, source_meta in enumerate(source_pool, start=1):
        if source_meta.video_id in claimed_video_ids:
            continue
        if ep_idx > 1 and (time.monotonic() - slot_t0) > 1200.0:
            print(f"  [SLOT #{slot_index}] Elapsed > 20m; locking highest-scoring candidate rendered so far.")
            break
        tried_any = True

        try:
            meta, segments, all_words = fetch_video_metadata_and_transcript(source_meta.url, pillar=source_meta.pillar)
            print(
                f"\n[SLOT #{slot_index} | EP #{ep_idx} | PILLAR:{meta.pillar.upper()}] '{meta.title}' "
                f"({meta.channel}, {meta.view_count:,} views, {len(segments)} segs, {len(all_words)} ms-words)"
            )
            plans = curate_viral_clips(cfg, meta, segments, max_candidates=max_candidates)
        except Exception as err:
            episode_errors.append(f"{source_meta.title[:40]}: {err}")
            print(f"  [EP #{ep_idx} ERROR] {err}")
            continue

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            tmp_path = Path(tmp_dir)
            broll_cache = tmp_path / "broll"

            for cand_i, raw_plan in enumerate(plans[:max_candidates], start=1):
                mood = raw_plan.mood
                if mood in used_moods:
                    mood = next((m for m in VALID_MOODS if m not in used_moods), VALID_MOODS[slot_index % len(VALID_MOODS)])
                snapped_start = snap_clip_start_to_sentence(all_words, raw_plan.start_sec)
                plan = replace(raw_plan, index=slot_index, start_sec=snapped_start, mood=mood)

                if hook_mode_override in {"narrator_intro", "native_hook"}:
                    eff_mode = hook_mode_override
                else:
                    eff_mode = plan.hook_mode

                print(
                    f"  [CAND #{cand_i}] [{plan.start_sec:.0f}s->{plan.end_sec:.0f}s | mode={eff_mode} | "
                    f"voice={plan.narrator_voice} | Score={plan.viral_score}] {plan.hook_banner}"
                )

                # Pre-download 6s before start_sec when a narrator script exists so Smart Narrator Rescue never re-downloads!
                need_preroll = (eff_mode == "narrator_intro") or (len((plan.narrator_script or "").split()) >= 5)
                slice_base = tmp_path / f"slice_4k_{meta.video_id}_{cand_i}.mp4"
                print("    -> Pulling 1440p/4K sync-locked HLS streams...")
                dl = download_4k_clip_slice(
                    url=meta.url,
                    start_sec=plan.start_sec,
                    end_sec=plan.end_sec,
                    output_path=slice_base,
                    pad_after_sec=10.0,
                    pad_before_sec=(6.5 if need_preroll else 0.0),
                )
                slice_mb = (dl.video_path.stat().st_size + dl.audio_path.stat().st_size) / (1024 * 1024)
                print(
                    f"    -> Downloaded streams: {dl.resolution[0]}x{dl.resolution[1]} ({slice_mb:.1f} MB | "
                    f"v_trim={dl.video_trim_sec:.2f}s, preroll={dl.preroll_sec:.2f}s)"
                )

                rec = _render_and_audit_candidate(
                    cfg=cfg,
                    meta=meta,
                    plan=plan,
                    hook_mode=eff_mode,
                    slot_index=slot_index,
                    cand_i=cand_i,
                    tag_suffix="",
                    batch_dir=batch_dir,
                    tmp_path=tmp_path,
                    broll_cache=broll_cache,
                    segments=segments,
                    all_words=all_words,
                    dl=dl,
                    campaign=campaign,
                    min_pass_score=min_pass_score,
                )
                ins = rec["inspection"]
                rec_key = (1 if ins["passed"] else 0, int(ins["score"]), int(plan.viral_score))
                if rec_key > best_key:
                    best_key = rec_key
                    best_record = rec

                if ins["passed"]:
                    break

                # Smart Narrator Rescue: strong body/framing/ending + weak native 0-3s hook -> upgrade immediately to narrator_intro
                if (
                    eff_mode == "native_hook"
                    and hook_mode_override == "auto"
                    and not ins["hook_eyes_closed_ok"]
                    and ins["framing_ok"]
                    and ins["ending_complete"]
                    and len((plan.narrator_script or "").split()) >= 5
                ):
                    print("    -> [AUDITOR RESCUE] Strong body/ending but weak native 0-3s hook; upgrading to NARRATOR_INTRO...")
                    rescue_rec = _render_and_audit_candidate(
                        cfg=cfg,
                        meta=meta,
                        plan=plan,
                        hook_mode="narrator_intro",
                        slot_index=slot_index,
                        cand_i=cand_i,
                        tag_suffix="_narr",
                        batch_dir=batch_dir,
                        tmp_path=tmp_path,
                        broll_cache=broll_cache,
                        segments=segments,
                        all_words=all_words,
                        dl=dl,
                        campaign=campaign,
                        min_pass_score=min_pass_score,
                    )
                    r_ins = rescue_rec["inspection"]
                    r_key = (1 if r_ins["passed"] else 0, int(r_ins["score"]), int(plan.viral_score))
                    if r_key > best_key:
                        best_key = r_key
                        best_record = rescue_rec
                    if r_ins["passed"]:
                        break

        if best_record is not None and best_record["inspection"]["passed"]:
            break
        if ep_idx < len(source_pool):
            print(f"  [CHASER] Episode #{ep_idx} did not reach {min_pass_score}/10 PASS — pulling backup episode...")

    if best_record is None:
        detail = "; ".join(episode_errors) if episode_errors else ("all pool videos already claimed" if not tried_any else "no valid candidates")
        raise RuntimeError(f"Slot #{slot_index} failed across episode pool: {detail}")

    claimed_video_ids.add(best_record["source_video"]["video_id"])
    final_mp4 = Path(best_record["mp4_path"])
    canonical_mp4 = batch_dir / f"clip_{slot_index}_{best_record['pillar']}_{best_record['source_video']['video_id']}.mp4"
    if final_mp4 != canonical_mp4:
        if canonical_mp4.is_file():
            canonical_mp4.unlink()
        final_mp4.rename(canonical_mp4)
        best_record["mp4_path"] = str(canonical_mp4)

    win_clip = best_record["clip"]
    used_moods.add(win_clip["mood"])
    win_plan = ViralClipPlan(
        index=slot_index,
        start_sec=win_clip["start_sec"],
        end_sec=win_clip["end_sec"],
        viral_score=win_clip["viral_score"],
        hook_banner=win_clip["hook_banner"],
        youtube_title=win_clip["youtube_title"],
        tiktok_caption=win_clip["tiktok_caption"],
        facebook_caption=win_clip["facebook_caption"],
        hashtags=tuple(win_clip["hashtags"]),
        why_viral=win_clip["why_viral"],
        mood=win_clip["mood"],
        end_cta=win_clip.get("end_cta", "READ THAT AGAIN."),
        speaker_context=win_clip.get("speaker_context", ""),
        hook_mode=win_clip.get("hook_mode", "native_hook"),
        narrator_voice=win_clip.get("narrator_voice", "male_authority"),
        narrator_script=win_clip.get("narrator_script", ""),
        story_beginning=win_clip.get("story_beginning", ""),
        story_middle=win_clip.get("story_middle", ""),
        story_ending=win_clip.get("story_ending", ""),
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
        sv = best_record["source_video"]
        camp_line = (
            f"PAID CAMPAIGN: {campaign.name} (${campaign.cpm_usd:.2f}/1K)\nSubmit: {campaign.submit_url}\n"
            if campaign
            else ""
        )
        hook_label = (
            f"NARRATOR ({win_plan.narrator_voice})" if win_plan.hook_mode == "narrator_intro" else "NATIVE"
        )
        pub_status = pub_res.get("status", "UNKNOWN")
        pub_err_line = ""
        if pub_res.get("errors"):
            pub_err_line = f"Buffer Error: {'; '.join(pub_res['errors'])[:220]}\n"
        cap = (
            f"[{cfg.studio_name} v4 | {best_record['pillar'].upper()}] Clip #{slot_index}\n"
            f"{camp_line}"
            f"Source: {sv['channel']} ({sv['resolution']})\n"
            f"Hook: {hook_label} | AI Auditor: {ins['score']}/10 ({'PASS' if ins['passed'] else 'BEST'})\n"
            f"Publish: {pub_status} ({slot_utc.strftime('%H:%M UTC')})\n"
            f"{pub_err_line}"
            f"Music: {best_record['music_track']} | B-Roll: {best_record['broll_count']}\n"
            f"YT: {win_plan.youtube_title}\n"
            f"{tags}"
        )
        if not cfg.telegram_bot_token or not cfg.telegram_chat_id:
            best_record["telegram_video"] = {"ok": False, "error": "Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID"}
            print("    -> [TELEGRAM ERROR] --send-telegram-videos requested but Telegram secrets are missing.")
        else:
            try:
                tg_resp = send_telegram_video(cfg, canonical_mp4, cap)
                best_record["telegram_video"] = {
                    "ok": tg_resp is not None,
                    "message_id": ((tg_resp or {}).get("result") or {}).get("message_id"),
                }
            except Exception as tg_err:
                best_record["telegram_video"] = {"ok": False, "error": str(tg_err)}
                print(f"    -> [TELEGRAM ERROR] Video upload failed for {canonical_mp4.name}: {tg_err}")

    return best_record


def run_daily_batch(
    *,
    video_url: str | None = None,
    dry_run: bool = False,
    send_videos_to_telegram: bool = False,
    hook_mode_override: str = "auto",
) -> dict[str, Any]:
    cfg = StudioConfig.load()
    state = StudioState(cfg.state_path)
    pending_store = PendingSubmissionsStore(Path("state/pending_submissions.json"))
    campaign_map: dict[str, CampaignSpec] = {}

    print(f"\n=== {cfg.studio_name} v4 :: 3-Act Storytelling + 9/10+ Autonomous Clipping Studio ({cfg.niche}) ===")

    if video_url:
        slot_pools = [
            [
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
        ]
    else:
        slot_pools, campaign_map = discover_slot_video_pools(
            cfg.sources_config_path,
            None,
            state,
            total_count=cfg.clips_per_day,
            backups_per_slot=2,
        )
        paid_n = sum(1 for pool in slot_pools if pool and pool[0].campaign_id)
        growth_n = len(slot_pools) - paid_n
        print(f"[SCOUT] Built {len(slot_pools)} slot pools ({paid_n} Paid Content Rewards + {growth_n} Growth):")
        for s_idx, pool in enumerate(slot_pools, start=1):
            prim = pool[0]
            tag = f"PAID:{prim.campaign_id.upper()}" if prim.campaign_id else f"GROWTH:{prim.pillar.upper()}"
            print(f"  - Slot #{s_idx} [{tag}] '{prim.title}' ({prim.channel}, {prim.view_count:,} views) + {len(pool) - 1} backups")

    day_stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    batch_dir = cfg.output_dir / f"{day_stamp}_v4_batch"
    batch_dir.mkdir(parents=True, exist_ok=True)
    slots = compute_schedule_slots_utc(cfg.post_slots_utc, len(slot_pools))

    rendered_items: list[dict[str, Any]] = []
    pillar_errors: list[str] = []
    delivery_errors: list[str] = []
    used_moods: set[str] = set()
    claimed_video_ids: set[str] = set()
    for idx, (pool, slot_utc) in enumerate(zip(slot_pools, slots), start=1):
        prim = pool[0]
        camp = campaign_map.get(prim.campaign_id) if prim.campaign_id else None
        try:
            rec = _produce_verified_clip_across_pool(
                cfg=cfg,
                source_pool=pool,
                claimed_video_ids=claimed_video_ids,
                slot_index=idx,
                slot_utc=slot_utc,
                batch_dir=batch_dir,
                used_moods=used_moods,
                dry_run=dry_run,
                send_videos_to_telegram=send_videos_to_telegram,
                campaign=camp,
                max_candidates=5,
                hook_mode_override=hook_mode_override,
                min_pass_score=9,
            )
            rendered_items.append(rec)
            pub = rec.get("publish") or {}
            pub_status = str(pub.get("status") or "")
            if not dry_run:
                if pub_status in {"SCHEDULED_BUFFER", "PARTIAL_BUFFER_ERROR"}:
                    sv = rec["source_video"]
                    state.mark_processed(
                        video_id=sv["video_id"],
                        title=sv["title"],
                        channel=sv["channel"],
                        url=sv["url"],
                        clips_created=1,
                    )
                    if camp is not None:
                        pending_store.add_pending(
                            campaign=camp,
                            youtube_title=rec["clip"]["youtube_title"],
                            scheduled_utc=slot_utc.isoformat(),
                            source_video_id=sv["video_id"],
                        )
                elif not cfg.buffer_api_key:
                    delivery_errors.append(f"Clip #{idx}: BUFFER_API_KEY is not configured (status={pub_status}).")

                if pub_status in {"BUFFER_ERROR", "PARTIAL_BUFFER_ERROR", "NO_CHANNELS_CONNECTED"}:
                    detail = "; ".join(pub.get("errors") or [pub_status])
                    delivery_errors.append(f"Clip #{idx} Buffer ({pub_status}): {detail}")

            tg_vid = rec.get("telegram_video")
            if isinstance(tg_vid, dict) and not tg_vid.get("ok") and tg_vid.get("error"):
                delivery_errors.append(f"Clip #{idx} Telegram video: {tg_vid['error']}")
        except Exception as err:
            err_msg = f"Slot #{idx} ({prim.pillar}/{prim.channel}): {err}"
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
                "YouTube rotated your session cookies, so today's clips could not download.\n\n"
                "Quick 60-second fix:\n"
                "1. Open Chrome Incognito -> sign into youtube.com (spare account)\n"
                "2. Click Get cookies.txt LOCALLY -> Copy -> close Incognito (don't Sign Out)\n"
                "3. Update YOUTUBE_COOKIES_TXT at:\n"
                "https://github.com/PiusM-hue/monolith-mind-studio/settings/secrets/actions"
            )
        else:
            snippet = "\n".join(f"- {e[:160]}" for e in pillar_errors[:3])
            alert = f"[{cfg.studio_name} v4] Daily Batch Failed (0 clips rendered):\n{snippet}"
        try:
            send_telegram_text(cfg, alert)
        except Exception as tg_err:
            print(f"  [WARN] Could not send Telegram failure alert: {tg_err}")
        raise RuntimeError("No v4 clips succeeded in this batch.")

    all_failures = [*pillar_errors, *delivery_errors]
    manifest = {
        "studio": cfg.studio_name,
        "engine_version": "v4",
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "clips": rendered_items,
        "errors": all_failures,
    }
    (batch_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    status_headline = (
        f"[{cfg.studio_name} v4] Batch Completed WITH ERRORS ({len(all_failures)} issue(s))!"
        if all_failures
        else f"[{cfg.studio_name} v4] 3-Act 9/10+ Batch Complete!"
    )
    lines = [
        status_headline,
        f"Rendered: {len(rendered_items)}/{len(slot_pools)} audited vertical clips",
    ]
    for item in rendered_items:
        c = item["clip"]
        ins = item["inspection"]
        sv = item["source_video"]
        st = item["publish"]["status"]
        hook_tag = "NARRATOR" if c.get("hook_mode") == "narrator_intro" else "NATIVE"
        lines.append(
            f"• #{c['index']} [{item['pillar'].upper()} | {hook_tag}] {sv['channel']} ({sv['resolution']}) "
            f"| AI Auditor {ins['score']}/10 | {c['youtube_title']} [{st}]"
        )
    if all_failures:
        lines.append("\nERRORS:")
        for err_line in all_failures[:8]:
            lines.append(f"- {err_line[:240]}")
    summary_text = "\n".join(lines)
    print("\n" + summary_text)

    if not dry_run and (not cfg.telegram_bot_token or not cfg.telegram_chat_id):
        all_failures.append("Telegram summary skipped: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is not configured.")
    else:
        try:
            send_telegram_text(cfg, summary_text)
        except Exception as tg_err:
            print(f"  [TELEGRAM ERROR] Could not send summary message: {tg_err}")
            all_failures.append(f"Telegram summary failed: {tg_err}")

    if all_failures and not dry_run:
        raise RuntimeError(
            f"Daily batch completed with {len(all_failures)} failure(s): " + " | ".join(all_failures[:5])
        )
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Monolith Mind v4 — 3-Act Storytelling Autonomous Clipping Studio")
    parser.add_argument("--url", default=None, help="Optional specific YouTube URL instead of 3-pillar auto-discovery")
    parser.add_argument("--dry-run", action="store_true", help="Render clips locally without posting to Buffer")
    parser.add_argument(
        "--send-telegram-videos",
        action="store_true",
        help="Also upload rendered preview MP4 clips directly to Telegram",
    )
    parser.add_argument(
        "--hook-mode",
        choices=("auto", "narrator_intro", "native_hook"),
        default="auto",
        help="Override v4 opening hook mode (auto lets Curator + Auditor decide)",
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
        cap = f"[{cfg.studio_name} v4 | MINDSET] Clip ({target.name})\n#Mindset #Discipline #MonolithMind"
        send_telegram_video(cfg, target, cap)
        print(f"[TELEGRAM] Sent {target.name} ({target.stat().st_size / (1024 * 1024):.1f} MB)")
        return
    run_daily_batch(
        video_url=args.url,
        dry_run=args.dry_run,
        send_videos_to_telegram=args.send_telegram_videos,
        hook_mode_override=args.hook_mode,
    )


if __name__ == "__main__":
    main()
