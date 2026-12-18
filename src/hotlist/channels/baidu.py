"""Baidu realtime hot-search adapter with API, HTML, and TodayHot fallbacks."""

import json
import logging
import re

from src.utils.http_utils import get

from ..models import EmptySourceError, HotItem, Ranking
from .common import snapshot
from .tophub import fetch_ranking as fetch_tophub_ranking


SOURCE_URL = "https://top.baidu.com/board?tab=realtime"
API_URL = "https://top.baidu.com/api/board?tab=realtime"
TOPHUB_URL = "https://tophub.today/n/Jb0vmloB1G"
_DATA_PATTERN = re.compile(r"<!--s-data:(.*?)-->", re.DOTALL)
logger = logging.getLogger(__name__)


def _number(value):
    try:
        return int(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _extract_rows(cards) -> list:
    for component in ("rankList", "hotList", "tabTextList"):
        for card in cards or []:
            if not isinstance(card, dict) or card.get("component") != component:
                continue
            content = card.get("content") or []
            if component == "tabTextList" and content and isinstance(content[0], dict) and isinstance(content[0].get("content"), list):
                return content[0]["content"]
            if content:
                return content
    return []


def parse_board_payload(payload: dict) -> list[HotItem]:
    if not isinstance(payload, dict):
        return []
    cards = (payload.get("data") or {}).get("cards") or []
    rows = _extract_rows(cards)
    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = str(row.get("word") or row.get("query") or "").strip()
        url = str(row.get("url") or row.get("rawUrl") or row.get("appUrl") or "").strip()
        if not title or not url:
            continue
        items.append(
            HotItem(
                len(items) + 1,
                title,
                url,
                hot=_number(row.get("hotScore")),
                description=row.get("desc") or "",
                image_url=row.get("img") or "",
            )
        )
        if len(items) >= 50:
            break
    return items


def parse_hot_list(html: str) -> list[HotItem]:
    match = _DATA_PATTERN.search(html or "")
    if not match:
        return []
    try:
        payload = json.loads(match.group(1))
    except json.JSONDecodeError:
        return []
    return parse_board_payload(payload)


def collect() -> "ChannelSnapshot":
    items = []
    provider_name = "百度官方"
    provider_url = SOURCE_URL
    try:
        items = parse_board_payload(get(API_URL, res_type="json", timeout=15, retries=2))
    except Exception as api_error:  # noqa: BLE001 - fall back to HTML page / TodayHot
        logger.warning("百度官方热搜接口请求失败，尝试官方页面: %s", api_error)

    if not items:
        try:
            items = parse_hot_list(get(SOURCE_URL, timeout=15, retries=1))
        except Exception as html_error:  # noqa: BLE001 - fall back to TodayHot
            logger.warning("百度官方页面请求失败，尝试今日热榜: %s", html_error)

    if not items:
        try:
            items = fetch_tophub_ranking(
                TOPHUB_URL,
                allowed_hosts=("baidu.com",),
                limit=50,
                min_items=5,
            )
            provider_name = "今日热榜"
            provider_url = TOPHUB_URL
        except Exception as tophub_error:  # noqa: BLE001 - surface empty/unavailable cleanly
            logger.warning("百度今日热榜降级失败: %s", tophub_error)
            items = []

    if not items:
        raise EmptySourceError("百度官方及今日热榜均未返回有效数据")

    return snapshot(
        "baidu",
        [Ranking("realtime", "实时热搜", items, SOURCE_URL, provider_name, provider_url)],
    )
