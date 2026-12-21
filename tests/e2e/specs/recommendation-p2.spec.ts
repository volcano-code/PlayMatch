import { expect, test, type Page } from '@playwright/test';
import { randomUUID } from 'node:crypto';

async function root(page: Page, query: string) {
  await page.getByLabel('购买地区').selectOption('CN');
  await page.getByLabel('描述你想玩的游戏', { exact: true }).fill(query);
  await page.getByRole('button', { name: '为我推荐', exact: true }).click();
  await expect(page.getByText('第 1 轮', { exact: true })).toBeVisible();
}

test('four-player online recommendations show sourced PC details and keep local counts separate', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/');
  await expect(page.getByTestId('game-card')).toHaveCount(24);
  await root(page, '星露谷物语，4 人在线合作，必须中文');
  const conditions = page.getByRole('region', { name: '本轮推荐条件' });
  await expect(conditions).toContainText('4 人');
  await expect(conditions).not.toContainText('未找到符合全部条件');
  const card = page.getByTestId('game-card').filter({ hasText: '星露谷物语' });
  await expect(card.getByText('在线合作 2–8 人', { exact: true })).toBeVisible();
  await expect(card.getByText('本地合作', { exact: true })).toBeVisible();
  await card.getByRole('button', { name: '查看 星露谷物语 详情与报价' }).click();
  const drawer = page.getByRole('dialog', { name: '游戏详情与报价' });
  const facts = drawer.locator('dl');
  await expect(facts.getByText('单人', { exact: true })).toBeVisible();
  await expect(facts).toContainText('在线合作 2–8 人');
  await expect(facts).toContainText('本地合作 · 人数待核验');
  await expect(facts.getByText('ConcernedApe', { exact: true })).toHaveCount(2);
  await expect(facts).toContainText('2016-02-26');
  await expect(facts.getByRole('link', { name: /第三方 Steam 历史快照/ })).toHaveAttribute('href', /^https:\/\/huggingface\.co\//);
  await expect(drawer).toContainText('总计 2 至 8 人');
  expect(await drawer.evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true);
});

test('anonymous continuation uses the capability header and preserves hard conditions', async ({
  page,
}) => {
  await page.goto('/');
  await expect(page.getByTestId('game-card')).toHaveCount(24);
  await expect(page.getByLabel('偏好排序')).toHaveCount(0);
  await page.getByLabel('证据重排', { exact: true }).check();
  await root(page, '72 人在线合作，必须中文');
  const panel = page.getByRole('region', { name: '本轮推荐条件' });
  await expect(panel).toContainText('72 人在线合作');
  await expect(panel).toContainText('只取消人数限制');
  await expect(page.getByTestId('game-card')).toHaveCount(0);
  await panel.getByLabel('不再限定人数').check();
  await expect(panel.getByLabel('补充条件')).not.toHaveValue('');
  const next = page.waitForRequest((r) => r.method() === 'POST' && r.url().endsWith('/api/v1/runs'));
  await panel.getByRole('button', { name: '继续推荐' }).click();
  const request = await next;
  expect(request.headers()['x-run-token']).toBeTruthy();
  expect(request.url()).not.toContain(request.headers()['x-run-token']);
  expect(request.postData()).not.toContain(request.headers()['x-run-token']);
  expect(request.postDataJSON()).toEqual({
    query: '继续找在线合作游戏',
    parent_run_id: expect.any(String),
    release_player_count: true,
    rerank: true,
  });
  await expect(panel).toContainText('第 2 轮');
  await expect(panel).toContainText('中国大陆');
  await expect(panel).toContainText('支持中文');
  await expect(panel).toContainText('在线合作');
  await expect(panel.getByLabel('不再限定人数')).toHaveCount(0);
  await expect(page.getByTestId('game-card').first()).toBeVisible();
  await expect(page.getByTestId('retrieval-status')).toContainText('已使用证据重排');
  await panel.getByRole('button', { name: '不要恐怖' }).click();
  await expect(panel.getByLabel('补充条件')).toHaveValue('不要恐怖');
  await panel.getByLabel('补充条件').press('Enter');
  await expect(panel).toContainText('第 3 轮');
  await expect(panel).toContainText('排除恐怖内容');
  await panel.getByLabel('补充条件').fill('更喜欢解谜');
  await panel.getByRole('button', { name: '继续推荐' }).click();
  await expect(panel).toContainText('已达到四轮上限');
  await expect(panel.getByLabel('补充条件')).toHaveCount(0);
  await panel.getByRole('button', { name: '重新设置条件' }).click();
  await expect(page.getByLabel('描述你想玩的游戏', { exact: true })).toBeFocused();
  expect(await page.evaluate(() => JSON.stringify(window.sessionStorage))).not.toContain('更喜欢解谜');
});

