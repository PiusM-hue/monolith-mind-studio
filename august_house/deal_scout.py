"""DEAL SCOUT — Daily Content Rewards Discovery & Budget Watchdog."""

from __future__ import annotations

import html
import json
import os
import re
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CAMPAIGNS_PATH = Path("config/campaigns.json")
STATE_PATH = Path("state/deal_scout_state.json")
DISCOVER_URL = "https://contentrewards.com/c/discover/clipping"
MIN_CPM_USD = float(os.environ.get("DEAL_SCOUT_MIN_CPM", "1.50"))
LOW_BUDGET_PCT = float(os.environ.get("DEAL_SCOUT_LOW_BUDGET_PCT", "20.0"))
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def _fetch_html(url: str, timeout: int = 25) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _send_telegram(token: str, chat_id: str, text: str, parse_mode: str = "HTML") -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload_dict: dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": True,
    }
    if parse_mode:
        payload_dict["parse_mode"] = parse_mode
    payload = json.dumps(payload_dict).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        resp.read()


def _slugify(name: str, fallback_id: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    slug = re.sub(r"_+", "_", slug)[:36]
    return slug or f"camp_{fallback_id[:8]}"


def _parse_money(raw: str) -> float:
    cleaned = raw.replace("$", "").replace(",", "").strip().upper()
    mult = 1.0
    if cleaned.endswith("K"):
        mult = 1000.0
        cleaned = cleaned[:-1]
    elif cleaned.endswith("M"):
        mult = 1_000_000.0
        cleaned = cleaned[:-1]
    try:
        return float(cleaned) * mult
    except ValueError:
        return 0.0


def _load_state() -> dict[str, Any]:
    if not STATE_PATH.is_file():
        return {"seen_urls": [], "last_run_utc": ""}
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("seen_urls", [])
            return data
    except Exception:
        pass
    return {"seen_urls": [], "last_run_utc": ""}


def _save_state(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    state["seen_urls"] = list(dict.fromkeys(state.get("seen_urls") or []))[-500:]
    state["last_run_utc"] = datetime.now(timezone.utc).isoformat()
    STATE_PATH.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def _extract_budget_from_campaign_page(url: str) -> tuple[float | None, float | None, str]:
    """Return (remaining_usd, total_usd, status_text) from a Content Rewards campaign page."""
    try:
        page_html = _fetch_html(url)
    except Exception as err:
        return None, None, f"fetch error: {err}"

    m_left = re.search(
        r"\$([0-9,.]+[KMkm]?)\s+of\s+\$([0-9,.]+[KMkm]?)\s+(?:budget\s+)?left",
        page_html,
        re.IGNORECASE,
    )
    if m_left:
        rem = _parse_money(m_left.group(1))
        tot = _parse_money(m_left.group(2))
        status = "Accepting clips" if "accepting clips" in page_html.lower() else "Check page"
        return rem, tot, status

    m_spent = re.search(r"\$([0-9,.]+[KMkm]?)\s*/\s*\$([0-9,.]+[KMkm]?)", page_html)
    if m_spent:
        spent = _parse_money(m_spent.group(1))
        tot = _parse_money(m_spent.group(2))
        rem = max(0.0, tot - spent) if tot > 0 else 0.0
        status = "Accepting clips" if "accepting clips" in page_html.lower() else "Check page"
        return rem, tot, status

    return None, None, "Budget not parsed"


def _discover_new_deals() -> list[dict[str, Any]]:
    """Scrape active clipping campaign links & rough CPMs from Content Rewards Discover."""
    deals: list[dict[str, Any]] = []
    try:
        page_html = _fetch_html(DISCOVER_URL)
    except Exception as err:
        print(f"[DEAL SCOUT WARN] Could not fetch {DISCOVER_URL}: {err}")
        return deals

    uuids = list(
        dict.fromkeys(
            re.findall(
                r"/c/campaigns/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
                page_html,
                re.IGNORECASE,
            )
        )
    )
    print(f"[DEAL SCOUT] Found {len(uuids)} campaign links on Discover page.")

    for uuid in uuids[:40]:
        url = f"https://contentrewards.com/c/campaigns/{uuid}"
        try:
            page = _fetch_html(url, timeout=15)
        except Exception:
            continue

        if "youtube" not in page.lower():
            continue

        title_m = re.search(r"<title[^>]*>(.*?)</title>", page, re.IGNORECASE | re.DOTALL)
        raw_title = re.sub(r"\s+", " ", title_m.group(1)).strip() if title_m else f"Campaign {uuid[:8]}"
        name = raw_title.split(" - Content Rewards")[0].split("|")[0].strip()

        cpm_m = re.search(r"\$([0-9]+(?:\.[0-9]{1,2})?)\s*(?:/|per)\s*1[,.]?000?\s*k?", page, re.IGNORECASE)
        cpm = float(cpm_m.group(1)) if cpm_m else 0.0
        if cpm < MIN_CPM_USD:
            continue

        rem, tot, _status = _extract_budget_from_campaign_page(url)
        deals.append(
            {
                "uuid": uuid,
                "name": name[:80],
                "url": url,
                "cpm_usd": cpm,
                "remaining_usd": rem,
                "total_usd": tot,
            }
        )

    deals.sort(key=lambda d: d["cpm_usd"], reverse=True)
    return deals


def main() -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID")

    if not CAMPAIGNS_PATH.is_file():
        raise RuntimeError("config/campaigns.json not found.")

    cfg = json.loads(CAMPAIGNS_PATH.read_text(encoding="utf-8"))
    campaigns: list[dict[str, Any]] = list(cfg.get("campaigns") or [])
    known_urls = {str(c.get("submit_url") or "").strip().lower() for c in campaigns}
    known_ids = {str(c.get("id") or "").strip().lower() for c in campaigns}

    state = _load_state()
    seen_urls = set(state.get("seen_urls") or [])

    # 1. Check budgets for already-configured campaigns
    budget_lines: list[str] = []
    for camp in campaigns:
        label = "ACTIVE" if camp.get("enabled") else "STANDBY"
        name = html.escape(str(camp.get("name") or camp.get("id")))
        submit_url = str(camp.get("submit_url") or "").strip()
        if not submit_url:
            continue
        rem, tot, status = _extract_budget_from_campaign_page(submit_url)
        if rem is not None and tot and tot > 0:
            pct = (rem / tot) * 100.0
            warn = " ⚠️ LOW" if pct < LOW_BUDGET_PCT else ""
            budget_lines.append(
                f"• [{label}] {name}: ${rem:,.2f} / ${tot:,.2f} left ({pct:.1f}%){warn} — {html.escape(status)}"
            )
        else:
            budget_lines.append(f"• [{label}] {name}: {html.escape(status)}")

    # 2. Discover new high-CPM YouTube clipping campaigns
    discovered = _discover_new_deals()
    new_deals: list[dict[str, Any]] = []
    campaigns_modified = False

    for deal in discovered:
        d_url = deal["url"].lower()
        if d_url in known_urls or d_url in seen_urls:
            continue

        cid = _slugify(deal["name"], deal["uuid"])
        if cid in known_ids:
            cid = f"{cid}_{deal['uuid'][:4]}"

        campaigns.append(
            {
                "id": cid,
                "name": deal["name"],
                "enabled": False,
                "daily_slots": 1,
                "cpm_usd": deal["cpm_usd"],
                "pillar": "wealth_mindset",
                "source_channel": "",
                "min_duration_seconds": 180,
                "max_duration_seconds": 14400,
                "lookback_videos": 20,
                "title_must_include": [],
                "mandatory_description_footer": "",
                "required_hashtags": [],
                "submit_url": deal["url"],
                "submit_window_minutes": 30,
                "burn_watermark": True,
                "notes": f"Auto-discovered on {datetime.now(timezone.utc).strftime('%Y-%m-%d')}. Add source_channel & rules after joining, then send /enable {cid}.",
            }
        )
        known_urls.add(d_url)
        known_ids.add(cid)
        seen_urls.add(d_url)
        deal["id"] = cid
        new_deals.append(deal)
        campaigns_modified = True

    if campaigns_modified:
        cfg["campaigns"] = campaigns
        CAMPAIGNS_PATH.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")

    state["seen_urls"] = list(seen_urls)
    _save_state(state)

    # 3. Send daily summary message first
    summary_lines = [
        "<b>[Monolith Mind] Daily Deal Scout Report</b>",
        "",
        "<b>CONFIGURED CAMPAIGN BUDGETS:</b>",
    ]
    summary_lines.extend(budget_lines if budget_lines else ["• No configured campaigns found."])
    summary_lines.append("")
    if new_deals:
        summary_lines.append(
            f"<b>{len(new_deals)} new YouTube deal(s) (&gt;= ${MIN_CPM_USD:.2f}/1K)</b> sent below — tap any command box to copy."
        )
    else:
        summary_lines.append(f"No brand-new deals above ${MIN_CPM_USD:.2f}/1K today.")

    summary_msg = "\n".join(summary_lines)
    print(summary_msg)
    _send_telegram(token, chat_id, summary_msg, parse_mode="HTML")

    # 4. Send each new deal as its own message with a tap-to-copy <code> command
    for d in new_deals[:8]:
        rem_txt = (
            f"${d['remaining_usd']:,.0f} / ${d['total_usd']:,.0f}"
            if d.get("remaining_usd") is not None and d.get("total_usd")
            else "Check page"
        )
        deal_msg = (
            f"<b>{html.escape(d['name'])}</b>\n"
            f"YouTube: ${d['cpm_usd']:.2f}/1K | Left: {rem_txt}\n"
            f"{html.escape(d['url'])}\n\n"
            f"Tap to copy after joining:\n"
            f"<code>/enable {html.escape(d['id'])}</code>"
        )
        _send_telegram(token, chat_id, deal_msg, parse_mode="HTML")


if __name__ == "__main__":
    main()
