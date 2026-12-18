"""Collector runner and static latest.json writer."""

import concurrent.futures
import json
import os
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional

from src.utils.file_utils import write_json
from src.utils.http_utils import DomainCooldownError
from src.utils.time_utils import now_string, project_now

from .models import ChannelSnapshot, EmptySourceError
from .registry import (
    CHANNEL_ORDER,
    CHANNELS,
    RETIRED_CHANNEL_IDS,
    RETIRED_RANKING_IDS,
    ChannelDefinition,
)


SURFACES = ("hotlist", "live", "digest", "authority")
SURFACE_FILENAMES = {
    "hotlist": "latest.json",
    "live": "live.json",
    "digest": "digest.json",
    "authority": "authority.json",
}


def surface_data_path(latest_path, surface: str) -> Path:
    """Return the sibling data file for a ranking surface."""
    if surface not in SURFACE_FILENAMES:
        raise ValueError(f"unsupported ranking surface: {surface}")
    return Path(latest_path).with_name(SURFACE_FILENAMES[surface])


class RunDeadlineExceeded(RuntimeError):
    """The batch spent its allotted seconds; later channels stay untouched."""


def _collect_deadline() -> Optional[float]:
    """Absolute monotonic deadline for one collection batch, or None when unset."""
    raw = os.environ.get("HOTLIST_COLLECT_BUDGET_SECONDS", "").strip()
    if not raw:
        return None
    try:
        budget = float(raw)
    except ValueError:
        return None
    if budget <= 0:
        return None
    return time.monotonic() + budget


DEFAULT_COLLECT_WORKERS = 4
MAX_COLLECT_WORKERS = 8


def _collect_workers() -> int:
    raw = os.environ.get("HOTLIST_COLLECT_WORKERS", "").strip()
    if not raw:
        return DEFAULT_COLLECT_WORKERS
    try:
        workers = int(raw)
    except ValueError:
        return DEFAULT_COLLECT_WORKERS
    return max(1, min(MAX_COLLECT_WORKERS, workers))


def _collect_one(
    channel_id: str,
    definition: ChannelDefinition,
    use_registered_collectors: bool,
    surface: str,
    deadline: Optional[float],
) -> ChannelSnapshot:
    started = time.monotonic()
    try:
        if deadline is not None and started >= deadline:
            raise RunDeadlineExceeded("collection budget exhausted before this channel")
        if definition.collector is None:
            raise RuntimeError("collector is not implemented")
        if surface and use_registered_collectors:
            from .channels import collect_channel

            snapshot = collect_channel(channel_id, surface=surface)
        else:
            snapshot = definition.collector()
        if snapshot.channel_id != channel_id:
            raise ValueError(
                f"collector returned channel {snapshot.channel_id!r}, expected {channel_id!r}"
            )
        undeclared = sorted({ranking.surface for ranking in snapshot.rankings} - set(definition.surfaces))
        if undeclared:
            raise ValueError(
                f"collector returned undeclared ranking surface(s): {', '.join(undeclared)}"
            )
        snapshot.health = {
            **snapshot.health,
            "durationMs": round((time.monotonic() - started) * 1000, 1),
            "itemCount": sum(len(ranking.items) for ranking in snapshot.rankings),
            "provider": ",".join(sorted({ranking.provider_name for ranking in snapshot.rankings if ranking.provider_name})),
        }
        return snapshot
    except Exception as exc:  # noqa: BLE001 - a single source must not abort the batch
        duration = round((time.monotonic() - started) * 1000, 1)
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status == 429:
            error_type = "rate_limited"
        elif status == 403:
            error_type = "forbidden"
        elif status and status >= 500:
            error_type = "upstream_server"
        elif isinstance(exc, (DomainCooldownError, RunDeadlineExceeded)):
            error_type = "rate_limited" if isinstance(exc, DomainCooldownError) else "deadline"
        elif isinstance(exc, TimeoutError) or exc.__class__.__name__ in {"Timeout", "ConnectTimeout", "ReadTimeout"}:
            error_type = "timeout"
        elif isinstance(exc, EmptySourceError):
            error_type = "empty_response"
        elif isinstance(exc, ValueError):
            error_type = "parse_error"
        else:
            error_type = "request_error"
        return ChannelSnapshot.unavailable(
            channel_id=channel_id,
            channel_name=definition.name,
            source_url=definition.homepage,
            fetched_at=now_string(),
            status="error",
            error=str(exc),
            health={"durationMs": duration, "itemCount": 0, "errorType": error_type},
        )


