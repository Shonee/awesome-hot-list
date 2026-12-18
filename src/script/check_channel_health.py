#!/usr/bin/env python3
"""Inspect published surface snapshots for chronically degraded channels."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.hotlist.registry import CHANNELS
from src.hotlist.runner import SURFACE_FILENAMES
from src.utils.time_utils import project_now


DEFAULT_FAILURE_THRESHOLD = 5
DEFAULT_STALE_HOURS = 24.0


def _parse_timestamp(value: str) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text[:19], fmt)
        except ValueError:
            continue
    return None


def _load_surface_channels(path: Path) -> Dict[str, dict]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    channels = payload.get("channels", []) if isinstance(payload, dict) else []
    return {
        str(item.get("channelId")): item
        for item in channels
        if isinstance(item, dict) and item.get("channelId")
    }


def inspect_channel_health(
    data_root: str | Path,
    failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
    stale_hours: float = DEFAULT_STALE_HOURS,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Return a structured report of healthy and degraded enabled channels."""
    data_dir = Path(data_root) / "site" / "data"
    reference_now = (now or project_now()).replace(tzinfo=None)
    surface_maps = {
        surface: _load_surface_channels(data_dir / filename)
        for surface, filename in SURFACE_FILENAMES.items()
    }

    degraded: List[dict] = []
    checked = 0
    for channel_id, definition in CHANNELS.items():
        if not definition.enabled_by_default:
            continue
        active_surfaces = [s for s in definition.surfaces if s not in definition.disabled_surfaces]
        if not active_surfaces:
            continue
        checked += 1
        for surface in active_surfaces:
            item = surface_maps.get(surface, {}).get(channel_id)
            if item is None:
                degraded.append({
                    "channelId": channel_id,
                    "name": definition.name,
                    "surface": surface,
                    "status": "missing",
                    "failureCount": 0,
                    "ageHours": None,
                    "fetchedAt": "",
                    "reason": f"missing from {SURFACE_FILENAMES[surface]}",
                })
                continue

            status = str(item.get("status") or "")
            health = item.get("health") if isinstance(item.get("health"), dict) else {}
            failure_count = int(health.get("failureCount") or 0)
            fetched_at = str(item.get("fetchedAt") or "")
            parsed = _parse_timestamp(fetched_at)
            age_hours = (
                round((reference_now - parsed).total_seconds() / 3600.0, 1)
                if parsed is not None
                else None
            )
            error_msg = str(item.get("error") or "").strip()

            reasons = []
            if status == "error":
                reasons.append("status=error")
            if failure_count >= failure_threshold:
                reasons.append(f"failureCount={failure_count}>={failure_threshold}")
            if status == "stale" and age_hours is not None and age_hours > stale_hours:
                reasons.append(f"stale {age_hours}h>{stale_hours:g}h")

            if reasons:
                detail = "; ".join(reasons)
                if error_msg:
                    detail = f"{detail} ({error_msg[:80]})"
                degraded.append({
                    "channelId": channel_id,
                    "name": definition.name,
                    "surface": surface,
                    "status": status or "unknown",
                    "failureCount": failure_count,
                    "ageHours": age_hours,
                    "fetchedAt": fetched_at,
                    "reason": detail,
                })

    return {
        "checkedAt": reference_now.strftime("%Y-%m-%d %H:%M:%S"),
        "checkedChannels": checked,
        "degradedCount": len(degraded),
        "healthy": len(degraded) == 0,
        "degraded": degraded,
    }


def format_markdown(report: Dict[str, Any]) -> str:
    """Format a health inspection report as Markdown."""
    lines = [
        f"巡检时间：{report['checkedAt']}（共检查 {report['checkedChannels']} 个启用渠道）",
        "",
    ]
    if not report["degraded"]:
        lines.append("所有启用渠道均运行正常，未发现持续异常或超时陈旧渠道。")
        return "\n".join(lines)

    lines.extend([
        f"发现 **{report['degradedCount']}** 项渠道异常：",
        "",
        "| 渠道 | 内容面 | 状态 | 连续失败 | 滞后(h) | 最后成功时间 | 原因 |",
        "| --- | --- | --- | ---: | ---: | --- | --- |",
    ])
    for row in report["degraded"]:
        age = f"{row['ageHours']:.1f}" if row["ageHours"] is not None else "-"
        fetched = row["fetchedAt"] or "-"
        lines.append(
            f"| `{row['channelId']}` ({row['name']}) | `{row['surface']}` | `{row['status']}` | "
            f"{row['failureCount']} | {age} | {fetched} | {row['reason']} |"
        )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="检查启用热榜渠道的持续失败与陈旧状态")
    parser.add_argument("--data-root", default=".", help="包含 site/data 的根目录")
    parser.add_argument("--failure-threshold", type=int, default=DEFAULT_FAILURE_THRESHOLD)
    parser.add_argument("--stale-hours", type=float, default=DEFAULT_STALE_HOURS)
    parser.add_argument("--json", action="store_true", help="输出 JSON（含 markdown 字段）")
    parser.add_argument("--exit-nonzero-on-degraded", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    report = inspect_channel_health(
        args.data_root,
        failure_threshold=args.failure_threshold,
        stale_hours=args.stale_hours,
    )
    markdown = format_markdown(report)
    if args.json:
        print(json.dumps({**report, "markdown": markdown}, ensure_ascii=False, indent=2))
    else:
        print(markdown)

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as handle:
            handle.write(f"## 渠道健康巡检\n\n{markdown}\n\n")

    if args.exit_nonzero_on_degraded and not report["healthy"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
