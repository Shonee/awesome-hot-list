import json
import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from src.hotlist.channels import collect_channel
from src.hotlist.models import ChannelSnapshot, EmptySourceError, HotItem, Ranking
from src.hotlist.registry import (
    CHANNEL_ORDER,
    ChannelDefinition,
    _reject_unknown_channel_ids,
    get_channel,
    resolve_channels,
)
from src.hotlist.runner import collect_channels, merge_latest_snapshot
from src.script.collect import _exit_code_for_snapshots, _failure_summary


class HotlistModelTests(unittest.TestCase):
    def test_snapshot_supports_multiple_rankings(self):
        snapshot = ChannelSnapshot(
            channel_id="bilibili",
            channel_name="哔哩哔哩",
            source_url="https://www.bilibili.com/v/popular/all",
            fetched_at="2026-09-04 10:00:00",
            rankings=[
                Ranking(
                    ranking_id="popular",
                    name="全站热门",
                    items=[HotItem(rank=1, title="示例视频", url="https://b23.tv/example", hot=123)],
                ),
                Ranking(ranking_id="search", name="热门搜索", items=[]),
            ],
        )

        payload = snapshot.to_dict()

        self.assertEqual(payload["schemaVersion"], 1)
        self.assertEqual(payload["channelId"], "bilibili")
        self.assertEqual([item["id"] for item in payload["rankings"]], ["popular", "search"])
        self.assertEqual(payload["rankings"][0]["items"][0]["hot"], 123)

    def test_legacy_rows_keep_ranking_name_and_fetch_time(self):
        snapshot = ChannelSnapshot(
            channel_id="demo",
            channel_name="示例",
            source_url="https://example.com",
            fetched_at="2026-09-04 11:30:00",
            rankings=[
                Ranking(
                    ranking_id="hot",
                    name="热榜",
                    items=[HotItem(rank=1, title="热点", url="https://example.com/hot")],
                )
            ],
        )

        self.assertEqual(
            snapshot.to_legacy_rows(),
            [
                {
                    "index": 1,
                    "title": "热点",
                    "desc": "",
                    "hot": "",
                    "url": "https://example.com/hot",
                    "image": "",
                    "source": "示例",
                    "type": "热榜",
                    "ranking_id": "hot",
                    "surface": "hotlist",
                    "published_at": "",
                    "datetime": "2026-09-04 11:30:00",
                }
            ],
        )


class RegistryTests(unittest.TestCase):
    def test_bing_is_disabled_and_hidden_by_default(self):
        from src.hotlist.registry import SPECIAL_CHANNELS, get_channel

        self.assertFalse(get_channel('bing').enabled_by_default)
        self.assertFalse(get_channel('bing').visible_by_default)
        self.assertNotIn('bing', SPECIAL_CHANNELS)

    def test_channel_order_is_gapless_and_fully_registered(self):
        from src.hotlist.registry import CHANNELS, _METADATA

        self.assertEqual(len(CHANNEL_ORDER), len(set(CHANNEL_ORDER)))
        # A metadata entry missing from CHANNEL_ORDER would silently vanish from
        # the site instead of failing, because CHANNELS is built from the order.
        self.assertEqual(set(CHANNEL_ORDER), set(_METADATA))
        self.assertEqual(
            [CHANNELS[channel_id].order for channel_id in CHANNEL_ORDER],
            list(range(1, len(CHANNEL_ORDER) + 1)),
        )

    def test_channel_order_keeps_the_product_anchors(self):
        self.assertEqual(
            CHANNEL_ORDER[:5],
            ("weibo", "zhihu", "douyin", "kuaishou", "bilibili"),
        )
        self.assertEqual(CHANNEL_ORDER[-1], "fuliba")

    def test_hupu_is_enabled_by_default_after_mobile_ssr_adapter(self):
        from src.hotlist.registry import get_channel

        self.assertTrue(get_channel("hupu").enabled_by_default)

    def test_tieba_detail_page_uses_homepage(self):
        from src.hotlist.registry import get_channel

        self.assertEqual(get_channel("tieba").homepage, "https://tieba.baidu.com/")

    def test_resolve_channels_accepts_all_or_comma_separated_ids(self):
        self.assertEqual(resolve_channels("bilibili,douyin"), ["bilibili", "douyin"])
        self.assertEqual(resolve_channels("bing,cctv"), ["bing", "cctv"])
        self.assertEqual(resolve_channels("all"), [channel_id for channel_id in CHANNEL_ORDER if get_channel(channel_id).enabled_by_default])
        with self.assertRaises(ValueError):
            resolve_channels("unknown")

    def test_optional_registry_tables_only_reference_registered_channels(self):
        _reject_unknown_channel_ids("demo", CHANNEL_ORDER)

        with self.assertRaisesRegex(RuntimeError, "typo-channel"):
            _reject_unknown_channel_ids("DEMO_TABLE", ("weibo", "typo-channel"))