def collect_channels(
    channel_ids: Iterable[str],
    definitions: Optional[Mapping[str, ChannelDefinition]] = None,
    surface: str = "",
) -> List[ChannelSnapshot]:
    use_registered_collectors = definitions is None
    definitions = definitions or CHANNELS
    deadline = _collect_deadline()
    active_ids = []
    for channel_id in channel_ids:
        definition = definitions[channel_id]
        if surface in definition.disabled_surfaces or (
            not surface and set(definition.surfaces).issubset(definition.disabled_surfaces)
        ):
            continue
        active_ids.append(channel_id)

    if not active_ids:
        return []

    workers = min(_collect_workers(), len(active_ids))
    if workers <= 1:
        return [
            _collect_one(channel_id, definitions[channel_id], use_registered_collectors, surface, deadline)
            for channel_id in active_ids
        ]

    results: Dict[str, ChannelSnapshot] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        future_map = {
            executor.submit(
                _collect_one,
                channel_id,
                definitions[channel_id],
                use_registered_collectors,
                surface,
                deadline,
            ): channel_id
            for channel_id in active_ids
        }
        for future in concurrent.futures.as_completed(future_map):
            channel_id = future_map[future]
            results[channel_id] = future.result()
    return [results[channel_id] for channel_id in active_ids]


def _load_latest(path: str) -> Dict[str, dict]:
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as file:
            payload = json.load(file)
    except (OSError, json.JSONDecodeError):
        return {}
    channels = payload.get("channels", []) if isinstance(payload, dict) else []
    return {
        item.get("channelId"): item
        for item in channels
        if isinstance(item, dict) and item.get("channelId")
    }


def _load_all_surfaces(latest_path) -> Dict[str, dict]:
    merged = {}
    for surface in SURFACES:
        for channel_id, item in _load_latest(os.fspath(surface_data_path(latest_path, surface))).items():
            previous = merged.get(channel_id)
            if previous is None or str(item.get("fetchedAt") or "") > str(previous.get("fetchedAt") or ""):
                merged[channel_id] = item
    return merged


def _latest_surface_snapshots(latest_path) -> Dict[tuple, dict]:
    """Load the newest snapshot independently for each channel/content surface."""
    merged = {}
    for surface in SURFACES:
        for channel_id, item in _load_latest(os.fspath(surface_data_path(latest_path, surface))).items():
            key = (channel_id, surface)
            previous = merged.get(key)
            if previous is None or str(item.get("fetchedAt") or "") > str(previous.get("fetchedAt") or ""):
                merged[key] = item
    return merged


