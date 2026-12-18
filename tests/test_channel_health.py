import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from src.hotlist.registry import CHANNELS
from src.script.check_channel_health import format_markdown, inspect_channel_health


class ChannelHealthMonitorTests(unittest.TestCase):
    @staticmethod
    def _write_healthy_surfaces(data_root: Path, fetched_at: str) -> None:
        data_dir = data_root / "site" / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        by_surface = {"hotlist": [], "live": [], "digest": [], "authority": []}
        for cid, definition in CHANNELS.items():
            if not definition.enabled_by_default:
                continue
            for surface in definition.surfaces:
                if surface in definition.disabled_surfaces:
                    continue
                by_surface[surface].append({
                    "channelId": cid,
                    "status": "ok",
                    "fetchedAt": fetched_at,
                    "health": {"failureCount": 0},
                })
        filenames = {
            "hotlist": "latest.json",
            "live": "live.json",
            "digest": "digest.json",
            "authority": "authority.json",
        }
        for surface, channels in by_surface.items():
            (data_dir / filenames[surface]).write_text(
                json.dumps({"schemaVersion": 1, "channels": channels}, ensure_ascii=False),
                encoding="utf-8",
            )

    def test_flags_chronically_failing_and_stale_channels_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._write_healthy_surfaces(root, "2026-12-18 08:00:00")
            latest_path = root / "site" / "data" / "latest.json"
            payload = json.loads(latest_path.read_text(encoding="utf-8"))
            for ch in payload["channels"]:
                if ch["channelId"] == "baidu":
                    ch["status"] = "stale"
                    ch["fetchedAt"] = "2026-11-26 09:54:54"
                    ch["error"] = "source returned no usable items"
                    ch["health"] = {"failureCount": 49}
                elif ch["channelId"] == "jandan":
                    ch["status"] = "stale"
                    ch["fetchedAt"] = "2026-12-18 07:00:00"
                    ch["health"] = {"failureCount": 2}
            latest_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

            report = inspect_channel_health(
                root,
                failure_threshold=5,
                stale_hours=24,
                now=datetime(2026, 12, 18, 9, 0, 0),
            )

        self.assertFalse(report["healthy"])
        self.assertEqual(report["degradedCount"], 1)
        self.assertEqual(report["degraded"][0]["channelId"], "baidu")
        self.assertIn("failureCount=49>=5", report["degraded"][0]["reason"])
        md = format_markdown(report)
        self.assertIn("`baidu`", md)

    def test_all_healthy_channels_produce_clean_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._write_healthy_surfaces(root, "2026-12-18 08:30:00")
            report = inspect_channel_health(
                root,
                failure_threshold=5,
                stale_hours=24,
                now=datetime(2026, 12, 18, 9, 0, 0),
            )

        self.assertTrue(report["healthy"])
        self.assertEqual(report["degradedCount"], 0)
        self.assertIn("未发现持续异常", format_markdown(report))


if __name__ == "__main__":
    unittest.main()
