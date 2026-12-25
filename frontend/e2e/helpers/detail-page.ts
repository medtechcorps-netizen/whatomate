import { Page, type Locator, type Response, expect } from '@playwright/test'
import type { DialogPage } from '../pages/DialogPage'
import type { TablePage } from '../pages/TablePage'

/**
 * Reusable assertions for detail pages with metadata, audit log, and unsaved changes guard.
 */

export async function expectMetadataVisible(page: Page) {
  await expect(page.getByText('Metadata')).toBeVisible({ timeout: 15000 })
}

export async function expectActivityLogVisible(page: Page) {
  await expect(page.getByText('Activity Log')).toBeVisible({ timeout: 15000 })
}

export async function expectSaveButtonOnChange(page: Page) {
  const input = page.locator('input').first()
  const original = await input.inputValue()
  await input.fill(original + '-test')
  await page.waitForTimeout(300)

  const saveBtn = page.getByRole('button', { name: /Save/i })
  await expect(saveBtn).toBeVisible({ timeout: 5000 })

  await input.fill(original)
}

export async function expectDeleteFromForm(page: Page, listUrl: string) {
  // Remove toasts from DOM so they don't block clicks
  await page.evaluate(() => {
    document.querySelectorAll('[data-sonner-toast]').forEach(el => el.remove())
  })
  await page.waitForTimeout(300)

  const deleteBtn = page.getByRole('button', { name: /Delete/i }).first()
  if (await deleteBtn.isVisible()) {
    await deleteBtn.click()
    const dialog = page.locator('[role="alertdialog"]')
    await expect(dialog).toBeVisible({ timeout: 5000 })
    await dialog.getByRole('button', { name: /Delete/i }).click()
    await page.waitForTimeout(2000)
    expect(page.url()).toContain(listUrl)
  }
}

/**
 * Navigate to the first data item's detail page from a list view.
 * Only matches links inside table rows that point to a UUID detail page
 * (excludes /new links and empty state links).
 * Returns the href or null if no data items exist.
 */
