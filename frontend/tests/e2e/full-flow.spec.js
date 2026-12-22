const { test, expect } = require('@playwright/test');

async function signInAsAdmin(page) {
  await page.goto('/');
  await page.getByLabel('Email').fill('admin@example.test');
  await page.getByLabel('Password').fill('long-demo-password');
  page.once('dialog', (dialog) => dialog.accept());
  await page.getByRole('button', { name: 'Log In' }).click();
  await expect(page).toHaveURL(/\/index$/);
}

test('full staff flow keeps critical pages and theme controls working', async ({ page }) => {
  await signInAsAdmin(page);

  for (const route of ['/index', '/catalog', '/dashboard/analytics', '/reports', '/staff/permissions', '/alerts']) {
    const response = await page.goto(route);
    expect(response && response.status()).toBeLessThan(400);
    await expect(page.locator('#main-content')).toBeVisible();
  }

  const themeToggle = page.locator('[data-theme-toggle]').first();
  await themeToggle.click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await page.reload();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');

  await page.goto('/alerts?status=open');
  await expect(page.getByRole('navigation', { name: 'Notification status filters' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Open', exact: true })).toHaveAttribute('aria-current', 'page');
});
