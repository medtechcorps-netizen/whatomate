/** @vitest-environment happy-dom */
import { reactive } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { useContactsStore } from '@/stores/contacts'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { SELECTED_ORGANIZATION_STORAGE_KEY } from '@/lib/browserIdentity'
import { AUTH_SESSION_EVENT } from '@/lib/authSessionEvent'
import ChatExportDialog from './ChatExportDialog.vue'
import type { ChatExportConversation, ChatExportRequest } from '@/services/chatExport'

const mocks = vi.hoisted(() => ({ capabilities: vi.fn(), preview: vi.fn(), download: vi.fn(), cancel: vi.fn(), marker: vi.fn(), auth: {} as any, organizations: {} as any }))
const onChannelSync = vi.hoisted(() => vi.fn())
const warnExport = vi.hoisted(() => vi.fn())
vi.mock('vue-sonner', () => ({ toast: { warning: warnExport } }))
vi.mock('@/services/websocket', () => ({ wsService: { onChannelSync } }))
vi.mock('@/services/chatExport', async importOriginal => ({ ...(await importOriginal<typeof import('@/services/chatExport')>()), chatExportsService: mocks }))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => mocks.auth }))
vi.mock('@/stores/organizations', () => ({ useOrganizationsStore: () => mocks.organizations }))
vi.mock('@/composables/useChatAttachments', async importOriginal => ({
  ...await importOriginal<typeof import('@/composables/useChatAttachments')>(),
  readLogicalSessionMarker: mocks.marker,
}))
vi.mock('@/components/ui/dialog', () => ({
  Dialog: { props: ['open'], template: '<div v-if="open"><slot /></div>' },
  DialogContent: { template: '<section><slot /></section>' }, DialogHeader: { template: '<header><slot /></header>' },
  DialogFooter: { template: '<footer><slot /></footer>' }, DialogTitle: { template: '<h2><slot /></h2>' }, DialogDescription: { template: '<p><slot /></p>' },
}))
vi.mock('@/components/ui/button', () => ({ Button: { template: '<button><slot /></button>' } }))
vi.mock('@/components/ui/input', () => ({ Input: { props: ['modelValue'], emits: ['update:modelValue'], template: '<input :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)" />' } }))

let wrapper: VueWrapper | undefined
let objectURL: ReturnType<typeof vi.spyOn>
const row = (number: number): ChatExportConversation => ({ key: `inbox:${number}`, contact_id: `contact-${number}`, name: `Person ${number}`, account: 'Clinic', channel: 'whatsapp', messages: 5 })
const allRows = Array.from({ length: 85 }, (_, index) => row(index + 1))
const zip = () => new Blob(['synthetic zip'], { type: 'application/zip' })
function downloadAfter(promise: Promise<Blob>) {
  mocks.download.mockImplementation((_request, _org, _signal, _progress, enterTransport: () => boolean) => {
    expect(enterTransport()).toBe(true)
    return promise
  })
}
const button = (label: string) => wrapper!.findAll('button').find(item => item.text() === label)!
async function settle() { await new Promise(resolve => setTimeout(resolve, 225)); await flushPromises() }
async function open() {
  wrapper = mount(ChatExportDialog, { props: { filters: { search: 'Clinic', unread: true }, initialAccount: null } })
  await flushPromises()
  await wrapper.get('[aria-label="Export chats"]').trigger('click')
  await settle()
}
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>(done => { resolve = done }); return { promise, resolve } }

beforeEach(() => {
  vi.resetAllMocks()
  setActivePinia(createPinia())
  localStorage.removeItem(SELECTED_ORGANIZATION_STORAGE_KEY)
  localStorage.removeItem('user')
  mocks.auth = reactive({ user: { id: 'user-1', role: { id: 'exporter', permissions: [
    { resource: 'chat', action: 'read' },
    { resource: 'chat', action: 'export' },
    { resource: 'contacts', action: 'read' },
    { resource: 'conversations', action: 'read' },
  ] } }, organizationId: 'org-1', nativeInbox: true,
  hasProductEntitlement(key: string) { return key === 'omnichannel.enabled' && this.nativeInbox },
  hasPermission(resource: string, action: string) {
    return this.user.role.permissions.some(permission => permission.resource === resource && permission.action === action)
  } })
  mocks.organizations = reactive({ selectedOrgId: 'org-1' })
  mocks.marker.mockReturnValue('session-1')
  mocks.capabilities.mockResolvedValue({ available: true, max_selected: 2000 })
  mocks.cancel.mockResolvedValue({ cancelled: true, preparation_finished: false })
  downloadAfter(Promise.resolve(zip()))
  mocks.preview.mockImplementation(async (request: ChatExportRequest) => {
    const matches = request.scope === 'selected' ? allRows.filter(item => request.selected?.includes(item.key)) : allRows
    const offset = request.after ? matches.findIndex(item => item.key === request.after) + 1 : 0
    const rows = matches.slice(offset, offset + 40)
    return { as_of: '2026-10-26T00:00:00Z', conversations: matches.length, messages: matches.length * 5, rows, accounts: [], next: offset + 40 < matches.length ? rows[rows.length - 1]!.key : undefined, can_download: matches.length > 0, max_messages: 100000, max_bytes: 67108864 }
  })
  objectURL = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:synthetic')
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
})
afterEach(async () => {
  wrapper?.unmount()
  wrapper = undefined
  await flushPromises()
  vi.restoreAllMocks()
  localStorage.removeItem(SELECTED_ORGANIZATION_STORAGE_KEY)
  localStorage.removeItem('user')
})

