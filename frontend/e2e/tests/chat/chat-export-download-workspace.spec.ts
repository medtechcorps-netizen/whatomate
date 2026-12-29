import { expect, test, type Page, type Request, type WebSocketRoute } from '@playwright/test'
import { Buffer } from 'node:buffer'

test.use({ acceptDownloads: true, serviceWorkers: 'block' })

const home = 'd4111111-1111-4111-8111-111111111111'
const selected = 'd4222222-2222-4222-8222-222222222222'
const other = 'd4333333-3333-4333-8333-333333333333'
const user = {
  id: 'd4444444-4444-4444-8444-444444444444',
  email: 'zip-review@example.test',
  full_name: 'Synthetic Export Reviewer',
  organization_id: home,
  // Match the existing mocked native Chat fixture: its workspace picker
  // restores a different selected workspace for a synthetic super admin.
  is_super_admin: true,
  is_reseller_admin: false,
}
const account = 'whatsapp:7a6970'
const exportPath = '/api/chat-exports/'
const tabPath = '/__chat-export-workspace-tab'
// Synthetic stored ZIP with one transcript.txt line pair, never customer data.
const zip = Buffer.from('UEsDBBQAAAAAAAAAIVzjYNTvMgAAADIAAAAOAAAAdHJhbnNjcmlwdC50eHREZWxpdmVyeTogdW5jb25maXJtZWQKPiBTeW50aGV0aWMgZml4dHVyZSBtZXNzYWdlClBLAQIUABQAAAAAAAAAIVzjYNTvMgAAADIAAAAOAAAAAAAAAAAAAACAAQAAAAB0cmFuc2NyaXB0LnR4dFBLBQYAAAAAAQABADwAAABeAAAAAAA=', 'base64')

type ExportCall = {
  path: string
  method: string
  organization: string | null
  body?: { scope?: string; account?: string; selected?: string[]; request_id?: string }
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(done => { resolve = done })
  return { promise, resolve }
}