test('mobile follow-up keeps text on failed creation and supports a retry', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto('/');
  await expect(page.getByTestId('game-card')).toHaveCount(24);
  await root(page, '太空探索');
  const panel = page.getByRole('region', { name: '本轮推荐条件' });
  await expect(panel.getByRole('button', { name: '继续推荐' })).toBeDisabled();
  await panel.getByRole('button', { name: '必须支持中文' }).click();
  await page.route(
    '**/api/v1/runs',
    (route) => route.fulfill({ status: 503, json: { detail: '模拟暂时不可用' } }),
    { times: 1 },
  );
  await panel.getByRole('button', { name: '继续推荐' }).click();
  await expect(page.getByText('模拟暂时不可用')).toBeVisible();
  await expect(panel.getByLabel('补充条件')).toHaveValue('必须支持中文');
  await panel.getByRole('button', { name: '继续推荐' }).click();
  await expect(panel).toContainText('第 2 轮');
  await expect(panel).toContainText('支持中文');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('personalization reflects account feedback and is cleared on logout', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByTestId('game-card')).toHaveCount(24);
  await page.getByRole('button', { name: '登录 / 注册' }).click();
  const auth = page.getByRole('dialog').filter({ has: page.getByRole('group', { name: '账户操作' }) });
  await auth.getByRole('button', { name: '注册', exact: true }).click();
  await auth.getByLabel('邮箱', { exact: true }).fill('p2-' + randomUUID() + '@example.test');
  await auth.getByLabel('密码', { exact: true }).fill('PlayMatch-e2e-only-582!');
  const registration = page.waitForResponse(r => r.request().method() === 'POST' && r.url().endsWith('/api/v1/auth/register'));
  await auth.getByRole('button', { name: '创建账户', exact: true }).click();
  expect((await registration).status()).toBe(201);
  await expect(page.getByRole('button', { name: '退出登录' })).toBeVisible();
  const toggle = page.getByLabel('偏好排序', { exact: true });
  await expect(toggle).not.toBeChecked();
  await toggle.check();
  await root(page, '太空探索');
  await expect(page.getByTestId('retrieval-status')).toContainText('未使用偏好排序');
  const first = page.getByTestId('game-card').first();
  await first.getByRole('button', { name: '喜欢这款' }).click();
  await expect(first.getByRole('button', { name: '已喜欢' })).toBeVisible();
  await page.getByLabel('补充条件').fill('太空探索');
  const next = page.waitForRequest((r) => r.method() === 'POST' && r.url().endsWith('/api/v1/runs'));
  await page.getByRole('button', { name: '继续推荐' }).click();
  expect((await next).headers()['x-run-token']).toBeUndefined();
  await expect(page.getByTestId('retrieval-status')).toContainText('已使用偏好排序');
  await page.getByRole('button', { name: '退出登录' }).click();
  await expect(page.getByRole('button', { name: '登录 / 注册' })).toBeVisible();
  await expect(toggle).toHaveCount(0);
  await expect(page.getByLabel('补充条件')).toHaveCount(0);
});
