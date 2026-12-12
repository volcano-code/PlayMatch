import { expect, test, type Page } from '@playwright/test';
import { readFile, writeFile } from 'node:fs/promises';
import { pathToFileURL } from 'node:url';

const template = new URL('../../../scripts/p3_reviewer.html', import.meta.url);
const marker = '__PLAYMATCH_REVIEW_PACK__';
const hostileText = '</script><img src="https://invalid.example/pixel" onerror="alert(1)">';
const candidateId = (n: number) => n.toString(16).padStart(24, '0');
const game = (n: number) => ({
  candidate_id: candidateId(n),
  title: 'Synthetic ' + n,
  title_zh: '测试游戏' + n,
  themes: ['探索', '太空'],
  genres: ['冒险'],
  description: n === 1 ? hostileText : '驾驶飞船去寻找远方的星球。',
});
const pack = {
  schema_version: 1,
  pack_id: 'a'.repeat(64),
  slot: 'B',
  tasks: [
    { case_id: 'q-01', query: '在太空中探索未知的星球', candidates: [game(1), game(2), game(3)] },
    { case_id: 'q-02', query: '想一起建造基地', candidates: [game(4), game(5)] },
  ],
};
const draft = {
  schema_version: 1,
  pack_id: pack.pack_id,
  slot: pack.slot,
  reviewer_id: '',
  human_attested: false,
  grades: { [candidateId(1)]: 0 },
};

async function downloadJson(page: Page, action: string) {
  const downloading = page.waitForEvent('download');
  await page.getByRole('button', { name: action, exact: true }).click();
  const file = await downloading;
  return JSON.parse(await readFile(await file.path(), 'utf8'));
}

async function loadDraft(page: Page, value: unknown) {
  const chooser = page.waitForEvent('filechooser');
  await page.getByRole('button', { name: '恢复草稿' }).click();
  await (await chooser).setFiles({
    name: 'draft.json',
    mimeType: 'application/json',
    buffer: Buffer.from(typeof value === 'string' ? value : JSON.stringify(value)),
  });
}

