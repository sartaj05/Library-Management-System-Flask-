const { test, expect } = require('@playwright/test');

test.describe('library browser flows', () => {
  test('public catalog searches seeded inventory', async ({ page }) => {
    await page.goto('/catalog');

    await expect(page).toHaveTitle('Library catalog');
    await expect(page.getByRole('heading', { name: 'Library catalog' })).toBeVisible();
    await expect(page.getByRole('status')).toHaveCount(0);

    await page.getByLabel('Search by title, author, ISBN, or subject').fill('Pragmatic');
    await page.getByRole('button', { name: 'Search' }).click();

    await expect(page.getByRole('heading', { name: 'The Pragmatic Programmer' })).toBeVisible();
    await expect(page.getByText('Andrew Hunt')).toBeVisible();
    await expect(page.getByText('1 available')).toBeVisible();
  });

  test('staff sign-in opens the dashboard and staff navigation', async ({ page }) => {
    await page.goto('/');

    await expect(page.getByRole('heading', { name: 'Log In' })).toBeVisible();
    await page.getByLabel('Email').fill('admin@example.test');
    await page.getByLabel('Password').fill('long-demo-password');
    page.once('dialog', (dialog) => dialog.accept());
    await page.getByRole('button', { name: 'Log In' }).click();

    await expect(page).toHaveURL(/\/index$/);
    await expect(page.getByRole('heading', { name: 'Library Management System' })).toBeVisible();
    await expect(page.locator('#totalBooks')).not.toHaveText('Loading...');
    await expect(page.getByRole('navigation', { name: 'Staff navigation' })).toBeVisible();
    await expect(page.getByRole('link', { name: 'Online catalog' }).first()).toBeVisible();
  });
});