async function mockChat(page: Page, baseURL: string | undefined, ordinaryMember = false) {
  if (!baseURL) throw new Error('The mocked browser harness requires a local base URL')
  const base = new URL(baseURL)
  if (!['http:', 'https:'].includes(base.protocol) || !['localhost', '127.0.0.1', '[::1]'].includes(base.hostname))
    throw new Error('The Chat Export browser fixture is local only')

  const calls: ExportCall[] = []
  const downloads: string[] = []
  const failed: Request[] = []
  const held = deferred<ExportCall>()
  const release = deferred<Buffer>()
  const offered = deferred<boolean>()
  const connected = deferred<WebSocketRoute>()
  const wsToken = 'synthetic-export-role-notification'
  let exportGranted = true
  function currentUser() {
    if (!ordinaryMember) return user
    const permissions = ['chat', 'contacts', 'conversations'].map(resource => ({ resource, action: 'read' }))
    if (exportGranted) permissions.push({ resource: 'chat', action: 'export' })
    return { ...user, organization_id: selected, is_super_admin: false, role: { id: 'export-reviewer', permissions } }
  }
  if (ordinaryMember) {
    await page.routeWebSocket('**/ws', socket => {
      socket.onMessage(frame => {
        const message = JSON.parse(frame.toString())
        if (message.type === 'auth' && message.payload?.token === wsToken) connected.resolve(socket)
      })
    })
  }
  page.on('download', download => downloads.push(download.suggestedFilename()))
  page.on('requestfailed', request => {
    if (new URL(request.url()).pathname === exportPath + 'download') failed.push(request)
  })
  await page.addInitScript(({ actor, workspace }) => {
    if (!localStorage.getItem('user')) localStorage.setItem('user', JSON.stringify(actor))
    localStorage.setItem('selected_organization_id', workspace)
    localStorage.setItem('whm_session_id', 'synthetic-chat-zip-browser')
    localStorage.setItem('color-mode', 'light')
    const archiveSizes: number[] = []
    Object.defineProperty(window, '__chatExportArchiveSizes', { value: archiveSizes })
    const create = URL.createObjectURL.bind(URL)
    URL.createObjectURL = (value: Blob | MediaSource) => {
      if (value instanceof Blob && value.type.includes('application/zip')) archiveSizes.push(value.size)
      return create(value)
    }
  }, { actor: currentUser(), workspace: selected })

  await page.context().route('**/*', async route => {
    const request = route.request()
    const url = new URL(request.url())
    if (url.origin !== base.origin) return route.abort('blockedbyclient')
    if (url.pathname === tabPath) return route.fulfill({ contentType: 'text/html', body: '<title>Synthetic workspace tab</title>' })
    if (!url.pathname.startsWith('/api/')) return route.continue()
    if (url.pathname.startsWith(exportPath)) {
      const action = url.pathname.slice(exportPath.length)
      const call: ExportCall = {
        path: action,
        method: request.method(),
        organization: await request.headerValue('x-organization-id'),
        ...(request.method() === 'POST' ? { body: request.postDataJSON() } : {}),
      }
      calls.push(call)
      if (action === 'capabilities' && call.method === 'GET') {
        return route.fulfill({ json: { data: { available: call.organization === selected && exportGranted, native_inbox: false, max_selected: 2000 } } })
      }
      if (call.organization !== selected || call.method !== 'POST') return route.fulfill({ status: 404, json: { message: 'Unavailable' } })
      if (action === 'preview') {
        return route.fulfill({ json: { data: {
          as_of: '2026-01-01T00:00:00Z',
          conversations: 1,
          messages: 1,
          rows: [{
            key: 'synthetic-conversation',
            contact_id: 'd4777777-7777-4777-8777-777777777777',
            name: 'Synthetic ZIP Conversation',
            account: 'ZIP fixture',
            channel: 'whatsapp',
            messages: 1,
          }],
          accounts: [{ key: account, name: 'ZIP fixture', channel: 'whatsapp' }],
          can_download: true,
          max_messages: 100,
          max_bytes: 1048576,
        } } })
      }
      if (action === 'download') {
        held.resolve(call)
        const archive = await release.promise
        try {
          await route.fulfill({ contentType: 'application/zip', body: archive })
          offered.resolve(true)
        } catch (error) {
          // Chromium can retire the intercepted response after XHR abort.
          offered.resolve(false)
          if (!failed.some(entry => entry.url() === request.url() && entry.method() === request.method())) throw error
        }
        return
      }
      if (/^[0-9a-f-]{36}\/cancel$/.test(action)) {
        return route.fulfill({ json: { data: { cancelled: true, preparation_finished: false } } })
      }
      return route.fulfill({ status: 404, json: { message: 'Unavailable' } })
    }

    if (request.method() !== 'GET') return route.abort('blockedbyclient')
    switch (url.pathname) {
      case '/api/me':
        return route.fulfill({ json: { data: currentUser() } })
      case '/api/product/entitlements':
        return route.fulfill({ json: { data: { mode: 'licensed', entitlements: {} } } })
      case '/api/auth/ws-token':
        return route.fulfill({ json: { data: { token: ordinaryMember ? wsToken : '' } } })
      case '/api/contacts':
        return route.fulfill({ json: { data: { contacts: [], total: 0 } } })
      case '/api/me/organizations':
      case '/api/organizations':
        return route.fulfill({ json: { data: { organizations: [
          { id: home, name: 'Synthetic Home' },
          { id: selected, name: 'Synthetic Selected' },
          { id: other, name: 'Synthetic Other' },
        ] } } })
      default:
        return route.fulfill({ json: { data: {} } })
    }
  })
  const archiveSizes = () => page.evaluate(() =>
    (window as Window & { __chatExportArchiveSizes?: number[] }).__chatExportArchiveSizes,
  )
  return {
    calls, downloads, failed, archiveSizes, held: held.promise, offered: offered.promise,
    offerArchive: (archive = zip) => release.resolve(archive),
    async revokeExportGrant() {
      const socket = await connected.promise
      exportGranted = false
      const refreshed = page.waitForResponse(response => new URL(response.url()).pathname === '/api/me')
      socket.send(JSON.stringify({ type: 'permissions_updated', payload: {} }))
      return (await (await refreshed).json()).data
    },
  }
}