class ChannelLoaderTests(unittest.TestCase):
    @patch("src.hotlist.channels.import_module")
    def test_lazy_loader_requires_snapshot_result(self, import_module):
        import_module.return_value = SimpleNamespace(collect=lambda: "invalid")

        with self.assertRaises(TypeError):
            collect_channel("demo")

    @patch("src.hotlist.channels.import_module")
    def test_lazy_loader_returns_channel_snapshot(self, import_module):
        snapshot = ChannelSnapshot("demo", "示例", "https://example.com", "2026-09-04 11:30:00")
        import_module.return_value = SimpleNamespace(collect=lambda: snapshot)

        self.assertIs(collect_channel("demo"), snapshot)


class RunnerTests(unittest.TestCase):
    def test_one_channel_failure_does_not_hide_successful_channels(self):
        def successful():
            return ChannelSnapshot(
                channel_id="ok",
                channel_name="正常渠道",
                source_url="https://example.com/ok",
                fetched_at="2026-09-04 10:00:00",
                rankings=[Ranking("hot", "热榜", [HotItem(1, "热点", "https://example.com/1")])],
            )

        def failed():
            raise RuntimeError("temporary failure")

        definitions = {
            "ok": ChannelDefinition("ok", "正常渠道", 1, "OK", "#111111", successful),
            "bad": ChannelDefinition("bad", "异常渠道", 2, "BAD", "#222222", failed),
        }

        snapshots = collect_channels(["ok", "bad"], definitions=definitions)

        self.assertEqual([item.status for item in snapshots], ["ok", "error"])
        self.assertIn("temporary failure", snapshots[1].error)

    def test_collector_failures_are_classified_by_root_cause(self):
        class UpstreamForbidden(Exception):
            response = SimpleNamespace(status_code=403)

        failures = {
            "forbidden": UpstreamForbidden(),
            "timeout": TimeoutError("connect timed out"),
            "empty": EmptySourceError("source returned no usable items"),
            "parse": ValueError("unexpected shape"),
            "other": RuntimeError("unclassified"),
        }

        def raise_(error):
            def collector():
                raise error
            return collector

        definitions = {
            channel_id: ChannelDefinition(
                channel_id, "渠道", order, "CH", "#111111", raise_(error)
            )
            for order, (channel_id, error) in enumerate(failures.items(), 1)
        }

        snapshots = collect_channels(list(failures), definitions=definitions)

        self.assertEqual(
            [snapshot.health["errorType"] for snapshot in snapshots],
            ["forbidden", "timeout", "empty_response", "parse_error", "request_error"],
        )

    def test_empty_source_is_reported_separately_from_request_failures(self):
        def empty():
            raise EmptySourceError("source returned no usable items")

        snapshots = collect_channels(
            ["empty"],
            definitions={"empty": ChannelDefinition("empty", "空数据渠道", 1, "EMP", "#111111", empty)},
        )

        self.assertEqual(snapshots[0].health["errorType"], "empty_response")
        self.assertEqual(snapshots[0].status, "error")

    def test_domain_cooldown_and_run_deadline_are_classified(self):
        from src.hotlist.runner import RunDeadlineExceeded
        from src.utils.http_utils import DomainCooldownError

        failures = {
            "cooling": DomainCooldownError("api.example.com is cooling down"),
            "late": RunDeadlineExceeded("collection budget exhausted"),
        }

        def raise_(error):
            def collector():
                raise error
            return collector

        definitions = {
            channel_id: ChannelDefinition(channel_id, "渠道", order, "CH", "#111111", raise_(error))
            for order, (channel_id, error) in enumerate(failures.items(), 1)
        }

        snapshots = collect_channels(list(failures), definitions=definitions)

        self.assertEqual(
            [snapshot.health["errorType"] for snapshot in snapshots],
            ["rate_limited", "deadline"],
        )

    def test_exhausted_collection_budget_skips_remaining_channels(self):
        def collector():
            raise AssertionError("a channel must not be fetched once the budget is gone")

        definitions = {
            channel_id: ChannelDefinition(channel_id, "渠道", order, "CH", "#111111", collector)
            for order, channel_id in enumerate(("first", "second"), 1)
        }

        with patch("src.hotlist.runner._collect_deadline", return_value=0.0):
            snapshots = collect_channels(list(definitions), definitions=definitions)

        self.assertEqual([snapshot.status for snapshot in snapshots], ["error", "error"])
        self.assertEqual([snapshot.health["errorType"] for snapshot in snapshots], ["deadline", "deadline"])
        self.assertEqual([snapshot.rankings for snapshot in snapshots], [[], []])

    def test_collection_budget_setting_is_optional(self):
        from src.hotlist.runner import _collect_deadline

        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(_collect_deadline())
        for value in ("0", "-5", "not-a-number", ""):
            with patch.dict(os.environ, {"HOTLIST_COLLECT_BUDGET_SECONDS": value}):
                self.assertIsNone(_collect_deadline(), msg=value)
        with patch.dict(os.environ, {"HOTLIST_COLLECT_BUDGET_SECONDS": "300"}):
            self.assertGreater(_collect_deadline(), time.monotonic())

    def test_latest_snapshot_merge_preserves_other_channels(self):
        with tempfile.TemporaryDirectory() as directory:
            output = os.path.join(directory, "latest.json")
            with open(output, "w", encoding="utf-8") as file:
                json.dump(
                    {
                        "schemaVersion": 1,
                        "generatedAt": "old",
                        "channels": [{"channelId": "kept", "status": "ok"}],
                    },
                    file,
                )

            incoming = ChannelSnapshot(
                channel_id="fresh",
                channel_name="新渠道",
                source_url="https://example.com/fresh",
                fetched_at="2026-09-04 12:00:00",
                rankings=[],
            )
            merge_latest_snapshot([incoming], output, channel_order=("fresh", "kept"))

            with open(output, "r", encoding="utf-8") as file:
                payload = json.load(file)

            self.assertEqual([item["channelId"] for item in payload["channels"]], ["fresh", "kept"])
            self.assertEqual(payload["channels"][0]["channelName"], "新渠道")

    def test_failed_refresh_keeps_last_successful_rankings(self):
        with tempfile.TemporaryDirectory() as directory:
            output = os.path.join(directory, "latest.json")
            previous = ChannelSnapshot(
                channel_id="demo",
                channel_name="示例",
                source_url="https://example.com",
                fetched_at="2026-09-04 10:00:00",
                rankings=[Ranking("hot", "热榜", [HotItem(1, "旧数据", "https://example.com/1")])],
            ).to_dict()
            with open(output, "w", encoding="utf-8") as file:
                json.dump({"channels": [previous]}, file)

            failed = ChannelSnapshot.unavailable(
                "demo",
                "示例",
                "https://example.com",
                "2026-09-04 11:00:00",
                "error",
                "network down",
            )
            merge_latest_snapshot([failed], output, channel_order=("demo",))

            with open(output, "r", encoding="utf-8") as file:
                channel = json.load(file)["channels"][0]

            self.assertEqual(channel["status"], "stale")
            self.assertEqual(channel["fetchedAt"], "2026-09-04 10:00:00")
            self.assertEqual(channel["rankings"][0]["items"][0]["title"], "旧数据")
            self.assertEqual(channel["checkedAt"], "2026-09-04 11:00:00")

    def test_partial_refresh_keeps_last_nonempty_ranking(self):
        with tempfile.TemporaryDirectory() as directory:
            output = os.path.join(directory, "latest.json")
            previous = ChannelSnapshot(
                channel_id="pojie52",
                channel_name="吾爱破解",
                source_url="https://www.52pojie.cn/",
                fetched_at="2026-09-04 10:00:00",
                rankings=[Ranking("hot", "热门热帖", [HotItem(1, "旧热门", "https://www.52pojie.cn/thread-1.html")])],
            ).to_dict()
            with open(output, "w", encoding="utf-8") as file:
                json.dump({"channels": [previous]}, file)

            fresh = ChannelSnapshot(
                channel_id="pojie52",
                channel_name="吾爱破解",
                source_url="https://www.52pojie.cn/",
                fetched_at="2026-09-04 11:00:00",
                warnings=[],
                rankings=[
                    Ranking("hot", "人气热门", []),
                    Ranking("digest", "精华采撷", [HotItem(1, "新精华", "https://www.52pojie.cn/thread-2.html")]),
                ],
            )
            merge_latest_snapshot([fresh], output, channel_order=("pojie52",))

            with open(output, "r", encoding="utf-8") as file:
                channel = json.load(file)["channels"][0]

            self.assertEqual(channel["status"], "ok")
            self.assertEqual(channel["warnings"], ["人气热门"])
            self.assertEqual(channel["rankings"][0]["name"], "人气热门")
            self.assertEqual(channel["rankings"][0]["items"][0]["title"], "旧热门")
            self.assertEqual(channel["rankings"][1]["items"][0]["title"], "新精华")

    def test_disabled_channels_are_treated_as_noop_success(self):
        snapshots = [
            ChannelSnapshot.unavailable(
                "maimai",
                "脉脉",
                "https://maimai.cn/web/gossip_list",
                "2026-09-04 11:30:00",
                "disabled",
                "missing MAIMAI_COOKIE",
            ),
            ChannelSnapshot.unavailable(
                "xueqiu",
                "雪球",
                "https://xueqiu.com/today",
                "2026-09-04 11:31:00",
                "disabled",
                "xueqiu API unavailable: 400 Client Error",
            ),
        ]

        self.assertEqual(_exit_code_for_snapshots(snapshots), 0)

    def test_all_failed_channels_return_nonzero_health_status(self):
        snapshots = [
            ChannelSnapshot.unavailable(
                "demo",
                "示例",
                "https://example.com",
                "2026-09-04 11:30:00",
                "error",
                "network down",
            )
        ]

        self.assertEqual(_exit_code_for_snapshots(snapshots), 1)

    @staticmethod
    def _batch(ok_count, error_count):
        snapshots = []
        for index in range(ok_count):
            snapshots.append(
                ChannelSnapshot(
                    channel_id=f"good{index}",
                    channel_name="正常",
                    source_url="https://example.com",
                    fetched_at="2026-09-04 11:30:00",
                    rankings=[Ranking("hot", "热榜", [HotItem(1, "条目", "https://example.com/1")])],
                )
            )
        for index in range(error_count):
            snapshots.append(
                ChannelSnapshot.unavailable(
                    f"bad{index}",
                    "异常",
                    "https://example.com",
                    "2026-09-04 11:30:00",
                    "error",
                    "network down",
                    health={"errorType": "request_error"},
                )
            )
        return snapshots

    def test_one_survivor_cannot_mask_a_wiped_batch(self):
        snapshots = self._batch(ok_count=1, error_count=38)

        self.assertEqual(_exit_code_for_snapshots(snapshots), 1)

    def test_scattered_failures_below_both_thresholds_stay_green(self):
        snapshots = self._batch(ok_count=8, error_count=2)

        self.assertEqual(_exit_code_for_snapshots(snapshots), 0)

    def test_failure_thresholds_can_be_lowered_for_small_batches(self):
        snapshots = self._batch(ok_count=3, error_count=2)

        self.assertEqual(_exit_code_for_snapshots(snapshots), 0)
        with patch.dict(os.environ, {"HOTLIST_FAILURE_MIN": "2", "HOTLIST_FAILURE_RATIO": "0.4"}):
            self.assertEqual(_exit_code_for_snapshots(snapshots), 1)

    def test_malformed_threshold_env_falls_back_to_default(self):
        snapshots = self._batch(ok_count=8, error_count=2)

        with patch.dict(os.environ, {"HOTLIST_FAILURE_RATIO": "half"}):
            self.assertEqual(_exit_code_for_snapshots(snapshots), 0)

    def test_failure_summary_groups_channels_by_error_type(self):
        snapshots = self._batch(ok_count=2, error_count=3) + [
            ChannelSnapshot.unavailable(
                "off", "关闭", "https://example.com", "2026-09-04 11:30:00", "disabled", "no cookie"
            )
        ]

        summary = _failure_summary(snapshots)

        self.assertEqual(summary["attempted"], 5)
        self.assertEqual(summary["failed"], 3)
        self.assertEqual(summary["errorTypes"], {"request_error": 3})
        self.assertEqual(summary["failedChannels"], ["bad0", "bad1", "bad2"])

    def test_due_only_batch_does_not_fail_on_tiny_one_channel_hiccup(self):
        one_failed = self._batch(ok_count=0, error_count=1)
        two_failed = self._batch(ok_count=0, error_count=2)
        three_failed = self._batch(ok_count=0, error_count=3)

        self.assertEqual(_exit_code_for_snapshots(one_failed, due_only=False), 1)
        self.assertEqual(_exit_code_for_snapshots(one_failed, due_only=True), 0)
        self.assertEqual(_exit_code_for_snapshots(two_failed, due_only=True), 0)
        self.assertEqual(_exit_code_for_snapshots(three_failed, due_only=True), 1)

    def test_concurrent_collect_channels_preserves_order(self):
        from src.hotlist.registry import ChannelDefinition

        def make_def(cid: str, delay: float) -> ChannelDefinition:
            def collector():
                time.sleep(delay)
                return ChannelSnapshot(
                    channel_id=cid,
                    channel_name=cid,
                    source_url="https://example.com",
                    fetched_at="2026-09-04 11:30:00",
                    rankings=[Ranking("hot", "热榜", [HotItem(1, cid, "https://example.com/1")])],
                )
            return ChannelDefinition(cid, cid, 1, cid, "#000", collector)

        defs = {
            "slow": make_def("slow", 0.04),
            "medium": make_def("medium", 0.02),
            "fast": make_def("fast", 0.0),
        }
        with patch.dict(os.environ, {"HOTLIST_COLLECT_WORKERS": "3"}):
            snapshots = collect_channels(["slow", "medium", "fast"], definitions=defs)

        self.assertEqual([s.channel_id for s in snapshots], ["slow", "medium", "fast"])

    def test_merge_prunes_disabled_channels_unless_explicitly_collected(self):
        with tempfile.TemporaryDirectory() as directory:
            output = os.path.join(directory, "latest.json")
            with open(output, "w", encoding="utf-8") as file:
                json.dump(
                    {
                        "schemaVersion": 1,
                        "channels": [
                            {"channelId": "weibo", "status": "ok", "rankings": [{"id": "hot", "items": [{"rank": 1, "title": "旧微博", "url": "https://example.com/w"}]}]},
                            {"channelId": "googletrends", "status": "ok", "rankings": [{"id": "hot", "items": [{"rank": 1, "title": "僵尸热点", "url": "https://example.com/g"}]}]},
                        ],
                    },
                    file,
                )
            incoming = ChannelSnapshot(
                "weibo", "微博", "https://s.weibo.com", "2026-09-04 12:00:00",
                [Ranking("hot", "热搜榜", [HotItem(1, "新微博", "https://example.com/w2")])],
            )
            payload = merge_latest_snapshot([incoming], output, channel_order=("weibo", "googletrends"))
            self.assertEqual([c["channelId"] for c in payload["channels"]], ["weibo"])

            explicit = ChannelSnapshot(
                "googletrends", "Google Trends", "https://trends.google.com", "2026-09-04 12:05:00",
                [Ranking("hot", "趋势", [HotItem(1, "手动采集", "https://example.com/g2")])],
            )
            payload2 = merge_latest_snapshot([explicit], output, channel_order=("weibo", "googletrends"))
            self.assertEqual([c["channelId"] for c in payload2["channels"]], ["weibo", "googletrends"])

    def test_snapshot_serialization_compacts_unused_fields_but_keeps_archive_rows_full(self):
        hot_item = HotItem(1, "普通热榜", "https://example.com/1", hot="", description="详情", image_url="https://img.example/1.jpg", published_at="2026-09-04 11:00:00")
        live_item = HotItem(1, "快讯", "https://example.com/2", hot=None, description="快讯摘要", image_url="", published_at="2026-09-04 11:05:00")
        snap = ChannelSnapshot(
            "cls", "财联社", "https://www.cls.cn", "2026-09-04 12:00:00",
            [
                Ranking("hot", "热门", [hot_item], surface="hotlist"),
                Ranking("live", "电报", [live_item], surface="live"),
            ],
        )
        hot_dict = snap.to_dict()["rankings"][0]["items"][0]
        live_dict = snap.to_dict()["rankings"][1]["items"][0]
        self.assertEqual(hot_dict, {"rank": 1, "title": "普通热榜", "url": "https://example.com/1"})
        self.assertEqual(live_dict, {"rank": 1, "title": "快讯", "url": "https://example.com/2", "publishedAt": "2026-09-04 11:05:00"})
        legacy_rows = snap.to_legacy_rows()
        self.assertEqual(legacy_rows[0]["desc"], "详情")
        self.assertEqual(legacy_rows[0]["image"], "https://img.example/1.jpg")

        with tempfile.TemporaryDirectory() as directory:
            output = os.path.join(directory, "latest.json")
            with open(output, "w", encoding="utf-8") as file:
                json.dump(
                    {
                        "schemaVersion": 1,
                        "channels": [{
                            "channelId": "kept",
                            "status": "ok",
                            "rankings": [{
                                "id": "hot",
                                "surface": "hotlist",
                                "items": [{
                                    "rank": 1, "title": "旧条", "url": "https://example.com/old",
                                    "hot": None, "description": "无用摘要", "imageUrl": "https://img.example/old.jpg", "publishedAt": "2026-09-04 09:00:00",
                                }],
                            }],
                        }],
                    },
                    file,
                )
            payload = merge_latest_snapshot([], output, channel_order=("kept",))
            self.assertEqual(payload["channels"][0]["rankings"][0]["items"][0], {"rank": 1, "title": "旧条", "url": "https://example.com/old"})


if __name__ == "__main__":
    unittest.main()
