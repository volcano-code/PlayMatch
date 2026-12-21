import { expect, test } from '@playwright/test';

test('the 500-game release paginates without duplicates and coverage reflects all catalog pages', async ({ page, request }) => {
  const games = [];
  for (let offset = 0; offset < 500; offset += 100) {
    const batch = await (await request.get(`/api/v1/games?limit=100&offset=${offset}`)).json();
    expect(batch.total).toBe(500);
    expect(batch.items).toHaveLength(100);
    games.push(...batch.items);
  }
  expect(new Set(games.map(g => g.id)).size).toBe(500);
  const last = await (await request.get('/api/v1/games?limit=24&offset=480')).json();
  expect(last.items).toEqual(games.slice(480));
  const countMode = (mode: string) => games.filter(g => g.details.play_modes.includes(mode)).length;
  const stats = {
    '当前目录': games.length,
    '简体中文': games.filter(g => g.chinese_support === 'verified').length,
    '单人模式': countMode('single'),
    '在线合作': countMode('online'),
    '本地合作': countMode('local'),
    '合作人数有据': games.filter(g => Object.keys(g.details.party_sizes).length).length,
  };
  expect(stats).toEqual({
    '当前目录': 500,
    '简体中文': 498,
    '单人模式': 438,
    '在线合作': 182,
    '本地合作': 42,
    '合作人数有据': 15,
  });
  await page.goto('/');
  const coverage = page.getByRole('region', { name: '目录覆盖与证据范围' });
  for (const [label, count] of Object.entries(stats)) {
    await expect(coverage.locator('dl > div').filter({ hasText: label }).locator('dd')).toHaveText(`${count} 款`);
  }
  await expect(coverage).toContainText('第三方 Steam 历史快照');
  await expect(coverage).toContainText('不是独立玩家评测');
  const cards = page.getByTestId('game-card');
  await expect(cards).toHaveCount(24);
  await expect(cards.first()).toContainText(games[0].title_zh || games[0].title);
  await page.getByRole('button', { name: '下一页', exact: true }).click();
  await expect(cards).toHaveCount(24);
  await expect(cards.first()).toContainText(games[24].title_zh || games[24].title);
  await expect(page.getByRole('button', { name: '下一页', exact: true })).toBeEnabled();
});

test('editorial abbreviation is found by real catalog and recommendation paths', async ({ page, request }) => {
  const search = await (await request.get('/api/v1/games?q=BG3')).json();
  expect(search.items[0].steam_app_id).toBe(1086940);
  await page.goto('/');
  await page.getByLabel('购买地区').selectOption('CN');
  await page.getByLabel('描述你想玩的游戏', { exact: true }).fill('BG3');
  await page.getByRole('button', { name: '为我推荐', exact: true }).click();
  await expect(page.getByRole('button', { name: '回到游戏目录' })).toBeVisible();
  await expect(page.getByTestId('game-card').first()).toContainText('博德之门3');
});

test('coverage failure is labeled rather than asserting a complete catalog (synthetic failure)', async ({ page }) => {
  await page.route('**/api/v1/catalog/coverage', route => route.fulfill({ status: 503, json: { detail: 'Synthetic coverage failure' } }));
  await page.goto('/');
  await expect(page.getByRole('region', { name: '目录覆盖与证据范围' })).toContainText('暂时无法读取覆盖统计');
  await expect(page.getByTestId('game-card')).toHaveCount(24);
});
