import { test, expect, type Page } from '@playwright/test';
import { randomUUID } from 'node:crypto';

async function prepare(page: Page, country: 'US' | 'CN' = 'US', target: number | null = 1000) {
  const registered = await page.request.post('/api/v1/auth/register', {data: {
    email:`alerts-${randomUUID()}@example.test`, password:'Alert-e2e-only-584!'
  }});
  expect(registered.status()).toBe(201);
  const games = await (await page.request.get('/api/v1/games?limit=1')).json();
  const game = games.items[0];
  const saved = await page.request.post('/api/v1/watchlist', {data: {
    game_id:game.id, target_minor:target, country, currency:country === 'US' ? 'USD' : 'CNY'
  }});
  expect(saved.status()).toBe(200);
  await page.goto('/');
  await expect(page.getByRole('button', {name:'退出登录'})).toBeVisible();
  await page.getByRole('button', {name:/^我的收藏/}).click();
  return game;
}

test('explicit consent -> query -> SQL outbox -> inbox read/delete (synthetic provider only)', async ({page}) => {
  const game = await prepare(page);
  const control = page.getByRole('region', {name:`${game.title_zh || game.title} 查价提醒`});
  await expect(control.getByRole('button', {name:'开启查价提醒'})).toBeDisabled();
  await expect(control).toContainText('不持续抓价、不发送邮件');
  await control.getByRole('checkbox').check();
  await control.getByRole('button', {name:'开启查价提醒'}).click();
  await expect(control).toContainText('等待你主动查价');
  const response = page.waitForResponse(r => r.url().endsWith(`/watchlist/${game.id}/check`));
  await control.getByRole('button', {name:'查价并检查提醒'}).click();
  expect((await (await response).json()).alert_evaluation).toBe('queued');
  await expect(control).toContainText('已生成站内通知');
  await page.getByRole('button', {name:'通知中心', exact:true}).click();
  const card = page.getByTestId('notification-card');
  await expect(card).toHaveCount(1);
  await expect(card).toContainText('Synthetic E2E Store');
  await expect(card).toContainText('7.99');
  await expect(card).toContainText('购买资格未核验');
  await card.getByRole('button', {name:'标为已读'}).click();
  await expect(card.getByText('已读', {exact:true})).toBeVisible();
  await page.reload();
  await page.getByRole('button', {name:'通知中心', exact:true}).click();
  await expect(card).toHaveCount(1);
  await expect(card.getByText('已读', {exact:true})).toBeVisible();
  await card.getByRole('button', {name:'删除通知'}).click();
  await expect(page.getByRole('heading', {name:'还没有站内通知'})).toBeVisible();
  await page.getByRole('button', {name:/^我的收藏/}).click();
  await expect(control).toContainText('本次提醒已结束');
  await expect(control.getByRole('button', {name:'开启查价提醒'})).toBeDisabled();
});

test('inbox data is removed on logout; only the owner sees notification history', async ({page}) => {
  const game = await prepare(page);
  const enabled = await page.request.put(`/api/v1/watchlist/${game.id}/alert`, {data:{enabled:true, expected_version:0, consent_version:'observed-usd-inapp-v1'}});
  expect(enabled.ok()).toBe(true);
  const checked = await page.request.post(`/api/v1/watchlist/${game.id}/check`);
  expect((await checked.json()).alert_evaluation).toBe('queued');
  // The API queued the event. Wait for the independent outbox before testing account isolation.
  await expect.poll(async () => {
    const inbox = await page.request.get('/api/v1/notifications');
    expect(inbox.ok()).toBe(true);
    return (await inbox.json()).items.map((item: {payload: {game_id: string}}) => item.payload.game_id);
  }).toEqual([game.id]);
  await page.getByRole('button', {name:'通知中心',exact:true}).click();
  await expect(page.getByTestId('notification-card')).toHaveCount(1);
  // Hold the response so navigating during sign-out is tested deterministically.
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  await page.route('**/api/v1/auth/logout', async route => {
    const response = await route.fetch();
    await pending;
    await route.fulfill({response});
  });
  await page.getByRole('button', {name:'退出登录'}).click();
  try {
    await expect(page.getByRole('button', {name:'通知中心',exact:true})).toBeDisabled();
    await expect(page.getByRole('button', {name:'正在退出'})).toBeDisabled();
  } finally {
    release();
  }
  await expect(page.getByRole('button', {name:'登录 / 注册'})).toBeVisible();
  await page.getByRole('button', {name:'通知中心',exact:true}).click();
  await expect(page.getByRole('heading', {name:'登录后查看你的通知'})).toBeVisible();
  await expect(page.getByTestId('notification-card')).toHaveCount(0);
  const another = await page.request.post('/api/v1/auth/register', {data:{email:`new-${randomUUID()}@example.test`,password:'Other-e2e-only-582!'}});
  expect(another.status()).toBe(201);
  await page.reload();
  await page.getByRole('button', {name:'通知中心',exact:true}).click();
  await expect(page.getByRole('heading', {name:'还没有站内通知'})).toBeVisible();
  await expect(page.getByTestId('notification-card')).toHaveCount(0);
});

