# -*- coding: utf-8 -*-
"""Generate the static dashboard and daily report JSON files."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta
import glob
import json
import logging
import os
import re
import sys


PROJECT_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, os.pardir)
)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.hotlist.catalog import CATEGORY_LABELS, CHANNEL_CATEGORIES
from src.hotlist.models import ChannelSnapshot, Ranking, items_from_legacy
from src.hotlist.registry import CHANNEL_ORDER, get_channel, iter_channels
from src.hotlist.report import add_day_comparison as _add_day_comparison
from src.hotlist.report import build_report_from_rows, load_rows
from src.hotlist.runner import merge_latest_snapshot, migrate_surface_files
from src.utils.file_utils import current_date, read_csv, write_json, yesterday_date
from src.utils.time_utils import now_string


logger = logging.getLogger(__name__)
logging.basicConfig(format="%(asctime)s %(levelname)s - %(message)s", level=logging.INFO)


def _channel_config() -> list[dict]:
    configs = []
    for channel in iter_channels():
        category = CHANNEL_CATEGORIES[channel.channel_id]
        configs.append({
            "channelId": channel.channel_id,
            "name": channel.name,
            "short": channel.short_name,
            "color": channel.color,
            "category": category,
            "categoryLabel": CATEGORY_LABELS[category],
            "sourceUrl": channel.homepage,
            "enabledByDefault": channel.enabled_by_default,
            "visibleByDefault": getattr(channel, "visible_by_default", True),
            "includeInReport": getattr(channel, "include_in_report", True),
            "staleAfterHours": getattr(channel, "stale_after_hours", None),
            "surfaces": list(channel.surfaces),
            "disabledSurfaces": list(channel.disabled_surfaces),
        })
    return configs


@contextmanager
def _use_data_root(data_root: str):
    root = os.path.abspath(data_root)
    os.makedirs(root, exist_ok=True)
    previous = os.getcwd()
    os.chdir(root)
    try:
        yield root
    finally:
        os.chdir(previous)


def _write_enabled() -> bool:
    return os.environ.get("HOTLIST_WRITE", "1").strip().lower() not in {
        "0", "false", "no", "off",
    }


def _available_report_dates(reports_dir: str, limit: int = 7) -> list[str]:
    dates = []
    for path in glob.glob(os.path.join(reports_dir, "*.json")):
        name = os.path.splitext(os.path.basename(path))[0]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", name):
            continue
        try:
            datetime.strptime(name, "%Y-%m-%d")
        except ValueError:
            continue
        dates.append(name)
    return sorted(set(dates), reverse=True)[:limit]


def _timestamp(row: dict, fallback: str) -> str:
    """Return the collection timestamp, never an item's publication time."""
    return str(row.get("datetime") or row.get("now_time") or fallback).strip()


