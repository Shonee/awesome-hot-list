import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

const html = readFileSync(new URL('../src/template/site.html', import.meta.url), 'utf8');
const source = html.slice(html.indexOf('  <script>') + '  <script>'.length, html.indexOf('  </script>'));
const context = vm.createContext({ URL, window: { location: { href: 'https://example.com/' } } });

function loadFunctions(start, end) {
  vm.runInContext(source.slice(source.indexOf(`    function ${start}(`), source.indexOf(`    function ${end}(`)), context);
}

loadFunctions('splitRankSegments', 'renderSignals');
loadFunctions('groupHits', 'openTopic');
loadFunctions('openTopic', 'bindTopicButtons');
loadFunctions('safeUrl', 'rankMovementValue');
loadFunctions('snapshotTimeMs', 'applyLatest');
loadFunctions('applyLatest', 'populateHistoryDates');
loadFunctions('resolveTheme', 'channelCard');
loadFunctions('channelCard', 'htmlNodeCount');
new vm.Script(source.replace('__HOTLIST_CHANNEL_CONFIG__', '[]'));

test('stale snapshots expire against project timestamps after the configured window', () => {
  const { snapshotIsExpired } = context;
  const channel = { staleAfterHours: 24 };
  const snapshot = { status: 'stale', fetchedAt: '2026-09-16 12:00:00' };
  assert.equal(snapshotIsExpired(snapshot, channel, Date.parse('2026-09-17T11:59:59+08:00')), false);
  assert.equal(snapshotIsExpired(snapshot, channel, Date.parse('2026-09-17T12:00:01+08:00')), true);
  assert.equal(snapshotIsExpired({ ...snapshot, status: 'ok' }, channel, Date.parse('2026-09-18T12:00:00+08:00')), false);
});

test('applying an expired Bing snapshot removes its rankings from the rendered state', () => {
  const elements = new Map();
  context.document = {
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, { hidden: false, textContent: '' });
      return elements.get(id);
    },
  };
  context.CHANNEL_RANKINGS = { bing: { 国内热点: [{ title: '旧热点' }] } };
  context.CHANNEL_RANKING_URLS = { bing: {} };
  context.CHANNEL_RANKING_PROVIDERS = { bing: {} };
  context.CHANNEL_RANKING_SURFACES = { bing: {} };
  context.CHANNELS = { bing: { name: '必应国内热点', sourceUrl: '', staleAfterHours: 24 } };
  context.latestGeneratedAt = '';
  context.shortDateTime = value => String(value || '');
  context.renderChannels = () => {};
  context.renderSettings = () => {};

  context.applyLatest({ generatedAt: '2026-09-17 13:00:00', channels: [{
    channelId: 'bing',
    channelName: '必应国内热点',
    fetchedAt: '2026-09-15 12:00:00',
    checkedAt: '2026-09-17 13:00:00',
    status: 'stale',
    rankings: [{ id: 'domestic-trending', name: '国内热点', items: [{ title: '旧热点' }] }],
  }] });

  assert.equal(context.CHANNELS.bing.status, 'unavailable');
  assert.match(context.CHANNELS.bing.statusMessage, /超过保留时限/);
  assert.equal(context.CHANNEL_RANKINGS.bing['暂无数据'].length, 0);
});

test('applying a legacy international Bing snapshot never exposes its ranking', () => {
  context.applyLatest({ generatedAt: '2026-09-17 13:00:00', channels: [{
    channelId: 'bing',
    channelName: '必应热门新闻',
    sourceUrl: 'https://www.bing.com/news?cc=us',
    fetchedAt: '2026-09-17 12:00:00',
    status: 'ok',
    rankings: [{ id: 'trending-news', name: '美国新闻', items: [{ title: 'International item' }] }],
  }] });

  assert.equal(context.CHANNELS.bing.name, '必应国内热点');
  assert.equal(context.CHANNELS.bing.status, 'unavailable');
  assert.match(context.CHANNELS.bing.statusMessage, /国际版快照已停用/);
  assert.equal(context.CHANNEL_RANKINGS.bing['暂无数据'].length, 0);
});