test.beforeEach(async ({ page }, testInfo) => {
  // Exercise the same file:// path an offline reviewer uses. No API or Python generator required.
  const pagePath = testInfo.outputPath('review.html');
  const html = await readFile(template, 'utf8');
  expect(html.split(marker)).toHaveLength(2);
  const json = JSON.stringify(pack).replaceAll('<', '\\u003c').replaceAll('>', '\\u003e');
  await writeFile(pagePath, html.replace(marker, () => json));
  await page.route(/^https?:/, route => route.abort());
  const requests: string[] = [];
  page.on('request', request => requests.push(request.url()));
  await page.goto(pathToFileURL(pagePath).href);
  await expect(page.getByRole('heading', { name: pack.tasks[0].query })).toBeVisible();
  await expect(page.getByText(hostileText, { exact: true })).toBeVisible();
  await expect(page.locator('img,iframe,script[src],link,a')).toHaveCount(0);
  expect(requests).toEqual([pathToFileURL(pagePath).href]);
  const csp = await page.locator('meta[http-equiv="Content-Security-Policy"]').getAttribute('content');
  expect(csp).toContain("default-src 'none'");
  expect(csp).toContain("connect-src 'none'");
  expect(csp).toMatch(/script-src 'sha256-/);
});

test('keyboard scoring, skipping and corrections keep the right game and question', async ({ page }) => {
  const title = page.getByRole('heading', { level: 3 });
  const count = page.getByRole('progressbar');
  const final = page.getByRole('button', { name: '下载最终报告' });
  const task = page.getByRole('combobox', { name: '选择题目' });
  await expect(final).toBeDisabled();
  const rubric = page.locator('summary');
  await expect(rubric).toContainText('只依据卡片资料');
  await rubric.press('Enter');
  await expect(page.locator('dt')).toHaveText(['0 不相关', '1 弱相关', '2 相关', '3 高度相关']);
  await expect(page.locator('dd')).toHaveText([
    /没有相关证据/, /关键体验缺少证据/, /核心体验符合/, /核心体验与重要细节都有依据/,
  ]);
  await rubric.press('Enter');
  await page.keyboard.press('0');
  await expect(title).toContainText('测试游戏2');
  await expect(count).toHaveAttribute('value', '1');
  expect(await downloadJson(page, '导出草稿')).toEqual(draft);
  await page.keyboard.press('n');
  await expect(title).toContainText('测试游戏3');
  await page.keyboard.press('2');
  await expect(task).toHaveValue('1');
  await expect(title).toContainText('测试游戏4');
  await page.keyboard.press('ArrowLeft');
  await expect(page.getByRole('button', { name: /^2\s*相关$/, pressed: true })).toBeVisible();
  await page.keyboard.press('3');
  await expect(count).toHaveAttribute('value', '2');
  await page.keyboard.press('Control+z');
  await expect(title).toContainText('测试游戏3');
  await expect(page.getByRole('button', { name: /^2\s*相关$/, pressed: true })).toBeVisible();
  await page.getByRole('button', { name: '撤销上次评分' }).click();
  await expect(count).toHaveAttribute('value', '1');
  await page.keyboard.press('ArrowRight');
  await expect(title).toContainText('测试游戏4');
  await task.selectOption('0');
  await expect(title).toContainText('测试游戏2');
  await page.getByRole('button', { name: '游戏 1，测试游戏1，已评 0 分' }).click();
  await expect(title).toContainText('测试游戏1');
  await page.getByRole('button', { name: '跳到未评' }).click();
  await expect(title).toContainText('测试游戏2');
  await expect(final).toBeDisabled();
});

test('restoring a draft never silently replaces work or accepts another pack or invalid grades', async ({ page }) => {
  const status = page.getByRole('status');
  const progress = page.getByRole('progressbar');
  await loadDraft(page, draft);
  await expect(status).toContainText('已恢复草稿');
  await expect(page.getByRole('heading', { level: 3 })).toContainText('测试游戏2');
  const badDrafts = [
    { ...draft, slot: 'A' },
    { ...draft, pack_id: 'b'.repeat(64) },
    { ...draft, schema_version: '1' },
    { ...draft, reviewer_id: '-bad' },
    { ...draft, human_attested: true },
    { ...draft, human_attested: 0 },
    { ...draft, extra: 1 },
    { ...draft, grades: [] },
    { ...draft, grades: { [candidateId(99)]: 1 } },
    ...[true, -1, 2.5, 4, '1'].map(grade => ({ ...draft, grades: { [candidateId(1)]: grade } })),
    JSON.stringify(draft).replace('"grades":{', '"grades":{"' + candidateId(1) + '":2,'),
    'not-json',
    ' '.repeat(65537),
  ];
  for (const invalid of badDrafts) {
    await page.getByRole('button', { name: '跳到未评' }).click();
    await expect(status).toBeEmpty();
    await loadDraft(page, invalid);
    await expect(status).toContainText('无法恢复');
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(progress).toHaveAttribute('value', '1');
  }
  expect(await downloadJson(page, '导出草稿')).toEqual(draft);
  const replacement = {
    ...draft,
    reviewer_id: 'Reviewer-05',
    grades: { [candidateId(2)]: 2, [candidateId(4)]: 3 },
  };
  await loadDraft(page, replacement);
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.keyboard.press('1');
  await page.getByRole('button', { name: '取消' }).click();
  expect(await downloadJson(page, '导出草稿')).toEqual(draft);
  await loadDraft(page, replacement);
  await page.getByRole('button', { name: '确认替换' }).click();
  await expect(progress).toHaveAttribute('value', '2');
  await expect(page.getByRole('button', { name: '撤销上次评分' })).toBeDisabled();
  expect(await downloadJson(page, '导出草稿')).toEqual(replacement);
});

test('mobile layout requires complete grades, valid anonymous ID and fresh manual attestation', async ({ page }) => {
  const reviewer = page.getByRole('textbox', { name: '评审代号' });
  const attested = page.getByRole('checkbox', { name: /独立.*人工评审/ });
  const final = page.getByRole('button', { name: '下载最终报告' });
  for (const width of [320, 390]) {
    await page.setViewportSize({ width, height: 830 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  }
  await reviewer.pressSequentially('A12');
  await expect(page.getByRole('progressbar')).toHaveAttribute('value', '0');
  await expect(attested).toBeDisabled();
  await expect(final).toBeDisabled();
  for (const grade of [0, 1, 2, 3, 0]) {
    await page.getByRole('group', { name: '与本题的相关程度' }).getByRole('button').nth(grade).click();
  }
  await expect(page.getByRole('progressbar')).toHaveAttribute('value', '5');
  await expect(page.getByRole('button', { name: '跳到未评' })).toBeDisabled();
  for (const invalid of ['', 'A1', '-012', 'A/B', 'x'.repeat(33)]) {
    await reviewer.fill(invalid);
    await expect(attested).toBeDisabled();
    await expect(final).toBeDisabled();
  }
  const reviewerId = '1_Reviewer-B';
  await reviewer.fill(reviewerId);
  await expect(final).toBeDisabled();
  await attested.check();
  await expect(final).toBeEnabled();
  await reviewer.fill('new');
  await expect(attested).not.toBeChecked();
  await reviewer.fill(reviewerId);
  await attested.check();
  await page.getByRole('button', { name: /^3\s*高度相关$/ }).click();
  await expect(attested).not.toBeChecked();
  await expect(final).toBeDisabled();
  await attested.check();
  const report = {
    ...draft,
    reviewer_id: reviewerId,
    human_attested: true,
    grades: Object.fromEntries([0, 1, 2, 3, 3].map((v, i) => [candidateId(i + 1), v])),
  };
  expect(await downloadJson(page, '下载最终报告')).toEqual(report);
  expect(await downloadJson(page, '导出草稿')).toEqual({ ...report, human_attested: false });
});
