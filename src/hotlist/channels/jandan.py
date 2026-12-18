"""Jandan 4-hour hot ranking, mostly image posts with a pinned hot comment."""

import logging

from bs4 import BeautifulSoup

from src.utils.http_utils import get

from ..models import HotItem, Ranking
from .common import clean_html, snapshot, unavailable


API_URL = "https://jandan.net/api/top/4hr"
TOP_PAGE_URL = "https://jandan.net/top"
SOURCE_URL = "https://jandan.net/top#tab=4hr"
TOPIC_PREFIX = "https://jandan.net/t/"
ITEM_LIMIT = 50
HEADERS = {
    "Referer": TOP_PAGE_URL,
    "Accept": "application/json, text/plain, */*",
}
logger = logging.getLogger(__name__)


def _title(value) -> str:
    # Posts and hot comments carry their own line breaks; cards want one line.
    return " ".join(clean_html(value).split())


def parse_rank(payload: dict) -> list[HotItem]:
    if not isinstance(payload, dict) or payload.get("code") != 0:
        raise RuntimeError(f"jandan returned an unusable payload: {str(payload)[:120]}")

    candidates = []
    seen = set()
    for row in payload.get("data") or []:
        if not isinstance(row, dict):
            continue
        item_id = str(row.get("id") or "").strip()
        title = _title(row.get("content"))
        if not title:
            hot_tucao = row.get("hot_tucao")
            title = _title(hot_tucao.get("content")) if isinstance(hot_tucao, dict) else ""
        if not title or item_id in seen:
            continue
        seen.add(item_id)
        candidates.append((row, title))

    # The endpoint returns the newest posts first, unlike the other /top tabs.
    candidates.sort(key=lambda pair: -int(pair[0].get("vote_positive") or 0))
    return [
        HotItem(
            rank,
            title,
            f"{TOPIC_PREFIX}{row.get('id')}",
            hot=row.get("vote_positive"),
            published_at=str(row.get("date_gmt") or ""),
        )
        for rank, (row, title) in enumerate(candidates[:ITEM_LIMIT], 1)
    ]


def parse_top_page(html: str) -> list[HotItem]:
    """Fallback HTML parser for https://jandan.net/top when the JSON API flakes."""
    soup = BeautifulSoup(html or "", "html.parser")
    items = []
    seen = set()
    for meta in soup.select(".comment-meta"):
        num_link = meta.select_one("a.comment-num[href*='/t/']")
        if not num_link:
            continue
        href = str(num_link.get("href") or "").strip()
        topic_id = href.rstrip("/").rsplit("/", 1)[-1]
        if not topic_id or topic_id in seen:
            continue

        container = meta.parent
        content_node = container.select_one(".comment-content") if container else None
        text = ""
        if content_node is not None:
            clone = BeautifulSoup(str(content_node), "html.parser")
            for noisy in clone.select("a.img-link, .img-container"):
                noisy.decompose()
            text = " ".join(clone.get_text(" ", strip=True).split())
        if not text and container is not None:
            tucao_node = container.select_one(".tucao-content")
            if tucao_node is not None:
                text = " ".join(tucao_node.get_text(" ", strip=True).split())
        if not text:
            continue

        seen.add(topic_id)
        items.append(
            HotItem(
                len(items) + 1,
                text,
                f"{TOPIC_PREFIX}{topic_id}",
            )
        )
        if len(items) >= ITEM_LIMIT:
            break
    return items


def collect() -> "ChannelSnapshot":
    items = []
    try:
        items = parse_rank(get(API_URL, res_type="json", headers=HEADERS, timeout=15, retries=2))
    except Exception as api_error:  # noqa: BLE001 - fall back to HTML page
        logger.warning("煎蛋 4 小时热门 API 请求失败，尝试网页兜底: %s", api_error)

    if not items:
        try:
            html = get(TOP_PAGE_URL, headers={"Referer": "https://jandan.net/"}, timeout=15, retries=1)
            if isinstance(html, str):
                items = parse_top_page(html)
        except Exception as html_error:  # noqa: BLE001 - return disabled snapshot cleanly
            logger.warning("煎蛋网页兜底请求失败: %s", html_error)

    if not items:
        return unavailable("jandan", "煎蛋 4 小时热门未返回有效数据")
    return snapshot(
        "jandan",
        [Ranking("4hr", "4小时热门", items, SOURCE_URL, "煎蛋官方", SOURCE_URL)],
    )
