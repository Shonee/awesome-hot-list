"""Channel metadata and lazy collector registry."""

from dataclasses import dataclass
from typing import Callable, Dict, Iterable, Optional, Tuple

from .models import ChannelSnapshot


Collector = Callable[[], ChannelSnapshot]


@dataclass(frozen=True)
class ChannelDefinition:
    channel_id: str
    name: str
    order: int
    short_name: str
    color: str
    collector: Optional[Collector]
    homepage: str = ""
    enabled_by_default: bool = True
    requires_env: Tuple[str, ...] = ()
    frequency_minutes: int = 30
    visible_by_default: bool = True
    include_in_report: bool = True
    stale_after_hours: Optional[int] = None
    surfaces: Tuple[str, ...] = ("hotlist",)
    disabled_surfaces: Tuple[str, ...] = ()


CHANNEL_ORDER = (
    "weibo",
    "zhihu",
    "douyin",
    "kuaishou",
    "bilibili",
    "acfun",
    "toutiao",
    "github",
    "juejin",
    "cnblogs",
    "pojie52",
    "googletrends",
    "bing",
    "baidu",
    "wechat",
    "36kr",
    "readhub",
    "thepaper",
    "cctv",
    "mfa",
    "qqnews",
    "netease",
    "sina",
    "cls",
    "autohome",
    "gamersky",
    "ithome",
    "yicai",
    "wallstreetcn",
    "xueqiu",
    "eastmoney",
    "tonghuashun",
    "tieba",
    "douban",
    "hupu",
    "jandan",
    "maimai",
    "nodeseek",
    "v2ex",
    "huggingface",
    "hackernews",
    "stackoverflow",
    "lobsters",
    "fuliba",
)

RETIRED_CHANNEL_IDS = ("linuxdo", "rss")
RETIRED_RANKING_IDS = {"bing": ("trending-news",)}
_DISABLED_SURFACES = {
    "sina": ("live",),
    "cls": ("live",),
    "yicai": ("live",),
    "wallstreetcn": ("live",),
}

# GitHub Actions collects default hotlist channels every 30 minutes. A small
# number of trend/digest channels keep a longer interval because their source
# data is not expected to change at half-hour cadence.
DEFAULT_FREQUENCY_MINUTES = 30
CHANNEL_FREQUENCIES = {
    "github": 360,
    "googletrends": 360,
    "bing": 180,
    "huggingface": 360,
    "readhub": 60,
    "cctv": 60,
    "mfa": 60,
    "maimai": 360,
    "wallstreetcn": 15,
}


def _lazy(channel_id: str) -> Collector:
    def collect() -> ChannelSnapshot:
        from .channels import collect_channel

        return collect_channel(channel_id)

    return collect