async function openExport(page: Page, firstName = 'Synthetic ZIP Conversation') {
  await page.goto('/chat')
  await page.getByRole('button', { name: 'Export chats', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: 'Export chats' })
  await expect(dialog.getByText(firstName, { exact: true })).toBeVisible()
  const download = dialog.getByRole('button', { name: 'Download ZIP' })
  await expect(download).toBeEnabled()
  return { dialog, download }
}

test('downloads one exact ZIP for the selected workspace', async ({ page, baseURL }) => {
  const fixture = await mockChat(page, baseURL)
  const { dialog, download } = await openExport(page)
  try {
    await download.click()
    await expect(dialog.getByText('Preparing your complete archive…')).toBeVisible()
    const call = await fixture.held
    expect(call).toMatchObject({ method: 'POST', organization: selected, body: { scope: 'filtered' } })
    expect(call.body?.request_id).toMatch(/^[0-9a-f-]{36}$/)
    const event = page.waitForEvent('download')
    fixture.offerArchive()
    const archive = await event
    expect(await fixture.offered).toBe(true)
    expect(archive.suggestedFilename()).toMatch(/^rereply-chats-\d{4}-\d{2}-\d{2}\.zip$/)
    const bytes: Buffer[] = []
    for await (const part of await archive.createReadStream()) bytes.push(Buffer.from(part))
    expect(Buffer.concat(bytes)).toEqual(zip)
    await expect(dialog.getByRole('status')).toContainText('Your complete archive is ready.')
    expect(fixture.downloads).toEqual([archive.suggestedFilename()])
    expect(await fixture.archiveSizes()).toEqual([zip.length])
    expect(fixture.calls.filter(request => request.path === 'download')).toEqual([call])
  } finally {
    fixture.offerArchive()
  }
})

test('lets staff recheck the preview when conversation access changes during export', async ({ page, baseURL }) => {
  const fixture = await mockChat(page, baseURL, true)
  const { dialog, download } = await openExport(page)
  const preview = fixture.calls.find(call => call.path === 'preview')!
  const message = 'conversation access or selection changed; preview the export again'
  await page.route(new URL(exportPath + 'download', baseURL).href, route => route.fulfill({
    status: 409, json: { status: 'error', error_type: 'chat_export_scope_changed', message },
  }), { times: 1 })
  await download.click()
  await expect(dialog.getByRole('alert')).toHaveText(message)
  await expect(dialog.getByText('Synthetic ZIP Conversation')).toHaveCount(0)
  await expect(download).toBeDisabled()
  expect(await fixture.archiveSizes()).toEqual([])

  const previewURL = new URL(exportPath + 'preview', baseURL).href
  await page.route(previewURL, route => route.fulfill({ json: { data: {
    as_of: '2026-01-01T00:01:00Z', conversations: 0, messages: 0, accounts: [], rows: [],
    can_download: false, max_messages: 100, max_bytes: 1048576,
  } } }), { times: 1 })
  const request = page.waitForRequest(previewURL)
  await dialog.getByRole('button', { name: 'Retry preview' }).click()
  const refreshed = await request
  expect(refreshed.postDataJSON()).toEqual(preview.body)
  expect(await refreshed.headerValue('x-organization-id')).toBe(selected)
  await expect(dialog.getByText('No conversations match this scope.')).toBeVisible()
  await expect(dialog.getByRole('alert')).toHaveCount(0)
  await expect(download).toBeDisabled()
  expect(fixture.downloads).toEqual([])
})

test('discards an in-flight ZIP when another tab changes the selected workspace', async ({ page, baseURL }) => {
  const fixture = await mockChat(page, baseURL)
  const { dialog, download } = await openExport(page)
  const secondTab = await page.context().newPage()
  try {
    await download.click()
    await expect(dialog.getByText('Preparing your complete archive…')).toBeVisible()
    const call = await fixture.held
    expect(call).toMatchObject({ method: 'POST', organization: selected, body: { scope: 'filtered' } })
    expect(call.body?.request_id).toMatch(/^[0-9a-f-]{36}$/)

    await secondTab.goto(new URL(tabPath, page.url()).href)
    await secondTab.evaluate(workspace => localStorage.setItem('selected_organization_id', workspace), other)
    await expect(dialog).toBeHidden()
    await expect.poll(() => fixture.failed.map(request => request.failure()?.errorText)).toEqual(['net::ERR_ABORTED'])
    await expect.poll(() => fixture.calls.filter(request => request.path.endsWith('/cancel'))).toEqual([{
      path: call.body?.request_id + '/cancel',
      method: 'POST',
      organization: selected,
      body: {},
    }])

    fixture.offerArchive()
    await fixture.offered
    expect(await fixture.archiveSizes()).toEqual([])
    expect(fixture.downloads).toEqual([])
    expect(fixture.calls.filter(request => request.path === 'download')).toEqual([call])
    await expect(page.getByText('Your complete archive is ready.', { exact: false })).toHaveCount(0)
  } finally {
    fixture.offerArchive()
    await secondTab.close()
  }
})