test('disabled live snapshots cannot display rankings or overwrite ordinary channel health', () => {
  for (const key of ['sina', 'cls', 'yicai', 'wallstreetcn']) {
    context.CHANNELS = { [key]: {
      name: key, sourceUrl: '', disabledSurfaces: ['live'],
      surfaces: key === 'wallstreetcn' ? ['live'] : ['hotlist', 'live'],
    } };
    context.CHANNEL_RANKINGS = { [key]: {} };
    context.CHANNEL_RANKING_URLS = { [key]: {} };
    context.CHANNEL_RANKING_PROVIDERS = { [key]: {} };
    context.CHANNEL_RANKING_SURFACES = { [key]: {} };
    context.applyLatest({ channels: [{
      channelId: key, status: 'ok', rankings: [
        { id: 'hot', name: '热门文章', items: [{ title: '普通热榜', url: 'https://example.com/hot' }] },
        { id: 'live', name: '7x24', surface: 'live', items: [{ title: '旧快讯' }] },
        { id: 'ranking-2', name: '电报', items: [{ title: '旧电报' }] },
      ],
    }] });
    assert.equal(context.CHANNEL_RANKINGS[key]['7x24'], undefined);
    assert.equal(context.CHANNEL_RANKINGS[key]['电报'], undefined);
    assert.equal(context.channelHasEnabledSurface(key), key !== 'wallstreetcn');
    if (key === 'wallstreetcn') {
      assert.equal(context.CHANNEL_RANKINGS[key]['热门文章'], undefined);
      continue;
    }
    assert.equal(context.CHANNEL_RANKINGS[key]['热门文章'][0].title, '普通热榜');
    context.mergeSnapshotPayload({ surface: 'live', channels: [{ channelId: key, status: 'error', rankings: [] }] });
    assert.equal(context.CHANNELS[key].status, 'ok');
    assert.equal(context.CHANNEL_RANKINGS[key]['热门文章'].length, 1);
  }
});

test('Zhihu hot list leads legacy search-first snapshots and is active by default', () => {
  context.CHANNELS = { zhihu: { name: '知乎', sourceUrl: '', status: 'ok', statusMessage: '', updated: '', short: 'ZH' } };
  context.CHANNEL_RANKINGS = { zhihu: { 知乎热搜: [], 知乎热榜: [] } };
  context.CHANNEL_RANKING_URLS = { zhihu: {} };
  context.CHANNEL_RANKING_PROVIDERS = { zhihu: {} };
  context.CHANNEL_RANKING_SURFACES = { zhihu: {} };
  context.prefs = { activeRankings: {}, topCount: 20 };
  context.isMobileViewport = () => false;
  context.escapeHtml = value => String(value);
  context.channelStatusLabel = value => value;
  context.MOBILE_TOP_COUNT = 10;
  const card = context.channelCard('zhihu');
  assert.ok(card.indexOf('data-ranking-name="知乎热榜"') < card.indexOf('data-ranking-name="知乎热搜"'));
  assert.match(card, /class="ranking-tab active"[^>]+data-ranking-name="知乎热榜"/);
  context.prefs.activeRankings.zhihu = '知乎热搜';
  assert.match(context.channelCard('zhihu'), /class="ranking-tab active"[^>]+data-ranking-name="知乎热搜"/);
});

test('unranked samples use a dashed baseline and transitions without invented rank points', () => {
  const { rankPlotPaths } = context;
  const xAt = index => 4 + index * 46;
  const yAt = rank => 12 + (rank - 1) * 2;
  const rising = rankPlotPaths([null, null, 10], xAt, yAt);
  assert.equal(rising.solid.length, 0);
  assert.equal(rising.missing.length, 2);
  assert.equal(rising.points.filter(Boolean).length, 1);
  assert.equal(rising.points[0], null);
  assert.match(rising.missing[0], /M 4 94 L 50 94/);
  assert.match(rising.missing[1], /L 96 30/);

  const returned = rankPlotPaths([2, null, 3], xAt, yAt);
  assert.equal(returned.solid.length, 0);
  assert.equal(returned.missing.length, 2);
  assert.equal(returned.points.filter(Boolean).length, 2);
  assert.equal(rankPlotPaths([2], () => 50, yAt).missing.length, 0);
  assert.equal(rankPlotPaths([2, 3], xAt, yAt).solid.length, 1);
});

test('legacy report hits group the same event while retaining distinct source links', () => {
  const { groupHits } = context;
  const groups = groupHits([
    { channelId: 'weibo', title: '男子30年前存一万定期忘取', url: 'https://example.com/a', rank: 1 },
    { channelId: 'kuaishou', title: '男子30年前存一万定期忘取', url: 'https://example.com/b', rank: 4 },
    { channelId: 'baidu', title: '男子30年前存一万定期忘取法院判了', url: 'https://example.com/c', rank: 8 },
    { channelId: 'weibo', title: '另一条完全不同的事件', url: 'https://example.com/d', rank: 3 },
  ]);
  assert.equal(groups.length, 2);
  assert.equal(groups[0].sources.length, 3);
  assert.equal(groups[1].sources.length, 1);
});