test('closing pending consent cancels future checks without removing target', async ({page}) => {
  const game = await prepare(page);
  const control=page.getByRole('region', {name:`${game.title_zh || game.title} 查价提醒`});
  await control.getByRole('checkbox').check();
  await control.getByRole('button', {name:'开启查价提醒'}).click();
  await control.getByRole('button', {name:'关闭查价提醒'}).click();
  await expect(control).toContainText('查价提醒未开启');
  const saved=await (await page.request.get('/api/v1/watchlist')).json();
  expect(saved.items[0].target_minor).toBe(1000);
  expect(saved.items[0].alert.state).toBe('off');
  expect((await page.request.post(`/api/v1/watchlist/${game.id}/check`)).status()).toBe(409);
});

test('a one-shot CN check at the exact target delivers a scoped Steam receipt on mobile', async ({page}) => {
  await page.setViewportSize({width:390, height:844});
  let checks = 0;
  page.on('request', r => {if (r.url().endsWith('/check') && r.method() === 'POST') checks++;});
  const game = await prepare(page, 'CN', 2688);
  const control = page.getByRole('region', {name:`${game.title_zh || game.title} 查价提醒`});
  const enable = control.getByRole('button', {name:'开启查价提醒'});
  await expect(control.getByRole('checkbox')).not.toBeChecked();
  await expect(enable).toBeDisabled();
  await expect(control).toContainText('Steam 商店中国区 CNY');
  await expect(control).not.toContainText('USD');
  await expect(control.getByRole('button', {name:'查价并检查提醒'})).toHaveCount(0);
  const saved = await (await page.request.get('/api/v1/watchlist')).json();
  expect(saved.items[0].game.id).toBe(game.id);
  expect(saved.items[0].alert.state).toBe('off');
  expect((await (await page.request.get('/api/v1/notifications')).json()).total).toBe(0);
  const consent = page.waitForRequest(r => r.method() === 'PUT' && r.url().endsWith('/alert'));
  await control.getByRole('checkbox').check();
  await enable.click();
  expect((await consent).postDataJSON().consent_version).toBe('observed-cny-inapp-v1');
  const response = page.waitForResponse(r => r.url().endsWith(`/watchlist/${game.id}/check`));
  const check = control.getByRole('button', {name:'查价并检查提醒'});
  await expect(check).toBeVisible();
  expect(checks).toBe(0);
  await check.click();
  expect(await (await response).json()).toMatchObject({
    country: 'CN', currency:'CNY', provider:'steam_store', alert_evaluation:'queued',
    steam_app_id:game.steam_app_id, best_offer_id:null,
  });
  await expect(control).toContainText('已生成站内通知');
  await expect(control.getByRole('checkbox')).not.toBeChecked();
  await expect(enable).toBeDisabled();
  await page.getByRole('button', {name:'通知中心', exact:true}).click();
  const card = page.getByTestId('notification-card');
  await expect(card).toHaveCount(1);
  expect(checks).toBe(1);
  await expect(card).toContainText(/CNY\s*26\.88/);
  await expect(card).toContainText(/目标价 CNY\s*26\.88/);
  await expect(card).toContainText(`中国大陆 · Steam 商店 · AppID ${game.steam_app_id}`);
  await expect(card).toContainText('应用页报价，具体版本待核验');
  await expect(card).toContainText('购买资格未核验');
  await expect(card.locator('time')).toHaveAttribute('datetime', /T/);
  await expect(card).not.toContainText(/USD|CheapShark/);
  await expect(card.getByRole('link')).toHaveAttribute('href', `https://store.steampowered.com/app/${game.steam_app_id}/?cc=cn`);
  await expect(card).toBeVisible();
  expect(await page.evaluate(() => document.body.scrollWidth)).toBeLessThanOrEqual(390);
});

test('above-target CN prices keep the alert armed, and disabling a market still allows cancellation', async ({page}) => {
  const game = await prepare(page, 'CN', 2687);
  const control = page.getByRole('region', {name:`${game.title_zh || game.title} 查价提醒`});
  await control.getByRole('checkbox').check();
  await control.getByRole('button', {name:'开启查价提醒'}).click();
  await control.getByRole('button', {name:'查价并检查提醒'}).click();
  await expect(control).toContainText('高于目标价');
  await expect(control).toContainText('等待你主动查价');
  const inbox = await page.request.get('/api/v1/notifications');
  expect((await inbox.json()).total).toBe(0);
  // Synthetic capability downgrade on the client. The revoke uses the real API.
  await page.route('**/api/v1/capabilities', async route => {
    const response = await route.fetch();
    const caps = await response.json();
    caps.price_alerts.supported_price_countries = ['US'];
    delete caps.price_alerts.consent_versions.CN;
    await route.fulfill({response,json:caps});
  });
  await page.reload();
  await page.getByRole('button', {name:/^我的收藏/}).click();
  await expect(control).toContainText('CNY 查价提醒暂不可用');
  await expect(control.getByRole('button', {name:'查价并检查提醒'})).toHaveCount(0);
  await control.getByRole('button', {name:'关闭查价提醒'}).click();
  await expect(control).toContainText('查价提醒未开启');
  await expect(control.getByRole('checkbox')).toHaveCount(0);
  await expect(control.getByRole('button', {name:'开启查价提醒'})).toHaveCount(0);
});