test('retires an in-flight ZIP after a same-workspace role update over the authenticated socket', async ({ page, baseURL }) => {
  await page.clock.install()
  const fixture = await mockChat(page, baseURL, true)
  const { dialog, download } = await openExport(page)
  try {
    await download.click()
    const call = await fixture.held
    // Keep the layout's delayed reload from satisfying any of the retirement assertions.
    await page.clock.pauseAt(await page.evaluate(() => Date.now() + 3000))
    expect(call).toMatchObject({ method: 'POST', organization: selected })
    const expected = {
      id: user.id, organization_id: selected, is_super_admin: false,
      role: { id: 'export-reviewer', permissions: ['chat', 'contacts', 'conversations'].map(resource => ({ resource, action: 'read' })) },
    }
    expect(await fixture.revokeExportGrant()).toMatchObject(expected)
    await expect.poll(() => page.evaluate(() => JSON.parse(localStorage.getItem('user')!))).toMatchObject(expected)
    await page.clock.runFor(350)
    await expect(dialog).toBeHidden()
    await expect.poll(() => fixture.failed.map(request => request.failure()?.errorText)).toEqual(['net::ERR_ABORTED'])
    await expect.poll(() => fixture.calls.filter(request => request.path.endsWith('/cancel'))).toEqual([{
      path: call.body?.request_id + '/cancel', method: 'POST', organization: selected, body: {},
    }])
    fixture.offerArchive()
    await fixture.offered
    expect(await fixture.archiveSizes()).toEqual([])
    await Promise.all([page.waitForNavigation({ waitUntil: 'domcontentloaded' }), page.clock.fastForward(1800)])
    await expect(page).toHaveURL(/\/chat$/)
    await expect(page.getByRole('button', { name: 'Export chats', exact: true })).toHaveCount(0)
    expect(await page.evaluate(() => JSON.parse(localStorage.getItem('user')!))).toMatchObject(expected)
    expect(fixture.calls.filter(request => request.path === 'download')).toEqual([call])
    expect(fixture.downloads).toEqual([])
  } finally {
    fixture.offerArchive()
  }
})

