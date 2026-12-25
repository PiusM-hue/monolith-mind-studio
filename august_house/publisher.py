"""PUBLISHER — Buffer Free Plan API Scheduler (YouTube, TikTok, Facebook) + Telegram Digest."""

from __future__ import annotations

import base64
import json
import mimetypes
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from august_house.config import StudioConfig
from august_house.curator import ViralClipPlan

BUFFER_GRAPHQL_URL = "https://api.buffer.com/graphql"
BUFFER_UPLOAD_URL = "https://uploads.buffer.com/uploads"
BUFFER_HEADERS_BASE = {"User-Agent": "MonolithMindStudio/1.0"}


def compute_schedule_slots_utc(
    slot_strings: tuple[str, ...],
    count: int,
    *,
    now_utc: datetime | None = None,
) -> list[datetime]:
    """Return the next `count` upcoming UTC posting timestamps (e.g. 13:00, 17:00, 21:00 UTC)."""
    now = now_utc or datetime.now(timezone.utc)
    slots: list[datetime] = []
    day_offset = 0
    while len(slots) < count:
        base_day = (now + timedelta(days=day_offset)).date()
        for raw in slot_strings:
            if len(slots) >= count:
                break
            hh, mm = [int(p) for p in raw.strip().split(":")]
            candidate = datetime(base_day.year, base_day.month, base_day.day, hh, mm, tzinfo=timezone.utc)
            if candidate > now + timedelta(minutes=10):
                slots.append(candidate)
        day_offset += 1
        if day_offset > 14:
            break
    return slots