def _previous_date(date: str) -> str:
    return (datetime.strptime(date, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")


def _latest_from_rows(date: str, rows_by_channel: dict) -> list:
    """Build channel snapshots from the newest archived slice of each ranking."""
    snapshots = []
    for channel_id in CHANNEL_ORDER:
        rows = rows_by_channel.get(channel_id, [])
        if not rows:
            continue

        slices_by_ranking = {}
        for row in rows:
            name = row.get("type") or "热榜"
            fetched_at = _timestamp(row, date)
            slices_by_ranking.setdefault(name, {}).setdefault(fetched_at, []).append(row)

        rankings = []
        latest_channel_time = ""
        for index, (name, slices) in enumerate(slices_by_ranking.items(), 1):
            latest_time = max(slices)
            latest_channel_time = max(latest_channel_time, latest_time)
            ranking_id = re.sub(r"[^0-9a-z]+", "-", name.lower()).strip("-")
            surface = str(slices[latest_time][0].get("surface") or "hotlist").strip().lower()
            rankings.append(
                Ranking(
                    ranking_id or f"ranking-{index}",
                    name,
                    items_from_legacy(slices[latest_time]),
                    surface=surface,
                )
            )

        definition = get_channel(channel_id)
        snapshots.append(
            ChannelSnapshot(
                channel_id=channel_id,
                channel_name=definition.name,
                source_url=definition.homepage,
                fetched_at=latest_channel_time or date,
                rankings=rankings,
            )
        )
    return snapshots


def _latest_available_rows() -> dict:
    """Read each channel's newest CSV when today's archive is still empty."""
    rows_by_channel = {}
    for channel_id in CHANNEL_ORDER:
        pattern = os.path.join("archived", channel_id, "*", "*", "csv", "*.csv")
        candidates = sorted(glob.glob(pattern))
        rows_by_channel[channel_id] = read_csv(candidates[-1]) if candidates else []
    return rows_by_channel


def _ensure_latest_snapshot(today: str, today_rows: dict, latest_path: str) -> None:
    if os.path.isfile(latest_path):
        return

    fallback_rows = today_rows if any(today_rows.values()) else _latest_available_rows()
    snapshots = _latest_from_rows(today, fallback_rows)
    known_ids = {snapshot.channel_id for snapshot in snapshots}
    for channel_id in CHANNEL_ORDER:
        if channel_id in known_ids:
            continue
        definition = get_channel(channel_id)
        snapshots.append(
            ChannelSnapshot.unavailable(
                channel_id,
                definition.name,
                definition.homepage,
                now_string(),
                "unavailable",
                "not collected yet",
            )
        )
    merge_latest_snapshot(snapshots, latest_path, channel_order=CHANNEL_ORDER)


def main(data_root: str = PROJECT_ROOT) -> None:
    with _use_data_root(data_root):
        today = current_date()
        previous = yesterday_date()
        previous_baseline = _previous_date(previous)
        logger.info("生成正式站点：今日 %s，历史 %s", today, previous)

        report_dates = (today, previous, previous_baseline)
        rows_by_date = {date: load_rows(date) for date in report_dates}
        base_reports = {
            date: build_report_from_rows(date, rows_by_date[date])
            for date in report_dates
        }
        today_rows = rows_by_date[today]
        today_report = _add_day_comparison(base_reports[today], base_reports[previous])
        previous_report = _add_day_comparison(base_reports[previous], base_reports[previous_baseline])
        if not _write_enabled():
            logger.info("当前为调试模式（HOTLIST_WRITE=0），只分析不落盘")
            return

        reports_dir = os.path.join("site", "data", "reports")
        write_json(today_report, os.path.join(reports_dir, "today.json"), indent=None, atomic=True)
        write_json(previous_report, os.path.join(reports_dir, "previous.json"), indent=None, atomic=True)
        write_json(previous_report, os.path.join(reports_dir, f"{previous}.json"), indent=None, atomic=True)
        report_dates = _available_report_dates(reports_dir)
        write_json(
            {
                "schemaVersion": 1,
                "generatedAt": now_string(),
                "dates": report_dates,
                "reports": [
                    {"date": date, "path": f"./data/reports/{date}.json"}
                    for date in report_dates
                ],
            },
            os.path.join(reports_dir, "index.json"),
            atomic=True,
        )

        latest_path = os.path.join("site", "data", "latest.json")
        _ensure_latest_snapshot(today, today_rows, latest_path)
        migrate_surface_files(latest_path)

        template_path = os.path.join(PROJECT_ROOT, "src", "template", "site.html")
        output_path = os.path.join("site", "index.html")
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        with open(template_path, "r", encoding="utf-8") as file:
            template = file.read()
        rendered = template.replace(
            "__HOTLIST_CHANNEL_CONFIG__",
            json.dumps(_channel_config(), ensure_ascii=False, indent=2),
        )
        with open(output_path, "w", encoding="utf-8") as file:
            file.write(rendered)
        logger.info(
            "站点已生成：%s（今日 %d 条去重热点，昨日 %d 条）",
            os.path.abspath(output_path),
            today_report["metrics"]["deduplicated"],
            previous_report["metrics"]["deduplicated"],
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="生成热榜静态页面和日报")
    parser.add_argument(
        "--data-root",
        default=os.environ.get("HOTLIST_DATA_ROOT", PROJECT_ROOT),
        help="归档和 site 产物根目录；CI 使用独立的 data-pages 工作区",
    )
    return parser


if __name__ == "__main__":
    main(build_parser().parse_args().data_root)