test('the chart renders missing intervals and the dialog shows one title with three links', () => {
  const elements = new Map();
  context.document = {
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, { innerHTML: '', textContent: '', showModal() {} });
      return elements.get(id);
    },
  };
  context.escapeHtml = value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;');
  context.bindTopicButtons = () => {};
  context.CHANNELS = {};
  context.TOPIC_LABELS = {};
  context.relatedItems = () => [
    { channel: 'weibo', title: '男子30年前存一万定期忘取', url: 'https://example.com/a' },
    { channel: 'kuaishou', title: '男子30年前存一万定期忘取', url: 'https://example.com/b' },
    { channel: 'baidu', title: '男子30年前存一万定期忘取法院判了', url: 'https://example.com/c' },
  ];
  context.renderRankFlow('chart', { times: ['09:00', '10:00', '11:00'], rows: [{
    topic: '新热点', query: 'new', ranks: [null, null, 10],
    source: '哔哩哔哩', ranking: '视频排行', tenure: '1/3 个切片', tone: 'new', state: '新上榜',
  }] });
  assert.equal((elements.get('chart').innerHTML.match(/class="rank-absence"/g) || []).length, 2);
  assert.equal((elements.get('chart').innerHTML.match(/class="rank-point /g) || []).length, 1);
  assert.match(elements.get('chart').innerHTML, /09:00未上榜/);
  context.openTopic('topic');
  assert.match(elements.get('topicDialogTitle').textContent, /1 条关联内容/);
  assert.equal((elements.get('topicDialogBody').innerHTML.match(/class="topic-result-title"/g) || []).length, 1);
  assert.equal((elements.get('topicDialogBody').innerHTML.match(/class="topic-source"/g) || []).length, 3);
});

test('one deduplicated destination opens directly', () => {
  const opened = [];
  context.window.open = (...args) => opened.push(args);
  context.relatedItems = () => [
    { channel: 'weibo', title: '同一件事的新闻标题', url: 'https://example.com/one' },
    { channel: 'weibo', title: '同一件事的新闻标题', url: 'https://example.com/one?rank=2' },
  ];
  context.openTopic('same');
  assert.equal(opened.length, 1);
  assert.equal(opened[0][0], 'https://example.com/one');
});

test('channel names from published JSON reach the DOM only through escapeHtml', () => {
  // applyLatest() replaces the build-time channel name with snapshot.channelName,
  // so a source that renames a channel could otherwise break attributes or inject
  // markup into the card header, the ranking tabs and the visibility drawer.
  assert.ok(html.includes('CHANNELS[key].name = snapshot.channelName'), 'channel name is JSON-derived');
  for (const sink of ['${channel.name}', '${CHANNELS[key].name}', ': activeRanking}']) {
    assert.equal(html.includes(sink), false, `unescaped name reaches a sink: ${sink}`);
  }
  assert.ok(html.includes('${escapeHtml(channel.name)}'));
  assert.ok(html.includes('${escapeHtml(CHANNELS[key].name)}'));
  assert.ok(html.includes(': escapeHtml(activeRanking)}'));
});

test('relative time formatting, theme resolution, category grouping, and search matching work cleanly', () => {
  context.DISPLAY_THEMES = { system: '跟随系统', editorial: '编辑部浅色', night: '夜间阅读' };
  context.CATEGORY_GROUPS = [
    { id: 'all', label: '全部' },
    { id: 'tech', label: '科技开发', categories: ['developer', 'ai'] },
    { id: 'finance', label: '财经', categories: ['finance'] },
  ];
  context.shortDateTime = value => String(value || '').slice(5, 16);

  assert.equal(context.resolveTheme('system', true), 'night');
  assert.equal(context.resolveTheme('system', false), 'editorial');
  assert.equal(context.resolveTheme('night', false), 'night');

  const base = Date.parse('2026-12-18T10:00:00+08:00');
  assert.equal(context.formatRelativeTime('2026-12-18 09:59:40', base), '刚刚');
  assert.equal(context.formatRelativeTime('2026-12-18 09:45:00', base), '15 分钟前');
  assert.equal(context.formatRelativeTime('2026-12-18 07:00:00', base), '3 小时前');
  assert.equal(context.formatRelativeTime('2026-12-16 09:00:00', base), '2 天前');

  assert.equal(context.categoryGroupFor('ai'), 'tech');
  assert.equal(context.categoryGroupFor('finance'), 'finance');

  const matched = context.matchingChannelRows([
    { title: 'DeepSeek V4 发布' },
    { title: '普通新闻一条' },
  ], 'deepseek');
  assert.equal(matched.length, 1);
  assert.equal(matched[0].title, 'DeepSeek V4 发布');
});
