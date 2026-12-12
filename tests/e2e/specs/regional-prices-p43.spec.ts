import { test, expect, type Page } from '@playwright/test';

async function openDetails(page: Page) {
  await page.getByTestId('game-card').first().getByRole('button', { name: /^查看 .* 详情与报价$/ }).click();
  return page.getByRole('dialog', { name: '游戏详情与报价' });
}

test('US and CN cache, currency, provenance and budgets stay separate for the same game', async ({ page }) => {
  await page.goto('/');
  const country = page.getByLabel('购买地区');
  const budget = page.getByLabel('预算上限');
  await budget.fill('6.99');
  const us = await openDetails(page);
  await expect(us).toContainText(/USD\s*7\.99/);
  await expect(us).toContainText('CheapShark');
  await expect(us).toContainText('商店条目，具体版本待核验');
  await page.keyboard.press('Escape');

  await country.selectOption('CN');
  await expect(budget).toHaveValue('');
  await budget.fill('88');
  await expect(page.getByText(/人民币报价来自 Steam 商店/)).toBeVisible();
  const response = page.waitForResponse(r => r.url().endsWith('/offers?country=CN'));
  const cn = await openDetails(page);
  const data = await (await response).json();
  expect(data.provider).toBe('steam_store');
  expect(data.best_offer_id).toBeNull();
  await expect(cn).toContainText(/CNY\s*26\.88/);
  await expect(cn.locator('del')).toHaveText(/CNY\s*38\.88/);
  await expect(cn).toContainText('应用页报价，具体版本待核验');
  await expect(cn).toContainText('激活地区待核验');
  await expect(cn).toContainText('AppID ' + data.steam_app_id);
  await expect(cn.locator('time')).toHaveAttribute('datetime', data.fetched_at);
  await expect(cn.getByRole('link', { name: 'Steam 商店', exact: true })).toHaveAttribute(
    'href', `https://store.steampowered.com/app/${data.steam_app_id}/?cc=cn`
  );
  await expect(cn).not.toContainText(/USD|最低|已匹配购买包|激活地区已核验/);
  await page.keyboard.press('Escape');
  await country.selectOption('US');
  await expect(budget).toHaveValue('6.99');
  await country.selectOption('CN');
  await expect(budget).toHaveValue('88');
});

test('a matched package does not establish activation, and a failed refresh removes stale amounts', async ({ page }) => {
  await page.route('**/offers?country=CN', async route => {
    const data = await (await route.fetch()).json();
    Object.assign(data.offers[0], { edition_scope: 'package', package_id: 13 });
    await route.fulfill({ json: data });
  });
  await page.goto('/');
  await page.getByLabel('购买地区').selectOption('CN');
  const drawer = await openDetails(page);
  await expect(drawer).toContainText('已匹配购买包 #13');
  await expect(drawer).toContainText('激活地区待核验');
  await expect(drawer).not.toContainText('激活地区已核验');
  await page.route('**/offers?country=CN', route =>
    route.fulfill({ status: 503, json: { detail: '模拟报价请求失败' } })
  );
  await drawer.getByRole('button', { name: '刷新报价' }).click();
  await expect(drawer).toContainText('模拟报价请求失败');
  await expect(drawer).not.toContainText(/26\.88|购买包 #13/);
});

test('disabled CN pricing is distinct from a temporarily unavailable source; neither falls back to USD', async ({ page }) => {
  await page.route('**/capabilities', async route => {
    const data = await (await route.fetch()).json();
    data.pricing_regions.CN.enabled = false;
    data.supported_price_countries = ['US'];
    await route.fulfill({ json: data });
  });
  let disabled = true;
  await page.route('**/offers?country=CN', async route => {
    const data = await (await route.fetch()).json();
    await route.fulfill({ json: {
      ...data, supported: !disabled, status: disabled ? 'unsupported' : 'unavailable',
      currency: disabled ? null : 'CNY', offers: [], notices: [], fetched_at: null,
    } });
  });
  await page.goto('/');
  await page.getByLabel('购买地区').selectOption('CN');
  await expect(page.getByText(/中国大陆报价未启用/)).toBeVisible();
  const drawer = await openDetails(page);
  await expect(drawer).toContainText('当前地区报价未启用');
  await expect(drawer).not.toContainText(/26\.88|USD/);
  disabled = false;
  await drawer.getByRole('button', { name: '刷新报价' }).click();
  await expect(drawer).toContainText('报价来源暂不可用');
  await expect(drawer).not.toContainText(/26\.88|USD|0\.00/);
});

test('a synthetic CN observation above budget keeps the recommendation and its caveat', async ({ page }) => {
  await page.goto('/');
  await page.getByLabel('购买地区').selectOption('CN');
  await page.getByLabel('预算上限').fill('1.00');
  await page.getByLabel('描述你想玩的游戏', { exact: true }).fill('太空探索');
  await page.getByRole('button', { name: '为我推荐', exact: true }).click();
  await expect(page.getByRole('button', { name: '回到游戏目录' })).toBeVisible();
  const card = page.getByTestId('game-card').first();
  await expect(card).toContainText(/Steam.*26\.88.*CNY/);
  await expect(card).toContainText('高于输入金额');
  await expect(card).toContainText('预算尚未核验');
});

test('resuming a CN task restores its region, and switching to US hides its CN observation', async ({ page }) => {
  await page.goto('/');
  const country = page.getByLabel('购买地区');
  await country.selectOption('CN');
  await page.getByLabel('预算上限').fill('1');
  await page.getByLabel('描述你想玩的游戏', { exact: true }).fill('太空探索');
  await page.getByRole('button', { name: '为我推荐', exact: true }).click();
  const restored = page.getByRole('button', { name: '回到游戏目录' });
  await expect(restored).toBeVisible();
  await page.reload();
  await page.getByRole('button', { name: '继续查看原任务' }).click();
  await expect(restored).toBeVisible();
  await expect(country).toHaveValue('CN');
  await expect(await openDetails(page)).toContainText(/CNY\s*26\.88/);
  await page.keyboard.press('Escape');
  await country.selectOption('US');
  await expect(page.getByTestId('game-card').first()).not.toContainText('CNY');
  const drawer = await openDetails(page);
  await expect(drawer).toContainText(/USD\s*7\.99/);
  await expect(drawer).not.toContainText(/CNY|26\.88/);
  await page.keyboard.press('Escape');

  // A resumed task may first be queued without a parsed country.
  await page.reload();
  await page.route(/\/api\/v1\/runs\/[^/]+$/, async route => {
    const data = await (await route.fetch()).json();
    await route.fulfill({ json: { ...data, status: 'queued', intent: {}, results: [] } });
  }, { times: 1 });
  await page.getByRole('button', { name: '继续查看原任务' }).click();
  await expect(restored).toBeVisible();
  await expect(country).toHaveValue('CN');
});
