import { test, expect } from '@playwright/test';

test('real disabled metadata worker does not imply a populated Steam recommendation corpus', async ({ page }) => {
  await page.goto('/');
  const section = page.getByRole('region', { name: '自动资料补全与推荐接入' });
  await expect(section.getByText('自动资料补全未启用', { exact: true })).toBeVisible();
  await expect(section).toContainText('自动补全且有效 0 款');
  await expect(section).toContainText('有效推荐资料 500 款');
  await expect(section).toContainText('不是全库向量检索');
  await expect(section.getByTestId('metadata-quality')).toContainText('尚无已持久化的质量观测');
  await expect(section).toContainText('零计数不表示上游健康');
});

test('synthetic metadata status outage recovers through a read-only refresh', async ({ page }) => {
  let unavailable = true;
  await page.route('**/api/v1/catalog/enrichment/status', async route => {
    expect(route.request().method()).toBe('GET');
    if (unavailable) await route.fulfill({ status: 503, json: { detail: 'synthetic outage' } });
    else await route.continue();
  });
  await page.goto('/');
  const section = page.getByRole('region', { name: '自动资料补全与推荐接入' });
  await expect(section.getByRole('alert')).toContainText('资料状态读取失败');
  unavailable = false;
  await section.getByRole('button', { name: '刷新资料状态' }).click();
  await expect(section.getByText('自动资料补全未启用', { exact: true })).toBeVisible();
});

// These observations are synthetic HTTP contract fixtures, not live upstream results.
const syntheticStatus = {
  status: 'ready', enabled: true, configured: true, worker_recent: true,
  jobs_by_state: { ready: 2, unmatched: 1, rejected: 1 },
  eligible_metadata: 50, automatic_metadata: 2,
  last_success_at: 1791676800, last_error: null, next_request_at: 0,
  reserved_requests_today: 51, request_budget: 600, refresh_seconds: 604800,
  retrieval_candidate_limit: 256, notes: [],
  metadata_provider: 'steam_rawg', rawg_configured: true,
};

const syntheticQuality = {
  status: 'observed', window_days: 30, window_start_at: 1791504000,
  observed_batches: 2, last_observed_at: 1791676800, notes: [],
  providers: [
    {
      provider: 'steam_store', requests: 8, succeeded: 7, failed: 1, auth_requests: 0,
      duration_ms_total: 2400, duration_ms_max: 1000, mean_duration_ms: 300,
      accepted: 3, rejected: 1, skipped: 1,
      reasons: { 'request:rate_limited': 1, 'record:identity_conflict': 1 },
      fields: { description: 2, platforms: 3, genres: 3, themes: 1, chinese_support: 1, coop: 0, horror: 0 },
    },
    {
      provider: 'rawg', requests: 2, succeeded: 2, failed: 0, auth_requests: 0,
      duration_ms_total: 500, duration_ms_max: 300, mean_duration_ms: 250,
      accepted: 0, rejected: 1, skipped: 1,
      reasons: { 'record:future-code-sensitive-fixture-text': 1 }, fields: {},
    },
  ],
};

test('synthetic provider quality separates reservations, HTTP requests and accepted field observations', async ({ page }) => {
  const methods: string[] = [];
  let unavailable = false;
  await page.route('**/api/v1/catalog/enrichment/status', async route => {
    methods.push(route.request().method());
    if (unavailable) await route.fulfill({ status: 503, json: { detail: 'synthetic quality outage' } });
    else await route.fulfill({ json: { ...syntheticStatus, quality: syntheticQuality } });
  });
  await page.goto('/');
  const section = page.getByRole('region', { name: '自动资料补全与推荐接入' });
  const quality = section.getByTestId('metadata-quality');
  await expect(section).toContainText('今日请求额度预留 51 / 600 单位');
  await expect(section).toContainText('不是实际 HTTP 请求数');
  await expect(quality).toContainText('已记录 2 个批次');
  await expect(quality).toContainText('同一游戏可被重复观测');
  await expect(quality).toContainText('尚未持久化的请求可能缺失');
  const steam = quality.getByRole('region', { name: 'Steam Store 质量观测' });
  await expect(steam).toContainText(/已记录 HTTP 请求\s*8 次/);
  await expect(steam).toContainText('资料校验通过 3 次');
  await expect(steam).toContainText('请求累计耗时 2.4 秒');
  await steam.getByText('查看字段覆盖与原因', { exact: true }).click();
  await expect(steam.getByRole('row').filter({ has: page.getByRole('rowheader', { name: '简介', exact: true }) })).toContainText('2 / 3（66.7%）');
  await expect(steam).toContainText('请求：上游限流：1 次');
  await expect(steam).toContainText('资料：身份不一致：1 次');
  const rawg = quality.getByRole('region', { name: 'RAWG 质量观测' });
  await rawg.getByText('查看字段覆盖与原因', { exact: true }).click();
  await expect(rawg.getByRole('row').filter({ has: page.getByRole('rowheader', { name: '简介', exact: true }) })).toContainText('无通过观测，无法计算');
  await expect(rawg).toContainText('其他已分类原因：1 次');
  await expect(section).not.toContainText('sensitive-fixture-text');

  unavailable = true;
  await section.getByRole('button', { name: '刷新资料状态' }).click();
  await expect(section.getByRole('alert')).toContainText('资料状态读取失败');
  await expect(quality).toHaveCount(0);
  expect(methods.length).toBeGreaterThanOrEqual(2);
  expect(methods.every(method => method === 'GET')).toBe(true);
});

test('synthetic legacy status without quality keeps existing counts and does not manufacture zero observations', async ({ page }) => {
  await page.route('**/api/v1/catalog/enrichment/status', async route => {
    expect(route.request().method()).toBe('GET');
    const { metadata_provider, rawg_configured, ...legacy } = syntheticStatus;
    void metadata_provider;
    void rawg_configured;
    await route.fulfill({ json: legacy });
  });
  await page.goto('/');
  const section = page.getByRole('region', { name: '自动资料补全与推荐接入' });
  await expect(section).toContainText('有效推荐资料 50 款');
  await expect(section).toContainText('当前资料源：资料源未报告');
  await expect(section.getByTestId('metadata-quality')).toContainText('此服务尚未提供质量观测');
  await expect(section.getByTestId('metadata-quality')).not.toContainText('已记录 0 个批次');
});