_METADATA = {
    "weibo": ("微博", "WB", "#e6162d", "https://s.weibo.com/top/summary", True, ()),
    "douyin": ("抖音", "DY", "#161823", "https://www.douyin.com/hot", True, ()),
    "kuaishou": ("快手", "KS", "#ff5000", "https://www.kuaishou.com/?isHome=1&cc=CN", True, ()),
    "zhihu": ("知乎", "ZH", "#1772f6", "https://www.zhihu.com/hot", True, ()),
    "baidu": ("百度热搜", "百", "#315efb", "https://top.baidu.com/board?tab=realtime", True, ()),
    "bilibili": ("哔哩哔哩", "BILI", "#fb7299", "https://www.bilibili.com/v/popular/all", True, ()),
    "toutiao": ("今日头条", "TT", "#f04142", "https://www.toutiao.com/hot-event/hot-board/", True, ()),
    "cls": ("财联社", "财", "#c72b2b", "https://www.cls.cn/telegraph", True, ()),
    "36kr": ("36氪", "36", "#0066ff", "https://www.36kr.com/hot-list/catalog", True, ()),
    "pojie52": ("吾爱破解", "吾", "#c44c42", "https://www.52pojie.cn/forum.php?mod=guide&view=hot", True, ()),
    "acfun": ("AcFun", "AC", "#fd4c5d", "https://www.acfun.cn/rank/list/", True, ()),
    "tonghuashun": ("同花顺", "THS", "#e83b35", "https://t.10jqka.com.cn/", True, ()),
    "eastmoney": ("东方财富", "东", "#f04444", "https://guba.eastmoney.com/rank/", True, ()),
    "github": ("GitHub", "GH", "#24292f", "https://github.com/trending", True, ()),
    "hackernews": ("Hacker News", "HN", "#ff6600", "https://news.ycombinator.com/", True, ()),
    "huggingface": ("Hugging Face", "HF", "#e0a000", "https://huggingface.co/models?sort=trending", True, ()),
    "googletrends": ("Google Trends", "G", "#4285f4", "https://trends.google.com/trending?geo=HK", False, ()),
    "bing": ("必应国内热点", "B", "#167a83", "https://www.bing.com/?mkt=zh-CN&cc=cn&setlang=zh-hans", False, ()),
    "juejin": ("掘金", "掘", "#1e80ff", "https://juejin.cn/hot/articles", True, ()),
    "lobsters": ("Lobsters", "L", "#ac130d", "https://lobste.rs/", True, ()),
    "douban": ("豆瓣", "DB", "#00a65a", "https://movie.douban.com/chart", True, ()),
    "hupu": ("虎扑", "HP", "#b31b1b", "https://m.hupu.com/", True, ()),
    "jandan": ("煎蛋网", "蛋", "#ff8f1f", "https://jandan.net/top", True, ()),
    "qqnews": ("腾讯新闻", "腾", "#1769aa", "https://news.qq.com/", True, ()),
    "netease": ("网易新闻", "网", "#d22128", "https://news.163.com/", True, ()),
    "sina": ("新浪", "新", "#e6162d", "https://news.sina.com.cn/", True, ()),
    "thepaper": ("澎湃新闻", "澎", "#b5121b", "https://www.thepaper.cn/", True, ()),
    "wechat": ("微信文章", "微", "#07c160", "https://tophub.today/n/WnBe01o371", True, ()),
    "readhub": ("Readhub", "R", "#1677ff", "https://readhub.cn/", True, ()),
    "cctv": ("央视新闻", "视", "#c8171e", "https://news.cctv.com/", False, ()),
    "mfa": ("外交部", "外", "#1d4f91", "https://www.mfa.gov.cn/web/wjdt_674879/fyrbt_674889/", False, ()),
    "wallstreetcn": ("华尔街见闻", "见", "#d8a23f", "https://wallstreetcn.com/live/global", False, ()),
    "autohome": ("汽车之家", "汽", "#e64036", "https://www.autohome.com.cn/cars/hotrank/1", True, ()),
    "gamersky": ("游民星空", "游", "#bb2925", "https://www.gamersky.com/news/", True, ()),
    "ithome": ("IT之家", "IT", "#d3342f", "https://www.ithome.com/", True, ()),
    "yicai": ("第一财经", "一", "#a82728", "https://www.yicai.com/", True, ()),
    "maimai": ("脉脉", "MM", "#00a6a6", "https://maimai.cn/web/gossip_list", False, ("MAIMAI_COOKIE",)),
    "xueqiu": ("雪球", "XQ", "#1f6fb2", "https://xueqiu.com/today", True, ()),
    "v2ex": ("V2EX", "V2", "#778087", "https://www.v2ex.com/?tab=hot", True, ()),
    "stackoverflow": ("Stack Overflow", "SO", "#f48024", "https://stackoverflow.com/questions?tab=hot", True, ()),
    "cnblogs": ("博客园", "园", "#2c7a4b", "https://www.cnblogs.com/", True, ()),
    "nodeseek": ("NodeSeek", "N", "#4e6e8e", "https://www.nodeseek.com/?tab=hot", True, ()),
    "tieba": ("百度贴吧", "贴", "#2f76c7", "https://tieba.baidu.com/", True, ()),
    "fuliba": ("福利吧", "福", "#d94c4c", "https://fuliba2023.net/", True, ()),
}


_HIDDEN_BY_DEFAULT = {"maimai", "fuliba", "bing", "googletrends", "cctv", "mfa", "wallstreetcn"}
_EXCLUDED_FROM_REPORT = {"maimai", "fuliba", "bing", "readhub", "cctv", "mfa", "wallstreetcn", "googletrends"}
DEFAULT_STALE_AFTER_HOURS = 48
_STALE_AFTER_HOURS = {"bing": 24}
_HOTLIST_SURFACE_CHANNELS = (
    "weibo", "zhihu", "douyin", "kuaishou", "bilibili", "acfun", "toutiao",
    "github", "juejin", "cnblogs", "pojie52", "googletrends", "bing", "baidu",
    "wechat", "36kr", "thepaper", "qqnews", "netease", "sina", "cls", "xueqiu",
    "eastmoney", "tonghuashun", "tieba", "douban", "hupu", "jandan", "maimai", "huggingface",
    "autohome", "gamersky", "ithome", "yicai",
    "v2ex", "lobsters", "hackernews", "stackoverflow", "nodeseek", "fuliba",
)
CHANNEL_SURFACES = {channel_id: ("hotlist",) for channel_id in _HOTLIST_SURFACE_CHANNELS}
CHANNEL_SURFACES.update({
    "sina": ("hotlist", "live"),
    "cls": ("hotlist", "live"),
    "wallstreetcn": ("live",),
    "readhub": ("digest",),
    "cctv": ("authority",),
    "mfa": ("authority",),
    "yicai": ("hotlist", "live"),
})
if set(CHANNEL_SURFACES) != set(CHANNEL_ORDER):
    missing = sorted(set(CHANNEL_ORDER) - set(CHANNEL_SURFACES))
    extra = sorted(set(CHANNEL_SURFACES) - set(CHANNEL_ORDER))
    raise RuntimeError(f"channel surface registry mismatch: missing={missing}, extra={extra}")