describe('chat export dialog', () => {
  it('starts one preview with the current account and leaves a failed preview for staff to retry', async () => {
    mocks.preview.mockRejectedValueOnce({ response: { status: 503 } })
    wrapper = mount(ChatExportDialog, { props: { filters: { unread: true }, initialAccount: 'Clinic' } })
    await flushPromises()
    await wrapper.get('[aria-label="Export chats"]').trigger('click')
    await settle()
    expect(mocks.preview).toHaveBeenCalledOnce()
    expect(mocks.preview.mock.calls[0][0]).toMatchObject({ account: 'whatsapp:436c696e6963', unread: true })
    await button('Retry preview').trigger('click'); await flushPromises()
    expect(mocks.preview).toHaveBeenCalledTimes(2)
    expect(mocks.preview.mock.calls[1][0]).toEqual(mocks.preview.mock.calls[0][0])
  })

  it('starts one preview when reopening after switching scope and entering a date', async () => {
    await open()
    await wrapper!.get('input[value="selected"]').setValue()
    await wrapper!.get('[aria-label="Export start date"]').setValue('2026-10-26')
    await button('Close').trigger('click')
    mocks.preview.mockClear()
    await wrapper!.get('[aria-label="Export chats"]').trigger('click')
    await settle()
    expect(mocks.preview).toHaveBeenCalledOnce()
    expect(mocks.preview.mock.calls[0][0]).toMatchObject({ scope: 'filtered', from: undefined })
  })

  it('discards the old cursor and rows if conversation access changes on a later page', async () => {
    await open()
    mocks.preview.mockRejectedValueOnce({ response: { status: 409, data: { error_type: 'chat_export_scope_changed' } } })
    await button('Load more conversations').trigger('click'); await flushPromises()
    expect(wrapper!.text()).not.toContain('Person 1')
    expect(wrapper!.text()).not.toContain('Load more conversations')
    expect((button('Download ZIP').element as HTMLButtonElement).disabled).toBe(true)
    await button('Retry preview').trigger('click'); await flushPromises()
    expect(mocks.preview.mock.lastCall![0].after).toBeUndefined()
    expect(mocks.download).not.toHaveBeenCalled()
  })

  it('lets staff recheck new chat filters after a download already started', async () => {
    const pending = deferred<Blob>()
    downloadAfter(pending.promise)
    await open()
    await button('Download ZIP').trigger('click')
    await wrapper!.setProps({ filters: { search: 'New filter' } })
    expect(mocks.preview).toHaveBeenCalledOnce()
    expect(wrapper!.text()).not.toContain('Person 1')
    pending.resolve(zip())
    await flushPromises()
    expect(mocks.download).toHaveBeenCalledOnce()
    expect(mocks.download.mock.calls[0][0].search).toBe('Clinic')
    expect((button('Download ZIP').element as HTMLButtonElement).disabled).toBe(true)
    await button('Recheck conversations').trigger('click'); await flushPromises()
    expect(mocks.preview.mock.lastCall![0].search).toBe('New filter')
    expect((button('Download ZIP').element as HTMLButtonElement).disabled).toBe(false)
  })

  it.each([
    { event: 'online', failure: { code: 'ERR_NETWORK' } },
    { event: 'focus', failure: { response: { status: 503 } } },
  ])('rechecks an unavailable export action after $event without starting an export', async ({ event, failure }) => {
    mocks.capabilities.mockRejectedValueOnce(failure)
    wrapper = mount(ChatExportDialog, { props: { filters: {} } })
    await flushPromises()
    expect(wrapper.find('[aria-label="Export chats"]').exists()).toBe(false)

    const retry = deferred<{ available: boolean; max_selected: number }>()
    mocks.capabilities.mockReturnValueOnce(retry.promise)
    window.dispatchEvent(new Event(event))
    window.dispatchEvent(new Event('focus'))
    window.dispatchEvent(new Event('online'))
    expect(mocks.capabilities).toHaveBeenCalledTimes(2)
    expect(mocks.capabilities).toHaveBeenLastCalledWith('org-1', expect.any(AbortSignal), expect.any(Function))
    expect(wrapper.find('[aria-label="Export chats"]').exists()).toBe(false)
    retry.resolve({ available: true, max_selected: 2000 })
    await flushPromises()
    expect(wrapper.find('[aria-label="Export chats"]').exists()).toBe(true)
    window.dispatchEvent(new Event('focus'))
    expect(mocks.capabilities).toHaveBeenCalledTimes(2)
    expect(mocks.preview).not.toHaveBeenCalled()
    expect(mocks.download).not.toHaveBeenCalled()
  })

  it('rechecks a hidden action on focus at most once per 30 seconds until a missed grant arrives', async () => {
    const clock = vi.spyOn(Date, 'now').mockReturnValue(100_000)
    mocks.auth.user.role.permissions = [{ resource: 'chat', action: 'read' }]
    const denied = { available: false, max_selected: 2000 }
    mocks.capabilities.mockResolvedValueOnce(denied).mockResolvedValueOnce(denied)
    wrapper = mount(ChatExportDialog, { props: { filters: {} } })
    await flushPromises()
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    clock.mockReturnValue(129_999)
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(mocks.capabilities).toHaveBeenCalledTimes(2)
    expect(wrapper.find('[aria-label="Export chats"]').exists()).toBe(false)

    clock.mockReturnValue(130_000)
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(wrapper.find('[aria-label="Export chats"]').exists()).toBe(true)
    clock.mockReturnValue(160_000)
    window.dispatchEvent(new Event('focus'))
    expect(mocks.capabilities).toHaveBeenCalledTimes(3)
    expect(mocks.preview).not.toHaveBeenCalled()
    expect(mocks.download).not.toHaveBeenCalled()
  })

  it('retires an open preview on socket reconnect after revocation and leaves a later grant closed', async () => {
    const unsubscribe = vi.fn()
    onChannelSync.mockReturnValueOnce(unsubscribe)
    await open()
    const sync = onChannelSync.mock.calls[0]![0]
    const clock = vi.spyOn(Date, 'now').mockReturnValue(100_000)
    sync({ reason: 'message' })
    expect(mocks.capabilities).toHaveBeenCalledOnce()
    mocks.capabilities.mockResolvedValueOnce({ available: false, max_selected: 2000 })
    sync({ reason: 'reconnected' })
    window.dispatchEvent(new Event('online'))
    await flushPromises()
    expect(wrapper!.find('[aria-label="Export chats"]').exists()).toBe(false)
    expect(wrapper!.text()).not.toContain('Person 1')
    expect(mocks.capabilities).toHaveBeenCalledTimes(2)

    clock.mockReturnValue(130_000)
    window.dispatchEvent(new Event('online'))
    await flushPromises()
    expect(wrapper!.find('[aria-label="Export chats"]').exists()).toBe(true)
    expect(wrapper!.text()).not.toContain('Download ZIP')
    expect(mocks.preview).toHaveBeenCalledOnce()
    expect(mocks.download).not.toHaveBeenCalled()
    wrapper!.unmount()
    wrapper = undefined
    expect(unsubscribe).toHaveBeenCalledOnce()
  })

  it('drops a pending capability retry when the workspace changes', async () => {
    mocks.capabilities.mockRejectedValueOnce({ response: { status: 503 } })
    wrapper = mount(ChatExportDialog, { props: { filters: {} } })
    await flushPromises()
    const stale = deferred<{ available: boolean; max_selected: number }>()
    mocks.capabilities.mockReturnValueOnce(stale.promise)
    window.dispatchEvent(new Event('online'))
    const signal = mocks.capabilities.mock.calls[1]![1] as AbortSignal
    mocks.capabilities.mockResolvedValueOnce({ available: false, max_selected: 2000 })
    localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'org-2')
    mocks.organizations.selectedOrgId = 'org-2'
    await flushPromises()
    expect(mocks.capabilities).toHaveBeenLastCalledWith('org-2', expect.any(AbortSignal), expect.any(Function))

    expect(signal.aborted).toBe(true)
    stale.resolve({ available: true, max_selected: 2000 })
    await flushPromises()
    expect(mocks.capabilities).toHaveBeenCalledTimes(3)
    expect(wrapper.find('[aria-label="Export chats"]').exists()).toBe(false)
  })

  it('keeps a refused capability hidden after reconnecting', async () => {
    mocks.capabilities.mockRejectedValueOnce({ response: { status: 403 } })
    wrapper = mount(ChatExportDialog, { props: { filters: {} } })
    await flushPromises()
    window.dispatchEvent(new Event('online'))
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(wrapper.find('[aria-label="Export chats"]').exists()).toBe(false)
    expect(mocks.capabilities).toHaveBeenCalledOnce()
  })

  it('hides export when the dedicated capability is unavailable', async () => {
    mocks.capabilities.mockResolvedValue({ available: false, max_selected: 2000 })
    wrapper = mount(ChatExportDialog, { props: { filters: {} } }); await flushPromises()
    expect(wrapper.find('[aria-label="Export chats"]').exists()).toBe(false)
    expect(mocks.preview).not.toHaveBeenCalled()
  })

  it('exports all filtered results rather than the visible page', async () => {
    await open()
    expect(wrapper!.text()).toContain('425')
    expect(wrapper!.text()).toContain('85 conversations')
    expect(wrapper!.text()).not.toContain('Person 85')
    await button('Download ZIP').trigger('click'); await flushPromises()
    expect(mocks.download.mock.calls[0][0]).toEqual(expect.objectContaining({ scope: 'filtered', search: 'Clinic', unread: true }))
    expect(mocks.download.mock.calls[0][0].selected).toBeUndefined()
    expect(objectURL).toHaveBeenCalledTimes(1)
  })

  it('finds a stored phone from its formatted number and exports that conversation', async () => {
    const preview = mocks.preview.getMockImplementation()!
    const contact = row(1)
    const storedPhone = '12025550120'
    mocks.preview.mockImplementation(async (request: ChatExportRequest) => {
      const result = await preview(request)
      if (request.scope !== 'filtered' || !request.search) return result
      const matches = storedPhone.includes(request.search) || contact.name.toLowerCase().includes(request.search.toLowerCase())
      return { ...result, rows: matches ? [contact] : [], conversations: matches ? 1 : 0, messages: matches ? contact.messages : 0, next: undefined }
    })

    await open(); await wrapper!.get('input[value="selected"]').setValue(); await settle()
    const search = wrapper!.get('[aria-label="Find conversations to export"]')
    await search.setValue('+1 (202) 555-0120'); await settle()
    expect(wrapper!.find('[aria-label="Export Person 1, Clinic"]').exists()).toBe(true)
    expect(mocks.preview.mock.lastCall?.[0]).toMatchObject({ scope: 'filtered', search: storedPhone, unread: true })
    await wrapper!.get('[aria-label="Export Person 1, Clinic"]').setValue(true); await settle()
    await button('Download ZIP').trigger('click'); await flushPromises()
    expect(mocks.download.mock.calls[0][0]).toMatchObject({ scope: 'selected', selected: [contact.key] })
    expect(objectURL).toHaveBeenCalledTimes(1)
  })

  it('keeps selection across pages and exports the complete selection', async () => {
    await open(); await wrapper!.get('input[value="selected"]').setValue(); await settle()
    await wrapper!.get('input[aria-label="Export Person 1, Clinic"]').setValue(true); await settle()
    await button('Load more conversations').trigger('click'); await flushPromises()
    await wrapper!.get('input[aria-label="Export Person 41, Clinic"]').setValue(true); await settle()
    expect(wrapper!.find('input[aria-label="Export Person 42, Clinic"]').exists()).toBe(true)
    await wrapper!.get('input[aria-label="Export Person 42, Clinic"]').setValue(true); await settle()
    await button('Load more conversations').trigger('click'); await flushPromises()
    expect(wrapper!.find('input[aria-label="Export Person 85, Clinic"]').exists()).toBe(true)
    expect(wrapper!.find('[aria-label="Remove Person 1, Clinic from export"]').exists()).toBe(true)
    expect(wrapper!.find('[aria-label="Remove Person 41, Clinic from export"]').exists()).toBe(true)
    await button('Download ZIP').trigger('click'); await flushPromises()
    expect(mocks.download.mock.calls[0][0]).toEqual(expect.objectContaining({ scope: 'selected', selected: ['inbox:1', 'inbox:41', 'inbox:42'] }))
  })

  it('retries a temporary first-page failure with the same chat filters', async () => {
    mocks.preview.mockRejectedValueOnce({ response: { status: 503, data: { message: 'Preview temporarily unavailable' } } })
    await open()
    expect(wrapper!.get('[role="alert"]').text()).toContain('Preview temporarily unavailable')
    expect((button('Download ZIP').element as HTMLButtonElement).disabled).toBe(true)
    await button('Retry preview').trigger('click'); await flushPromises()
    expect(mocks.preview.mock.calls[1]![0]).toEqual(mocks.preview.mock.calls[0]![0])
    expect(wrapper!.find('[role="alert"]').exists()).toBe(false)
    expect((button('Download ZIP').element as HTMLButtonElement).disabled).toBe(false)
    expect(mocks.download).not.toHaveBeenCalled()
  })

  it('retries a failed next page at the original cursor', async () => {
    await open()
    await wrapper!.get('input[value="selected"]').setValue(); await settle()
    mocks.preview.mockRejectedValueOnce({ code: 'ERR_NETWORK', message: 'Network error' })
    await button('Load more conversations').trigger('click'); await flushPromises()
    expect(wrapper!.find('[aria-label="Export Person 1, Clinic"]').exists()).toBe(true)
    expect(wrapper!.find('[aria-label="Export Person 41, Clinic"]').exists()).toBe(false)
    await button('Retry preview').trigger('click'); await flushPromises()
    expect(mocks.preview.mock.calls.slice(-2).map(call => call[0].after)).toEqual(['inbox:40', 'inbox:40'])
    expect(wrapper!.findAll('input[type="checkbox"]')).toHaveLength(80)
    expect(mocks.download).not.toHaveBeenCalled()
  })

  it('retries the selected count without reloading a successful candidate page', async () => {
    await open()
    await wrapper!.get('input[value="selected"]').setValue(); await settle()
    await wrapper!.get('[aria-label="Export Person 1, Clinic"]').setValue(true); await settle()
    const preview = mocks.preview.getMockImplementation()!
    mocks.preview.mockImplementationOnce(preview).mockRejectedValueOnce({ code: 'ECONNABORTED', message: 'Preview timed out' })
    await button('Load more conversations').trigger('click'); await flushPromises()
    expect(wrapper!.find('[aria-label="Export Person 80, Clinic"]').exists()).toBe(true)
    expect((button('Download ZIP').element as HTMLButtonElement).disabled).toBe(true)
    mocks.preview.mockClear()
    await button('Retry preview').trigger('click'); await flushPromises()
    expect(mocks.preview).toHaveBeenCalledTimes(1)
    expect(mocks.preview.mock.calls[0]![0]).toMatchObject({ scope: 'selected', selected: ['inbox:1'] })
    expect(wrapper!.findAll('input[type="checkbox"]')).toHaveLength(80)
    expect((button('Download ZIP').element as HTMLButtonElement).disabled).toBe(false)
    expect(mocks.download).not.toHaveBeenCalled()
  })

  it('retires a retry when the workspace denies the fresh preview', async () => {
    mocks.preview.mockRejectedValueOnce({ response: { status: 503, data: { message: 'Try again' } } })
    await open()
    mocks.capabilities.mockResolvedValue({ available: false, max_selected: 2000 })
    mocks.preview.mockRejectedValueOnce({ response: { status: 403, data: { error_type: 'chat_export_denied' } } })
    await button('Retry preview').trigger('click'); await flushPromises()
    expect(wrapper!.find('[aria-label="Export chats"]').exists()).toBe(false)
    expect(wrapper!.text()).not.toContain('Retry preview')
    expect(mocks.download).not.toHaveBeenCalled()
  })

  const alpha = { name: 'Alpha', key: 'whatsapp:416c706861', channel: 'whatsapp' }
  const beta = { name: 'Beta', key: 'whatsapp:42657461', channel: 'whatsapp' }
  function accountPreview(request: ChatExportRequest) {
    // One contact with the same display name on two WhatsApp accounts.
    const accounts = [alpha, beta]
    const rows = accounts.filter(item => !request.account || item.key === request.account)
      .map(item => ({ ...row(1), key: 'whatsapp:contact-1:' + item.key.slice('whatsapp:'.length), account: item.name }))
      .filter(item => request.scope !== 'selected' || request.selected?.includes(item.key))
    return {
      as_of: '2026-10-26T00:00:00Z', conversations: rows.length, messages: rows.length * 5, rows, accounts,
      can_download: rows.length > 0, max_messages: 100000, max_bytes: 67108864,
    }
  }

  async function chooseFromAccounts() {
    mocks.preview.mockImplementation(async (request: ChatExportRequest) => accountPreview(request))
    await open()
    await wrapper!.get('input[value="selected"]').setValue()
    await settle()
    return wrapper!.get('select')
  }

  function hint(id: string, kind = 'assignment') {
    // Drive the actual store action used by WebSocketService. Cancel only
    // its later list fetch so this test never asks for real contacts.
    const contacts = useContactsStore()
    contacts.scheduleContactsRefresh(id, kind)
    contacts.resetForIdentityChange()
  }

  it('hides both account labels on reassignment until a fresh preview names the retained keys', async () => {
    await chooseFromAccounts()
    await wrapper!.get('[aria-label="Find conversations to export"]').setValue('Previous')
    await settle()
    for (const name of ['Beta', 'Alpha']) {
      await wrapper!.get('[aria-label="Export Person 1, ' + name + '"]').setValue(true)
    }
    await settle()
    const picked = mocks.preview.mock.lastCall![0]
    expect(picked.selected).toEqual(['whatsapp:contact-1:42657461', 'whatsapp:contact-1:416c706861'])
    const count = mocks.preview.mock.calls.length
    hint('contact-1')
    await flushPromises()
    expect(wrapper!.html()).not.toMatch(/Person 1|Alpha|Beta|Previous|whatsapp:|contact-1/)
    expect(wrapper!.find('[aria-label="Find conversations to export"]').exists()).toBe(false)
    expect(wrapper!.get('[aria-label="Remove selected chat 2 from export"]').text()).toBe('Selected chat 2')
    expect(button('Download ZIP').attributes('disabled')).toBeDefined()
    expect(mocks.preview).toHaveBeenCalledTimes(count)
    mocks.preview.mockImplementation(async (request: ChatExportRequest) => {
      const current = accountPreview(request)
      return { ...current, rows: current.rows.map(chat => ({ ...chat, name: 'Confirmed' })) }
    })
    await button('Retry preview').trigger('click')
    await flushPromises()
    expect(mocks.preview.mock.lastCall![0]).toEqual(picked)
    expect(wrapper!.find('[aria-label="Remove Confirmed, Beta from export"]').exists()).toBe(true)
    expect(button('Download ZIP').attributes('disabled')).toBeUndefined()
  })

  it('retires an unselected preview on a matching transfer without starting a new request', async () => {
    await open()
    hint('contact-3', 'transfer')
    await flushPromises()
    expect(wrapper!.text()).not.toContain('Person 3')
    expect(wrapper!.get('[role="alert"]').text()).toContain('Check the preview again')
    expect(button('Download ZIP').attributes('disabled')).toBeDefined()
    expect(mocks.preview).toHaveBeenCalledOnce()
  })

  it('ignores a late archive when a displayed contact is reassigned during download', async () => {
    await open()
    const delayed = deferred<Blob>()
    downloadAfter(delayed.promise)
    await button('Download ZIP').trigger('click')
    await flushPromises()
    expect(mocks.download).toHaveBeenCalledOnce()
    hint('contact-1')
    delayed.resolve(zip())
    await flushPromises()
    expect(objectURL).not.toHaveBeenCalled()
    expect(mocks.cancel).toHaveBeenCalledTimes(1)
    expect(mocks.cancel).toHaveBeenCalledWith(mocks.download.mock.calls[0]![0].request_id, 'org-1')
    expect(wrapper!.text()).not.toContain('Person 1')
    expect(button('Download ZIP').attributes('disabled')).toBeDefined()
  })

  it('discards an in-flight first page containing a reassigned contact', async () => {
    const first = deferred<ReturnType<typeof accountPreview>>()
    mocks.preview.mockReturnValueOnce(first.promise)
    await open()
    hint('contact-1')
    first.resolve(accountPreview({ scope: 'filtered' }))
    await flushPromises()
    expect(wrapper!.text()).not.toContain('Person 1')
    expect(button('Download ZIP').attributes('disabled')).toBeDefined()
    expect(button('Retry preview')).toBeDefined()
  })

  it('keeps an unrelated pending page and ignores ordinary contact updates', async () => {
    const first = deferred<ReturnType<typeof accountPreview>>()
    mocks.preview.mockReturnValueOnce(first.promise)
    await open()
    hint('contact-80')
    hint('contact-1', 'read_state')
    first.resolve(accountPreview({ scope: 'filtered' }))
    await flushPromises()
    expect(wrapper!.text()).toContain('Person 1')
    hint('contact-1', 'read_state')
    hint('contact-80', 'transfer')
    await flushPromises()
    expect(button('Download ZIP').attributes('disabled')).toBeUndefined()
    expect(mocks.preview).toHaveBeenCalledOnce()
    expect(mocks.cancel).not.toHaveBeenCalled()
  })

  it('rechecks an off-page pick on reassignment while a different search is displayed', async () => {
    await open()
    await wrapper!.get('input[value="selected"]').setValue()
    await settle()
    await wrapper!.get('[aria-label="Export Person 1, Clinic"]').setValue(true)
    await settle()
    mocks.preview.mockImplementation(async (req: ChatExportRequest) => ({
      ...accountPreview(req), rows: req.scope === 'selected' ? [row(1)] : [row(2)],
    }))
    await wrapper!.get('[aria-label="Find conversations to export"]').setValue('Other')
    await settle()
    expect(wrapper!.find('[aria-label="Remove Person 1, Clinic from export"]').exists()).toBe(true)
    expect(wrapper!.find('[aria-label="Export Person 1, Clinic"]').exists()).toBe(false)
    hint('contact-1')
    await flushPromises()
    expect(wrapper!.text()).not.toContain('Person 1')
    expect(button('Download ZIP').attributes('disabled')).toBeDefined()
  })

  it('discards visible labels on socket recovery even when the workspace remains eligible', async () => {
    await open()
    const sync = onChannelSync.mock.calls[0]![0]
    sync({ reason: 'reconnected' })
    await flushPromises()
    expect(wrapper!.text()).not.toContain('Person 1')
    expect(button('Download ZIP').attributes('disabled')).toBeDefined()
    expect(mocks.preview).toHaveBeenCalledOnce()
    await button('Retry preview').trigger('click')
    await flushPromises()
    expect(wrapper!.text()).toContain('Person 1')
    expect(button('Download ZIP').attributes('disabled')).toBeUndefined()
  })

  it('keeps a filtered ZIP on ordinary contact activity', async () => {
    await open()
    const delayed = deferred<Blob>()
    downloadAfter(delayed.promise)
    await button('Download ZIP').trigger('click')
    hint('contact-1', 'read_state')
    delayed.resolve(zip())
    await flushPromises()
    expect(mocks.cancel).not.toHaveBeenCalled()
    expect(objectURL).toHaveBeenCalledOnce()
  })

  it('stops an all-chats ZIP when membership may have changed after a complete preview', async () => {
    mocks.preview.mockImplementation(async (req: ChatExportRequest) => accountPreview(req))
    await open()
    await wrapper!.get('input[value="all"]').setValue()
    await settle()
    const delayed = deferred<Blob>()
    downloadAfter(delayed.promise)
    await button('Download ZIP').trigger('click')
    expect(mocks.download.mock.calls[0]![0].scope).toBe('all')
    hint('contact-99')
    delayed.resolve(zip())
    await flushPromises()
    expect(objectURL).not.toHaveBeenCalled()
    expect(mocks.cancel).toHaveBeenCalledOnce()
  })

  it('conceals a moved candidate without cancelling the ZIP of another explicit pick', async () => {
    await open()
    await wrapper!.get('input[value="selected"]').setValue()
    await settle()
    await wrapper!.get('[aria-label="Export Person 1, Clinic"]').setValue(true)
    await settle()
    const delayed = deferred<Blob>()
    downloadAfter(delayed.promise)
    await button('Download ZIP').trigger('click')
    hint('contact-2', 'transfer')
    delayed.resolve(zip())
    await flushPromises()
    expect(mocks.cancel).not.toHaveBeenCalled()
    expect(objectURL).toHaveBeenCalledOnce()
    expect(wrapper!.text()).not.toContain('Person 2')
    expect(button('Download ZIP').attributes('disabled')).toBeDefined()
  })

  it('stops a filtered ZIP for a reassignment on an unseen page', async () => {
    await open()
    expect(button('Load more conversations')).toBeDefined()
    const delayed = deferred<Blob>()
    downloadAfter(delayed.promise)
    await button('Download ZIP').trigger('click')
    hint('contact-80')
    delayed.resolve(zip())
    await flushPromises()
    expect(objectURL).not.toHaveBeenCalled()
    expect(mocks.cancel).toHaveBeenCalledOnce()
  })

  it('checks the original selected ZIP after a parent filter change clears the picker', async () => {
    await open()
    await wrapper!.get('input[value="selected"]').setValue()
    await settle()
    await wrapper!.get('[aria-label="Export Person 1, Clinic"]').setValue(true)
    await settle()
    const delayed = deferred<Blob>()
    downloadAfter(delayed.promise)
    await button('Download ZIP').trigger('click')
    await wrapper!.setProps({ filters: { search: 'New filter' } })
    hint('contact-1', 'transfer')
    delayed.resolve(zip())
    await flushPromises()
    expect(objectURL).not.toHaveBeenCalled()
    expect(mocks.cancel).toHaveBeenCalledOnce()
  })

  it('keeps a selected ZIP when an unseen contact outside the selection moves', async () => {
    await open()
    await wrapper!.get('input[value="selected"]').setValue()
    await settle()
    await wrapper!.get('[aria-label="Export Person 1, Clinic"]').setValue(true)
    await settle()
    const delayed = deferred<Blob>()
    downloadAfter(delayed.promise)
    await button('Download ZIP').trigger('click')
    hint('contact-80', 'transfer')
    delayed.resolve(zip())
    await flushPromises()
    expect(mocks.cancel).not.toHaveBeenCalled()
    expect(objectURL).toHaveBeenCalledOnce()
  })

  it('distinguishes selected accounts with identical contact names and removes only Beta', async () => {
    await chooseFromAccounts()
    for (const name of ['Alpha', 'Beta']) {
      await wrapper!.get(`[aria-label="Export Person 1, ${name}"]`).setValue(true)
      await settle()
    }
    const removeAlpha = '[aria-label="Remove Person 1, Alpha from export"]'
    const removeBeta = '[aria-label="Remove Person 1, Beta from export"]'
    expect(wrapper!.get(removeAlpha).text()).toContain('Person 1 · Alpha')
    expect(wrapper!.get(removeBeta).text()).toContain('Person 1 · Beta')
    await wrapper!.get(removeBeta).trigger('click')
    await settle()
    expect(wrapper!.find(removeBeta).exists()).toBe(false)
    expect(wrapper!.get(removeAlpha).text()).toContain('Person 1 · Alpha')
    await button('Download ZIP').trigger('click')
    await flushPromises()
    expect(mocks.download).toHaveBeenCalledTimes(1)
    expect(mocks.download.mock.lastCall![0]).toMatchObject({
      scope: 'selected', selected: ['whatsapp:contact-1:416c706861'],
    })
  })

  it('drops earlier picks when narrowing All accounts and downloads only the new account selection', async () => {
    const picker = await chooseFromAccounts()
    await wrapper!.get('[aria-label="Export Person 1, Alpha"]').setValue(true)
    await settle()
    expect((button('Download ZIP').element as HTMLButtonElement).disabled).toBe(false)
    mocks.preview.mockClear()
    await picker.setValue(beta.key)
    expect(wrapper!.text()).not.toContain('Clear selection')
    expect(wrapper!.find('input[type="checkbox"]').exists()).toBe(false)
    expect((button('Download ZIP').element as HTMLButtonElement).disabled).toBe(true)
    await settle()
    expect(mocks.preview).toHaveBeenCalledTimes(1)
    expect(mocks.preview.mock.lastCall![0]).toMatchObject({ scope: 'filtered', account: beta.key, selected: undefined })
    expect(wrapper!.find('[aria-label="Export Person 1, Alpha"]').exists()).toBe(false)
    expect((button('Download ZIP').element as HTMLButtonElement).disabled).toBe(true)
    await wrapper!.get('[aria-label="Export Person 1, Beta"]').setValue(true)
    await settle()
    await button('Download ZIP').trigger('click')
    await flushPromises()
    expect(mocks.download).toHaveBeenCalledTimes(1)
    expect(mocks.download.mock.lastCall![0]).toMatchObject({
      scope: 'selected', account: beta.key, selected: ['whatsapp:contact-1:42657461'],
    })
  })

  it('ignores a late selected count when returning to All accounts', async () => {
    const picker = await chooseFromAccounts()
    await picker.setValue(alpha.key)
    await settle()
    const pending = deferred<ReturnType<typeof accountPreview>>()
    mocks.preview.mockReturnValueOnce(pending.promise)
    await wrapper!.get('[aria-label="Export Person 1, Alpha"]').setValue(true)
    await settle()
    const [request, , signal] = mocks.preview.mock.lastCall!
    expect(request).toMatchObject({ scope: 'selected', account: alpha.key, selected: ['whatsapp:contact-1:416c706861'] })
    await picker.setValue('')
    expect(signal.aborted).toBe(true)
    await settle()
    pending.resolve(accountPreview(request))
    await flushPromises()
    expect(mocks.preview.mock.lastCall![0]).toMatchObject({ scope: 'filtered', account: undefined, selected: undefined })
    expect(wrapper!.findAll('input[type="checkbox"]')).toHaveLength(2)
    expect(wrapper!.find('input[type="checkbox"]:checked').exists()).toBe(false)
    expect(wrapper!.text()).not.toContain('Clear selection')
    expect((button('Download ZIP').element as HTMLButtonElement).disabled).toBe(true)
    expect(mocks.download).not.toHaveBeenCalled()
  })

  const conflictBody = { status: 'error', error_type: 'chat_export_scope_changed',
    message: 'conversation access or selection changed; preview the export again' }
  const conflict = { response: { status: 409, data: conflictBody } }
  const eligible = { available: true, native_inbox: true, max_selected: 2000 }

  it('protects export choices while a conflict check is pending and closes on lost eligibility', async () => {
    await chooseFromAccounts()
    const pending = deferred<unknown>()
    mocks.capabilities.mockReturnValueOnce(pending.promise).mockResolvedValue({ ...eligible, available: false })
    mocks.preview.mockRejectedValueOnce(conflict)
    for (const pick of wrapper!.findAll('input[type="checkbox"]')) await pick.setValue(true)
    await settle()
    expect(wrapper!.get('[role="status"]').text()).toBe('Checking export access…')
    expect(wrapper!.html()).not.toMatch(/Person 1|Alpha|Beta|whatsapp:/)
    expect(button('Download ZIP')).toBeUndefined()
    expect(button('Retry preview')).toBeUndefined()
    window.dispatchEvent(new Event('online'))
    await flushPromises()
    expect(mocks.capabilities).toHaveBeenCalledTimes(2)
    pending.resolve({ ...eligible, available: false })
    await flushPromises()
    expect(wrapper!.find('section').exists()).toBe(false)
    expect(wrapper!.find('[aria-label="Export chats"]').exists()).toBe(false)
    expect(warnExport).toHaveBeenCalledWith(expect.stringContaining('Export access changed'))
    expect(mocks.preview).toHaveBeenCalledTimes(3)
    expect(mocks.download).not.toHaveBeenCalled()
  })

  it('protects export choices without restoring old labels when the account and search filters survive', async () => {
    mocks.capabilities.mockResolvedValue({ ...eligible, native_inbox: false })
    const picker = await chooseFromAccounts()
    await picker.setValue(alpha.key)
    await wrapper!.get('[aria-label="Export start date"]').setValue('2026-10-26')
    await wrapper!.get('[aria-label="Find conversations to export"]').setValue('Previous')
    await settle()
    mocks.preview.mockRejectedValueOnce(conflict)
    await wrapper!.get('[aria-label="Export Person 1, Alpha"]').setValue(true)
    await settle()
    expect(wrapper!.html()).not.toMatch(/Person 1|Alpha|Beta|Previous|whatsapp:|contact-1|416c706861/)
    expect(wrapper!.find('[aria-label="Find conversations to export"]').exists()).toBe(false)
    expect(wrapper!.get('[aria-label="Remove selected chat 1 from export"]').text()).toBe('Selected chat 1')
    expect(button('Download ZIP').attributes('disabled')).toBeDefined()
    const chosen = mocks.preview.mock.lastCall![0]
    mocks.preview.mockClear()
    mocks.preview.mockImplementation(async (request: ChatExportRequest) => {
      const result = accountPreview(request)
      return { ...result, rows: result.rows.map(chat => ({ ...chat, name: 'Updated label' })) }
    })
    await button('Retry preview').trigger('click')
    await flushPromises()
    expect(mocks.preview.mock.calls.map(([payload]) => payload.scope)).toEqual(['filtered', 'selected'])
    expect(mocks.preview.mock.calls[0]![0]).toMatchObject({
      account: alpha.key, search: 'Previous', from: new Date(2026, 9, 26).toISOString(), unread: true,
    })
    expect(mocks.preview.mock.calls[1]![0]).toEqual(chosen)
    expect(wrapper!.find('[aria-label="Remove Updated label, Alpha from export"]').exists()).toBe(true)
    expect(wrapper!.html()).not.toMatch(/Person 1|Previous/)
    expect(button('Download ZIP').attributes('disabled')).toBeUndefined()
    expect(mocks.download).not.toHaveBeenCalled()
    await button('Clear search').trigger('click')
    await settle()
    expect(wrapper!.get<HTMLInputElement>('[aria-label="Find conversations to export"]').element.value).toBe('')
    expect(mocks.preview.mock.lastCall![0]).toEqual(chosen)
  })

  it('protects export choices across pages until an authorized result names each retained pick', async () => {
    mocks.capabilities.mockResolvedValue(eligible)
    await open()
    await wrapper!.get('input[value="selected"]').setValue()
    await settle()
    await button('Load more conversations').trigger('click')
    await flushPromises()
    mocks.preview.mockRejectedValueOnce(conflict)
    for (const pick of wrapper!.findAll('input[type="checkbox"]').slice(0, 41).reverse()) await pick.setValue(true)
    await settle()
    const keys = allRows.slice(0, 41).reverse().map(chat => chat.key)
    expect(mocks.preview.mock.lastCall![0].selected).toEqual(keys)
    expect(wrapper!.html()).not.toMatch(/Person |Clinic|inbox:|contact-/)
    expect(wrapper!.findAll('[aria-label^="Remove selected chat "]')).toHaveLength(41)
    await button('Retry preview').trigger('click')
    await flushPromises()
    expect(mocks.preview.mock.lastCall![0].selected).toEqual(keys)
    expect(wrapper!.findAll('[aria-label^="Remove Person "]')).toHaveLength(40)
    expect(wrapper!.find('[aria-label="Remove selected chat 1 from export"]').exists()).toBe(true)
    expect(wrapper!.html()).not.toMatch(/Person 41|inbox:41|contact-41/)
    await wrapper!.get('[aria-label="Remove selected chat 1 from export"]').trigger('click')
    await settle()
    expect(mocks.preview.mock.lastCall![0].selected).toEqual(keys.slice(1))
    expect(wrapper!.findAll('[aria-label^="Remove selected chat "]')).toHaveLength(0)
    expect(mocks.download).not.toHaveBeenCalled()
  })

  it('protects export choices on a ZIP conflict and lets staff clear all without retrying the ZIP', async () => {
    mocks.capabilities.mockResolvedValue({ ...eligible, native_inbox: false })
    await chooseFromAccounts()
    for (const pick of wrapper!.findAll('input[type="checkbox"]')) await pick.setValue(true)
    await settle()
    mocks.download.mockImplementationOnce(async (_request, _org, _signal, _progress, enterTransport: () => boolean) => {
      expect(enterTransport()).toBe(true)
      throw { response: { status: 409, data: new Blob([JSON.stringify(conflictBody)]) } }
    })
    await button('Download ZIP').trigger('click')
    await flushPromises()
    expect(wrapper!.html()).not.toMatch(/Person 1|Alpha|Beta|whatsapp:/)
    expect(button('Download ZIP').attributes('disabled')).toBeDefined()
    expect(button('Clear selection')).toBeDefined()
    mocks.preview.mockClear()
    await button('Clear selection').trigger('click')
    await settle()
    expect(mocks.preview).toHaveBeenCalledOnce()
    expect(mocks.preview.mock.lastCall![0]).toMatchObject({ scope: 'filtered', selected: undefined })
    expect(wrapper!.find('input[type="checkbox"]:checked').exists()).toBe(false)
    expect(button('Download ZIP').attributes('disabled')).toBeDefined()
    expect(mocks.download).toHaveBeenCalledOnce()
    expect(mocks.cancel).not.toHaveBeenCalled()
    expect(objectURL).not.toHaveBeenCalled()
  })

  it('protects export choices when the same workspace loses native Inbox access', async () => {
    mocks.capabilities.mockResolvedValueOnce(eligible).mockResolvedValue({ ...eligible, native_inbox: false })
    await open()
    await wrapper!.get('input[value="selected"]').setValue()
    await settle()
    mocks.preview.mockRejectedValueOnce(conflict)
    await wrapper!.get('[aria-label="Export Person 1, Clinic"]').setValue(true)
    await settle()
    expect(wrapper!.find('section').exists()).toBe(false)
    expect(warnExport).toHaveBeenCalledOnce()
    expect(mocks.download).not.toHaveBeenCalled()
  })

  it('protects export choices when the capability check fails in the original workspace', async () => {
    await chooseFromAccounts()
    mocks.capabilities.mockRejectedValueOnce({ code: 'ERR_NETWORK' })
    mocks.preview.mockRejectedValueOnce(conflict)
    await wrapper!.get('[aria-label="Export Person 1, Alpha"]').setValue(true)
    await settle()
    expect(wrapper!.find('section').exists()).toBe(false)
    expect(warnExport).toHaveBeenCalledWith(expect.stringContaining('could not be verified'))
    expect(mocks.download).not.toHaveBeenCalled()
  })

  it('protects export choices from a late conflict check after a workspace switch', async () => {
    await chooseFromAccounts()
    const pending = deferred<unknown>()
    mocks.capabilities.mockReturnValueOnce(pending.promise)
    mocks.preview.mockRejectedValueOnce(conflict)
    await wrapper!.get('[aria-label="Export Person 1, Alpha"]').setValue(true)
    await settle()
    expect(mocks.capabilities).toHaveBeenCalledTimes(2)
    const [workspace, signal, current] = mocks.capabilities.mock.lastCall!
    expect(workspace).toBe('org-1')
    expect(signal).toBe(mocks.preview.mock.lastCall![2])
    expect(current()).toBe(true)
    localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'org-2')
    mocks.organizations.selectedOrgId = 'org-2'
    await flushPromises()
    expect(signal.aborted).toBe(true)
    expect(current()).toBe(false)
    await wrapper!.get('[aria-label="Export chats"]').trigger('click')
    await flushPromises()
    expect(mocks.preview.mock.lastCall![1]).toBe('org-2')
    pending.resolve({ ...eligible, available: false })
    await flushPromises()
    expect(wrapper!.find('section').exists()).toBe(true)
    expect(button('Download ZIP').attributes('disabled')).toBeUndefined()
    expect(warnExport).not.toHaveBeenCalled()
    expect(mocks.download).not.toHaveBeenCalled()
  })

  it('protects export choices without a capability request for ordinary filtered conflicts', async () => {
    await open()
    mocks.preview.mockRejectedValueOnce(conflict)
    await button('Load more conversations').trigger('click')
    await flushPromises()
    expect(mocks.capabilities).toHaveBeenCalledOnce()
    expect(button('Download ZIP').attributes('disabled')).toBeDefined()
    expect(button('Retry preview')).toBeDefined()
    expect(warnExport).not.toHaveBeenCalled()
    expect(mocks.download).not.toHaveBeenCalled()
  })

  it('lets staff clear an invalid selection and reselect within the same export filters', async () => {
    const preview = mocks.preview.getMockImplementation()!
    const from = new Date(2026, 9, 26).toISOString()
    const conflict = 'conversation access or selection changed; preview the export again'
    mocks.preview.mockImplementation(async (request: ChatExportRequest) => {
      if (!request.from) return preview(request)
      if (request.scope === 'selected' && request.selected?.includes('inbox:1')) {
        return Promise.reject({ response: { status: 409, data: { message: conflict, code: 'chat_export_scope_changed' } } })
      }
      return { ...await preview(request), rows: [row(2)], next: undefined, conversations: 1, messages: 5 }
    })

    await open()
    const choose = wrapper!.get('input[value="selected"]')
    const start = wrapper!.get('[aria-label="Export start date"]')
    await choose.setValue(); await settle()
    await wrapper!.get('input[aria-label="Export Person 1, Clinic"]').setValue(true); await settle()
    await start.setValue('2026-10-26'); await settle()
    expect(wrapper!.get('[role="alert"]').text()).toContain(conflict)
    expect(wrapper!.text()).not.toContain('Retry preview')
    expect((button('Download ZIP').element as HTMLButtonElement).disabled).toBe(true)
    expect(wrapper!.find('[aria-label="Remove Person 1, Clinic from export"]').exists()).toBe(true)
    expect(mocks.download).not.toHaveBeenCalled()

    mocks.preview.mockClear()
    await button('Clear selection').trigger('click'); await settle()
    expect(wrapper!.find('[role="alert"]').exists()).toBe(false)
    expect(wrapper!.find('[aria-label="Remove Person 1, Clinic from export"]').exists()).toBe(false)
    expect((choose.element as HTMLInputElement).checked).toBe(true)
    expect((start.element as HTMLInputElement).value).toBe('2026-10-26')
    expect((button('Download ZIP').element as HTMLButtonElement).disabled).toBe(true)
    expect(mocks.preview).toHaveBeenCalledTimes(1)
    expect(mocks.preview.mock.calls[0][0]).toMatchObject({ scope: 'filtered', from, selected: undefined })
    expect(mocks.download).not.toHaveBeenCalled()

    await wrapper!.get('input[aria-label="Export Person 2, Clinic"]').setValue(true); await settle()
    await button('Download ZIP').trigger('click'); await flushPromises()
    expect(mocks.download).toHaveBeenCalledTimes(1)
    expect(mocks.download.mock.calls[0][0]).toMatchObject({ scope: 'selected', selected: ['inbox:2'], from })
  })

  it('clears chat filters for all accessible scope without creating a selected-page substitute', async () => {
    await open(); await wrapper!.get('input[value="all"]').setValue(); await settle()
    await button('Download ZIP').trigger('click'); await flushPromises()
    expect(mocks.download.mock.calls[0][0]).toEqual(expect.objectContaining({ scope: 'all', selected: undefined, search: undefined }))
    expect(mocks.download.mock.calls[0][0].unread).toBeUndefined()
  })

  it('cancels the old organization and suppresses late bytes after a workspace change', async () => {
    const pending = deferred<Blob>(); downloadAfter(pending.promise)
    await open(); await button('Download ZIP').trigger('click')
    const signal = mocks.download.mock.calls[0][2] as AbortSignal
    localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'org-2')
    mocks.organizations.selectedOrgId = 'org-2'
    await flushPromises()
    expect(signal.aborted).toBe(true)
    expect(mocks.cancel).toHaveBeenCalledWith(expect.any(String), 'org-1')
    pending.resolve(new Blob(['late'], { type: 'application/zip' })); await flushPromises()
    expect(objectURL).not.toHaveBeenCalled()
  })

  it('discards a late ZIP when the current reader loses export permission and permits a fresh grant', async () => {
    const pending = deferred<Blob>()
    downloadAfter(pending.promise)
    await open()
    await button('Download ZIP').trigger('click')
    const signal = mocks.download.mock.calls[0]![2] as AbortSignal
    mocks.capabilities.mockResolvedValueOnce({ available: false, max_selected: 2000 })

    const permissions = mocks.auth.user.role.permissions as Array<{ resource: string; action: string }>
    mocks.auth.user.role.permissions = permissions.filter(p => p.resource !== 'chat' || p.action !== 'export')

    expect(signal.aborted).toBe(true)
    pending.resolve(zip())
    await flushPromises()
    expect(wrapper!.find('[aria-label="Export chats"]').exists()).toBe(false)
    expect(mocks.capabilities).toHaveBeenCalledTimes(2)
    expect(mocks.cancel).toHaveBeenCalledExactlyOnceWith(expect.any(String), 'org-1')
    expect(objectURL).not.toHaveBeenCalled()

    mocks.capabilities.mockResolvedValueOnce({ available: true, max_selected: 2000 })
    mocks.auth.user.role.permissions = permissions
    await flushPromises()

    expect(wrapper!.find('[aria-label="Export chats"]').exists()).toBe(true)
    expect(wrapper!.text()).not.toContain('Download ZIP')
    expect(mocks.capabilities).toHaveBeenCalledTimes(3)
  })

  it('uses a fresh selected-workspace capability after local contact scope changes', async () => {
    const pending = deferred<Blob>()
    downloadAfter(pending.promise)
    await open()
    await button('Download ZIP').trigger('click')
    const signal = mocks.download.mock.calls[0]![2] as AbortSignal
    const permissions = mocks.auth.user.role.permissions as Array<{ resource: string; action: string }>

    mocks.auth.user.role.permissions = permissions.filter(p => p.resource !== 'contacts')

    expect(signal.aborted).toBe(true)
    pending.resolve(zip())
    await flushPromises()
    expect(mocks.capabilities).toHaveBeenCalledTimes(2)
    expect(mocks.capabilities).toHaveBeenLastCalledWith('org-1', expect.any(AbortSignal), expect.any(Function))
    expect(wrapper!.find('[aria-label="Export chats"]').exists()).toBe(true)
    expect(wrapper!.text()).not.toContain('Download ZIP')
    expect(objectURL).not.toHaveBeenCalled()
  })

  it('keeps an in-progress export when an auth refresh reports equivalent grants', async () => {
    const pending = deferred<Blob>()
    downloadAfter(pending.promise)
    await open()
    await button('Download ZIP').trigger('click')
    const signal = mocks.download.mock.calls[0]![2] as AbortSignal
    const user = mocks.auth.user
    mocks.auth.user = { ...user, role: { ...user.role, permissions: [...user.role.permissions].reverse() } }
    window.dispatchEvent(new CustomEvent(AUTH_SESSION_EVENT, { detail: { state: 'refreshed' } }))

    pending.resolve(zip())
    await flushPromises()

    expect(signal.aborted).toBe(false)
    expect(mocks.capabilities).toHaveBeenCalledOnce()
    expect(mocks.cancel).not.toHaveBeenCalled()
    expect(objectURL).toHaveBeenCalledOnce()
  })

  it('removes the stale export control on a typed preview denial', async () => {
    mocks.capabilities.mockResolvedValueOnce({ available: true, max_selected: 2000 })
      .mockResolvedValue({ available: false, max_selected: 2000 })
    mocks.preview.mockRejectedValueOnce({ response: { status: 403, data: {
      status: 'error', error_type: 'chat_export_denied', message: 'You do not have permission to export these chats.',
    } } })

    await open()

    expect(wrapper!.find('[aria-label="Export chats"]').exists()).toBe(false)
    expect(wrapper!.text()).not.toContain('Download ZIP')
    expect(mocks.download).not.toHaveBeenCalled()
  })

  it('removes the stale export control when a ZIP response denies availability', async () => {
    mocks.capabilities.mockResolvedValueOnce({ available: true, max_selected: 2000 })
      .mockResolvedValue({ available: false, max_selected: 2000 })
    mocks.download.mockImplementationOnce(async (_request, _org, _signal, _progress, enterTransport: () => boolean) => {
      expect(enterTransport()).toBe(true)
      throw { response: { status: 403, data: new Blob([JSON.stringify({
        status: 'error', error_type: 'chat_export_unavailable', message: 'Chat export is not available yet.',
      })], { type: 'application/json' }) } }
    })
    await open()
    await button('Download ZIP').trigger('click')
    await flushPromises()

    expect(wrapper!.find('[aria-label="Export chats"]').exists()).toBe(false)
    expect(wrapper!.text()).not.toContain('Download ZIP')
    expect(objectURL).not.toHaveBeenCalled()
  })

  it('requires a fresh preview when conversation access changes during ZIP preparation', async () => {
    const message = 'conversation access or selection changed; preview the export again'
    mocks.download.mockRejectedValueOnce({ response: { status: 409, data: new Blob([
      JSON.stringify({ error_type: 'chat_export_scope_changed', message }),
    ], { type: 'application/json' }) } })
    await open()
    const originalRequest = mocks.preview.mock.calls[0]![0]
    const preview = await mocks.preview.mock.results[0]!.value
    mocks.preview.mockResolvedValueOnce({ ...preview, rows: [row(3)], next: undefined, conversations: 1, messages: 5 })

    await button('Download ZIP').trigger('click'); await flushPromises()
    expect(wrapper!.get('[role="alert"]').text()).toContain(message)
    expect((button('Download ZIP').element as HTMLButtonElement).disabled).toBe(true)
    expect(wrapper!.text()).not.toContain('Person 1')
    expect(wrapper!.text()).not.toContain('85 conversations')
    expect(wrapper!.text()).not.toContain('Load more conversations')
    expect(objectURL).not.toHaveBeenCalled()

    await button('Retry preview').trigger('click'); await flushPromises()
    expect(mocks.preview.mock.lastCall![0]).toEqual(originalRequest)
    expect(wrapper!.text()).toContain('Person 3')
    expect(wrapper!.find('[role="alert"]').exists()).toBe(false)
    expect((button('Download ZIP').element as HTMLButtonElement).disabled).toBe(false)
    expect(mocks.download).toHaveBeenCalledTimes(1)
  })

  it('accepts selected-workspace capability when the local home role lacks export permission', async () => {
    const permissions = mocks.auth.user.role.permissions as Array<{ resource: string; action: string }>
    mocks.auth.user.role.permissions = permissions.filter(p => p.resource !== 'chat' || p.action !== 'export')
    mocks.organizations.selectedOrgId = 'org-2'
    localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'org-2')

    wrapper = mount(ChatExportDialog, { props: { filters: {} } })
    await flushPromises()

    expect(mocks.capabilities).toHaveBeenCalledExactlyOnceWith('org-2', expect.any(AbortSignal), expect.any(Function))
    expect(wrapper.find('[aria-label="Export chats"]').exists()).toBe(true)
  })

  it('ignores an older ZIP refusal that finishes decoding after a fresh role reopens export', async () => {
    const responseBody = deferred<string>()
    const body = new Blob(['synthetic error'], { type: 'application/json' })
    const readBody = vi.spyOn(body, 'text').mockReturnValue(responseBody.promise)
    mocks.download.mockImplementationOnce(async (_request, _org, _signal, _progress, enterTransport: () => boolean) => {
      expect(enterTransport()).toBe(true)
      throw { response: { status: 403, data: body } }
    })
    await open()
    await button('Download ZIP').trigger('click')
    await flushPromises()
    expect(readBody).toHaveBeenCalledOnce()

    mocks.auth.user.role.id = 'replacement-role'
    await flushPromises()
    await wrapper!.get('[aria-label="Export chats"]').trigger('click')
    await settle()
    responseBody.resolve(JSON.stringify({ status: 'error', error_type: 'chat_export_denied', message: 'Earlier access denied' }))
    await flushPromises()

    expect(wrapper!.find('[aria-label="Export chats"]').exists()).toBe(true)
    expect(wrapper!.text()).toContain('Download ZIP')
    expect(wrapper!.text()).not.toContain('Earlier access denied')
    expect(mocks.capabilities).toHaveBeenCalledTimes(2)
    expect(objectURL).not.toHaveBeenCalled()
  })

  it('rejects late bytes after the same user starts a different logical session', async () => {
    const pending = deferred<Blob>(); downloadAfter(pending.promise)
    await open(); await button('Download ZIP').trigger('click')
    mocks.marker.mockReturnValue('session-2')
    pending.resolve(new Blob(['late'], { type: 'application/zip' })); await flushPromises()
    expect(objectURL).not.toHaveBeenCalled()
  })

  it('ignores a delayed capability before the shared workspace switch reaches the store', async () => {
    const pending = deferred<{ available: boolean; max_selected: number }>()
    mocks.capabilities.mockReturnValueOnce(pending.promise)
    wrapper = mount(ChatExportDialog, { props: { filters: {} } })
    await flushPromises()
    expect(mocks.capabilities).toHaveBeenCalledTimes(1)
    const signal = mocks.capabilities.mock.calls[0][1] as AbortSignal
    localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'org-2')
    pending.resolve({ available: true, max_selected: 2000 })
    await flushPromises()

    expect(signal.aborted).toBe(true)
    expect(wrapper.find('[aria-label="Export chats"]').exists()).toBe(false)
  })

  it('discards a delayed preview when shared workspace changes but the store has not', async () => {
    const old = deferred<object>()
    mocks.preview.mockReturnValue(old.promise)
    wrapper = mount(ChatExportDialog, { props: { filters: {} } })
    await flushPromises()
    await wrapper.get('[aria-label="Export chats"]').trigger('click')
    expect(mocks.preview).toHaveBeenCalledTimes(1)
    const signal = mocks.preview.mock.calls[0][2] as AbortSignal
    localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'org-2')
    old.resolve({ rows: [{ ...row(1), name: 'Old synthetic preview' }], accounts: [], can_download: true })
    await flushPromises()

    expect(signal.aborted).toBe(true)
    expect(wrapper.text()).not.toContain('Old synthetic preview')
    expect(wrapper.text()).not.toContain('Download ZIP')
  })

  it('refuses to start a ZIP from a preview owned by the previous shared workspace', async () => {
    await open()
    localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'org-2')
    await button('Download ZIP').trigger('click')

    expect(mocks.download).not.toHaveBeenCalled()
    expect(mocks.cancel).not.toHaveBeenCalled()
    expect(objectURL).not.toHaveBeenCalled()
  })

  it.each([
    ['workspace', SELECTED_ORGANIZATION_STORAGE_KEY, 'org-2', true],
    ['actor', 'user', JSON.stringify({ id: 'user-2', organization_id: 'org-1' }), false],
  ] as const)('discards late ZIP bytes after a shared %s change before store updates', async (_, key, value, cleanup) => {
    const pending = deferred<Blob>()
    downloadAfter(pending.promise)
    await open()
    await button('Download ZIP').trigger('click')
    const [request, , signal] = mocks.download.mock.calls[0] as [ChatExportRequest, string, AbortSignal]
    localStorage.setItem(key, value)
    pending.resolve(zip())
    await flushPromises()

    expect(signal.aborted).toBe(true)
    expect(objectURL).not.toHaveBeenCalled()
    if (cleanup) expect(mocks.cancel).toHaveBeenCalledExactlyOnceWith(request.request_id, 'org-1')
    else expect(mocks.cancel).not.toHaveBeenCalled()
    expect(wrapper!.text()).not.toContain('Download ZIP')
  })

  it('confirms a staff cancellation before the request is sent and allows another export', async () => {
    const adapterGate = deferred<void>()
    const transportDecision = vi.fn()
    mocks.download.mockImplementationOnce(async (_request, _org, _signal, _progress, enterTransport: () => boolean) => {
      await adapterGate.promise
      transportDecision(enterTransport())
      throw new Error('Cancelled before transport')
    })
    await open()
    await button('Download ZIP').trigger('click')
    await button('Cancel export').trigger('click')
    expect(wrapper!.get('[role="status"]').text()).toBe('Export cancelled before preparation began.')
    expect(mocks.cancel).not.toHaveBeenCalled()
    expect(objectURL).not.toHaveBeenCalled()

    await button('Download ZIP').trigger('click')
    await flushPromises()
    adapterGate.resolve()
    await flushPromises()
    expect(transportDecision).toHaveBeenCalledExactlyOnceWith(false)
    expect(objectURL).toHaveBeenCalledTimes(1)
    expect(wrapper!.text()).toContain('Your complete archive is ready')
  })

  it('does not try server cleanup when a switch prevents the ZIP from reaching transport', async () => {
    const adapterGate = deferred<void>()
    mocks.download.mockImplementation(async (_request, _org, _signal, _progress, enterTransport: () => boolean) => {
      await adapterGate.promise
      expect(enterTransport()).toBe(false)
      throw new Error('Canceled before transport')
    })
    await open()
    await button('Download ZIP').trigger('click')
    localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'org-2')
    adapterGate.resolve()
    await flushPromises()

    expect(mocks.cancel).not.toHaveBeenCalled()
    expect(objectURL).not.toHaveBeenCalled()
  })

  it('shows a partial HTTP download as a failure and lets staff retry the same export', async () => {
    const { chatExportsService } = await vi.importActual<typeof import('@/services/chatExport')>('@/services/chatExport')
    const { api } = await import('@/services/api')
    const original = api.defaults.adapter
    const partial = new Blob(['partial archive'], { type: 'application/zip' })
    api.defaults.adapter = async config => ({ status: 206, statusText: 'Partial Content', headers: {}, config, data: partial })
    mocks.download.mockImplementationOnce(chatExportsService.download)
    try {
      await open()
      await button('Download ZIP').trigger('click'); await flushPromises()
      expect(wrapper!.get('[role="alert"]').text()).toContain('complete chat archive')
      expect(wrapper!.text()).not.toContain('Your complete archive is ready')
      expect(objectURL).not.toHaveBeenCalled()
      expect((button('Download ZIP').element as HTMLButtonElement).disabled).toBe(false)
      await button('Download ZIP').trigger('click'); await flushPromises()
      expect(objectURL).toHaveBeenCalledTimes(1)
      expect(wrapper!.text()).toContain('Your complete archive is ready')
    } finally {
      api.defaults.adapter = original
    }
  })

  it('reports a server failure and never downloads a partial archive', async () => {
    mocks.download.mockRejectedValue(new Error('Permission changed; preview again'))
    await open(); await button('Download ZIP').trigger('click'); await flushPromises()
    expect(wrapper!.get('[role="alert"]').text()).toContain('Permission changed')
    expect(objectURL).not.toHaveBeenCalled()
    expect(wrapper!.text()).not.toContain('Your complete archive is ready')
  })

  it('discards native inbox results when access narrows to legacy chats in the same workspace', async () => {
    const pending = deferred<Blob>()
    downloadAfter(pending.promise)
    await open()
    await button('Download ZIP').trigger('click')
    const [request, , signal] = mocks.download.mock.calls[0] as [ChatExportRequest, string, AbortSignal]
    mocks.capabilities.mockResolvedValue({ available: true, native_inbox: false, max_selected: 2000 })
    mocks.auth.nativeInbox = false
    expect(signal.aborted).toBe(true)
    pending.resolve(zip())
    await flushPromises()
    expect(wrapper!.find('section').exists()).toBe(false)
    expect(wrapper!.find('[aria-label="Export chats"]').exists()).toBe(true)
    expect(mocks.cancel).toHaveBeenCalledExactlyOnceWith(request.request_id, 'org-1')
    expect(objectURL).not.toHaveBeenCalled()
  })

  it('does not claim preparation was cancelled after delivery has already started', async () => {
    const pending = deferred<Blob>(); downloadAfter(pending.promise)
    mocks.cancel.mockResolvedValue({ cancelled: false, preparation_finished: true })
    await open(); await button('Download ZIP').trigger('click')
    await button('Cancel export').trigger('click'); await flushPromises()
    expect(wrapper!.text()).toContain('Archive preparation had already finished')
    pending.resolve(new Blob(['late'], { type: 'application/zip' })); await flushPromises()
    expect(objectURL).not.toHaveBeenCalled()
  })

  it.each(['close', 'role change'] as const)('releases one delivered archive on %s without cancelling completed work', async action => {
    await open()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      await button('Download ZIP').trigger('click')
      await flushPromises()
      expect(objectURL).toHaveBeenCalledTimes(1)
      expect(HTMLAnchorElement.prototype.click).toHaveBeenCalledTimes(1)

      if (action === 'close') {
        await button('Close').trigger('click')
      } else {
        mocks.auth.user.role.id = 'replacement-role'
        expect(URL.revokeObjectURL).toHaveBeenCalledExactlyOnceWith('blob:synthetic')
      }
      await flushPromises()
      expect(wrapper!.find('section').exists()).toBe(false)
      await vi.advanceTimersByTimeAsync(1000)
      wrapper!.unmount()
      wrapper = undefined
      expect(URL.revokeObjectURL).toHaveBeenCalledExactlyOnceWith('blob:synthetic')
      expect(mocks.download).toHaveBeenCalledTimes(1)
      expect(mocks.cancel).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })
})