def due_channel_ids(
    channel_ids: Iterable[str],
    latest_path: str,
    definitions: Optional[Mapping[str, ChannelDefinition]] = None,
    now: Optional[datetime] = None,
) -> List[str]:
    """Return channels whose configured interval has elapsed.

    ``fetchedAt`` is intentionally used instead of ``checkedAt``. A failed
    request must remain eligible for the next scheduled attempt rather than
    postponing retries for another full interval.
    """
    definitions = definitions or CHANNELS
    latest = _latest_surface_snapshots(latest_path)
    now = now or project_now().replace(tzinfo=None)
    due = []
    for channel_id in channel_ids:
        # A channel may have independent schedules for hotlist/live/etc.
        declared = definitions[channel_id].surfaces
        previous = latest.get((channel_id, "hotlist"))
        if previous is None:
            previous = max(
                (latest.get((channel_id, surface), {}) for surface in declared),
                key=lambda item: str(item.get("fetchedAt") or ""),
                default={},
            )
        if previous.get("status") and previous.get("status") != "ok" and not any(
            ranking.get("items")
            for ranking in previous.get("rankings", [])
            if isinstance(ranking, dict)
        ):
            due.append(channel_id)
            continue
        fetched_at = previous.get("fetchedAt", "")
        try:
            fetched = datetime.strptime(fetched_at, "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            due.append(channel_id)
            continue
        interval = timedelta(minutes=max(1, definitions[channel_id].frequency_minutes))
        if now - fetched >= interval:
            due.append(channel_id)
    return due


def _compact_item_dict(item: dict, keep_published_at: bool) -> dict:
    if not isinstance(item, dict):
        return item
    compacted = {
        "rank": item.get("rank"),
        "title": item.get("title", ""),
        "url": item.get("url", ""),
    }
    hot = item.get("hot")
    if hot is not None and hot != "":
        compacted["hot"] = hot
    published_at = item.get("publishedAt")
    if keep_published_at and published_at:
        compacted["publishedAt"] = published_at
    return compacted


def _compact_channel_dict(channel: dict) -> dict:
    rankings = []
    for ranking in channel.get("rankings", []):
        if not isinstance(ranking, dict):
            continue
        updated_ranking = dict(ranking)
        keep_published_at = str(ranking.get("surface") or "hotlist").strip().lower() == "live"
        updated_ranking["items"] = [
            _compact_item_dict(item, keep_published_at=keep_published_at)
            for item in ranking.get("items", [])
        ]
        rankings.append(updated_ranking)
    updated_channel = dict(channel)
    updated_channel["rankings"] = rankings
    return updated_channel


def merge_latest_snapshot(
    snapshots: Iterable[ChannelSnapshot],
    output_path: str,
    channel_order=CHANNEL_ORDER,
    preserve_existing_rankings: bool = False,
    surface: str = "",
) -> dict:
    merged = _load_latest(output_path)
    if surface:
        for channel_id, item in list(merged.items()):
            rankings = [
                ranking
                for ranking in item.get("rankings", [])
                if str(ranking.get("surface") or "hotlist").strip().lower() == surface
            ]
            if not rankings:
                merged.pop(channel_id, None)
                continue
            item = dict(item)
            item["rankings"] = rankings
            merged[channel_id] = item
    snapshots = list(snapshots)
    incoming_ids = {snapshot.channel_id for snapshot in snapshots}
    for channel_id in RETIRED_CHANNEL_IDS:
        merged.pop(channel_id, None)
    for channel_id in list(merged):
        definition = CHANNELS.get(channel_id)
        if definition is not None and not definition.enabled_by_default and channel_id not in incoming_ids:
            merged.pop(channel_id, None)
    if "ithome" in merged and not any(
        ranking.get("id") == "daily" for ranking in merged["ithome"].get("rankings", [])
        if isinstance(ranking, dict)
    ):
        merged.pop("ithome")
    for channel_id, ranking_ids in RETIRED_RANKING_IDS.items():
        if channel_id not in merged:
            continue
        retired = set(ranking_ids)
        merged[channel_id]["rankings"] = [
            ranking
            for ranking in merged[channel_id].get("rankings", [])
            if ranking.get("id") not in retired
        ]
    for snapshot in snapshots:
        if snapshot.channel_id in RETIRED_CHANNEL_IDS:
            continue
        incoming = snapshot.to_dict()
        if surface:
            incoming["rankings"] = [
                ranking
                for ranking in incoming["rankings"]
                if ranking.get("surface", "hotlist") == surface
            ]
            if snapshot.status == "ok" and not incoming["rankings"]:
                continue
        previous = merged.get(snapshot.channel_id)
        if snapshot.status != "ok" and previous and previous.get("rankings"):
            previous = dict(previous)
            prior_health = previous.get("health") if isinstance(previous.get("health"), dict) else {}
            previous.update(
                {
                    "status": "stale",
                    "error": snapshot.error,
                    "checkedAt": snapshot.fetched_at,
                    "health": {
                        **prior_health,
                        **snapshot.health,
                        "failureCount": int(prior_health.get("failureCount", 0) or 0) + 1,
                    },
                }
            )
            merged[snapshot.channel_id] = previous
        else:
            if snapshot.status == "ok" and previous:
                incoming["health"] = {
                    **incoming.get("health", {}),
                    "failureCount": 0,
                }
                prior_rankings = {
                    ranking.get("id"): ranking
                    for ranking in previous.get("rankings", [])
                    if isinstance(ranking, dict) and ranking.get("id")
                }
                for ranking in incoming["rankings"]:
                    prior = prior_rankings.get(ranking["id"])
                    if not ranking["items"] and prior and prior.get("items"):
                        ranking["items"] = prior["items"]
                        if ranking["name"] not in incoming["warnings"]:
                            incoming["warnings"].append(ranking["name"])
                if preserve_existing_rankings:
                    incoming_by_id = {ranking["id"]: ranking for ranking in incoming["rankings"]}
                    combined = []
                    for prior in previous.get("rankings", []):
                        combined.append(incoming_by_id.pop(prior.get("id"), prior))
                    combined.extend(incoming_by_id.values())
                    incoming["rankings"] = combined
            merged[snapshot.channel_id] = incoming

    ordered_ids = [channel_id for channel_id in channel_order if channel_id in merged]
    ordered_ids.extend(sorted(set(merged) - set(ordered_ids)))
    payload = {
        "schemaVersion": 1,
        "generatedAt": now_string(),
        "channels": [_compact_channel_dict(merged[channel_id]) for channel_id in ordered_ids],
    }
    write_json(payload, output_path, indent=None, atomic=True)
    return payload


def _payload_for_channels(channels: Dict[str, dict], generated_at: str = "") -> dict:
    ordered_ids = [channel_id for channel_id in CHANNEL_ORDER if channel_id in channels]
    ordered_ids.extend(sorted(set(channels) - set(ordered_ids)))
    return {
        "schemaVersion": 1,
        "generatedAt": generated_at or now_string(),
        "channels": [channels[channel_id] for channel_id in ordered_ids],
    }


def migrate_surface_files(latest_path) -> None:
    """Split rankings left in a legacy combined latest.json without losing newer files."""
    latest_path = Path(latest_path)
    legacy = _load_latest(os.fspath(latest_path))
    if not legacy and not latest_path.is_file():
        return
    try:
        with latest_path.open("r", encoding="utf-8") as file:
            generated_at = str(json.load(file).get("generatedAt") or "")
    except (OSError, json.JSONDecodeError, AttributeError):
        generated_at = ""

    for surface in SURFACES:
        target_path = surface_data_path(latest_path, surface)
        existing = _load_latest(os.fspath(target_path)) if target_path != latest_path else {}
        changed = False
        for channel_id, item in legacy.items():
            rankings = [
                ranking
                for ranking in item.get("rankings", [])
                if str(ranking.get("surface") or "hotlist").strip().lower() == surface
            ]
            if not rankings or channel_id in existing:
                continue
            migrated = dict(item)
            migrated["rankings"] = rankings
            existing[channel_id] = migrated
            changed = True

        if target_path == latest_path:
            changed = changed or any(
                str(ranking.get("surface") or "hotlist").strip().lower() != "hotlist"
                for item in legacy.values()
                for ranking in item.get("rankings", [])
            )
        if changed or not target_path.is_file():
            write_json(
                _payload_for_channels(existing, generated_at),
                os.fspath(target_path),
                indent=None,
                atomic=True,
            )


def write_surface_snapshots(
    snapshots: Iterable[ChannelSnapshot],
    latest_path,
    requested_surface: str = "",
    channel_order=CHANNEL_ORDER,
) -> Dict[str, dict]:
    """Persist snapshots by surface while retaining channel-level failure isolation."""
    snapshots = list(snapshots)
    migrate_surface_files(latest_path)
    outputs = {}
    surfaces = (requested_surface,) if requested_surface else SURFACES
    for surface in surfaces:
        selected = []
        for snapshot in snapshots:
            definition = CHANNELS.get(snapshot.channel_id)
            declared = definition.surfaces if definition else tuple(
                dict.fromkeys(ranking.surface for ranking in snapshot.rankings)
            )
            rankings = [ranking for ranking in snapshot.rankings if ranking.surface == surface]
            if rankings:
                selected.append(replace(snapshot, rankings=rankings))
            elif snapshot.status != "ok" and surface in declared:
                selected.append(replace(snapshot, rankings=[]))
        output_path = surface_data_path(latest_path, surface)
        if not selected and output_path.is_file():
            continue
        allowed_order = tuple(
            channel_id
            for channel_id in channel_order
            if channel_id not in CHANNELS or surface in CHANNELS[channel_id].surfaces
        )
        payload = merge_latest_snapshot(
            selected,
            os.fspath(output_path),
            channel_order=allowed_order,
            preserve_existing_rankings=bool(requested_surface),
            surface=surface,
        )
        if selected:
            outputs[surface] = payload
    return outputs
