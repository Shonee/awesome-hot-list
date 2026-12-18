"""Hacker News adapter preferring the single-request Algolia API with Firebase fallback."""

from datetime import datetime, timezone
import logging

from src.utils.http_utils import get

from ..models import HotItem, Ranking
from .common import snapshot


SOURCE_URL = "https://news.ycombinator.com/"
ALGOLIA_URL = "https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=25"
TOP_STORIES_URL = "https://hacker-news.firebaseio.com/v0/topstories.json"
ITEM_URL = "https://hacker-news.firebaseio.com/v0/item/{story_id}.json"
DETAIL_LIMIT = 25
OUTPUT_LIMIT = 20
logger = logging.getLogger(__name__)


def parse_algolia_hits(payload: dict) -> list[HotItem]:
    if not isinstance(payload, dict):
        return []
    items = []
    for row in payload.get("hits") or []:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or "").strip()
        story_id = str(row.get("objectID") or "").strip()
        if not title or not story_id:
            continue
        published = ""
        created_at_i = row.get("created_at_i")
        if isinstance(created_at_i, (int, float)):
            published = datetime.fromtimestamp(created_at_i, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        items.append(
            HotItem(
                len(items) + 1,
                title,
                row.get("url") or f"https://news.ycombinator.com/item?id={story_id}",
                hot=row.get("points"),
                description=f"{row.get('num_comments') or 0} comments",
                published_at=published,
            )
        )
        if len(items) >= OUTPUT_LIMIT:
            break
    return items


def parse_story(row: dict, rank: int):
    if not isinstance(row, dict) or row.get("type") != "story" or row.get("deleted") or row.get("dead"):
        return None
    title = str(row.get("title") or "").strip()
    story_id = row.get("id")
    if not title or not story_id:
        return None
    published = ""
    if isinstance(row.get("time"), (int, float)):
        published = datetime.fromtimestamp(row["time"], timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    return HotItem(
        rank,
        title,
        row.get("url") or f"https://news.ycombinator.com/item?id={story_id}",
        hot=row.get("score"),
        description=f"{row.get('descendants', 0)} comments",
        published_at=published,
    )


def _collect_firebase() -> tuple[list[HotItem], int]:
    story_ids = get(TOP_STORIES_URL, res_type="json", timeout=20, retries=2)
    items = []
    failed_details = 0
    for story_id in list(story_ids or [])[:DETAIL_LIMIT]:
        try:
            row = get(ITEM_URL.format(story_id=story_id), res_type="json", timeout=12, retries=1)
        except Exception as exc:  # noqa: BLE001 - one missing story must not drop the ranking
            failed_details += 1
            logger.warning("Hacker News 条目请求失败: id=%s: %s", story_id, exc)
            continue
        item = parse_story(row, len(items) + 1)
        if item:
            items.append(item)
        if len(items) >= OUTPUT_LIMIT:
            break
    return items, failed_details


def collect() -> "ChannelSnapshot":
    try:
        algolia_items = parse_algolia_hits(get(ALGOLIA_URL, res_type="json", timeout=15, retries=2))
    except Exception as exc:  # noqa: BLE001 - fall back to official Firebase API
        logger.warning("Hacker News Algolia API 请求失败，回退官方 Firebase API: %s", exc)
        algolia_items = []

    if algolia_items:
        return snapshot(
            "hackernews",
            [Ranking("top", "Top Stories", algolia_items, SOURCE_URL, "Hacker News Algolia API", ALGOLIA_URL)],
        )

    items, failed_details = _collect_firebase()
    result = snapshot(
        "hackernews",
        [Ranking("top", "Top Stories", items, SOURCE_URL, "Hacker News 官方 API", TOP_STORIES_URL)],
    )
    if failed_details:
        result.warnings.append(f"{failed_details} 个 Hacker News 条目请求失败")
    return result
