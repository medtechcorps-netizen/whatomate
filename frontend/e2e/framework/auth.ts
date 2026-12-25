/**
 * UI login helpers used by the new framework.
 *
 * These deliberately do not wrap the existing `loginAsAdmin` from
 * `helpers/auth.ts` — that one targets `admin@test.com`, which lacks
 * permissions like `analytics:read` and silently lands users on the
 * "not allowed" page (cost ~30 minutes of debugging earlier this month).
 *
 * For framework-level tests prefer `loginAsSuperAdmin` (admin@rereply.app,
 * always succeeds) or `loginAs(page, customCreds)` for permission-scoped
 * users created via `createUserWithPermissions`.
 */

import type { Page } from '@playwright/test'

export const SUPER_ADMIN = {
  email: 'admin@rereply.app',
  password: 'admin',
} as const

export interface Credentials {
  email: string
  password: string
}

export async function loginAs(page: Page, creds: Credentials, redirectPath?: `/${string}`): Promise<void> {
  await page.goto(redirectPath ? `/login?redirect=${encodeURIComponent(redirectPath)}` : '/login')
  await page.locator('input[type="email"], input[name="email"]').fill(creds.email)
  await page.locator('input[type="password"], input[name="password"]').fill(creds.password)
  await page.getByTestId('password-sign-in').click()
  await page.waitForURL(
    url => redirectPath ? url.pathname === redirectPath : !url.pathname.includes('/login'),
    { timeout: 10_000 },
  )
}

export async function loginAsSuperAdmin(page: Page): Promise<void> {
  await loginAs(page, SUPER_ADMIN)
}