export async function navigateToFirstItem(page: Page): Promise<string | null> {
  // Wait for table to load
  await page.waitForTimeout(1000)

  // Empty-state actions also render inside the table body. Select only a
  // canonical UUID detail route so links such as /settings/integrations and
  // /new can never be mistaken for a data row.
  const detailLinks = page.locator('tbody tr a[href]')
  const detailPathPattern = /\/[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\/?$/i

  let href: string | null = null
  for (let index = 0; index < await detailLinks.count(); index += 1) {
    const candidate = await detailLinks.nth(index).getAttribute('href')
    if (!candidate) continue

    const pathname = new URL(candidate, page.url()).pathname
    if (detailPathPattern.test(pathname)) {
      href = candidate
      break
    }
  }

  if (!href) return null

  await page.goto(href)
  await page.waitForLoadState('networkidle')
  // Wait for lazy-loaded panels (audit log, metadata) to render
  await page.waitForTimeout(2000)
  return href
}

// networkidle can already be satisfied on a detail page when Save is clicked.
// Observe this write before navigating away, then wait for the form to settle.
export async function saveSettingsDetail(page: Page, button: Locator) {
  const path = new URL(page.url()).pathname
  const detail = path.match(/\/settings\/(roles|users|contacts|webhooks)\/(new|[a-f0-9-]+)$/)
  if (!detail) throw new Error('Expected a settings detail page')
  const [, resource, id] = detail
  const creating = id === 'new'
  const endpoint = '/api/' + resource + (creating ? '' : '/' + id)
  const matches = (r: Response) => new URL(r.url()).pathname.endsWith(endpoint)
  let accepted = false
  const write = page.waitForResponse(r => {
    if (!matches(r) || r.request().method() !== (creating ? 'POST' : 'PUT')) return false
    accepted = r.ok()
    return true
  })
  // Register before clicking. The app may begin reloading before click resolves.
  const reload = creating ? undefined : page.waitForResponse(r =>
    accepted && matches(r) && r.request().method() === 'GET'
  ).catch(() => undefined)
  const [response] = await Promise.all([write, button.click()])
  expect(response.ok(), `Saving ${resource} returned HTTP ${response.status()}`).toBe(true)
  if (!creating) {
    const refreshed = await reload
    if (!refreshed) throw new Error(`Expected a reload after saving ${resource}`)
    expect(refreshed.ok()).toBe(true)
    await refreshed.finished()
    await expect(page.getByRole('button', { name: /^(?:Save|Saving(?:…|\.\.\.)?)$/i })).toHaveCount(0)
  } else {
    const prefix = path.slice(0, -'new'.length)
    await page.waitForURL(url =>
      url.pathname.startsWith(prefix) && /^[a-f0-9-]+$/.test(url.pathname.slice(prefix.length))
    )
  }
}

// Closing the dialog starts an automatic list fetch. Searching before it
// finishes cancels that request and can put the table in its error state.
export async function createSettingsUser(page: Page, dialog: DialogPage, table: TablePage) {
  let created = false
  const write = page.waitForResponse(r => {
    if (r.request().method() !== 'POST' || !new URL(r.url()).pathname.endsWith('/api/users')) return false
    created = r.ok()
    return true
  })
  const reload = page.waitForResponse(r => {
    const url = new URL(r.url())
    return created && r.request().method() === 'GET' && url.pathname.endsWith('/api/users') &&
      !url.searchParams.get('search')
  }).catch(() => undefined)
  const [response] = await Promise.all([write, dialog.submit()])
  expect(response.ok()).toBe(true)
  await dialog.waitForClose()
  const list = await reload
  if (!list) throw new Error('Expected a list reload after creating the user')
  expect(list.ok()).toBe(true)
  await list.finished()
  await expect(table.tableRows.first()).toBeVisible()
}

function matchesSearch(resource: string, term: string, response: Response) {
  const url = new URL(response.url())
  return response.request().method() === 'GET' && url.pathname.endsWith('/api/' + resource) &&
    url.searchParams.get('search') === term
}

export async function findSettingsRow(
  page: Page, table: TablePage, resource: 'users' | 'roles', term: string
) {
  const [list] = await Promise.all([
    page.waitForResponse(r => matchesSearch(resource, term, r)), table.searchInput.fill(term)
  ])
  expect(list.ok()).toBe(true)
  await list.finished()
  await table.expectRowExists(term)
  return table.getRow(term)
}

export async function deleteFilteredRow(
  page: Page, table: TablePage, resource: 'users' | 'roles', term: string
) {
  const row = await findSettingsRow(page, table, resource, term)
  const link = row.locator(`a[href*="/settings/${resource}/"]`).first()
  const href = await link.getAttribute('href')
  const id = href?.split('/').pop()
  if (!id || !/^[a-f0-9-]+$/.test(id)) throw new Error('Missing selected row ID')

  let deleted = false
  const removal = page.waitForResponse(r => {
    if (r.request().method() !== 'DELETE' ||
        !new URL(r.url()).pathname.endsWith(`/api/${resource}/${id}`)) return false
    deleted = r.ok()
    return true
  })
  const refresh = page.waitForResponse(r => deleted && matchesSearch(resource, term, r)).catch(() => undefined)
  const [result] = await Promise.all([removal, table.deleteRow(term)])
  expect(result.ok()).toBe(true)
  const refreshed = await refresh
  if (!refreshed) throw new Error('Expected a filtered list refresh after deletion')
  expect(refreshed.ok()).toBe(true)
  await refreshed.finished()
  await expect(page.getByRole('alertdialog')).toBeHidden()
  await expect(table.searchInput).toHaveValue(term)
  await expect(page.getByText('No matching ' + resource, { exact: true })).toBeVisible()
  await table.expectRowNotExists(term)
}
