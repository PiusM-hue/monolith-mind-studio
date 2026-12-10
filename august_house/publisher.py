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
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_buffer_channels(api_key: str) -> list[dict[str, Any]]:
    """Return all active connected channels (id, name, service, organizationId) for the Buffer account."""
    acct = _buffer_graphql(api_key, "{ account { organizations { id name } } }")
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
    with urllib.request.urlopen(init_req, timeout=30) as resp:
        upload_url = resp.headers.get("Location", "")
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
        with urllib.request.urlopen(patch_req, timeout=240) as resp:
            new_off = resp.headers.get("Upload-Offset")
            offset = int(new_off) if new_off and new_off.isdigit() else (offset + len(chunk))
            body_text = resp.read().decode("utf-8", errors="replace").strip()
            if body_text:
                final_body = body_text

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
        }

    # Resolve target channels (explicit BUFFER_CHANNEL_IDS or all active channels in this Buffer account)
    live_channels = fetch_buffer_channels(cfg.buffer_api_key)
    service_by_id = {str(ch["id"]): str(ch.get("service", "")).lower() for ch in live_channels}
    org_by_id = {str(ch["id"]): str(ch.get("organizationId", "")) for ch in live_channels}
    target_ids = list(cfg.buffer_channel_ids) if cfg.buffer_channel_ids else list(service_by_id.keys())
    if not target_ids:
        return {
            "status": "NO_CHANNELS_CONNECTED",
            "scheduled_utc": scheduled_utc.isoformat(),
            "channels": [],
            "mp4": str(mp4_path),
            "youtube_title": clip.youtube_title,
            "caption": tiktok_text,
        }

    org_id = next((org_by_id[cid] for cid in target_ids if org_by_id.get(cid)), "")
    if not org_id and live_channels:
        org_id = str(live_channels[0].get("organizationId", ""))
    if not org_id:
        raise RuntimeError("Could not resolve Buffer organizationId for video upload.")

    asset_id = _buffer_tus_upload(cfg.buffer_api_key, org_id, mp4_path)
    results: list[dict[str, Any]] = []
    mutation = """
    mutation CreatePost($input: CreatePostInput!) {
      createPost(input: $input) {
        __typename
        ... on PostActionSuccess { post { id status } }
        ... on InvalidInputError { message }
        ... on UnexpectedError { message }
      }
    }
    """
    any_ok = False
    for channel_id in target_ids:
        service = service_by_id.get(channel_id, "")
        text_for_channel = fb_text if service == "facebook" else tiktok_text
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
            cp = (resp_data.get("data") or {}).get("createPost") or {}
            if cp.get("__typename") == "PostActionSuccess":
                any_ok = True
            else:
                print(f"    -> [BUFFER WARN] channel={channel_id} ({service}): {resp_data}")
            results.append({"channel_id": channel_id, "service": service, "response": resp_data})
        except urllib.error.HTTPError as err:
            err_body = err.read().decode("utf-8", errors="replace")
            results.append({"channel_id": channel_id, "service": service, "error": f"HTTP {err.code}: {err_body[:300]}"})

    return {
        "status": "SCHEDULED_BUFFER" if any_ok else "BUFFER_ERROR",
        "scheduled_utc": scheduled_utc.isoformat(),
        "asset_id": asset_id,
        "results": results,
    }


def send_telegram_text(cfg: StudioConfig, message: str) -> None:
    if not cfg.telegram_bot_token or not cfg.telegram_chat_id:
        return
    url = f"https://api.telegram.org/bot{cfg.telegram_bot_token}/sendMessage"
    payload = json.dumps({"chat_id": cfg.telegram_chat_id, "text": message[:4000]}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=15):
        pass


def send_telegram_video(cfg: StudioConfig, video_path: Path, caption: str) -> None:
    """Upload a finished MP4 preview directly to Telegram (<= 50 MB Bot API limit)."""
    if not cfg.telegram_bot_token or not cfg.telegram_chat_id:
        return
    if not video_path.is_file() or video_path.stat().st_size > 49 * 1024 * 1024:
        return

    boundary = f"----AugustHouse{uuid.uuid4().hex}"
    mime = mimetypes.guess_type(video_path.name)[0] or "video/mp4"
    parts: list[bytes] = []

    def _add_field(name: str, value: str) -> None:
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode("utf-8")
        )

    _add_field("chat_id", cfg.telegram_chat_id)
    _add_field("caption", caption[:1000])
    parts.append(
        (
            f"--{boundary}\r\n"
            f"Content-Disposition: form-data; name=\"video\"; filename=\"{video_path.name}\"\r\n"
            f"Content-Type: {mime}\r\n\r\n"
        ).encode("utf-8")
        + video_path.read_bytes()
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)

    url = f"https://api.telegram.org/bot{cfg.telegram_bot_token}/sendVideo"
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=240):
        pass
