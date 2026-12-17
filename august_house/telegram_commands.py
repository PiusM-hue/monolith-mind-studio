"""TELEGRAM COMMANDS — Toggle campaigns in config/campaigns.json via Telegram replies."""

from __future__ import annotations

import json
import os
import re
import urllib.request
from pathlib import Path
from typing import Any

CAMPAIGNS_PATH = Path("config/campaigns.json")
OFFSET_PATH = Path("state/telegram_offset.json")


def _tg_request(token: str, method: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = json.dumps(payload).encode("utf-8") if payload else None
    headers = {"Content-Type": "application/json"} if data else {}
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _send_reply(token: str, chat_id: str, text: str) -> None:
    _tg_request(token, "sendMessage", {"chat_id": chat_id, "text": text})


def _load_offset() -> int:
    if not OFFSET_PATH.is_file():
        return 0
    try:
        return int(json.loads(OFFSET_PATH.read_text(encoding="utf-8")).get("last_update_id", 0))
    except Exception:
        return 0


def _save_offset(update_id: int) -> None:
    OFFSET_PATH.parent.mkdir(parents=True, exist_ok=True)
    OFFSET_PATH.write_text(json.dumps({"last_update_id": update_id}, indent=2), encoding="utf-8")


def _set_campaign_enabled(campaign_id: str, enabled: bool) -> tuple[bool, str]:
    if not CAMPAIGNS_PATH.is_file():
        return False, "config/campaigns.json not found."
    data = json.loads(CAMPAIGNS_PATH.read_text(encoding="utf-8"))
    for camp in data.get("campaigns") or []:
        if str(camp.get("id", "")).strip().lower() == campaign_id.lower():
            camp["enabled"] = enabled
            CAMPAIGNS_PATH.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            state_label = "ENABLED" if enabled else "DISABLED"
            return True, f"[{state_label}] {camp.get('name', campaign_id)} (`{campaign_id}`)"
    return False, f"Campaign ID `{campaign_id}` not found. Send /campaigns to list IDs."


def _list_campaigns_text() -> str:
    if not CAMPAIGNS_PATH.is_file():
        return "config/campaigns.json not found."
    data = json.loads(CAMPAIGNS_PATH.read_text(encoding="utf-8"))
    lines = ["Campaigns in config/campaigns.json:"]
    for camp in data.get("campaigns") or []:
        status = "ON" if camp.get("enabled") else "OFF"
        cid = camp.get("id", "")
        cpm = camp.get("cpm_usd", 0)
        lines.append(f"• [{status}] {cid} (${cpm}/1K) — {camp.get('name', '')}")
    lines.append("\nCommands:\n/enable <id>\n/disable <id>\n/campaigns")
    return "\n".join(lines)


def main() -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    allowed_chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not allowed_chat_id:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID")

    last_offset = _load_offset()
    params = {"offset": last_offset + 1, "timeout": 5} if last_offset else {"timeout": 5}
    updates = _tg_request(token, "getUpdates", params).get("result") or []

    newest_id = last_offset
    changed = False

    for upd in updates:
        uid = int(upd.get("update_id", 0))
        if uid > newest_id:
            newest_id = uid

        msg = upd.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id", "")).strip()
        if chat_id != allowed_chat_id:
            continue

        text = str(msg.get("text") or "").strip()
        if not text:
            continue

        if text.lower().startswith("/campaigns"):
            _send_reply(token, allowed_chat_id, _list_campaigns_text())
            continue

        m = re.match(r"^/(enable|disable)\s+([A-Za-z0-9_-]+)$", text, re.IGNORECASE)
        if not m:
            continue

        action, cid = m.group(1).lower(), m.group(2)
        ok, reply = _set_campaign_enabled(cid, enabled=(action == "enable"))
        if ok:
            changed = True
        _send_reply(token, allowed_chat_id, reply)

    if newest_id > last_offset:
        _save_offset(newest_id)

    print(f"Processed {len(updates)} updates. campaigns_changed={changed}")


if __name__ == "__main__":
    main()
