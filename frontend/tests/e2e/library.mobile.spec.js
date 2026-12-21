const { test, expect } = require('@playwright/test');

test('mobile staff navigation remains usable', async ({ page }) => {
  await page.goto('/');
  await page.getByLabel('Email').fill('admin@example.test');
  await page.getByLabel('Password').fill('long-demo-password');
  page.once('dialog', (dialog) => dialog.accept());
  await page.getByRole('button', { name: 'Log In' }).click();

  await expect(page).toHaveURL(/\/index$/);
  const menu = page.getByRole('button', { name: /Menu/ });
  await expect(menu).toBeVisible();
  await menu.click();
  await expect(menu).toHaveAttribute('aria-expanded', 'true');
  await expect(page.getByRole('link', { name: 'Online catalog' }).first()).toBeVisible();
});