CHANNELS: Dict[str, ChannelDefinition] = {
    channel_id: ChannelDefinition(
        channel_id=channel_id,
        name=values[0],
        order=index,
        short_name=values[1],
        color=values[2],
        collector=_lazy(channel_id),
        homepage=values[3],
        enabled_by_default=values[4] and (channel_id not in _HIDDEN_BY_DEFAULT or channel_id == "fuliba"),
        requires_env=values[5],
        frequency_minutes=CHANNEL_FREQUENCIES.get(channel_id, DEFAULT_FREQUENCY_MINUTES),
        visible_by_default=channel_id not in _HIDDEN_BY_DEFAULT,
        include_in_report=channel_id not in _EXCLUDED_FROM_REPORT,
        stale_after_hours=_STALE_AFTER_HOURS.get(channel_id, DEFAULT_STALE_AFTER_HOURS),
        surfaces=CHANNEL_SURFACES[channel_id],
        disabled_surfaces=_DISABLED_SURFACES.get(channel_id, ()),
    )
    for index, channel_id in enumerate(CHANNEL_ORDER, 1)
    for values in (_METADATA[channel_id],)
}


def _reject_unknown_channel_ids(table_name: str, channel_ids) -> None:
    """Catch mistyped or retired channel IDs instead of silently taking defaults.

    The optional tables below are read with ``.get`` or ``in``, so an unknown key
    would otherwise be ignored and the channel would keep its default schedule,
    visibility or report membership.
    """
    unknown = sorted({channel_id for channel_id in channel_ids if channel_id not in CHANNELS})
    if unknown:
        raise RuntimeError(f"{table_name} references unknown channel id(s): {', '.join(unknown)}")


for _table_name, _table in (
    ("CHANNEL_FREQUENCIES", CHANNEL_FREQUENCIES),
    ("_HIDDEN_BY_DEFAULT", _HIDDEN_BY_DEFAULT),
    ("_EXCLUDED_FROM_REPORT", _EXCLUDED_FROM_REPORT),
    ("_STALE_AFTER_HOURS", _STALE_AFTER_HOURS),
    ("_DISABLED_SURFACES", _DISABLED_SURFACES),
):
    _reject_unknown_channel_ids(_table_name, _table)
del _table_name, _table


LIVE_CHANNELS = tuple(
    channel_id
    for channel_id in CHANNEL_ORDER
    if CHANNELS[channel_id].enabled_by_default
    and "live" in CHANNELS[channel_id].surfaces
    and "live" not in CHANNELS[channel_id].disabled_surfaces
)
SPECIAL_CHANNELS = tuple(
    channel_id
    for channel_id in CHANNEL_ORDER
    if CHANNELS[channel_id].frequency_minutes > DEFAULT_FREQUENCY_MINUTES
    and "hotlist" in CHANNELS[channel_id].surfaces
    and CHANNELS[channel_id].enabled_by_default
)
HOURLY_CHANNELS = tuple(
    channel_id
    for channel_id in CHANNEL_ORDER
    if channel_id not in SPECIAL_CHANNELS and CHANNELS[channel_id].enabled_by_default
)


def get_channel(channel_id: str) -> ChannelDefinition:
    try:
        return CHANNELS[channel_id]
    except KeyError as exc:
        raise ValueError(f"unknown channel: {channel_id}") from exc


def iter_channels(enabled_only: bool = False) -> Iterable[ChannelDefinition]:
    channels = (CHANNELS[channel_id] for channel_id in CHANNEL_ORDER)
    if enabled_only:
        channels = (channel for channel in channels if channel.enabled_by_default)
    return channels


def resolve_channels(value) -> list:
    if isinstance(value, str) and value in {"hourly", "special", "live"}:
        if value == "hourly":
            return list(HOURLY_CHANNELS)
        if value == "special":
            return list(SPECIAL_CHANNELS)
        return list(LIVE_CHANNELS)
    if value is None or value == "all" or value == ["all"]:
        return [channel.channel_id for channel in iter_channels(enabled_only=True)]
    if isinstance(value, str):
        values = [part.strip() for part in value.split(",") if part.strip()]
    else:
        values = list(value)
    unknown = [channel_id for channel_id in values if channel_id not in CHANNELS]
    if unknown:
        raise ValueError(f"unknown channel(s): {', '.join(unknown)}")
    return values