def _buffer_graphql(api_key: str, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"query": query}
    if variables is not None:
        payload["variables"] = variables
    req = urllib.request.Request(
        BUFFER_GRAPHQL_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            **BUFFER_HEADERS_BASE,
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        err_body = err.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Buffer GraphQL HTTP {err.code}: {err_body[:500]}") from err


def fetch_buffer_channels(api_key: str) -> list[dict[str, Any]]:
    """Return all active connected channels (id, name, service, organizationId) for the Buffer account."""
    acct = _buffer_graphql(api_key, "{ account { organizations { id name } } }")
    if acct.get("errors"):
        raise RuntimeError(f"Buffer account query failed: {acct['errors']}")
    orgs = ((acct.get("data") or {}).get("account") or {}).get("organizations") or []
    channels: list[dict[str, Any]] = []
    for org in orgs:
        org_id = org.get("id")
        if not org_id:
            continue
        res = _buffer_graphql(
            api_key,
            """
            query GetChannels($orgId: OrganizationId!) {
              channels(input: { organizationId: $orgId }) {
                id
                name
                service
                isDisconnected
              }
            }
            """,
            {"orgId": org_id},
        )
        if res.get("errors"):
            raise RuntimeError(f"Buffer channels query failed for org {org_id}: {res['errors']}")
        for ch in (res.get("data") or {}).get("channels") or []:
            if not ch.get("isDisconnected"):
                ch["organizationId"] = org_id
                channels.append(ch)
    return channels


def _buffer_tus_upload(api_key: str, organization_id: str, video_path: Path) -> str:
    """Upload an MP4 file via Buffer's tus endpoint (https://uploads.buffer.com/uploads) and return the asset ID."""
    file_bytes = video_path.read_bytes()
    size = len(file_bytes)
    b64_name = base64.b64encode(video_path.name.encode("utf-8")).decode("ascii")
    b64_org = base64.b64encode(organization_id.encode("utf-8")).decode("ascii")
    init_req = urllib.request.Request(
        BUFFER_UPLOAD_URL,
        data=b"",
        headers={
            **BUFFER_HEADERS_BASE,
            "Authorization": f"Bearer {api_key}",
            "Tus-Resumable": "1.0.0",
            "Upload-Length": str(size),
            "Upload-Metadata": f"filename {b64_name},organizationId {b64_org}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(init_req, timeout=30) as resp:
            upload_url = resp.headers.get("Location", "")
    except urllib.error.HTTPError as err:
        err_body = err.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Buffer tus init HTTP {err.code}: {err_body[:500]}") from err
    if not upload_url:
        raise RuntimeError("Buffer tus upload did not return a Location header.")

    chunk_size = 16 * 1024 * 1024  # 16 MB chunks (safely under Buffer's 100 MB per-chunk cap)
    offset = 0
    final_body = ""
    while offset < size:
        chunk = file_bytes[offset : offset + chunk_size]
        patch_req = urllib.request.Request(
            upload_url,
            data=chunk,
            headers={
                **BUFFER_HEADERS_BASE,
                "Authorization": f"Bearer {api_key}",
                "Tus-Resumable": "1.0.0",
                "Upload-Offset": str(offset),
                "Content-Type": "application/offset+octet-stream",
            },
            method="PATCH",
        )
        try:
            with urllib.request.urlopen(patch_req, timeout=240) as resp:
                new_off = resp.headers.get("Upload-Offset")
                offset = int(new_off) if new_off and new_off.isdigit() else (offset + len(chunk))
                body_text = resp.read().decode("utf-8", errors="replace").strip()
                if body_text:
                    final_body = body_text
        except urllib.error.HTTPError as err:
            err_body = err.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Buffer tus chunk HTTP {err.code} at offset {offset}: {err_body[:500]}") from err

    if final_body:
        try:
            parsed = json.loads(final_body)
            asset_id = str(parsed.get("id") or parsed.get("assetId") or "").strip()
            if asset_id:
                return asset_id
        except json.JSONDecodeError:
            pass
    raise RuntimeError(f"Buffer tus upload completed without returning an asset ID: {final_body[:300]}")


def _build_channel_metadata(service: str, clip: ViralClipPlan) -> dict[str, Any] | None:
    svc = service.strip().lower()
    if svc == "youtube":
        return {
            "youtube": {
                "title": clip.youtube_title[:95],
                "categoryId": "27",
                "type": "short",
                "privacy": "public",
                "embeddable": True,
                "madeForKids": False,
                "notifySubscribers": True,
            }
        }
    if svc == "tiktok":
        return {
            "tiktok": {
                "title": clip.youtube_title[:90],
            }
        }
    if svc == "facebook":
        return {
            "facebook": {
                "type": "reel",
            }
        }
    return None


def format_text_for_service(
    service: str,
    *,
    tiktok_text: str,
    fb_text: str,
    tags: list[str],
    caption: str,
    footer: str = "",
) -> str:
    """Format post copy safely for the target Buffer service (enforcing X/Twitter's 280-char cap)."""
    svc = service.strip().lower()
    if svc == "facebook":
        return fb_text
    if svc in {"twitter", "x"}:
        limit = 280
        base = caption.strip()
        if footer.strip():
            candidate = f"{base}\n\n{footer.strip()}"
            if len(candidate) <= limit:
                base = candidate
        if len(base) > limit:
            return base[: limit - 1].rstrip() + "…"
        picked_tags: list[str] = []
        for t in tags:
            tag = f"#{t}"
            sep = "\n\n" if not picked_tags else " "
            trial = f"{base}{sep}{' '.join(picked_tags + [tag])}"
            if len(trial) <= limit:
                picked_tags.append(tag)
        if picked_tags:
            return f"{base}\n\n{' '.join(picked_tags)}"
        return base
    return tiktok_text


def _extract_buffer_error(resp_data: dict[str, Any]) -> str | None:
    """Return a concise error description if a Buffer createPost GraphQL response failed, else None."""
    gql_errors = resp_data.get("errors")
    if gql_errors:
        msgs = [str(e.get("message") or e) for e in gql_errors if isinstance(e, dict)]
        return f"GraphQL errors: {'; '.join(msgs) or str(gql_errors)}"
    cp = (resp_data.get("data") or {}).get("createPost")
    if not isinstance(cp, dict):
        return f"Missing createPost payload: {resp_data}"
    typename = str(cp.get("__typename") or "UnknownError")
    if typename == "PostActionSuccess":
        return None
    msg = str(cp.get("message") or "").strip()
    return f"{typename}: {msg}" if msg else typename


def schedule_clip_to_buffer(
    *,
    cfg: StudioConfig,
    clip: ViralClipPlan,
    mp4_path: Path,
    scheduled_utc: datetime,
    dry_run: bool = False,
    description_footer: str = "",
    extra_hashtags: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Queue a rendered vertical clip into Buffer across all active configured channels."""
    merged_tags: list[str] = []
    for t in (*extra_hashtags, *clip.hashtags):
        clean_t = t.strip().lstrip("#")
        if clean_t and clean_t.lower() not in {x.lower() for x in merged_tags}:
            merged_tags.append(clean_t)
    tags_str = " ".join(f"#{t}" for t in merged_tags[:8])
    footer_block = f"\n\n{description_footer.strip()}" if description_footer.strip() else ""
    tiktok_text = f"{clip.tiktok_caption}{footer_block}\n\n{tags_str}".strip()
    fb_text = f"{clip.facebook_caption}{footer_block}\n\n{tags_str}".strip()

    if dry_run or not cfg.buffer_api_key:
        return {
            "status": "STAGED_LOCAL" if not cfg.buffer_api_key else "DRY_RUN",
            "scheduled_utc": scheduled_utc.isoformat(),
            "channels": list(cfg.buffer_channel_ids),
            "mp4": str(mp4_path),
            "youtube_title": clip.youtube_title,
            "caption": tiktok_text,
            "errors": [],
        }

    # Resolve target channels (explicit BUFFER_CHANNEL_IDS or all active channels in this Buffer account)
    live_channels = fetch_buffer_channels(cfg.buffer_api_key)
    ch_by_id = {str(ch["id"]): ch for ch in live_channels}
    service_by_id = {cid: str(ch.get("service", "")).lower() for cid, ch in ch_by_id.items()}
    name_by_id = {cid: str(ch.get("name") or cid) for cid, ch in ch_by_id.items()}
    org_by_id = {cid: str(ch.get("organizationId", "")) for cid, ch in ch_by_id.items()}

    if live_channels:
        live_summary = ", ".join(f"{ch.get('name', '?')} ({ch.get('service', '?')})" for ch in live_channels)
        print(f"    -> [BUFFER] Connected active channels ({len(live_channels)}): {live_summary}")
    else:
        print("    -> [BUFFER ERROR] Buffer account returned 0 connected active channels.")

    target_ids = list(cfg.buffer_channel_ids) if cfg.buffer_channel_ids else list(service_by_id.keys())
    if not target_ids:
        return {
            "status": "NO_CHANNELS_CONNECTED",
            "scheduled_utc": scheduled_utc.isoformat(),
            "channels": [],
            "mp4": str(mp4_path),
            "youtube_title": clip.youtube_title,
            "caption": tiktok_text,
            "errors": ["No active Buffer channels connected or configured."],
        }

    if cfg.buffer_channel_ids:
        skipped = [
            f"{name_by_id[cid]} ({service_by_id[cid]})"
            for cid in service_by_id
            if cid not in cfg.buffer_channel_ids
        ]
        if skipped:
            print(
                f"    -> [BUFFER INFO] BUFFER_CHANNEL_IDS restricts targets to {len(target_ids)} channel(s); "
                f"skipping connected channels: {', '.join(skipped)}"
            )

    valid_targets = [cid for cid in target_ids if cid in ch_by_id]
    if not valid_targets:
        active_desc = ", ".join(f"{name_by_id[c]}:{service_by_id[c]}" for c in ch_by_id) or "none"
        missing_errors = [
            f"Configured channel_id '{cid}' is missing or disconnected in this Buffer account (active channels: {active_desc})."
            for cid in target_ids
        ]
        for msg in missing_errors:
            print(f"    -> [BUFFER ERROR] {msg}")
        return {
            "status": "BUFFER_ERROR",
            "scheduled_utc": scheduled_utc.isoformat(),
            "asset_id": "",
            "succeeded_count": 0,
            "target_count": len(target_ids),
            "errors": missing_errors,
            "results": [{"channel_id": cid, "channel_name": "unknown", "service": "", "error": msg} for cid, msg in zip(target_ids, missing_errors)],
        }

    org_id = next((org_by_id[cid] for cid in valid_targets if org_by_id.get(cid)), "")
    if not org_id and live_channels:
        org_id = str(live_channels[0].get("organizationId", ""))
    if not org_id:
        raise RuntimeError("Could not resolve Buffer organizationId for video upload.")

    asset_id = _buffer_tus_upload(cfg.buffer_api_key, org_id, mp4_path)
    results: list[dict[str, Any]] = []
    errors: list[str] = []
    mutation = """
    mutation CreatePost($input: CreatePostInput!) {
      createPost(input: $input) {
        __typename
        ... on PostActionSuccess { post { id status } }
        ... on LimitReachedError { message }
        ... on InvalidInputError { message }
        ... on UnauthorizedError { message }
        ... on NotFoundError { message }
        ... on UnexpectedError { message }
        ... on RestProxyError { message }
        ... on MutationError { message }
      }
    }
    """
    ok_count = 0
    for channel_id in target_ids:
        service = service_by_id.get(channel_id, "")
        ch_name = name_by_id.get(channel_id, "unknown")
        if channel_id not in ch_by_id:
            err_msg = (
                f"Configured channel_id '{channel_id}' is missing or disconnected in this Buffer account "
                f"(active channels: {', '.join(f'{name_by_id[c]}:{service_by_id[c]}' for c in ch_by_id) or 'none'})."
            )
            print(f"    -> [BUFFER ERROR] {err_msg}")
            errors.append(err_msg)
            results.append({"channel_id": channel_id, "channel_name": ch_name, "service": service, "error": err_msg})
            continue

        text_for_channel = format_text_for_service(
            service,
            tiktok_text=tiktok_text,
            fb_text=fb_text,
            tags=merged_tags[:8],
            caption=clip.tiktok_caption,
            footer=description_footer,
        )
        post_input: dict[str, Any] = {
            "channelId": channel_id,
            "text": text_for_channel,
            "schedulingType": "automatic",
            "mode": "customScheduled",
            "needsApproval": False,
            "dueAt": scheduled_utc.isoformat().replace("+00:00", "Z"),
            "assets": [{"video": {"id": asset_id}}],
        }
        meta = _build_channel_metadata(service, clip)
        if meta:
            post_input["metadata"] = meta

        try:
            resp_data = _buffer_graphql(cfg.buffer_api_key, mutation, {"input": post_input})
            err_detail = _extract_buffer_error(resp_data)
            if err_detail is None:
                ok_count += 1
                post_info = ((resp_data.get("data") or {}).get("createPost") or {}).get("post") or {}
                print(
                    f"    -> [BUFFER OK] {ch_name} ({service}) post_id={post_info.get('id', '?')} "
                    f"status={post_info.get('status', '?')} due={post_input['dueAt']}"
                )
                results.append({"channel_id": channel_id, "channel_name": ch_name, "service": service, "response": resp_data})
            else:
                err_msg = f"{ch_name} ({service}): {err_detail}"
                print(f"    -> [BUFFER ERROR] channel={channel_id} {err_msg} | raw={resp_data}")
                errors.append(err_msg)
                results.append(
                    {
                        "channel_id": channel_id,
                        "channel_name": ch_name,
                        "service": service,
                        "error": err_detail,
                        "response": resp_data,
                    }
                )
        except Exception as err:
            err_msg = f"{ch_name} ({service}): {err}"
            print(f"    -> [BUFFER ERROR] channel={channel_id} {err_msg}")
            errors.append(err_msg)
            results.append({"channel_id": channel_id, "channel_name": ch_name, "service": service, "error": str(err)})

    if ok_count == len(target_ids):
        status = "SCHEDULED_BUFFER"
    elif ok_count > 0:
        status = "PARTIAL_BUFFER_ERROR"
    else:
        status = "BUFFER_ERROR"

    return {
        "status": status,
        "scheduled_utc": scheduled_utc.isoformat(),
        "asset_id": asset_id,
        "succeeded_count": ok_count,
        "target_count": len(target_ids),
        "errors": errors,
        "results": results,
    }


def _parse_telegram_response(raw_bytes: bytes, method: str) -> dict[str, Any]:
    body = raw_bytes.decode("utf-8", errors="replace")
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError as err:
        raise RuntimeError(f"Telegram {method} returned non-JSON response: {body[:400]}") from err
    if not isinstance(parsed, dict) or not parsed.get("ok"):
        desc = parsed.get("description") if isinstance(parsed, dict) else body[:400]
        code = parsed.get("error_code") if isinstance(parsed, dict) else "?"
        raise RuntimeError(f"Telegram {method} failed (error_code={code}): {desc} | raw={body[:400]}")
    return parsed


def _format_telegram_target(resp_json: dict[str, Any]) -> str:
    res = resp_json.get("result") or {}
    chat = res.get("chat") or {}
    chat_id = chat.get("id", "?")
    chat_type = chat.get("type", "?")
    chat_label = chat.get("title") or chat.get("username") or chat.get("first_name") or ""
    msg_id = res.get("message_id", "?")
    label_part = f" ({chat_label})" if chat_label else ""
    return f"message_id={msg_id} chat_id={chat_id} type={chat_type}{label_part}"


def send_telegram_text(cfg: StudioConfig, message: str) -> dict[str, Any] | None:
    if not cfg.telegram_bot_token or not cfg.telegram_chat_id:
        print("    -> [TELEGRAM WARN] Skipping sendMessage: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is empty.")
        return None
    url = f"https://api.telegram.org/bot{cfg.telegram_bot_token}/sendMessage"
    payload = json.dumps({"chat_id": cfg.telegram_chat_id, "text": message[:4000]}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            parsed = _parse_telegram_response(resp.read(), "sendMessage")
    except urllib.error.HTTPError as err:
        err_body = err.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Telegram sendMessage HTTP {err.code}: {err_body[:500]}") from err
    print(f"    -> [TELEGRAM OK] sendMessage delivered: {_format_telegram_target(parsed)}")
    return parsed


def _upload_telegram_media(
    cfg: StudioConfig,
    *,
    method: str,
    field_name: str,
    video_path: Path,
    caption: str,
) -> dict[str, Any]:
    boundary = f"----AugustHouse{uuid.uuid4().hex}"
    mime = mimetypes.guess_type(video_path.name)[0] or "video/mp4"
    parts: list[bytes] = []

    def _add_field(name: str, value: str) -> None:
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode("utf-8")
        )

    _add_field("chat_id", cfg.telegram_chat_id)
    _add_field("caption", caption[:1000])
    if method == "sendVideo":
        _add_field("supports_streaming", "true")
    parts.append(
        (
            f"--{boundary}\r\n"
            f"Content-Disposition: form-data; name=\"{field_name}\"; filename=\"{video_path.name}\"\r\n"
            f"Content-Type: {mime}\r\n\r\n"
        ).encode("utf-8")
        + video_path.read_bytes()
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)

    url = f"https://api.telegram.org/bot{cfg.telegram_bot_token}/{method}"
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=240) as resp:
            return _parse_telegram_response(resp.read(), method)
    except urllib.error.HTTPError as err:
        err_body = err.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Telegram {method} HTTP {err.code}: {err_body[:500]}") from err


def send_telegram_video(cfg: StudioConfig, video_path: Path, caption: str) -> dict[str, Any] | None:
    """Upload a finished MP4 preview directly to Telegram (<= 50 MB Bot API limit) with sendDocument fallback."""
    if not cfg.telegram_bot_token or not cfg.telegram_chat_id:
        print("    -> [TELEGRAM WARN] Skipping sendVideo: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is empty.")
        return None
    if not video_path.is_file():
        raise FileNotFoundError(f"Telegram video file not found: {video_path}")
    size_mb = video_path.stat().st_size / (1024 * 1024)
    if video_path.stat().st_size > 49 * 1024 * 1024:
        warn_msg = (
            f"Telegram upload skipped for {video_path.name}: {size_mb:.1f} MB exceeds the 50 MB Bot API limit. "
            "Download the clip from the GitHub Actions artifact."
        )
        print(f"    -> [TELEGRAM WARN] {warn_msg}")
        send_telegram_text(cfg, f"{caption[:800]}\n\n[NOTE] {warn_msg}")
        return None

    try:
        parsed = _upload_telegram_media(
            cfg,
            method="sendVideo",
            field_name="video",
            video_path=video_path,
            caption=caption,
        )
        print(f"    -> [TELEGRAM OK] sendVideo ({video_path.name}, {size_mb:.1f} MB): {_format_telegram_target(parsed)}")
        return parsed
    except Exception as video_err:
        print(f"    -> [TELEGRAM WARN] sendVideo failed ({video_err}); retrying via sendDocument...")
        parsed = _upload_telegram_media(
            cfg,
            method="sendDocument",
            field_name="document",
            video_path=video_path,
            caption=caption,
        )
        print(f"    -> [TELEGRAM OK] sendDocument ({video_path.name}, {size_mb:.1f} MB): {_format_telegram_target(parsed)}")
        return parsed
