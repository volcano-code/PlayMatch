import { expect, test, type APIRequestContext } from '@playwright/test';
import { randomUUID } from 'node:crypto';

// Even these synthetic codes and passwords should stay out of CI artifacts.
test.use({ trace: 'off', screenshot: 'off', video: 'off' });

async function readCode(request: APIRequestContext, email: string, purpose: 'verify' | 'reset') {
  let code = '';
  // The API replies before its background delivery task writes to the in-memory mailbox.
  await expect.poll(async () => {
    const response = await request.post('http://127.0.0.1:8100/__e2e/account-code', {
      data: { email, purpose },
    });
    if (response.ok()) code = (await response.json()).code;
    return typeof code === 'string' && /^[0-9]{8}$/.test(code);
  }).toBe(true);
  return code;
}

test('explicit verification and recovery use the isolated mailbox and require a fresh login', async ({ page, request }) => {
  const email = `account-${randomUUID()}@example.test`;
  const password = randomUUID();
  const replacement = randomUUID();
  let sends = 0;
  let resets = 0;
  page.on('request', r => {
    if (r.url().endsWith('/request') && r.method() === 'POST') sends++;
    if (r.url().endsWith('/password-reset/confirm')) resets++;
  });

  await page.goto('/');
  const login = page.getByRole('button', { name: '登录 / 注册' });
  const dialog = page.getByRole('dialog');
  await login.click();
  await dialog.getByRole('button', { name: '注册', exact: true }).click();
  await dialog.getByLabel('邮箱', { exact: true }).fill(email);
  await dialog.getByLabel('密码', { exact: true }).fill(password);
  await dialog.getByRole('button', { name: '创建账户' }).click();
  await page.getByRole('button', { name: '验证邮箱', exact: true }).click();
  const send = dialog.getByRole('button', { name: '发送验证码' });
  const input = dialog.getByLabel('验证码', { exact: true });
  await expect(send).toBeEnabled();
  expect(sends).toBe(0);
  await send.click();
  await expect(dialog.getByRole('button', { name: /秒后重发/ })).toBeDisabled();
  await expect(input).toBeFocused();
  const code = await readCode(request, email, 'verify');
  await input.fill(code === '00000000' ? '00000001' : '00000000');
  await input.press('Enter');
  await expect(dialog.getByRole('alert')).toContainText('验证码');
  await input.fill(code);
  await dialog.getByRole('button', { name: '确认验证' }).click();
  const verified = page.getByRole('button', { name: '邮箱已验证', exact: true });
  await expect(verified).toBeVisible();
  await page.reload();
  await expect(verified).toBeVisible();

  await page.setViewportSize({ width: 320, height: 680 });
  const logout = page.getByRole('button', { name: '退出登录' });
  await expect(logout).toBeInViewport({ ratio: 1 });
  await logout.click();
  await login.click();
  await dialog.getByRole('button', { name: '忘记密码？' }).click();
  await dialog.getByLabel('注册邮箱').fill(email);
  expect(sends).toBe(1);
  await send.click();
  await expect(dialog.getByRole('status')).toContainText('如果');
  await expect(dialog.getByRole('button', { name: /秒后重发/ })).toBeDisabled();
  expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  await input.fill(await readCode(request, email, 'reset'));
  await dialog.getByLabel('新密码', { exact: true }).fill(replacement);
  const repeat = dialog.getByLabel('确认新密码');
  await repeat.fill(password);
  await dialog.getByRole('button', { name: '重置密码' }).click();
  await expect(dialog.getByRole('alert')).toContainText('不一致');
  expect(resets).toBe(0);
  await repeat.fill(replacement);
  await repeat.press('Enter');
  await expect(dialog.getByRole('status')).toContainText('密码已重置');
  expect(resets).toBe(1);
  expect(sends).toBe(2);
  expect((await page.request.get('/api/v1/auth/me')).status()).toBe(401);

  const passwordInput = dialog.getByLabel('密码', { exact: true });
  await passwordInput.fill(password);
  await dialog.getByRole('button', { name: '登录账户' }).click();
  await expect(dialog.getByRole('alert')).toContainText('邮箱或密码错误');
  await passwordInput.fill(replacement);
  await passwordInput.press('Enter');
  await expect(verified).toBeVisible();
});

test('a mail-disabled deployment explains the limitation and keeps login available', async ({ page }) => {
  await page.route('**/api/v1/capabilities', async route => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...await response.json(), account_email: 'disabled' } });
  });
  await page.goto('/');
  await page.getByRole('button', { name: '登录 / 注册' }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toContainText('未启用邮件服务');
  await expect(dialog.getByRole('button', { name: '登录账户' })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: '忘记密码？' })).toHaveCount(0);
  await expect(dialog.getByRole('button', { name: '发送验证码' })).toHaveCount(0);
});