test('recovers the second preview page and downloads all three selected conversations', async ({ page, baseURL }) => {
  const fixture = await mockChat(page, baseURL)
  const rows = Array.from({ length: 85 }, (_, index) => {
    const number = index + 1
    const contact = 'd4777777-7777-4777-8777-' + String(number).padStart(12, '0')
    return { key: 'whatsapp:' + contact + ':7a6970', contact_id: contact, name: 'Person ' + number,
      channel: 'whatsapp', account: 'ZIP fixture', messages: 1 }
  })
  const selections: string[][] = []
  const pageCursors: string[] = []
  await page.route(new URL(exportPath + 'preview', baseURL).href, async route => {
    const req = route.request()
    if (req.method() !== 'POST' || await req.headerValue('x-organization-id') !== selected)
      return route.fulfill({ status: 404, json: { message: 'Unavailable' } })
    const body = req.postDataJSON()
    const matches = body.scope === 'selected' ? rows.filter(row => body.selected.includes(row.key)) : rows
    if (body.after) {
      pageCursors.push(body.after)
      if (pageCursors.length === 1)
        return route.fulfill({ status: 503, json: { message: 'Preview temporarily unavailable' } })
    }
    const start = body.after ? matches.findIndex(row => row.key === body.after) + 1 : 0
    if (body.after && !start) return route.fulfill({ status: 400, json: { message: 'Unknown cursor' } })
    const batch = matches.slice(start, start + 40)
    await route.fulfill({ json: { data: {
      as_of: '2026-01-01T00:00:00Z', conversations: matches.length, messages: matches.length,
      rows: batch, next: start + batch.length < matches.length ? batch[batch.length - 1]!.key : undefined,
      accounts: [{ key: account, name: 'ZIP fixture', channel: 'whatsapp' }], can_download: !!matches.length,
      max_messages: 100, max_bytes: 1048576,
    } } })
    if (body.scope === 'selected') selections.push(body.selected)
  })

  const { dialog, download } = await openExport(page, 'Person 1')
  const checkbox = (n: number) => dialog.getByRole('checkbox', { name: 'Export Person ' + n + ', ZIP fixture', exact: true })
  const more = dialog.getByRole('button', { name: 'Load more conversations' })
  const wanted = [1, 41, 42]
  const keys = wanted.map(n => rows[n - 1]!.key)
  try {
    await dialog.getByRole('radio', { name: /Choose conversations/ }).check()
    await checkbox(1).check()
    await expect(download).toBeEnabled()
    await more.click()
    await expect(dialog.getByRole('alert')).toContainText('Preview temporarily unavailable')
    await expect(download).toBeDisabled()
    await expect(checkbox(1)).toBeChecked()
    expect(fixture.calls.filter(request => request.path === 'download')).toHaveLength(0)
    await dialog.getByRole('button', { name: 'Retry preview' }).click()
    await expect(checkbox(41)).toBeVisible()
    expect(pageCursors).toEqual([rows[39]!.key, rows[39]!.key])
    await checkbox(41).check()
    await expect.poll(() => selections.at(-1)).toEqual(keys.slice(0, 2))
    await expect(download).toBeEnabled()
    await checkbox(42).check()
    await expect.poll(() => selections.at(-1)).toEqual(keys)
    await expect(download).toBeEnabled()
    await more.click()
    await expect(checkbox(85)).toBeVisible()

    await download.click()
    const call = await fixture.held
    expect(call).toMatchObject({ method: 'POST', organization: selected, body: { scope: 'selected', selected: keys } })
    expect(call.body?.request_id).toMatch(/^[0-9a-f-]{36}$/)
    // Stored ZIP containing exactly the three selected conversations in messages.jsonl.
    const selectedZip = Buffer.from('UEsDBBQAAAAAAAAAIVwm93ar+wAAAPsAAAAOAAAAbWVzc2FnZXMuanNvbmx7ImNvbnRhY3RfaWQiOiJkNDc3Nzc3Ny03Nzc3LTQ3NzctODc3Ny0wMDAwMDAwMDAwMDEiLCJ0ZXh0IjoiU3ludGhldGljIG1lc3NhZ2UgMSJ9CnsiY29udGFjdF9pZCI6ImQ0Nzc3Nzc3LTc3NzctNDc3Ny04Nzc3LTAwMDAwMDAwMDA0MSIsInRleHQiOiJTeW50aGV0aWMgbWVzc2FnZSA0MSJ9CnsiY29udGFjdF9pZCI6ImQ0Nzc3Nzc3LTc3NzctNDc3Ny04Nzc3LTAwMDAwMDAwMDA0MiIsInRleHQiOiJTeW50aGV0aWMgbWVzc2FnZSA0MiJ9ClBLAQIUABQAAAAAAAAAIVwm93ar+wAAAPsAAAAOAAAAAAAAAAAAAACAAQAAAABtZXNzYWdlcy5qc29ubFBLBQYAAAAAAQABADwAAAAnAQAAAAA=', 'base64')
    const event = page.waitForEvent('download')
    fixture.offerArchive(selectedZip)
    const archive = await event
    const parts: Buffer[] = []
    for await (const part of await archive.createReadStream()) parts.push(Buffer.from(part))
    const received = Buffer.concat(parts)
    expect(received).toEqual(selectedZip)
    const messages = wanted.map(n => JSON.stringify({ contact_id: rows[n - 1]!.contact_id, text: 'Synthetic message ' + n }))
    expect(received.includes(Buffer.from(messages.join('\n') + '\n'))).toBe(true)
    expect(fixture.downloads).toEqual([archive.suggestedFilename()])
    expect(fixture.calls.filter(request => request.path === 'download')).toEqual([call])
  } finally {
    fixture.offerArchive()
  }
})
