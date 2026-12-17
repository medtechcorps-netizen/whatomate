/** @vitest-environment happy-dom */

import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { nextTick, ref } from 'vue'
import { i18n } from '@/i18n'
import type { MetaMessengerPage } from '@/services/metaMessengerOnboarding'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { InternalAxiosRequestConfig } from 'axios'
import { api, messagesService } from '@/services/api'
import { SELECTED_ORGANIZATION_STORAGE_KEY } from '@/lib/browserIdentity'
import ChannelsView from './ChannelsView.vue'
import {
  clearLegacyWhatsAppReplyAttemptNamespace,
  LEGACY_WHATSAPP_REPLY_ATTEMPT_PREFIX,
} from '@/lib/legacyWhatsAppReplyAttempts'

const mocks = vi.hoisted(() => ({
  accounts: vi.fn(),
  conversations: vi.fn(),
  messages: vi.fn(),
  markRead: vi.fn(),
  refreshUnread: vi.fn(),
  sendChannelMessage: vi.fn(),
  sendLegacyWhatsAppReply: vi.fn(),
  setAIState: vi.fn(),
  updateAccount: vi.fn(),
  testAccount: vi.fn(),
  messengerStatus: vi.fn(),
  messengerBegin: vi.fn(),
  messengerReconnect: vi.fn(),
  messengerSelect: vi.fn(),
  messengerReconcile: vi.fn(),
  messengerApprove: vi.fn(),
  hasPermission: vi.fn(),
  hasProductEntitlement: vi.fn(),
  connectWebSocket: vi.fn(),
  onInboxActivity: vi.fn(),
  onConnectionStateChange: vi.fn(),
  toastSuccess: vi.fn(),
  toastWarning: vi.fn(),
  toastError: vi.fn(),
  blockOrganizationSwitch: vi.fn(),
  unblockOrganizationSwitch: vi.fn(),
  resizeObservers: [] as Array<{
    callback: ResizeObserverCallback
    observe: ReturnType<typeof vi.fn>
    disconnect: ReturnType<typeof vi.fn>
  }>,
  organizationStore: {
    selectedOrgId: 'organization-1',
  },
}))

vi.mock('vue-router', () => ({
  onBeforeRouteLeave: vi.fn(),
}))

vi.mock('vue-i18n', async importOriginal => ({
  ...(await importOriginal<typeof import('vue-i18n')>()),
  useI18n: () => ({ t: (key: string) => key }),
}))

vi.mock('@/lib/tabSession', async importOriginal => ({
  ...(await importOriginal<typeof import('@/lib/tabSession')>()),
  currentTabSession: () => 'session-1',
}))

vi.mock('@vueuse/core', () => ({
  useMediaQuery: () => ref(false),
}))

// The identity-review dialog has its own focused contract tests. Keeping it
// stubbed here isolates channel polling/control behavior and prevents this
// suite's deliberately narrow @vueuse mock from leaking into the dialog.
vi.mock('@/components/chat/ContactIdentityReviewDialog.vue', () => ({
  default: {
    name: 'ContactIdentityReviewDialog',
    props: ['open', 'contactId', 'effectiveState', 'canReview', 'canViewStaged'],
    emits: ['update:open', 'resolved', 'queue-invalidated'],
    template: '<div data-testid="identity-review-dialog-stub" :data-open="String(open)" />',
  },
}))

// The staged-queue notice has its own contract tests; stub it so this suite
// makes no protected queue request.
vi.mock('@/components/chat/StagedIdentityReviewNotice.vue', () => ({
  default: {
    name: 'StagedIdentityReviewNotice',
    props: ['canView', 'invalidation'],
    template: '<div data-testid="staged-identity-review-notice-stub" :data-can-view="String(canView)" />',
  },
}))

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({
    organizationId: 'organization-1',
    user: { id: 'agent-1' },
    hasPermission: mocks.hasPermission,
    hasProductEntitlement: mocks.hasProductEntitlement,
  }),
}))

vi.mock('@/stores/organizations', async () => {
  const { reactive } = await import('vue')
  const store = reactive({
    selectedOrgId: mocks.organizationStore.selectedOrgId,
    blockOrganizationSwitch: mocks.blockOrganizationSwitch,
    unblockOrganizationSwitch: mocks.unblockOrganizationSwitch,
  })
  mocks.organizationStore = store
  return { useOrganizationsStore: () => store }
})

vi.mock('@/stores/omnichannelUnread', () => ({
  useOmnichannelUnreadStore: () => ({
    refresh: mocks.refreshUnread,
  }),
}))

vi.mock('@/composables/useAppToast', () => ({
  useAppToast: () => ({
    success: mocks.toastSuccess,
    warning: mocks.toastWarning,
    error: mocks.toastError,
  }),
}))

vi.mock('@/services/productSuite', async importOriginal => ({
  channelsService: {
    replyContextMedia: (await importOriginal<typeof import('@/services/productSuite')>()).channelsService.replyContextMedia,
    accounts: mocks.accounts,
    conversations: mocks.conversations,
    messages: mocks.messages,
    markRead: mocks.markRead,
    send: mocks.sendChannelMessage,
    replyLegacyWhatsApp: mocks.sendLegacyWhatsAppReply,
    setAIState: mocks.setAIState,
    updateAccount: mocks.updateAccount,
    testAccount: mocks.testAccount,
  },
}))

vi.mock('@/services/metaMessengerOnboarding', async importOriginal => {
  const service = await importOriginal<typeof import('@/services/metaMessengerOnboarding')>()
  class MetaMessengerAuthorizationCancelledError extends Error {}
  class MetaMessengerOrganizationChangedError extends Error {}
  return {
    messengerSupportDetail: service.messengerSupportDetail,
    validMessengerSupportReference: service.validMessengerSupportReference,
    MetaMessengerAuthorizationCancelledError,
    MetaMessengerOrganizationChangedError,
    metaMessengerOnboarding: {
      status: mocks.messengerStatus,
      begin: mocks.messengerBegin,
      reconnect: mocks.messengerReconnect,
      select: mocks.messengerSelect,
      reconcile: mocks.messengerReconcile,
      approve: mocks.messengerApprove,
    },
  }
})

vi.mock('@/services/metaInstagramOnboarding', () => {
  class MetaInstagramOffPilotError extends Error {}
  class MetaInstagramOrganizationChangedError extends Error {}
  return {
    MetaInstagramOffPilotError,
    MetaInstagramOrganizationChangedError,
    metaInstagramOAuthAvailable: () => false,
    metaInstagramReconciliationAvailable: () => false,
    metaInstagramStaticCreationAvailable: () => false,
    metaInstagramTeardownAvailable: () => false,
    metaInstagramOnboarding: {
      status: vi.fn().mockResolvedValue({ configured: false }),
    },
  }
})

vi.mock('@/services/websocket', () => ({
  isInboxContentRefreshActivity: (event: { type: string; payload?: any }) =>
    event.type !== 'status_update'
    && !(event.type === 'realtime_sync' && event.payload?.kind === 'message_status_changed'),
  wsService: {
    getConnectionState: () => 'connected',
    connect: mocks.connectWebSocket,
    onInboxActivity: mocks.onInboxActivity,
    onConnectionStateChange: mocks.onConnectionStateChange,
  },
}))

interface InboxOptions {
  channel?: 'whatsapp' | 'instagram'
  selectedProvider?: string
  legacyReplyEndpoint?: boolean
  serviceWindowEndsAt?: string
  includeOtherLegacyAccount?: boolean
  unreadCount?: number
  aiPaused?: boolean
  effectiveAIState?: Record<string, unknown>
}

let wrapper: VueWrapper | null = null
let inboxActivityHandler: ((event?: unknown) => void) | null = null

function deferred<T>() {
  let resolve!: (value: T | PromiseLike<T>) => void
  const promise = new Promise<T>(res => {
    resolve = res
  })
  return { promise, resolve }
}

function storedLegacyReplyAttempts() {
  const attempts: Array<{ key: string; value: string }> = []
  for (let index = 0; index < sessionStorage.length; index += 1) {
    const key = sessionStorage.key(index)
    if (key?.startsWith(LEGACY_WHATSAPP_REPLY_ATTEMPT_PREFIX)) {
      attempts.push({ key, value: sessionStorage.getItem(key) ?? '' })
    }
  }
  return attempts
}

function sessionStorageWith(overrides: Partial<Storage>): Storage {
  const actual = window.sessionStorage
  return {
    get length() {
      return actual.length
    },
    clear: () => actual.clear(),
    getItem: key => actual.getItem(key),
    key: index => actual.key(index),
    removeItem: key => actual.removeItem(key),
    setItem: (key, value) => actual.setItem(key, value),
    ...overrides,
  }
}

function delayLegacyReplyDigestForValidation() {
  const delayMs = Number(process.env.VITEST_LEGACY_REPLY_DIGEST_DELAY_MS ?? 0)
  if (delayMs === 0) return
  if (!Number.isSafeInteger(delayMs) || delayMs < 1 || delayMs > 1000) {
    throw new Error('VITEST_LEGACY_REPLY_DIGEST_DELAY_MS must be an integer from 1 to 1000')
  }

  const digest = crypto.subtle.digest.bind(crypto.subtle)
  vi.spyOn(crypto.subtle, 'digest').mockImplementation(async (algorithm, data) => {
    await new Promise<void>(resolve => setTimeout(resolve, delayMs))
    return digest(algorithm, data)
  })
}

function setInbox(options: InboxOptions = {}) {
  const selectedAccount = {
    id: 'channel-account-selected',
    organization_id: mocks.organizationStore.selectedOrgId,
    channel: options.channel ?? 'whatsapp',
    provider: options.selectedProvider ?? 'meta_legacy',
    name: 'Selected WhatsApp',
    status: 'active',
    capabilities: {
      legacy_text_reply_endpoint: options.legacyReplyEndpoint ?? true,
      text: true,
      replies: true,
      service_window: true,
    },
    config: {
      reply_route: 'chat',
      legacy_read_only: true,
      outbound_enabled: false,
      ai_reply_enabled: true,
    },
    has_credentials: true,
    outbox_pending: 0,
    outbox_failed: 0,
  }
  const accounts = [selectedAccount]
  if (options.includeOtherLegacyAccount) {
    accounts.push({
      ...selectedAccount,
      id: 'channel-account-other',
      name: 'Other WhatsApp',
      provider: 'meta_legacy',
      capabilities: {
        legacy_text_reply_endpoint: true,
        text: true,
        replies: true,
        service_window: true,
      },
      config: {
        reply_route: 'chat',
        legacy_read_only: true,
        outbound_enabled: false,
        ai_reply_enabled: true,
      },
    })
  }
  const conversation = {
    id: 'conversation-1',
    organization_id: mocks.organizationStore.selectedOrgId,
    channel_account_id: selectedAccount.id,
    contact_id: 'contact-1',
    channel: options.channel ?? 'whatsapp',
    external_conversation_id: 'external-conversation-1',
    status: 'open',
    service_window_ends_at:
      options.serviceWindowEndsAt ??
      '2099-01-01T00:00:00.000Z',
    unread_count: options.unreadCount ?? 0,
    ai_paused: options.aiPaused ?? false,
    identity_review_ai_state: options.effectiveAIState ?? {
      known: true,
      ai_allowed: true,
      blocked: false,
      open_hold_count: 0,
      reason: 'no_open_identity_review',
    },
    contact: {
      id: 'contact-1',
      profile_name: 'Customer One',
      phone_number: '+60111111111',
    },
  }

  mocks.accounts.mockResolvedValue({
    data: { data: { accounts } },
  })
  mocks.conversations.mockResolvedValue({
    data: { data: { conversations: [conversation], total: 1 } },
  })
  mocks.messages.mockResolvedValue({
    data: { data: { messages: [], total: 0 } },
  })
  return { selectedAccount, conversation }
}

const defaultAdapter = api.defaults.adapter
let restoreAttachmentStorage: (() => void) | undefined
const firstAttachmentVersion = 'a'.repeat(64)

function forwardedAttachmentRow(id: string, message_type: string, descriptor?: Record<string, unknown>) {
  return {
    message: {
      id,
      direction: 'incoming',
      message_type,
      content: 'Customer caption',
      status: 'received',
      created_at: '2026-08-24T04:00:00Z',
      media_url: 'https://example.invalid/never-fetch-this',
    },
    customer_forwarded: true,
    forwarded_attachment: descriptor ? { version: firstAttachmentVersion, ...descriptor } : undefined,
  }
}

function recordForwardedAttachments(rows: Array<ReturnType<typeof forwardedAttachmentRow>>, storedSelection = true) {
  setInbox()
  mocks.messages.mockResolvedValue({ data: { data: { messages: rows, total: rows.length } } })
  const previous = localStorage.getItem(SELECTED_ORGANIZATION_STORAGE_KEY)
  restoreAttachmentStorage = () => {
    if (previous === null) localStorage.removeItem(SELECTED_ORGANIZATION_STORAGE_KEY)
    else localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, previous)
  }
  if (storedSelection) localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-1')
  else localStorage.removeItem(SELECTED_ORGANIZATION_STORAGE_KEY)
  const createURL = vi.fn<(body: Blob) => string>(() => 'blob:omni-forwarded')
  const revokeURL = vi.fn<(url: string) => void>()
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL = createURL
    static revokeObjectURL = revokeURL
  })
  const nativeMedia = vi.spyOn(messagesService, 'getMedia').mockRejectedValue(new Error('Unexpected native media request'))
  return { createURL, revokeURL, nativeMedia }
}

function respondWithAttachment(body: Blob | Promise<Blob>) {
  const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => ({
    config,
    data: await body,
    headers: {},
    status: 200,
    statusText: 'OK',
  }))
  api.defaults.adapter = adapter
  return adapter
}

async function mountAndSelectConversation(localize = false) {
  wrapper = mount(ChannelsView, {
    global: {
      mocks: { $t: localize ? i18n.global.t : (key: string) => key },
      stubs: {
        CustomerRevenueWorkspace: true,
        RouterLink: {
          template: '<a><slot /></a>',
        },
        Sheet: {
          template: '<div><slot /></div>',
        },
        SheetContent: {
          template: '<div><slot /></div>',
        },
        SheetDescription: true,
        SheetTitle: true,
      },
    },
  })
  await flushPromises()
  await wrapper.get('[data-testid="omnichannel-conversation"][data-conversation-id="conversation-1"]').trigger('click')
  await flushPromises()
  return wrapper
}

describe('ChannelsView messaging behavior', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.conversations.mockReset()
    mocks.messengerStatus.mockReset().mockResolvedValue(false)
    mocks.messengerBegin.mockReset()
    mocks.messengerReconnect.mockReset()
    mocks.messengerSelect.mockReset()
    mocks.messengerReconcile.mockReset()
    mocks.testAccount.mockReset()
    mocks.messengerApprove.mockReset()
    mocks.resizeObservers = []
    delayLegacyReplyDigestForValidation()
    clearLegacyWhatsAppReplyAttemptNamespace()
    mocks.organizationStore.selectedOrgId = 'organization-1'
    vi.spyOn(HTMLElement.prototype, 'scrollTo').mockImplementation(
      () => undefined,
    )
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
    vi.spyOn(crypto, 'randomUUID').mockReturnValue('00000000-0000-4000-8000-000000000001')
    mocks.hasPermission.mockReturnValue(true)
    mocks.hasProductEntitlement.mockReturnValue(true)
    mocks.connectWebSocket.mockResolvedValue(undefined)
    mocks.markRead.mockResolvedValue({ data: { data: { read_at: new Date().toISOString() } } })
    mocks.refreshUnread.mockResolvedValue(true)
    mocks.updateAccount.mockReset().mockResolvedValue({ data: { data: {} } })
    inboxActivityHandler = null
    mocks.onInboxActivity.mockImplementation((callback) => {
      inboxActivityHandler = callback
      return vi.fn()
    })
    mocks.onConnectionStateChange.mockImplementation((callback) => {
      callback('connected')
      return vi.fn()
    })
    mocks.sendLegacyWhatsAppReply.mockResolvedValue({
      data: {
        data: {
          id: 'message-sent-1',
          direction: 'outgoing',
          message_type: 'text',
          content: { body: 'Hello from Omnichannel' },
          status: 'sent',
          created_at: new Date().toISOString(),
        },
      },
    })
    class MockResizeObserver {
      observe = vi.fn()
      unobserve = vi.fn()
      disconnect = vi.fn()

      constructor(callback: ResizeObserverCallback) {
        mocks.resizeObservers.push({
          callback,
          observe: this.observe,
          disconnect: this.disconnect,
        })
      }
    }
    vi.stubGlobal('ResizeObserver', MockResizeObserver)
  })

  afterEach(() => {
    wrapper?.unmount()
    wrapper = null
    api.defaults.adapter = defaultAdapter
    restoreAttachmentStorage?.()
    restoreAttachmentStorage = undefined
    localStorage.removeItem(SELECTED_ORGANIZATION_STORAGE_KEY)
    inboxActivityHandler = null
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  const reviewPage: MetaMessengerPage = {
    business_id: '100', business_name: 'Team', page_id: '200', page_name: 'Review Page', ownership: 'owned', selectable: true,
  }

  async function openMessengerReconnect() {
    setInbox()
    mocks.messengerStatus.mockResolvedValue(true)
    mocks.accounts.mockResolvedValue({
      data: { data: { accounts: [{
        id: 'staged-account', name: 'Review Page', channel: 'messenger', provider: 'relay',
        organization_id: 'organization-1',
        external_account_id: '200', status: 'pending',
        config: { meta_registry_managed: true, outbound_enabled: false, ai_reply_enabled: false },
        capabilities: {}, last_error: '',
      }] } },
    })
    const view = await mountAndSelectConversation(true)
    await view.get('[aria-label="Manage Review Page"]').trigger('click')
    const reconnect = async () => {
      const settings = view.get('[aria-labelledby="channel-settings-title"]')
      const action = settings.findAll('button').find(button => button.text().trim() === 'Reconnect Facebook')
      expect(action, 'Reconnect Facebook should be available in the current settings').toBeDefined()
      await action!.trigger('click')
      await flushPromises()
    }
    return { view, reconnect }
  }

  function reconnectSelection(session: string, pages: MetaMessengerPage[]) {
    return { session_id: session, expires_at: new Date(Date.now() + 600_000).toISOString(), workspace: { organization_id: 'organization-1' }, pages }
  }

  it('keeps Messenger settings open for a fresh reconnect when Facebook returns only a namesake', async () => {
    const { view, reconnect } = await openMessengerReconnect()
    const other = { ...reviewPage, page_id: '201' }
    mocks.messengerReconnect.mockResolvedValueOnce(reconnectSelection('wrong', [other]))
    await reconnect()
    expect(view.find('[data-testid="messenger-page-select"]').exists()).toBe(false)
    expect(view.get('[data-testid="messenger-linked-page-missing"]').text()).toContain('Reconnect and choose the Page')
    expect(mocks.messengerSelect).not.toHaveBeenCalled()

    mocks.messengerReconnect.mockResolvedValueOnce(reconnectSelection('fresh', [other, reviewPage]))
    await reconnect()
    expect(mocks.messengerReconnect.mock.calls.map(args => args.slice(0, 2))).toEqual([
      ['staged-account', 'organization-1'], ['staged-account', 'organization-1'],
    ])
    const picker = view.get<HTMLSelectElement>('[data-testid="messenger-page-select"]')
    expect(Array.from(picker.element.options, option => option.value)).toEqual(['', '100:200'])
    expect(picker.element.value).toBe('100:200')
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()
    expect(mocks.messengerSelect).toHaveBeenCalledExactlyOnceWith('organization-1', 'fresh', '100', '200')
    expect(mocks.messengerBegin).not.toHaveBeenCalled()
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  it('does not substitute another eligible Messenger Page when the linked Page is disabled', async () => {
    const { view, reconnect } = await openMessengerReconnect()
    mocks.messengerReconnect.mockResolvedValueOnce(reconnectSelection('blocked', [
      { ...reviewPage, selectable: false, disabled_reason: 'ownership_not_verified' },
      { ...reviewPage, page_id: '201' },
    ]))
    await reconnect()
    const picker = view.get<HTMLSelectElement>('[data-testid="messenger-page-select"]')
    expect(picker.element.value).toBe('')
    expect(picker.element.options).toHaveLength(2)
    expect(picker.element.options[1].disabled).toBe(true)
    expect(picker.element.options[1].text).toContain('Not eligible')
    const help = view.get('[data-testid="messenger-unavailable-pages"]')
    expect(help.attributes('open')).toBeDefined()
    expect(help.text()).toContain('Ownership unavailable')
    expect(help.text()).not.toContain('Page ID 201')
    expect(view.get('[aria-labelledby="messenger-page-title"]').text()).not.toContain('After saving')
    expect(view.get('[data-testid="messenger-no-page"]').text()).toContain('No Page is ready to connect')
    expect(view.get<HTMLButtonElement>('[data-testid="messenger-page-confirm"]').element.disabled).toBe(true)
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
  })

  it('keeps portfolio choice explicit when reconnecting a Messenger Page with multiple matches', async () => {
    const { view, reconnect } = await openMessengerReconnect()
    mocks.messengerReconnect.mockResolvedValueOnce(reconnectSelection('multiple', [
      reviewPage, { ...reviewPage, business_id: '101' }, { ...reviewPage, page_id: '201' },
    ]))
    await reconnect()
    const picker = view.get<HTMLSelectElement>('[data-testid="messenger-page-select"]')
    expect(Array.from(picker.element.options, option => option.value)).toEqual(['', '100:200', '101:200'])
    expect(picker.element.value).toBe('')
    expect(view.get<HTMLButtonElement>('[data-testid="messenger-page-confirm"]').element.disabled).toBe(true)
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
  })

  it('allows a fresh Messenger reconnect after callback timeout and reconciles a lost selection only once', async () => {
    const { view, reconnect } = await openMessengerReconnect()
    mocks.messengerReconnect.mockRejectedValueOnce(new Error('Messenger setup timed out'))
    await reconnect()
    expect(view.find('[data-testid="messenger-page-select"]').exists()).toBe(false)
    expect(view.get('[data-testid="messenger-reconnect-error"]').text()).toContain('Messenger setup timed out')
    const settings = view.get('[aria-labelledby="channel-settings-title"]')
    expect(settings.find('[data-testid="messenger-cancel-facebook"]').exists()).toBe(false)
    expect(mocks.messengerReconnect).toHaveBeenCalledTimes(1)
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
    mocks.messengerReconnect.mockResolvedValueOnce({
      ...reconnectSelection('after-timeout', [reviewPage]),
      support_reference: 'MR-ab0123456789',
    })
    await reconnect()
    const reads = mocks.accounts.mock.calls.length
    mocks.messengerSelect.mockRejectedValueOnce({ isAxiosError: true, response: { status: 504, data: {} } })
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()
    expect(view.find('[data-testid="messenger-page-select"]').exists()).toBe(false)
    expect(mocks.accounts).toHaveBeenCalledTimes(reads + 1)
    expect(mocks.messengerSelect).toHaveBeenCalledExactlyOnceWith('organization-1', 'after-timeout', '100', '200')
    expect(mocks.toastError).toHaveBeenCalledWith(
      'Check channel connections before starting Facebook authorization again',
      expect.stringContaining('MR-ab0123456789'),
    )
    expect(view.get('[data-testid="messenger-save-review"]').text()).toContain('Support reference MR-ab0123456789')
    expect(mocks.messengerReconnect).toHaveBeenCalledTimes(2)
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  it('ignores a late Messenger reconnect after staff close the account settings', async () => {
    const { view, reconnect } = await openMessengerReconnect()
    const pending = deferred<ReturnType<typeof reconnectSelection>>()
    mocks.messengerReconnect.mockReturnValueOnce(pending.promise)
    await reconnect()
    const settings = view.get('[aria-labelledby="channel-settings-title"]')
    await settings.findAll('button').find(button => button.text().trim() === 'Close')!.trigger('click')
    const stillCurrent = mocks.messengerReconnect.mock.calls[0][2]()
    pending.resolve(reconnectSelection('late', [reviewPage]))
    await flushPromises()
    expect(stillCurrent).toBe(false)
    expect(view.find('[data-testid="messenger-page-select"]').exists()).toBe(false)
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
  })

  it('does not revive a dismissed Messenger reconnect when the same account is reopened', async () => {
    const { view, reconnect } = await openMessengerReconnect()
    const pending = deferred<ReturnType<typeof reconnectSelection>>()
    mocks.messengerReconnect.mockReturnValueOnce(pending.promise)
    await reconnect()
    const [, , isCurrent, signal] = mocks.messengerReconnect.mock.calls[0]
    expect(isCurrent()).toBe(true)
    await view.get('[aria-labelledby="channel-settings-title"]').trigger('click')
    expect(view.find('#channel-settings-title').exists()).toBe(false)
    await view.get('[aria-label="Manage Review Page"]').trigger('click')
    expect(view.get('#channel-settings-title').text()).toBe('Review Page')
    const revived = isCurrent()
    pending.resolve(reconnectSelection('dismissed', [reviewPage]))
    await flushPromises()
    expect(view.find('[data-testid="messenger-page-select"]').exists()).toBe(false)
    expect(revived).toBe(false)
    expect(signal.aborted).toBe(true)
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
    expect(mocks.messengerReconnect).toHaveBeenCalledTimes(1)

    mocks.messengerReconnect.mockResolvedValueOnce(reconnectSelection('new-dialog', [reviewPage]))
    await reconnect()
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()
    expect(mocks.messengerSelect).toHaveBeenCalledExactlyOnceWith('organization-1', 'new-dialog', '100', '200')
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  it('preserves Messenger reconnect across an automatic refresh of the same open account', async () => {
    const { view, reconnect } = await openMessengerReconnect()
    const pending = deferred<ReturnType<typeof reconnectSelection>>()
    mocks.messengerReconnect.mockReturnValueOnce(pending.promise)
    await reconnect()
    const [, , isCurrent, signal] = mocks.messengerReconnect.mock.calls[0]
    mocks.accounts.mockResolvedValue({
      data: { data: { accounts: [{
        id: 'staged-account', name: 'Review Page refreshed', channel: 'messenger', provider: 'relay',
        organization_id: 'organization-1',
        external_account_id: '200', status: 'pending',
        config: { meta_registry_managed: true, outbound_enabled: false, ai_reply_enabled: false },
        capabilities: {}, last_error: '',
      }] } },
    })
    window.dispatchEvent(new Event('focus'))
    await vi.waitFor(() => {
      expect(view.get('#channel-settings-title').text()).toBe('Review Page refreshed')
    })
    expect(isCurrent()).toBe(true)
    expect(signal.aborted).toBe(false)
    pending.resolve(reconnectSelection('still-open', [reviewPage]))
    await flushPromises()
    expect(view.get<HTMLSelectElement>('[data-testid="messenger-page-select"]').element.value).toBe('100:200')
    expect(signal.aborted).toBe(false)
    expect(mocks.messengerReconnect).toHaveBeenCalledTimes(1)
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  async function holdFirstLogin() {
    setInbox()
    mocks.messengerStatus.mockResolvedValue(true)
    const pending = deferred<ReturnType<typeof reconnectSelection>>()
    mocks.messengerBegin.mockReturnValueOnce(pending.promise)
    const view = await mountAndSelectConversation(true)
    await openFacebook(view)
    expect(view.find('[data-testid="messenger-cancel-facebook"]').exists()).toBe(true)
    const [, current, signal] = mocks.messengerBegin.mock.calls[0]
    return { view, current, signal, finish: async () => {
      pending.resolve(reconnectSelection('late', [reviewPage]))
      await flushPromises()
    } }
  }

  it('retires the first Messenger login when the Connect panel closes and reopens', async () => {
    const { view, current, signal, finish } = await holdFirstLogin()
    const toggle = () => view.findAll('button').find(button => button.text().trim() === 'Connect')!
    await toggle().trigger('click')
    expect(view.find('[data-testid="channel-connect-type"]').exists()).toBe(false)
    await toggle().trigger('click')
    const revived = current()
    await finish()
    expect(view.find('[data-testid="messenger-page-select"]').exists()).toBe(false)
    expect(revived).toBe(false)
    expect(signal.aborted).toBe(true)
    expect(view.get<HTMLButtonElement>('[data-testid="messenger-connect-facebook"]').element.disabled).toBe(false)
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
  })

  it('retires the first Messenger login when staff switch channels and return', async () => {
    const { view, current, signal, finish } = await holdFirstLogin()
    const channel = view.get('[data-testid="channel-connect-type"]')
    await channel.setValue('email')
    await channel.setValue('messenger')
    const revived = current()
    await finish()
    expect(view.find('[data-testid="messenger-page-select"]').exists()).toBe(false)
    expect(revived).toBe(false)
    expect(signal.aborted).toBe(true)
    expect(mocks.messengerBegin).toHaveBeenCalledTimes(1)
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
  })

  it('localizes the first Messenger authorization title and preserves the error detail', async () => {
    setInbox()
    mocks.messengerStatus.mockResolvedValue(true)
    mocks.messengerBegin.mockRejectedValueOnce(new Error('Synthetic login failure'))
    const view = await mountAndSelectConversation(true)
    const previous = i18n.global.locale.value
    try {
      i18n.global.locale.value = 'hi'
      await openFacebook(view)
      const notice = view.find('[data-testid="messenger-authorization-error"]')
      expect(notice.exists()).toBe(true)
      expect(notice.attributes('role')).toBe('alert')
      expect(notice.text()).toContain('Messenger को अनुमति देने की प्रक्रिया पूरी नहीं हुई')
      expect(notice.text()).toContain('Synthetic login failure')
      expect(mocks.toastError).not.toHaveBeenCalled()
      const button = view.get<HTMLButtonElement>('[data-testid="messenger-connect-facebook"]')
      expect(button.attributes('aria-describedby')).toBe(notice.attributes('id'))
      expect(button.element.disabled).toBe(false)
      expect(mocks.messengerBegin).toHaveBeenCalledTimes(1)
      expect(mocks.messengerSelect).not.toHaveBeenCalled()
    } finally {
      i18n.global.locale.value = previous
    }
  })

  it('localizes the Messenger reconnect title and preserves the response detail', async () => {
    const { view, reconnect } = await openMessengerReconnect()
    mocks.messengerReconnect.mockRejectedValueOnce({
      isAxiosError: true,
      response: { status: 409, data: { message: 'Synthetic retry detail', error_type: 'common.save' } },
    })
    const previous = i18n.global.locale.value
    try {
      i18n.global.locale.value = 'es'
      await reconnect()
      const notice = view.get('[data-testid="messenger-reconnect-error"]')
      expect(notice.text()).toContain('No se pudo volver a conectar Messenger')
      expect(notice.text()).toContain('Synthetic retry detail')
      expect(notice.attributes('role')).toBe('alert')
      expect(mocks.toastError).not.toHaveBeenCalled()
      expect(mocks.messengerReconnect).toHaveBeenCalledTimes(1)
      expect(mocks.messengerSelect).not.toHaveBeenCalled()
    } finally {
      i18n.global.locale.value = previous
    }
  })

  it('removes the first login error across retries, channel changes and panel reopens', async () => {
    setInbox()
    mocks.messengerStatus.mockResolvedValue(true)
    const pending = deferred<void>()
    mocks.messengerBegin.mockRejectedValueOnce(new Error('First failure'))
      .mockImplementationOnce(async () => {
        await pending.promise
        throw new Error('Second failure')
      })
      .mockRejectedValueOnce(new Error('Third failure'))
    const view = await mountAndSelectConversation(true)
    const notice = () => view.find('[data-testid="messenger-authorization-error"]')
    const retry = () => view.get('[data-testid="messenger-connect-facebook"]')
    await openFacebook(view)
    expect(notice().exists()).toBe(true)
    await retry().trigger('click')
    expect(notice().exists()).toBe(false)
    expect(retry().attributes('aria-describedby')).toBeUndefined()
    pending.resolve()
    await flushPromises()
    expect(notice().text()).toContain('Second failure')
    const channel = view.get('[data-testid="channel-connect-type"]')
    await channel.setValue('email')
    await channel.setValue('messenger')
    expect(notice().exists()).toBe(false)
    await retry().trigger('click')
    await flushPromises()
    expect(notice().text()).toContain('Third failure')
    const toggle = () => view.findAll('button').find(button => button.text().trim() === 'Connect')!
    await toggle().trigger('click')
    await toggle().trigger('click')
    expect(notice().exists()).toBe(false)
    expect(mocks.messengerBegin).toHaveBeenCalledTimes(3)
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
  })

  it('allows a fresh first login after callback timeout without checking a nonexistent selection', async () => {
    setInbox()
    mocks.messengerStatus.mockResolvedValue(true)
    mocks.messengerBegin.mockRejectedValueOnce(new Error('Messenger setup timed out'))
      .mockResolvedValueOnce(reconnectSelection('fresh', [reviewPage]))
    const view = await mountAndSelectConversation(true)
    const reads = mocks.accounts.mock.calls.length
    await openFacebook(view)
    expect(view.find('[data-testid="messenger-authorization-error"]').exists()).toBe(true)
    expect(view.get('[data-testid="messenger-authorization-error"]').text()).toContain('Messenger setup timed out')
    expect(mocks.toastError).not.toHaveBeenCalled()
    expect(view.find('[data-testid="messenger-save-review"]').exists()).toBe(false)
    expect(mocks.accounts).toHaveBeenCalledTimes(reads)
    await view.get('[data-testid="messenger-connect-facebook"]').trigger('click')
    await flushPromises()
    expect(view.find('[data-testid="messenger-authorization-error"]').exists()).toBe(false)
    expect(view.get<HTMLSelectElement>('[data-testid="messenger-page-select"]').element.value).toBe('100:200')
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
  })

  function savedPageResponse() {
    const page = {
      id: 'saved', name: 'Review Page', channel: 'messenger', provider: 'relay', external_account_id: '200', status: 'pending',
      organization_id: 'organization-1',
      config: { meta_registry_managed: true, outbound_enabled: false, ai_reply_enabled: false },
      capabilities: {}, last_error: 'Subscription unknown', meta_subscription_reconciliation_required: true,
    }
    return { data: { data: { accounts: [{ ...page, id: 'other', external_account_id: '201' }, page] } } }
  }

  async function openMessengerReconciliation(desired = 'subscribed') {
    setInbox()
    mocks.messengerStatus.mockResolvedValue(true)
    const page = { ...savedPageResponse().data.data.accounts[1], meta_subscription_reconciliation_desired_state: desired }
    mocks.accounts.mockResolvedValue({ data: { data: { accounts: [page] } } })
    const confirm = vi.fn(() => true)
    vi.stubGlobal('confirm', confirm)
    const view = await mountAndSelectConversation(true)
    await view.get('[aria-label="Manage Review Page"]').trigger('click')
    const reconcile = async () => {
      await view.get('[data-testid="messenger-reconcile-subscription"]').trigger('click')
      await flushPromises()
    }
    return { view, reconcile, confirm, page }
  }

  it.each([
    { label: '504', status: 504, outcome: 'pending' },
    { label: '502', status: 502, outcome: 'still required' },
    { label: '409', status: 409, outcome: 'missing after unsubscribe' },
    { label: 'a lost response', status: 0, outcome: 'active' },
  ])('rechecks only the original Messenger account after reconciliation reports $label', async ({ status, outcome }) => {
    const missing = outcome === 'missing after unsubscribe'
    const { view, reconcile, page } = await openMessengerReconciliation(missing ? 'unsubscribed' : 'subscribed')
    const reads = mocks.accounts.mock.calls.length
    const conversations = mocks.conversations.mock.calls.length
    const pending = deferred<unknown>()
    mocks.conversations.mockReturnValue(pending.promise)
    mocks.messengerReconcile.mockRejectedValueOnce(status
      ? { isAxiosError: true, response: { status, data: {} } }
      : new Error('Response lost'))
    const current = outcome === 'still required' ? page : {
      ...page, status: outcome, last_error: '', meta_subscription_reconciliation_required: false,
    }
    mocks.accounts.mockResolvedValue({ data: { data: { accounts: missing ? [] : [current] } } })
    try {
      await reconcile()
      expect(mocks.messengerReconcile).toHaveBeenCalledExactlyOnceWith('saved', 'organization-1')
      expect(mocks.accounts).toHaveBeenCalledTimes(reads + 1)
      expect(mocks.conversations).toHaveBeenCalledTimes(conversations)
      expect(view.find('[aria-labelledby="channel-settings-title"]').exists()).toBe(false)
      const banner = view.get('[data-testid="messenger-save-review"]')
      expect(banner.text()).toContain(missing ? 'original connection' : 'Page 200 is listed')
      expect(banner.find('[data-testid="messenger-review-settings"]').exists()).toBe(!missing)
      if (!missing) {
        await banner.get('[data-testid="messenger-review-settings"]').trigger('click')
        expect(view.get('[aria-labelledby="channel-settings-title"]').text()).toContain('Facebook-managed Page 200')
        expect(view.find('[data-testid="messenger-reconcile-subscription"]').exists()).toBe(outcome === 'still required')
      }
      expect(mocks.toastError).not.toHaveBeenCalledWith('Messenger subscription was not reconciled', expect.anything())
      expect(mocks.toastSuccess).not.toHaveBeenCalled()
      expect(mocks.testAccount).not.toHaveBeenCalled()
      expect(mocks.messengerApprove).not.toHaveBeenCalled()
      expect(mocks.messengerBegin).not.toHaveBeenCalled()
      expect(mocks.messengerReconnect).not.toHaveBeenCalled()
      expect(mocks.messengerSelect).not.toHaveBeenCalled()
    } finally {
      pending.resolve({ data: { data: { conversations: [] } } })
      await flushPromises()
    }
  })


  describe('confirmed Messenger reconciliation', () => {
    function confirmed(state = 'subscribed') {
      return {
        status: 200,
        data: { status: 'success', data: { reconciled: true, account_id: 'saved', subscription_state: state } },
      }
    }

    it.each(['subscribed', 'unsubscribed'])('retries only the account read after a confirmed %s response', async (desired) => {
      const { view, page, reconcile, confirm } = await openMessengerReconciliation(desired)
      const reads = mocks.accounts.mock.calls.length
      const threads = mocks.conversations.mock.calls.length
      mocks.messengerReconcile.mockResolvedValueOnce(confirmed(desired))
      mocks.accounts.mockRejectedValueOnce(new Error('Account refresh failed'))
      await reconcile()
      expect(mocks.toastSuccess).toHaveBeenCalledTimes(1)
      expect(view.get('[data-testid="messenger-save-review"]').text()).toContain('Subscription updated for Facebook Page 200')
      await view.get('[aria-label="Manage Review Page"]').trigger('click')
      const settings = view.get('[aria-labelledby="channel-settings-title"]')
      expect(settings.get('[data-testid="messenger-reconcile-subscription"]').attributes('disabled')).toBeDefined()
      await reconcile()
      expect(confirm).toHaveBeenCalledTimes(1)
      await settings.findAll('button').find(button => button.text().trim() === 'Close')!.trigger('click')
      const updated = { ...page, last_error: '', meta_subscription_reconciliation_required: false }
      const accounts = desired === 'subscribed' ? [updated] : []
      mocks.accounts.mockResolvedValueOnce({ data: { data: { accounts } } })
      await view.get('[data-testid="messenger-review-refresh"]').trigger('click')
      await flushPromises()
      expect(view.find('[data-testid="messenger-save-review"]').exists()).toBe(false)
      expect(view.find('[aria-label="Manage Review Page"]').exists()).toBe(desired === 'subscribed')
      expect(mocks.accounts).toHaveBeenCalledTimes(reads + 2)
      expect(mocks.conversations).toHaveBeenCalledTimes(threads)
      expect(mocks.messengerReconcile).toHaveBeenCalledTimes(1)
      expect(mocks.messengerApprove).not.toHaveBeenCalled()
    })

    it.each([
      ['wrong account', { account_id: 'other' }],
      ['opposite operation', { subscription_state: 'unsubscribed' }],
      ['unknown operation', { subscription_state: 'other' }],
      ['missing confirmation', { reconciled: undefined }],
      ['string confirmation', { reconciled: 'true' }],
      ['superseded operation', { reconciled: false }],
    ])('reads status without declaring success for %s', async (_, fields) => {
      const { view, reconcile } = await openMessengerReconciliation()
      const response = confirmed()
      Object.assign(response.data.data, fields)
      mocks.messengerReconcile.mockResolvedValueOnce(response)
      mocks.accounts.mockRejectedValueOnce(new Error('Account refresh failed'))
      await reconcile()
      expect(mocks.toastSuccess).not.toHaveBeenCalled()
      expect(view.get('[data-testid="messenger-save-review"]').text()).not.toContain('Subscription updated')
      expect(view.get('[data-testid="messenger-review-refresh"]').text()).toContain('Check connections')
      expect(mocks.messengerReconcile).toHaveBeenCalledTimes(1)
    })

    it('uses the new account read even if a stale Inbox refresh completes later', async () => {
      const { view, page, reconcile } = await openMessengerReconciliation()
      const older = deferred<unknown>()
      mocks.accounts.mockReturnValueOnce(older.promise)
      await view.get('[aria-label="Refresh omnichannel inbox"]').trigger('click')
      await flushPromises()
      const updated = { ...page, last_error: '', meta_subscription_reconciliation_required: false }
      mocks.messengerReconcile.mockResolvedValueOnce(confirmed())
      mocks.accounts.mockResolvedValueOnce({ data: { data: { accounts: [updated] } } })
      await reconcile()
      const ready = view.text().includes('Test connection to continue')
      older.resolve({ data: { data: { accounts: [page] } } })
      await flushPromises()
      expect(ready).toBe(true)
      expect(view.text()).toContain('Test connection to continue')
      expect(view.find('[data-testid="messenger-save-review"]').exists()).toBe(false)
      expect(mocks.messengerReconcile).toHaveBeenCalledTimes(1)
    })

    it('requests an explicit status check when the automatic read still reports reconciliation', async () => {
      const { view, reconcile } = await openMessengerReconciliation()
      mocks.messengerReconcile.mockResolvedValueOnce(confirmed())
      await reconcile()
      const banner = view.get('[data-testid="messenger-save-review"]')
      expect(banner.text()).toContain('Subscription updated for Facebook Page 200')
      await banner.get('[data-testid="messenger-review-refresh"]').trigger('click')
      await flushPromises()
      await view.get('[aria-label="Manage Review Page"]').trigger('click')
      expect(view.get('[data-testid="messenger-reconcile-subscription"]').attributes('disabled')).toBeUndefined()
      expect(mocks.messengerReconcile).toHaveBeenCalledTimes(1)
    })

    it('does not close unrelated settings when the original request completes', async () => {
      const { view, page, reconcile } = await openMessengerReconciliation()
      const pending = deferred<unknown>()
      mocks.messengerReconcile.mockReturnValueOnce(pending.promise)
      await reconcile()
      const settings = view.get('[aria-labelledby="channel-settings-title"]')
      await settings.findAll('button').find(button => button.text().trim() === 'Close')!.trigger('click')
      const other = { ...page, id: 'elsewhere', external_account_id: '201', name: 'Other Page' }
      mocks.accounts.mockResolvedValue({ data: { data: { accounts: [page, other] } } })
      await view.get('[aria-label="Refresh omnichannel inbox"]').trigger('click')
      await flushPromises()
      await view.get('[aria-label="Manage Other Page"]').trigger('click')
      expect(view.get('[aria-labelledby="channel-settings-title"]').text()).toContain('Other Page')
      pending.resolve(confirmed())
      await flushPromises()
      expect(view.get('[aria-labelledby="channel-settings-title"]').text()).toContain('Other Page')
    })
  })

  it('shows the two-minute Messenger reconciliation advice while the recorded operation is in progress', async () => {
    const { view, reconcile, page, confirm } = await openMessengerReconciliation()
    const message = 'A Messenger subscription change is still in progress. Check connections again in two minutes.'
    mocks.messengerReconcile.mockRejectedValueOnce({
      isAxiosError: true, response: { status: 409, data: { error_type: 'messenger_subscription_in_progress', message: 'Server text' } },
    })
    const reads = mocks.accounts.mock.calls.length
    await reconcile()
    const banner = view.get('[data-testid="messenger-save-review"]')
    expect(banner.text()).toContain(message)
    expect(banner.text()).not.toContain('Server text')
    expect(banner.text()).not.toContain('Close')
    await banner.get('[data-testid="messenger-review-settings"]').trigger('click')
    const settings = view.get('[aria-labelledby="channel-settings-title"]')
    expect(settings.get('[data-testid="messenger-reconcile-subscription"]').attributes('disabled')).toBeDefined()
    await reconcile()
    expect(confirm).toHaveBeenCalledTimes(1)
    await settings.findAll('button').find(button => button.text().trim() === 'Close')!.trigger('click')
    const refresh = async () => {
      await banner.get('[data-testid="messenger-review-refresh"]').trigger('click')
      await flushPromises()
    }
    mocks.accounts.mockRejectedValueOnce(new Error('Refresh failed'))
    await refresh()
    expect(banner.text()).toContain(message)
    mocks.accounts.mockResolvedValue({ data: { data: { accounts: [page] } } })
    await refresh()
    expect(banner.text()).not.toContain(message)
    expect(banner.text()).toContain('Page 200 is listed')
    await banner.get('[data-testid="messenger-review-settings"]').trigger('click')
    expect(view.get('[data-testid="messenger-reconcile-subscription"]').attributes('disabled')).toBeUndefined()
    expect(mocks.accounts).toHaveBeenCalledTimes(reads + 3)
    expect(mocks.messengerReconcile).toHaveBeenCalledTimes(1)
    expect(mocks.toastSuccess).not.toHaveBeenCalled()
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  it('does not infer a pending Messenger reconciliation from a plain 409 message', async () => {
    const { view, reconcile } = await openMessengerReconciliation()
    const message = 'A Messenger subscription change is still in progress. Check connections again in two minutes.'
    mocks.messengerReconcile.mockRejectedValueOnce({ isAxiosError: true, response: { status: 409, data: { message } } })
    await reconcile()
    const banner = view.get('[data-testid="messenger-save-review"]')
    expect(banner.text()).not.toContain(message)
    expect(banner.text()).toContain('Page 200 is listed')
    await banner.get('[data-testid="messenger-review-settings"]').trigger('click')
    expect(view.get('[data-testid="messenger-reconcile-subscription"]').attributes('disabled')).toBeUndefined()
    expect(mocks.messengerReconcile).toHaveBeenCalledTimes(1)
  })

  it('keeps Messenger reconciliation read-only until a fresh account check succeeds', async () => {
    const { view, reconcile, page, confirm } = await openMessengerReconciliation()
    mocks.messengerReconcile.mockRejectedValueOnce({ isAxiosError: true, response: { status: 504, data: {} } })
    mocks.accounts.mockRejectedValue(new Error('Could not refresh accounts'))
    await reconcile()
    expect(view.find('[data-testid="messenger-review-refresh"]').exists()).toBe(true)
    await view.get('[aria-label="Manage Review Page"]').trigger('click')
    const settings = view.get('[aria-labelledby="channel-settings-title"]')
    expect(settings.get('[data-testid="messenger-reconcile-subscription"]').attributes('disabled')).toBeDefined()
    await reconcile()
    expect(confirm).toHaveBeenCalledTimes(1)
    await settings.findAll('button').find(button => button.text().trim() === 'Close')!.trigger('click')
    const refresh = async () => {
      await view.get('[data-testid="messenger-review-refresh"]').trigger('click')
      await flushPromises()
    }
    const mismatches = [{ ...page, id: 'replacement' }, { ...page, external_account_id: '201' }]
    mocks.accounts.mockResolvedValue({ data: { data: { accounts: mismatches } } })
    await refresh()
    expect(view.find('[data-testid="messenger-review-settings"]').exists()).toBe(false)
    mocks.accounts.mockResolvedValue({ data: { data: { accounts: [page] } } })
    await refresh()
    await view.get('[data-testid="messenger-review-settings"]').trigger('click')
    expect(view.get('[data-testid="messenger-reconcile-subscription"]').attributes('disabled')).toBeUndefined()
    expect(mocks.messengerReconcile).toHaveBeenCalledTimes(1)
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  it('discards a late Messenger reconciliation check when the workspace changes', async () => {
    const { view, reconcile } = await openMessengerReconciliation()
    const old = deferred<unknown>()
    mocks.messengerReconcile.mockRejectedValueOnce({ isAxiosError: true, response: { status: 502, data: {} } })
    mocks.accounts.mockReturnValue(old.promise)
    await reconcile()
    const check = view.find('[data-testid="messenger-review-refresh"]')
    const checking = check.exists() && check.attributes('disabled') !== undefined
    mocks.accounts.mockResolvedValue({ data: { data: { accounts: [] } } })
    mocks.organizationStore.selectedOrgId = 'organization-2'
    await flushPromises()
    old.resolve(savedPageResponse())
    await flushPromises()
    expect(checking).toBe(true)
    expect(view.find('[data-testid="messenger-save-review"]').exists()).toBe(false)
    expect(view.find('[aria-label="Manage Review Page"]').exists()).toBe(false)
    expect(mocks.messengerReconcile).toHaveBeenCalledTimes(1)
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  it('leaves Messenger reconciliation manual after cancellation and a permission refusal', async () => {
    const { view, reconcile, confirm } = await openMessengerReconciliation()
    const reads = mocks.accounts.mock.calls.length
    confirm.mockReturnValueOnce(false)
    await reconcile()
    expect(mocks.messengerReconcile).not.toHaveBeenCalled()
    mocks.messengerReconcile.mockRejectedValueOnce({ isAxiosError: true, response: { status: 403, data: {} } })
    await reconcile()
    expect(mocks.messengerReconcile).toHaveBeenCalledTimes(1)
    expect(mocks.accounts).toHaveBeenCalledTimes(reads)
    expect(view.find('[data-testid="messenger-save-review"]').exists()).toBe(false)
    expect(view.find('[data-testid="messenger-reconcile-subscription"]').exists()).toBe(true)
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  async function loseFirstSelection(view: VueWrapper) {
    mocks.messengerSelect.mockRejectedValueOnce({ isAxiosError: true, response: { status: 504, data: {} } })
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()
    expect(view.find('[data-testid="messenger-page-confirm"]').exists()).toBe(false)
    expect(mocks.messengerSelect).toHaveBeenCalledExactlyOnceWith('organization-1', 'selection-1', '100', '200')
  }

  it('shows the newly connected Messenger Page when the conversation list fails', async () => {
    const view = await startMessengerSelection()
    const reads = mocks.accounts.mock.calls.length
    const page = {
      ...savedPageResponse().data.data.accounts[1],
      last_error: '', meta_subscription_reconciliation_required: false,
    }
    mocks.accounts.mockResolvedValueOnce({ data: { data: { accounts: [page] } } })
    mocks.conversations.mockRejectedValueOnce(new Error('Conversation list unavailable'))
    mocks.messengerSelect.mockResolvedValueOnce(pendingMessengerResult())
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()

    expect(view.find('[aria-label="Manage Review Page"]').exists()).toBe(true)
    expect(view.text()).toContain('Test connection to continue')
    expect(view.text()).toContain('Customer One')
    expect(mocks.toastError).toHaveBeenCalledWith('Conversations could not be loaded', 'Conversation list unavailable')
    expect(mocks.accounts).toHaveBeenCalledTimes(reads + 1)
    expect(mocks.messengerBegin).toHaveBeenCalledTimes(1)
    expect(mocks.messengerSelect).toHaveBeenCalledExactlyOnceWith('organization-1', 'selection-1', '100', '200')
    expect(mocks.testAccount).not.toHaveBeenCalled()
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  async function loseReconnectSelection(view: VueWrapper, status = 504) {
    mocks.messengerSelect.mockRejectedValueOnce({ isAxiosError: true, response: { status, data: {} } })
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()
    expect(view.find('[data-testid="messenger-page-confirm"]').exists()).toBe(false)
  }

  it('opens refreshed Page settings after a reconnect timeout without waiting for conversations', async () => {
    const { view, reconnect } = await openMessengerReconnect()
    mocks.messengerReconnect.mockResolvedValueOnce(reconnectSelection('reconnect', [reviewPage]))
    await reconnect()
    const delayed = deferred<unknown>()
    const before = mocks.conversations.mock.calls.length
    mocks.conversations.mockReturnValueOnce(delayed.promise)
    const page = { ...savedPageResponse().data.data.accounts[1], id: 'staged-account' }
    mocks.accounts.mockResolvedValueOnce({ data: { data: { accounts: [page] } } })
    try {
      await loseReconnectSelection(view)
      expect(view.text()).toContain('Subscription needs reconciliation')
      await view.get('[data-testid="messenger-review-settings"]').trigger('click')
      expect(view.get('[aria-labelledby="channel-settings-title"]').text()).toContain('Facebook-managed Page 200')
      expect(view.find('[data-testid="messenger-reconcile-subscription"]').exists()).toBe(true)
      expect(mocks.conversations).toHaveBeenCalledTimes(before)
      expect(mocks.messengerSelect).toHaveBeenCalledExactlyOnceWith('organization-1', 'reconnect', '100', '200')
      expect(mocks.messengerApprove).not.toHaveBeenCalled()
      expect(mocks.testAccount).not.toHaveBeenCalled()
    } finally {
      delayed.resolve({ data: { data: { conversations: [] } } })
      await flushPromises()
    }
  })

  it('rechecks a lost reconnect only for the original account and Page, without a second login', async () => {
    const { view, reconnect } = await openMessengerReconnect()
    mocks.messengerReconnect.mockResolvedValueOnce(reconnectSelection('reconnect', [reviewPage]))
    await reconnect()
    mocks.accounts.mockRejectedValueOnce(new Error('Could not read accounts'))
    await loseReconnectSelection(view, 502)
    expect(view.text()).toContain('Check connections')
    expect(view.find('[data-testid="messenger-review-settings"]').exists()).toBe(false)
    await view.get('[aria-label="Manage Review Page"]').trigger('click')
    const settings = view.get('[aria-labelledby="channel-settings-title"]')
    const retry = settings.findAll('button').find(button => button.text().trim() === 'Reconnect Facebook')
    expect(retry?.attributes('disabled')).toBeDefined()
    await settings.findAll('button').find(button => button.text().trim() === 'Close')!.trigger('click')
    const page = savedPageResponse().data.data.accounts[1]
    const wrongPage = { ...page, id: 'staged-account', external_account_id: '201' }
    mocks.accounts.mockResolvedValueOnce({ data: { data: { accounts: [page, wrongPage] } } })
    await view.get('[data-testid="messenger-review-refresh"]').trigger('click')
    await flushPromises()
    expect(view.find('[data-testid="messenger-review-settings"]').exists()).toBe(false)
    expect(view.get('[data-testid="messenger-save-review"]').text()).toContain('original connection')
    const original = { ...page, id: 'staged-account' }
    mocks.accounts.mockResolvedValueOnce({ data: { data: { accounts: [original] } } })
    await view.get('[data-testid="messenger-review-refresh"]').trigger('click')
    await flushPromises()
    expect(view.get('[data-testid="messenger-save-review"]').text()).toContain('Page 200 is listed')
    expect(view.find('[data-testid="messenger-review-settings"]').exists()).toBe(true)
    expect(mocks.messengerReconnect).toHaveBeenCalledTimes(1)
    expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  it('shows the delayed Messenger account after a reconnect timeout and conversation failure', async () => {
    const { view, reconnect } = await openMessengerReconnect()
    mocks.messengerReconnect.mockResolvedValueOnce(reconnectSelection('reconnect', [reviewPage]))
    await reconnect()
    const reads = mocks.accounts.mock.calls.length
    const pending = deferred<unknown>()
    mocks.messengerSelect.mockRejectedValueOnce({ isAxiosError: true, response: { status: 504, data: {} } })
    mocks.accounts.mockReturnValueOnce(pending.promise)
    mocks.conversations.mockRejectedValueOnce(new Error('Conversation list unavailable'))
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()
    const page = { ...savedPageResponse().data.data.accounts[1], id: 'staged-account' }
    pending.resolve({ data: { data: { accounts: [page] } } })
    await flushPromises()

    expect(view.text().includes('Subscription needs reconciliation')).toBe(true)
    expect(view.find('[data-testid="messenger-page-confirm"]').exists()).toBe(false)
    await view.get('[aria-label="Manage Review Page"]').trigger('click')
    expect(view.get('[aria-labelledby="channel-settings-title"]').text()).toContain('Facebook-managed Page 200')
    expect(view.find('[data-testid="messenger-reconcile-subscription"]').exists()).toBe(true)
    expect(mocks.accounts).toHaveBeenCalledTimes(reads + 1)
    expect(mocks.messengerReconnect).toHaveBeenCalledTimes(1)
    expect(mocks.messengerSelect).toHaveBeenCalledExactlyOnceWith('organization-1', 'reconnect', '100', '200')
    expect(mocks.testAccount).not.toHaveBeenCalled()
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  it('ignores a delayed account refresh from the prior workspace after a successful Messenger link', async () => {
    const view = await startMessengerSelection()
    const pending = deferred<unknown>()
    mocks.accounts.mockReturnValueOnce(pending.promise).mockResolvedValue({ data: { data: { accounts: [] } } })
    mocks.conversations.mockRejectedValueOnce(new Error('Old conversation list unavailable'))
    mocks.messengerSelect.mockResolvedValueOnce(pendingMessengerResult())
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()
    mocks.organizationStore.selectedOrgId = 'organization-2'
    await flushPromises()
    pending.resolve(savedPageResponse())
    await flushPromises()

    expect(view.find('[aria-label="Manage Review Page"]').exists()).toBe(false)
    expect(mocks.toastError).not.toHaveBeenCalledWith('Conversations could not be loaded', 'Old conversation list unavailable')
    expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  it('keeps the last account list when both Messenger follow-up reads fail', async () => {
    const { view, reconnect } = await openMessengerReconnect()
    mocks.messengerReconnect.mockResolvedValueOnce(reconnectSelection('reconnect', [reviewPage]))
    await reconnect()
    mocks.accounts.mockRejectedValueOnce(new Error('Account list unavailable'))
    mocks.conversations.mockRejectedValueOnce(new Error('Conversation list unavailable'))
    mocks.messengerSelect.mockResolvedValueOnce(pendingMessengerResult())
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()

    expect(view.find('[aria-label="Manage Review Page"]').exists()).toBe(true)
    expect(mocks.toastError).toHaveBeenCalledWith('Channels could not be loaded', 'Account list unavailable')
    expect(mocks.messengerSelect).toHaveBeenCalledExactlyOnceWith('organization-1', 'reconnect', '100', '200')
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  it('shows the saved Messenger Page after a selection timeout even when conversations cannot load', async () => {
    const view = await startMessengerSelection()
    mocks.accounts.mockResolvedValue(savedPageResponse())
    mocks.conversations.mockRejectedValue(new Error('Transcript service unavailable'))
    const reads = mocks.conversations.mock.calls.length
    await loseFirstSelection(view)
    expect(view.text()).toContain('Subscription needs reconciliation')
    expect(mocks.conversations).toHaveBeenCalledTimes(reads)
    await view.get('[data-testid="messenger-review-settings"]').trigger('click')
    expect(view.get('[aria-labelledby="channel-settings-title"]').text()).toContain('Facebook-managed Page 200')
    expect(mocks.messengerBegin).toHaveBeenCalledTimes(1)
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  it('keeps the setup reference in the Page review through a failed read and a read-only retry', async () => {
    const view = await startMessengerSelection([reviewPage], 'MR-12ab34cd56ef')
    const banner = () => view.get('[data-testid="messenger-save-review"]')
    mocks.accounts.mockRejectedValueOnce(new Error('Offline'))
    await loseFirstSelection(view)
    expect(banner().text()).toContain('Support reference MR-12ab34cd56ef')
    const pending = deferred<ReturnType<typeof savedPageResponse>>()
    mocks.accounts.mockReturnValueOnce(pending.promise)
    await banner().get('[data-testid="messenger-review-refresh"]').trigger('click')
    expect(banner().text()).toContain('MR-12ab34cd56ef')
    pending.resolve(savedPageResponse())
    await flushPromises()
    expect(banner().text()).toContain('Page 200 is listed')
    expect(banner().text()).toContain('Support reference MR-12ab34cd56ef')
    const original = i18n.global.locale.value
    try {
      i18n.global.locale.value = 'es'
      await nextTick()
      expect(banner().text()).toContain('Referencia de soporte MR-12ab34cd56ef')
    } finally {
      i18n.global.locale.value = original
    }
    expect(mocks.messengerBegin).toHaveBeenCalledTimes(1)
    expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
    mocks.organizationStore.selectedOrgId = 'organization-2'
    await flushPromises()
    expect(view.text()).not.toContain('MR-12ab34cd56ef')
  })

  it('keeps only the original reference for an ambiguous Page response until a fresh login', async () => {
    const view = await startMessengerSelection([reviewPage], 'MR-123456abcdef')
    mocks.accounts.mockResolvedValueOnce({ data: { data: { accounts: [] } } })
    mocks.messengerSelect.mockResolvedValueOnce({
      status: 200, data: { status: 'success', data: { support_reference: 'MR-abcdef123456' } },
    })
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()
    const banner = view.get('[data-testid="messenger-save-review"]')
    expect(banner.text()).toContain('Page 200 is not listed')
    expect(banner.text()).toContain('Support reference MR-123456abcdef')
    expect(banner.text()).not.toContain('MR-abcdef123456')
    await openFacebook(view)
    expect(view.find('[data-testid="messenger-save-review"]').exists()).toBe(false)
    expect(view.text()).not.toContain('MR-123456abcdef')
    expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
  })

  it('omits invalid setup references from the Page review', async () => {
    const view = await startMessengerSelection([reviewPage], 'MR-123456abcdef extra')
    await loseFirstSelection(view)
    const banner = view.get('[data-testid="messenger-save-review"]')
    expect(banner.text()).not.toContain('Support reference')
    expect(banner.text()).not.toContain('MR-123456abcdef')
  })

  it('keeps reconnect guidance by the retry button for this opening of the account only', async () => {
    const { view, reconnect } = await openMessengerReconnect()
    mocks.messengerReconnect.mockRejectedValueOnce(new Error('Timeout. Support reference MR-bb1234567890'))
    await reconnect()
    const settings = view.get('[aria-labelledby="channel-settings-title"]')
    const notice = settings.get('[data-testid="messenger-reconnect-error"]')
    const retry = settings.findAll('button').find(button => button.text().trim() === 'Reconnect Facebook')!
    expect(notice.text()).toContain('MR-bb1234567890')
    expect(retry.attributes('aria-describedby')).toBe(notice.attributes('id'))
    expect(retry.attributes('disabled')).toBeUndefined()
    await settings.findAll('button').find(button => button.text().trim() === 'Close')!.trigger('click')
    await view.get('[aria-label="Manage Review Page"]').trigger('click')
    expect(view.find('[data-testid="messenger-reconnect-error"]').exists()).toBe(false)
    expect(view.text()).not.toContain('MR-bb1234567890')
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
  })

  it('retries only the account read if the first Messenger save result cannot be checked', async () => {
    const view = await startMessengerSelection()
    mocks.accounts.mockRejectedValueOnce(new Error('Account read failed'))
    await loseFirstSelection(view)
    expect(view.find('[data-testid="messenger-save-review"]').exists()).toBe(true)
    await openMessengerSetup(view)
    expect(view.get<HTMLButtonElement>('[data-testid="messenger-connect-facebook"]').element.disabled).toBe(true)
    const reads = mocks.accounts.mock.calls.length
    mocks.accounts.mockResolvedValue(savedPageResponse())
    await view.get('[data-testid="messenger-review-refresh"]').trigger('click')
    await flushPromises()
    expect(mocks.accounts).toHaveBeenCalledTimes(reads + 1)
    expect(view.get('[data-testid="messenger-save-review"]').text()).toContain('Page 200 is listed')
    expect(mocks.messengerBegin).toHaveBeenCalledTimes(1)
    expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  it('shows the initial Inbox when the switcher persists the same home workspace during load', async () => {
    const { selectedAccount } = setInbox()
    expect(localStorage.getItem(SELECTED_ORGANIZATION_STORAGE_KEY)).toBeNull()
    mocks.accounts.mockImplementationOnce(async () => {
      localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-1')
      return { data: { data: { accounts: [selectedAccount] } } }
    })
    const view = await mountAndSelectConversation()
    expect(view.text()).toContain('Customer One')
    expect(mocks.conversations).toHaveBeenCalledTimes(1)
  })

  it.each(['before retry', 'during retry', 'mixed rows', 'missing workspace'])(
    'keeps a timed-out Messenger save unresolved when another workspace intervenes (%s)',
    async phase => {
      const view = await startMessengerSelection()
      mocks.accounts.mockRejectedValueOnce(new Error('Offline'))
      await loseFirstSelection(view)
      const check = () => view.get('[data-testid="messenger-review-refresh"]').trigger('click')
      const banner = () => view.get('[data-testid="messenger-save-review"]').text()
      const reads = mocks.accounts.mock.calls.length
      const key = SELECTED_ORGANIZATION_STORAGE_KEY
      const original = localStorage.getItem(key)
      const pending = deferred<unknown>()
      mocks.accounts.mockReturnValue(pending.promise)
      try {
        // The original tab still has the same Pinia selection and signed-in user.
        if (phase === 'before retry') localStorage.setItem(key, 'organization-2')
        await check()
        if (phase === 'during retry') localStorage.setItem(key, 'organization-2')
        const rows = savedPageResponse().data.data.accounts.map((row, i) => ({
          ...row, organization_id: phase === 'missing workspace' ? undefined : i ? 'organization-2' : 'organization-1',
        }))
        pending.resolve({ data: { data: { accounts: phase.endsWith('retry') ? [] : rows } } })
        await flushPromises()
        expect(banner()).toContain('may already be saved')
        expect(mocks.accounts).toHaveBeenCalledTimes(reads + (phase === 'before retry' ? 0 : 1))
        expect(view.find('[data-testid="messenger-review-settings"]').exists()).toBe(false)
        await openMessengerSetup(view)
        expect(view.get<HTMLButtonElement>('[data-testid="messenger-connect-facebook"]').element.disabled).toBe(true)
      } finally {
        if (original === null) localStorage.removeItem(key)
        else localStorage.setItem(key, original)
      }
      mocks.accounts.mockResolvedValue(savedPageResponse())
      await check()
      await flushPromises()
      expect(banner()).toContain('Page 200 is listed')
      expect(mocks.accounts.mock.calls.at(-1)?.[0]).toMatchObject({ organizationId: 'organization-1' })
      expect(mocks.messengerBegin).toHaveBeenCalledTimes(1)
      expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
    },
  )

  it.each(['workspace', 'user', 'foreign row'])(
    'keeps the confirmed Page when a partial Inbox refresh is stale (%s)',
    async change => {
      const view = await startMessengerSelection()
      const pending = deferred<unknown>()
      mocks.accounts.mockReturnValueOnce(pending.promise)
      mocks.conversations.mockRejectedValueOnce(new Error('Unavailable'))
      mocks.messengerSelect.mockResolvedValueOnce(pendingMessengerResult())
      await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
      await flushPromises()
      const key = change === 'user' ? 'user' : SELECTED_ORGANIZATION_STORAGE_KEY
      const original = localStorage.getItem(key)
      try {
        if (change === 'workspace') localStorage.setItem(key, 'organization-2')
        if (change === 'user') localStorage.setItem(key, JSON.stringify({ id: 'other', organization_id: 'organization-1' }))
        const page = {
          ...savedPageResponse().data.data.accounts[1],
          name: 'Foreign Page',
          organization_id: change === 'foreign row' ? 'organization-2' : 'organization-1',
        }
        pending.resolve({ data: { data: { accounts: [page] } } })
        await flushPromises()
        expect(view.find('[aria-label="Manage Foreign Page"]').exists()).toBe(false)
        expect(view.find('[aria-label="Manage Review Page"]').exists()).toBe(true)
        expect(view.text()).toContain('Customer One')
        expect(mocks.accounts.mock.calls.at(-1)?.[0]).toMatchObject({ organizationId: 'organization-1' })
        expect(mocks.conversations.mock.calls.at(-1)?.[1]).toMatchObject({ organizationId: 'organization-1' })
      } finally {
        if (original === null) localStorage.removeItem(key)
        else localStorage.setItem(key, original)
      }
    },
  )

  it('distinguishes an unavailable Messenger account list from a verified empty response', async () => {
    const view = await startMessengerSelection()
    mocks.accounts.mockResolvedValueOnce({ data: { data: {} } })
    await loseFirstSelection(view)
    expect(view.find('[data-testid="messenger-save-review"]').exists()).toBe(true)
    expect(view.get('[data-testid="messenger-save-review"]').text()).toContain('may already be saved')
    mocks.accounts.mockResolvedValueOnce({ data: { data: { accounts: [] } } })
    await view.get('[data-testid="messenger-review-refresh"]').trigger('click')
    await flushPromises()
    expect(view.get('[data-testid="messenger-save-review"]').text()).toContain('Page 200 is not listed')
    expect(mocks.messengerBegin).toHaveBeenCalledTimes(1)
    await openFacebook(view)
    expect(mocks.messengerBegin).toHaveBeenCalledTimes(2)
    expect(view.find('[data-testid="messenger-page-select"]').exists()).toBe(true)
    expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
  })

  describe('Messenger status after overlapping reads', () => {
    function accountReads() {
      const check = deferred<unknown>()
      const inbox = deferred<unknown>()
      const before = mocks.accounts.mock.calls.length
      mocks.accounts.mockReturnValueOnce(check.promise).mockReturnValueOnce(inbox.promise)
      return async (view: VueWrapper, order: string, stale: unknown, latest: unknown) => {
        expect(mocks.accounts).toHaveBeenCalledTimes(before + 1)
        await view.get('[aria-label="Refresh omnichannel inbox"]').trigger('click')
        await flushPromises()
        expect(mocks.accounts).toHaveBeenCalledTimes(before + 2)
        if (order === 'Inbox first') {
          inbox.resolve(latest)
          await flushPromises()
          check.resolve(stale)
        } else {
          check.resolve(stale)
          await flushPromises()
          inbox.resolve(latest)
        }
        await flushPromises()
        expect(mocks.accounts).toHaveBeenCalledTimes(before + 2)
      }
    }

    afterEach(() => {
      expect(mocks.sendChannelMessage).not.toHaveBeenCalled()
      expect(mocks.sendLegacyWhatsAppReply).not.toHaveBeenCalled()
      expect(mocks.testAccount).not.toHaveBeenCalled()
    })

    const orders = ['Inbox first', 'check first']
    it.each(orders)('keeps a newly listed Page after a save timeout (%s)', async order => {
      const view = await startMessengerSelection([reviewPage], 'MR-123456abcdef')
      const finish = accountReads()
      await loseFirstSelection(view)
      await finish(view, order, { data: { data: { accounts: [] } } }, savedPageResponse())
      const banner = view.get('[data-testid="messenger-save-review"]')
      expect(banner.text()).toContain('Page 200 is listed')
      expect(banner.text()).toContain('MR-123456abcdef')
      expect(banner.find('[data-testid="messenger-review-settings"]').exists()).toBe(true)
      expect(mocks.messengerBegin).toHaveBeenCalledTimes(1)
      expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
      expect(mocks.messengerApprove).not.toHaveBeenCalled()
    })

    it.each(orders)('keeps the new subscription warning after a reconnect timeout (%s)', async order => {
      const { view, reconnect } = await openMessengerReconnect()
      mocks.messengerReconnect.mockResolvedValueOnce(reconnectSelection('reconnect', [reviewPage]))
      await reconnect()
      const finish = accountReads()
      await loseReconnectSelection(view)
      const stale = pendingMessengerResult().data.data.account
      const latest = { ...savedPageResponse().data.data.accounts[1], id: stale.id }
      await finish(view, order, { data: { data: { accounts: [stale] } } }, { data: { data: { accounts: [latest] } } })
      await view.get('[data-testid="messenger-review-settings"]').trigger('click')
      const settings = view.get('[aria-labelledby="channel-settings-title"]')
      expect(settings.find('[data-testid="messenger-reconcile-subscription"]').exists()).toBe(true)
      expect(mocks.messengerReconnect).toHaveBeenCalledTimes(1)
      expect(mocks.messengerSelect).toHaveBeenCalledExactlyOnceWith('organization-1', 'reconnect', '100', '200')
      expect(mocks.messengerReconcile).not.toHaveBeenCalled()
      expect(mocks.messengerApprove).not.toHaveBeenCalled()
    })

    it.each(orders)('keeps activation unavailable after a later read shows an active Page (%s)', async order => {
      const { view, page, activation } = await openPendingActivation()
      const finish = accountReads()
      mocks.messengerApprove.mockRejectedValueOnce({ response: { status: 504 } })
      await activation().trigger('click')
      await flushPromises()
      const active = { ...page, status: 'active', config: { ...page.config, outbound_enabled: true } }
      await finish(view, order, { data: { data: { accounts: [page] } } }, { data: { data: { accounts: [active] } } })
      expect(view.find('[data-testid="messenger-approve-activation"]').exists()).toBe(false)
      expect(view.find('[data-testid="messenger-approve-activation-rail"]').exists()).toBe(false)
      await view.get('[data-testid="messenger-review-settings"]').trigger('click')
      expect(view.get('[aria-labelledby="channel-settings-title"]').text()).not.toContain('Approve activation')
      expect(mocks.messengerApprove).toHaveBeenCalledExactlyOnceWith('staged-account', 'organization-1')
      expect(mocks.messengerSelect).not.toHaveBeenCalled()
    })

    it('keeps an explicit check when only the older response shows reconciliation cleared', async () => {
      const { view, page, reconcile } = await openMessengerReconciliation()
      const finish = accountReads()
      mocks.messengerReconcile.mockResolvedValueOnce({
        status: 200,
        data: { status: 'success', data: { reconciled: true, account_id: page.id, subscription_state: 'subscribed' } },
      })
      await reconcile()
      const stale = { ...page, last_error: '', meta_subscription_reconciliation_required: false }
      await finish(view, 'Inbox first', { data: { data: { accounts: [stale] } } }, { data: { data: { accounts: [page] } } })
      expect(view.find('[data-testid="messenger-review-refresh"]').exists()).toBe(true)
      await view.get('[aria-label="Manage Review Page"]').trigger('click')
      expect(view.get('[data-testid="messenger-reconcile-subscription"]').attributes('disabled')).toBeDefined()
      expect(mocks.messengerReconcile).toHaveBeenCalledTimes(1)
      expect(mocks.messengerApprove).not.toHaveBeenCalled()
    })

    it('does not treat a missing account list as proof the saved Page disappeared', async () => {
      const view = await startMessengerSelection()
      mocks.accounts.mockResolvedValueOnce(savedPageResponse())
      await loseFirstSelection(view)
      mocks.accounts.mockResolvedValueOnce({ data: { data: {} } })
      await view.get('[aria-label="Refresh omnichannel inbox"]').trigger('click')
      await flushPromises()
      expect(view.get('[data-testid="messenger-save-review"]').text()).toContain('Page 200 is listed')
      expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
      expect(mocks.messengerApprove).not.toHaveBeenCalled()
    })

    it('accepts the account check when a later Inbox read failed', async () => {
      const view = await startMessengerSelection()
      const check = deferred<unknown>()
      mocks.accounts.mockReturnValueOnce(check.promise).mockRejectedValueOnce(new Error('Offline'))
      await loseFirstSelection(view)
      await view.get('[aria-label="Refresh omnichannel inbox"]').trigger('click')
      await flushPromises()
      check.resolve(savedPageResponse())
      await flushPromises()
      expect(view.get('[data-testid="messenger-save-review"]').text()).toContain('Page 200 is listed')
      expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
      expect(mocks.messengerApprove).not.toHaveBeenCalled()
    })
  })

  describe('Messenger approval during an overlapping refresh', () => {
    it.each(['active', 'pending', 'failed'])('holds a second click until a newer account read settles (%s)', async outcome => {
      const { view, page, activation, rail, settings } = await openPendingActivation()
      const check = deferred<unknown>()
      const inbox = deferred<unknown>()
      const reads = mocks.accounts.mock.calls.length
      mocks.accounts.mockReturnValueOnce(check.promise).mockReturnValueOnce(inbox.promise)
      mocks.messengerApprove.mockRejectedValueOnce({ response: { status: 504 } })
        .mockRejectedValueOnce({ response: { status: 400 } })
      await activation().trigger('click')
      await flushPromises()
      expect(mocks.accounts).toHaveBeenCalledTimes(reads + 1)
      await view.get('[aria-label="Refresh omnichannel inbox"]').trigger('click')
      await flushPromises()
      expect(mocks.accounts).toHaveBeenCalledTimes(reads + 2)
      check.resolve({ data: { data: { accounts: [page] } } })
      await flushPromises()
      const review = view.get('[data-testid="messenger-save-review"]')
      expect(review.text()).toContain('Page 200 is listed')
      const disabled = [activation(), rail()].map(button => button.attributes('disabled') !== undefined)
      // Closing the guidance must not release the approval while the Inbox read is pending.
      await review.findAll('button').find(button => button.text().trim() === 'Close')!.trigger('click')
      const action = await settings()
      disabled.push(action.attributes('disabled') !== undefined)
      const dialog = view.get('[aria-labelledby="channel-settings-title"]')
      const test = dialog.findAll('button').find(button => button.text().trim() === 'Test connection')
      expect(test).toBeDefined()
      expect(test!.attributes('disabled')).toBeUndefined()
      await action.trigger('click')
      await flushPromises()
      const submitted = mocks.messengerApprove.mock.calls.length
      const active = { ...page, status: 'active', config: { ...page.config, outbound_enabled: true } }
      inbox.resolve(outcome === 'failed' ? Promise.reject(new Error('No account list')) : {
        data: { data: { accounts: [outcome === 'active' ? active : page] } },
      })
      await flushPromises()
      expect(submitted).toBe(1)
      expect(disabled).toEqual([true, true, true])
      expect(mocks.messengerApprove).toHaveBeenCalledTimes(1)
      if (outcome === 'active') {
        expect(dialog.text()).not.toContain('Approve activation')
        expect(view.find('[data-testid="messenger-approve-activation-rail"]').exists()).toBe(false)
      } else {
        // A completed account check already reported pending, even if the later refresh failed.
        expect(activation().attributes('disabled')).toBeUndefined()
        expect(rail().attributes('disabled')).toBeUndefined()
        expect(action.attributes('disabled')).toBeUndefined()
        await action.trigger('click')
        await flushPromises()
        expect(mocks.messengerApprove).toHaveBeenCalledTimes(2)
      }
      expect(mocks.messengerSelect).not.toHaveBeenCalled()
      expect(mocks.testAccount).not.toHaveBeenCalled()
      expect(mocks.sendChannelMessage).not.toHaveBeenCalled()
    })

    it.each(['check', 'inbox'])('keeps the newest activation state across a search change (%s first)', async first => {
      vi.useFakeTimers()
      try {
        const { view, page, activation, rail, conversation } = await openPendingActivation()
        const check = deferred<unknown>()
        const inbox = deferred<unknown>()
        const active = { ...page, status: 'active', config: { ...page.config, outbound_enabled: true } }
        const reads = mocks.accounts.mock.calls.length
        mocks.accounts.mockReturnValueOnce(check.promise).mockReturnValueOnce(inbox.promise)
          .mockResolvedValue({ data: { data: { accounts: [active] } } })
        mocks.messengerApprove.mockRejectedValueOnce({ response: { status: 504 } })
        await activation().trigger('click')
        await flushPromises()
        const stale = { ...conversation, contact: { ...conversation.contact, profile_name: 'Stale search result' } }
        mocks.conversations.mockResolvedValueOnce({ data: { data: { conversations: [stale], total: 1 } } })
        await view.get('[aria-label="Refresh omnichannel inbox"]').trigger('click')
        await flushPromises()
        expect(mocks.accounts).toHaveBeenCalledTimes(reads + 2)
        await view.get('input[placeholder="Search conversations"]').setValue('new')
        const finishCheck = () => check.resolve({ data: { data: { accounts: [page] } } })
        const finishInbox = () => inbox.resolve({ data: { data: { accounts: [active] } } })
        if (first === 'check') {
          finishCheck()
          await flushPromises()
          expect(rail().attributes('disabled')).toBeDefined()
          finishInbox()
        } else {
          finishInbox()
          await flushPromises()
          finishCheck()
        }
        await flushPromises()
        expect(view.find('[data-testid="messenger-approve-activation-rail"]').exists()).toBe(false)
        expect(view.find('[data-testid="messenger-approve-activation"]').exists()).toBe(false)
        expect(view.text()).not.toContain('Stale search result')
        await vi.advanceTimersByTimeAsync(300)
        await flushPromises()
        expect(mocks.accounts).toHaveBeenCalledTimes(reads + 3)
        expect(view.find('[data-testid="messenger-approve-activation-rail"]').exists()).toBe(false)
        expect(mocks.messengerApprove).toHaveBeenCalledTimes(1)
      } finally {
        wrapper?.unmount()
        wrapper = null
        vi.useRealTimers()
      }
    })

    it('holds the original Page during a manual check and a later Inbox read', async () => {
      const { view, page, activation, rail } = await openPendingActivation()
      mocks.messengerApprove.mockRejectedValueOnce({ response: { status: 504 } })
      mocks.accounts.mockRejectedValueOnce(new Error('Automatic check failed'))
      await activation().trigger('click')
      await flushPromises()
      const check = deferred<unknown>()
      const inbox = deferred<unknown>()
      mocks.accounts.mockReturnValueOnce(check.promise).mockReturnValueOnce(inbox.promise)
      await view.get('[data-testid="messenger-review-refresh"]').trigger('click')
      await flushPromises()
      await view.get('[aria-label="Refresh omnichannel inbox"]').trigger('click')
      await flushPromises()
      expect(rail().attributes('disabled')).toBeDefined()
      check.resolve({ data: { data: { accounts: [page] } } })
      await flushPromises()
      const held = rail().attributes('disabled') !== undefined
      inbox.resolve({ data: { data: { accounts: [page] } } })
      await flushPromises()
      expect(held).toBe(true)
      expect(rail().attributes('disabled')).toBeUndefined()
      expect(mocks.messengerApprove).toHaveBeenCalledTimes(1)
    })

    it('allows a checked pending Page while an older Inbox read is outstanding', async () => {
      const { view, page, activation, rail } = await openPendingActivation()
      const inbox = deferred<unknown>()
      mocks.accounts.mockReturnValueOnce(inbox.promise)
      await view.get('[aria-label="Refresh omnichannel inbox"]').trigger('click')
      await flushPromises()
      mocks.messengerApprove.mockRejectedValueOnce({ response: { status: 504 } })
      await activation().trigger('click')
      await flushPromises()
      const available = rail().attributes('disabled') === undefined
      inbox.resolve({ data: { data: { accounts: [{ ...page, status: 'active' }] } } })
      await flushPromises()
      expect(available).toBe(true)
      expect(rail().attributes('disabled')).toBeUndefined()
      expect(mocks.messengerApprove).toHaveBeenCalledTimes(1)
    })
  })

  it('keeps a verified Messenger account visible when an earlier inbox refresh finishes late', async () => {
    const view = await startMessengerSelection()
    const old = deferred<unknown>()
    mocks.accounts.mockReturnValueOnce(old.promise).mockResolvedValue(savedPageResponse())
    await view.get('[aria-label="Refresh omnichannel inbox"]').trigger('click')
    await flushPromises()
    await loseFirstSelection(view)
    const visible = view.find('[data-testid="messenger-review-settings"]').exists()
    old.resolve({ data: { data: { accounts: [] } } })
    await flushPromises()
    expect(visible).toBe(true)
    expect(view.find('[data-testid="messenger-review-settings"]').exists()).toBe(true)
    expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
  })

  it('discards a late Messenger save check after a workspace change', async () => {
    const view = await startMessengerSelection()
    const old = deferred<unknown>()
    mocks.accounts.mockReturnValueOnce(old.promise)
    await loseFirstSelection(view)
    const reviewing = view.find('[data-testid="messenger-save-review"]').exists()
    mocks.organizationStore.selectedOrgId = 'organization-2'
    await flushPromises()
    old.resolve(savedPageResponse())
    await flushPromises()
    expect(reviewing).toBe(true)
    expect(view.find('[data-testid="messenger-save-review"]').exists()).toBe(false)
    expect(view.find('[aria-label="Manage Review Page"]').exists()).toBe(false)
    expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
  })

  async function startMessengerSelection(pages: MetaMessengerPage[] = [reviewPage], reference?: string, expiresAt?: string) {
    setInbox()
    mocks.messengerStatus.mockResolvedValue(true)
    mocks.messengerBegin.mockImplementation(async () => ({
      session_id: `selection-${mocks.messengerBegin.mock.calls.length}`,
      workspace: { organization_id: 'organization-1' },
      pages,
      expires_at: expiresAt ?? new Date(Date.now() + 600_000).toISOString(),
      support_reference: reference,
    }))
    const view = await mountAndSelectConversation(true)
    await openFacebook(view)
    return view
  }

  function messengerAdapter(view: VueWrapper) {
    return view.get('[data-testid="messenger-adapter-status"]').text()
  }

  it.each(['retry', 'focus', 'refresh'])('recovers a waiting workspace after its selection is confirmed by %s', async (action) => {
    setInbox()
    const view = await mountAndSelectConversation(true)
    mocks.accounts.mockClear()
    mocks.conversations.mockClear()
    mocks.organizationStore.selectedOrgId = 'organization-2'
    const next = setInbox()
    next.conversation.contact.profile_name = 'Second workspace contact'
    await flushPromises()
    const selector = '[data-testid="workspace-read-retry"]'
    expect(view.text()).not.toContain('Customer One')
    expect(view.text()).toContain('Check the selected workspace')
    await view.get(selector).trigger('click')
    await flushPromises()
    expect(mocks.accounts).not.toHaveBeenCalled()
    expect(mocks.conversations).not.toHaveBeenCalled()
    expect(view.find(selector).exists()).toBe(true)
    localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-2')
    if (action === 'focus') {
      vi.useFakeTimers()
      try {
        window.dispatchEvent(new Event('focus'))
        await vi.advanceTimersByTimeAsync(1)
      } finally {
        vi.useRealTimers()
      }
    } else {
      await view.get(action === 'refresh' ? '[aria-label="Refresh omnichannel inbox"]' : selector).trigger('click')
    }
    await flushPromises()
    expect(mocks.accounts).toHaveBeenCalledTimes(1)
    expect(mocks.conversations).toHaveBeenCalledTimes(1)
    expect(view.find(selector).exists()).toBe(false)
    expect(view.text()).toContain('Second workspace contact')
    expect(view.text()).not.toContain('Customer One')
    expect(mocks.messengerBegin).not.toHaveBeenCalled()
  })

  it.each(['timeout', 'different workspace'])('keeps Retry when the first account read after a workspace switch fails (%s)', async failure => {
    setInbox()
    const view = await mountAndSelectConversation(true)
    mocks.accounts.mockClear()
    mocks.conversations.mockClear()
    mocks.organizationStore.selectedOrgId = 'organization-2'
    const next = setInbox()
    next.conversation.contact.profile_name = 'Second workspace contact'
    await flushPromises()
    const retry = '[data-testid="workspace-read-retry"]'
    expect(view.find(retry).exists()).toBe(true)
    localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-2')
    const pending = deferred<unknown>()
    mocks.accounts.mockReturnValueOnce(pending.promise)
    await view.get(retry).trigger('click')
    await flushPromises()
    expect(view.find(retry).exists()).toBe(false)
    expect(mocks.accounts).toHaveBeenCalledTimes(1)
    if (failure === 'timeout') {
      pending.resolve(Promise.reject({ isAxiosError: true, response: { status: 504 } }))
    } else {
      const prior = { ...next.selectedAccount, organization_id: 'organization-1', name: 'Previous workspace Page' }
      pending.resolve({ data: { data: { accounts: [prior] } } })
    }
    await flushPromises()
    expect(view.text()).not.toContain('Previous workspace Page')
    expect(view.text()).not.toContain('Customer One')
    expect(view.text()).not.toContain('Second workspace contact')
    expect(view.find(retry).exists()).toBe(true)
    await view.get(retry).trigger('click')
    await flushPromises()
    expect(view.find(retry).exists()).toBe(false)
    expect(view.text()).toContain('Second workspace contact')
    expect(mocks.accounts).toHaveBeenCalledTimes(2)
    expect(mocks.conversations).toHaveBeenCalledTimes(2)
    expect(mocks.messengerBegin).not.toHaveBeenCalled()
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
  })

  it('keeps a newly loaded account visible when the first conversation read after a workspace switch fails', async () => {
    setInbox()
    const view = await mountAndSelectConversation(true)
    mocks.organizationStore.selectedOrgId = 'organization-2'
    const next = setInbox()
    next.selectedAccount.name = 'Second workspace account'
    await flushPromises()
    localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-2')
    mocks.conversations.mockRejectedValueOnce(new Error('Conversation list unavailable'))
    await view.get('[data-testid="workspace-read-retry"]').trigger('click')
    await flushPromises()
    expect(view.find('[data-testid="workspace-read-retry"]').exists()).toBe(false)
    expect(view.text()).toContain('Second workspace account')
    expect(view.text()).not.toContain('Customer One')
  })

  it('coalesces repeated refreshes during a delayed workspace retry and accepts an empty account list', async () => {
    setInbox()
    const view = await mountAndSelectConversation(true)
    mocks.accounts.mockClear()
    mocks.conversations.mockClear()
    mocks.organizationStore.selectedOrgId = 'organization-2'
    await flushPromises()
    localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-2')
    const retry = '[data-testid="workspace-read-retry"]'
    const refresh = '[aria-label="Refresh omnichannel inbox"]'
    const pending = deferred<unknown>()
    mocks.accounts.mockReturnValueOnce(pending.promise)
    mocks.accounts.mockResolvedValueOnce({ data: { data: { accounts: [] } } })
    mocks.conversations.mockResolvedValue({ data: { data: { conversations: [], total: 0 } } })
    await view.get(retry).trigger('click')
    await view.get(refresh).trigger('click')
    await view.get(refresh).trigger('click')
    await flushPromises()
    expect(mocks.accounts).toHaveBeenCalledTimes(1)
    expect(mocks.conversations).toHaveBeenCalledTimes(1)
    pending.resolve(Promise.reject({ isAxiosError: true, response: { status: 504 } }))
    await flushPromises()
    expect(mocks.accounts).toHaveBeenCalledTimes(2)
    expect(mocks.conversations).toHaveBeenCalledTimes(2)
    expect(view.find(retry).exists()).toBe(false)
    expect(view.text()).not.toContain('Customer One')
    expect(view.text()).not.toContain('Selected WhatsApp')
    const next = setInbox()
    next.conversation.contact.profile_name = 'Current workspace contact'
    await view.get(refresh).trigger('click')
    await flushPromises()
    expect(mocks.accounts).toHaveBeenCalledTimes(3)
    expect(mocks.conversations).toHaveBeenCalledTimes(3)
    expect(view.text()).toContain('Current workspace contact')
    expect(mocks.messengerBegin).not.toHaveBeenCalled()
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
  })

  it.each(['next selection', 'other tab'])('preserves Retry if a delayed workspace read becomes stale (%s)', async (source) => {
    setInbox()
    const view = await mountAndSelectConversation(true)
    const pending = deferred<unknown>()
    mocks.accounts.mockClear()
    mocks.conversations.mockClear()
    localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-2')
    mocks.organizationStore.selectedOrgId = 'organization-2'
    const stale = setInbox()
    stale.conversation.contact.profile_name = 'Delayed contact'
    mocks.accounts.mockReturnValueOnce(pending.promise)
    await flushPromises()
    expect(mocks.accounts).toHaveBeenCalledTimes(1)
    expect(mocks.conversations).toHaveBeenCalledTimes(1)
    const retry = '[data-testid="workspace-read-retry"]'
    if (source === 'next selection') {
      mocks.organizationStore.selectedOrgId = 'organization-3'
    } else {
      localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-3')
    }
    await nextTick()
    pending.resolve({ data: { data: { accounts: [stale.selectedAccount] } } })
    await flushPromises()
    expect(view.text()).not.toContain('Customer One')
    expect(view.text()).not.toContain('Delayed contact')
    expect(view.find(retry).exists()).toBe(true)
    await view.get(retry).trigger('click')
    await flushPromises()
    expect(mocks.accounts).toHaveBeenCalledTimes(1)
    expect(mocks.conversations).toHaveBeenCalledTimes(1)
    const ready = setInbox()
    ready.conversation.contact.profile_name = 'Current contact'
    localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, mocks.organizationStore.selectedOrgId)
    await view.get(retry).trigger('click')
    await flushPromises()
    expect(mocks.accounts).toHaveBeenCalledTimes(2)
    expect(mocks.conversations).toHaveBeenCalledTimes(2)
    expect(view.find(retry).exists()).toBe(false)
    expect(view.text()).toContain('Current contact')
    expect(view.text()).not.toContain('Delayed contact')
    expect(mocks.messengerBegin).not.toHaveBeenCalled()
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
  })

  it('identifies Messenger setup permission before showing a login method', async () => {
    setInbox()
    mocks.hasPermission.mockImplementation((resource: string) => resource !== 'channel_accounts')
    mocks.messengerStatus.mockResolvedValue(true)
    const view = await mountAndSelectConversation(true)
    expect(view.text()).not.toContain('Facebook Login for Business')
    expect(messengerAdapter(view)).toBe('Setup permission required')
    expect(mocks.messengerBegin).not.toHaveBeenCalled()
  })

  async function openMessengerSetup(view: VueWrapper) {
    await view.findAll('button').find(button => button.text().trim() === 'Connect')!.trigger('click')
    await view.get('[data-testid="channel-connect-type"]').setValue('messenger')
  }

  it('rechecks Messenger setup after a status timeout without opening Facebook or selecting a Page', async () => {
    setInbox()
    const retry = deferred<boolean>()
    mocks.messengerStatus
      .mockRejectedValueOnce({ isAxiosError: true, response: { status: 504 } })
      .mockReturnValueOnce(retry.promise)
    const view = await mountAndSelectConversation(true)
    await openMessengerSetup(view)
    const panel = () => view.get('[data-testid="messenger-onboarding-unavailable"]')
    expect(panel().text()).toContain('We couldn’t check Messenger setup')
    expect(view.text()).not.toContain('Facebook Login for Business')
    expect(messengerAdapter(view)).toBe('Setup check failed')
    expect(panel().text()).not.toContain('administrator must enable')
    expect(view.find('[data-testid="messenger-connect-facebook"]').exists()).toBe(false)
    expect(mocks.messengerStatus).toHaveBeenCalledExactlyOnceWith('organization-1')
    await panel().get('[data-testid="messenger-retry-status"]').trigger('click')
    expect(panel().text()).toContain('Checking Messenger setup')
    expect(messengerAdapter(view)).toBe('Checking Messenger setup…')
    expect(view.find('[data-testid="messenger-retry-status"]').exists()).toBe(false)
    expect(mocks.messengerStatus.mock.calls).toEqual([['organization-1'], ['organization-1']])
    retry.resolve(true)
    await flushPromises()
    expect(view.get('[data-testid="messenger-connect-facebook"]').text()).toContain('Continue with Facebook')
    expect(mocks.messengerBegin).not.toHaveBeenCalled()
    expect(messengerAdapter(view)).toBe('Facebook Login for Business')
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
  })

  it('keeps Messenger unavailable when a previous workspace status retry finishes late', async () => {
    setInbox()
    const previous = deferred<boolean>()
    mocks.messengerStatus.mockResolvedValueOnce(false).mockReturnValueOnce(previous.promise)
    const view = await mountAndSelectConversation(true)
    await openMessengerSetup(view)
    expect(view.get('[data-testid="messenger-onboarding-unavailable"]').text()).toContain('unavailable for this workspace')
    await view.get('[data-testid="messenger-retry-status"]').trigger('click')
    mocks.organizationStore.selectedOrgId = 'organization-2'
    await flushPromises()
    expect(mocks.messengerStatus).toHaveBeenLastCalledWith('organization-2')
    previous.resolve(true)
    await flushPromises()
    await openMessengerSetup(view)
    expect(view.get('[data-testid="messenger-onboarding-unavailable"]').text()).toContain('unavailable for this workspace')
    expect(view.find('[data-testid="messenger-connect-facebook"]').exists()).toBe(false)
    expect(mocks.messengerBegin).not.toHaveBeenCalled()
    expect(view.text()).not.toContain('Facebook Login for Business')
    expect(view.find('[data-testid="messenger-adapter-status"]').exists()).toBe(false)
  })

  it('keeps the Messenger adapter unavailable after a full workspace switch and stale status', async () => {
    setInbox()
    const previous = deferred<boolean>()
    mocks.messengerStatus.mockResolvedValueOnce(false).mockReturnValueOnce(previous.promise)
    const view = await mountAndSelectConversation(true)
    await openMessengerSetup(view)
    expect(view.get('[data-testid="messenger-onboarding-unavailable"]').text()).toContain('unavailable for this workspace')
    await view.get('[data-testid="messenger-retry-status"]').trigger('click')
    localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-2')
    mocks.organizationStore.selectedOrgId = 'organization-2'
    setInbox()
    await flushPromises()
    expect(mocks.messengerStatus).toHaveBeenLastCalledWith('organization-2')
    previous.resolve(true)
    await flushPromises()
    await openMessengerSetup(view)
    expect(view.get('[data-testid="messenger-onboarding-unavailable"]').text()).toContain('unavailable for this workspace')
    expect(view.find('[data-testid="messenger-connect-facebook"]').exists()).toBe(false)
    expect(mocks.messengerBegin).not.toHaveBeenCalled()
    expect(view.text()).not.toContain('Facebook Login for Business')
    expect(messengerAdapter(view)).toBe('Setup unavailable')
  })

  it('shows an unavailable workspace when Messenger status returns 404', async () => {
    setInbox()
    mocks.messengerStatus.mockRejectedValueOnce({ isAxiosError: true, response: { status: 404 } })
    const view = await mountAndSelectConversation(true)
    await openMessengerSetup(view)
    expect(view.get('[data-testid="messenger-onboarding-unavailable"]').text()).toContain('unavailable for this workspace')
    expect(view.find('[data-testid="messenger-connect-facebook"]').exists()).toBe(false)
    expect(mocks.messengerBegin).not.toHaveBeenCalled()
    expect(view.text()).not.toContain('Facebook Login for Business')
    expect(messengerAdapter(view)).toBe('Setup unavailable')
  })

  it('does not offer Messenger retry or login without integration write access', async () => {
    setInbox()
    mocks.hasPermission.mockImplementation((resource: string) => resource !== 'settings.integrations')
    mocks.messengerStatus.mockRejectedValueOnce(new Error('temporary'))
    const view = await mountAndSelectConversation(true)
    await openMessengerSetup(view)
    expect(view.get('[data-testid="messenger-onboarding-unavailable"]').text()).toContain('permission to edit channel accounts')
    expect(view.find('[data-testid="messenger-retry-status"]').exists()).toBe(false)
    expect(view.find('[data-testid="messenger-connect-facebook"]').exists()).toBe(false)
    expect(mocks.messengerBegin).not.toHaveBeenCalled()
    expect(view.text()).not.toContain('Facebook Login for Business')
    expect(messengerAdapter(view)).toBe('Setup permission required')
  })

  async function openFacebook(view: VueWrapper) {
    await openMessengerSetup(view)
    await view.get('[data-testid="messenger-connect-facebook"]').trigger('click')
    await flushPromises()
  }

  it.each(['backdrop', 'Page selector'])('keeps the pending Facebook connection stable at the %s', async control => {
    const other = { ...reviewPage, business_id: '101', page_id: '201' }
    const view = await startMessengerSelection([reviewPage, other])
    const select = () => view.get<HTMLSelectElement>('[data-testid="messenger-page-select"]')
    const confirm = () => view.get<HTMLButtonElement>('[data-testid="messenger-page-confirm"]')
    await select().setValue('100:200')
    const pending = deferred<void>()
    mocks.messengerSelect.mockImplementationOnce(async () => {
      await pending.promise
      throw { isAxiosError: true, response: { status: 429 } }
    })
    await confirm().trigger('click')
    try {
      if (control === 'backdrop') {
        await view.get('[aria-labelledby="messenger-page-title"]').trigger('click')
        expect(view.find('[data-testid="messenger-page-select"]').exists()).toBe(true)
      } else {
        expect(select().element.disabled).toBe(true)
      }
      expect(mocks.messengerSelect.mock.calls).toEqual([['organization-1', 'selection-1', '100', '200']])
    } finally {
      pending.resolve()
      await flushPromises()
    }
    expect(select().element.disabled).toBe(false)
    expect(select().element.value).toBe('100:200')
    expect(confirm().element.disabled).toBe(false)
    await select().setValue('101:201')
    await confirm().trigger('click')
    await flushPromises()
    expect(mocks.messengerSelect).toHaveBeenLastCalledWith('organization-1', 'selection-1', '101', '201')
    expect(mocks.messengerBegin).toHaveBeenCalledTimes(1)
  })

  it('explains an empty Messenger inventory without suggesting a Page was saved', async () => {
    const view = await startMessengerSelection([], 'MR-123456abcdef')
    const dialog = view.get('[aria-labelledby="messenger-page-title"]')
    const status = dialog.get('[data-testid="messenger-no-page"]')
    expect(status.attributes('role')).toBe('status')
    expect(status.text()).toContain('Facebook returned no Pages')
    expect(status.text()).toContain('Support reference MR-123456abcdef')
    expect(dialog.text()).not.toContain('After saving')
    expect(dialog.find('select').exists()).toBe(false)
    expect(dialog.find('[data-testid="messenger-page-confirm"]').exists()).toBe(false)
    await dialog.findAll('button').find(button => button.text() === 'Close')!.trigger('click')
    expect(view.find('[aria-labelledby="messenger-page-title"]').exists()).toBe(false)
    expect(mocks.messengerBegin).toHaveBeenCalledTimes(1)
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  const unavailableReasons = [
    ['client_access_only', 'client access'],
    ['ownership_not_verified', 'Ownership unavailable'],
    ['system_user_assignment_missing', 'assigned to this integration'],
    ['page_token_missing', 'Facebook login'],
    ['permission_target_mismatch', 'include this Page'],
    ['required_page_tasks_missing', 'messaging and moderation'],
  ] as const

  it('explains each blocked Page with its exact IDs and keeps unavailable selections disabled', async () => {
    const pages = unavailableReasons.map(([reason], index) => ({
      ...reviewPage, business_id: String(100 + index), page_id: String(200 + index),
      selectable: false, disabled_reason: reason,
    }))
    const view = await startMessengerSelection(pages, 'MR-012345abcdef')
    const dialog = view.get('[aria-labelledby="messenger-page-title"]')
    expect(dialog.get('[data-testid="messenger-no-page"]').text()).toContain('Support reference MR-012345abcdef')
    const help = dialog.get('[data-testid="messenger-unavailable-pages"]')
    expect(help.attributes('open')).toBeDefined()
    const entries = help.findAll('li')
    expect(entries).toHaveLength(pages.length)
    unavailableReasons.forEach(([code, guidance], index) => {
      const entry = entries[index].text()
      expect(entry).toContain('Page ID ' + (200 + index))
      expect(entry).toContain('Portfolio ID ' + (100 + index))
      expect(entry).toContain(guidance)
      expect(dialog.text()).not.toContain(code)
    })
    expect(dialog.get<HTMLSelectElement>('select').element.disabled).toBe(true)
    expect(dialog.get<HTMLButtonElement>('[data-testid="messenger-page-confirm"]').element.disabled).toBe(true)
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  it('uses a general explanation for unknown reasons and missing portfolios', async () => {
    const view = await startMessengerSelection([
      { ...reviewPage, selectable: false, disabled_reason: 'unexpected_code' },
      { ...reviewPage, business_id: undefined, page_id: '201' },
    ], 'MR-012345abcdef invalid')
    const dialog = view.get('[aria-labelledby="messenger-page-title"]')
    expect(dialog.text()).not.toContain('unexpected_code')
    expect(dialog.text()).not.toContain('MR-')
    expect(dialog.text()).toContain('No Business Portfolio')
    expect(dialog.get('[data-testid="messenger-unavailable-pages"]').findAll('li')).toHaveLength(2)
    expect(dialog.get<HTMLButtonElement>('[data-testid="messenger-page-confirm"]').element.disabled).toBe(true)
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
  })

  it.each(['ar', 'es', 'hi', 'ta'] as const)('updates unavailable Page guidance in %s without another Facebook login', async locale => {
    const view = await startMessengerSelection(unavailableReasons.map(([reason], index) => ({
      ...reviewPage, page_id: String(200 + index), selectable: false, disabled_reason: reason,
    })), 'MR-012345abcdef')
    const previous = i18n.global.locale.value
    const dialog = view.get('[aria-labelledby="messenger-page-title"]')
    const entries = () => dialog.get('[data-testid="messenger-unavailable-pages"]').findAll('li p').map(row => row.text())
    const english = entries()
    try {
      i18n.global.locale.value = locale
      await flushPromises()
      const localized = entries()
      expect(localized).toHaveLength(6)
      expect(new Set(localized).size).toBe(6)
      localized.forEach((label, index) => {
        expect(label).not.toBe(english[index])
        expect(label).not.toContain('accounts.messengerPagePicker')
        expect(label).not.toContain(unavailableReasons[index][0])
      })
      expect(dialog.get('[data-testid="messenger-no-page"]').text()).toContain('MR-012345abcdef')
      expect(dialog.text()).not.toContain('No Page is ready to connect')
      expect(mocks.messengerBegin).toHaveBeenCalledTimes(1)
      expect(mocks.messengerSelect).not.toHaveBeenCalled()
    } finally {
      i18n.global.locale.value = previous
    }
  })

  it('distinguishes identically named Pages and portfolios in the visible option text', async () => {
    const view = await startMessengerSelection([reviewPage, { ...reviewPage, business_id: '101', page_id: '201' }])
    const picker = view.get('[data-testid="messenger-page-select"]')
    const options = picker.findAll('option').slice(1)
    expect(options.map(option => option.text())).toEqual([
      'Review Page · Page ID 200 · Team · Portfolio ID 100',
      'Review Page · Page ID 201 · Team · Portfolio ID 101',
    ])
    expect(picker.element.closest('label')?.textContent).toContain('Owned Page')
  })

  it('requires a deliberate Messenger Page choice before submitting its portfolio and Page IDs', async () => {
    const view = await startMessengerSelection([reviewPage, { ...reviewPage, business_id: '101', page_id: '201' }])
    const picker = view.get<HTMLSelectElement>('[data-testid="messenger-page-select"]')
    const confirm = view.get<HTMLButtonElement>('[data-testid="messenger-page-confirm"]')
    expect(picker.element.value).toBe('')
    expect(confirm.element.disabled).toBe(true)
    await confirm.trigger('click')
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
    const intended = Array.from(picker.element.options).find(option =>
      option.text.includes('Page ID 201') && option.text.includes('Portfolio ID 101'))
    expect(intended).toBeDefined()
    await picker.setValue(intended!.value)
    expect(confirm.element.disabled).toBe(false)
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
    await confirm.trigger('click')
    await flushPromises()
    expect(mocks.messengerSelect).toHaveBeenCalledExactlyOnceWith('organization-1', 'selection-1', '101', '201')
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  it('keeps the only eligible Messenger Page selected and identifies the disabled option', async () => {
    const view = await startMessengerSelection([
      { ...reviewPage, business_id: undefined, business_name: undefined, page_id: '202', selectable: false, disabled_reason: 'required_page_tasks_missing' },
      reviewPage,
    ])
    const picker = view.get<HTMLSelectElement>('[data-testid="messenger-page-select"]')
    expect(picker.element.value).toBe('100:200')
    const disabled = picker.get('option[value=":202"]')
    expect(disabled.attributes('disabled')).toBeDefined()
    expect(disabled.text()).toBe('Review Page · Page ID 202 · No Business Portfolio · Not eligible')
    const help = view.get('[data-testid="messenger-unavailable-pages"]')
    expect(help.attributes('open')).toBeUndefined()
    expect(help.text()).toContain('messaging and moderation')
    expect(help.text()).toContain('Page ID 202')
    expect(help.text()).not.toContain('Page ID 200')
    expect(view.find('[data-testid="messenger-no-page"]').exists()).toBe(false)
    expect(view.get('[aria-labelledby="messenger-page-title"]').text()).toContain('After saving')
    expect(view.get<HTMLButtonElement>('[data-testid="messenger-page-confirm"]').element.disabled).toBe(false)
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
  })

  it('restarts Messenger authorization after the server consumes a refused Page selection', async () => {
    const view = await startMessengerSelection()
    const message = 'Meta authorization changed; start again'
    mocks.messengerSelect.mockRejectedValueOnce({ isAxiosError: true, response: { status: 400, data: { message } } })
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()
    expect(view.find('[data-testid="messenger-page-confirm"]').exists()).toBe(false)
    expect(mocks.toastError.mock.lastCall?.[1]).toContain(message)
    expect(mocks.messengerBegin).toHaveBeenCalledTimes(1)
    await openFacebook(view)
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()
    expect(mocks.messengerSelect.mock.calls).toEqual([
      ['organization-1', 'selection-1', '100', '200'],
      ['organization-1', 'selection-2', '100', '200'],
    ])
  })

  it.each([
    { label: 'a gateway timeout', error: {
      isAxiosError: true, response: { status: 504, data: { message: 'Synthetic gateway timeout' } },
    }, message: 'Facebook Page 200 may already be saved. Check connections before trying again.' },
    { label: 'an unverified subscription', error: {
      isAxiosError: true, response: { status: 502, data: { message: 'Meta did not verify the Page messages subscription' } },
    }, message: 'Meta did not verify the Page messages subscription' },
    { label: 'a lost response', error: new Error('Connection interrupted'), message: 'Connection interrupted' },
  ])('refreshes the saved pending Messenger Page after $label', async ({ error, message }) => {
    const view = await startMessengerSelection()
    mocks.messengerSelect.mockRejectedValueOnce(error)
    mocks.accounts.mockResolvedValue({
      data: { data: { accounts: [{
        id: 'staged-account', name: 'Review Page', channel: 'messenger', provider: 'relay', status: 'pending',
        organization_id: 'organization-1',
        config: { meta_registry_managed: true, outbound_enabled: false, ai_reply_enabled: false },
        capabilities: {}, last_error: 'Messenger subscription could not be verified', meta_subscription_reconciliation_required: true,
      }] } },
    })
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()
    expect(view.find('[data-testid="messenger-page-confirm"]').exists()).toBe(false)
    expect(mocks.toastError.mock.lastCall?.[1]).toContain(message)
    expect(view.find('[aria-label="Test Review Page"]').exists()).toBe(true)
    expect(view.text()).toContain('Subscription needs reconciliation')
    expect(view.find('[data-testid="messenger-approve-activation"]').exists()).toBe(false)
    await view.get('[aria-label="Manage Review Page"]').trigger('click')
    expect(view.get('[data-testid="messenger-reconcile-subscription"]').text()).toContain('Reconcile Meta subscription')
    expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
    expect(mocks.messengerBegin).toHaveBeenCalledTimes(1)
  })

  it.each([401, 403, 429])('retains a Messenger Page selection on a pre-selection HTTP %s refusal', async status => {
    const view = await startMessengerSelection()
    mocks.messengerSelect.mockRejectedValueOnce({
      isAxiosError: true, response: { status, data: { message: 'Selection is unavailable' } },
    })
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()
    expect(mocks.messengerSelect.mock.calls).toEqual([
      ['organization-1', 'selection-1', '100', '200'],
      ['organization-1', 'selection-1', '100', '200'],
    ])
  })

  describe('Messenger picker deadline', () => {
    beforeEach(() => {
      vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    })

    afterEach(() => {
      wrapper?.unmount()
      wrapper = null
      vi.useRealTimers()
    })

    const timeoutNotice = '[data-testid="messenger-authorization-error"]'
    const submit = '[data-testid="messenger-page-confirm"]'
    const login = '[data-testid="messenger-connect-facebook"]'

    it('returns to first login at expiry even with no Page chosen and waits for a click', async () => {
      const second = { ...reviewPage, page_id: '201' }
      const view = await startMessengerSelection([reviewPage, second], 'MR-012345abcdef')
      const reads = mocks.accounts.mock.calls.length
      await vi.advanceTimersByTimeAsync(599_999)
      expect(view.find(submit).exists()).toBe(true)
      await vi.advanceTimersByTimeAsync(1)
      await flushPromises()
      expect(view.find(submit).exists()).toBe(false)
      expect(view.get(timeoutNotice).text()).toContain('Messenger setup timed out')
      expect(view.get(timeoutNotice).text()).toContain('MR-012345abcdef')
      expect(mocks.messengerSelect).not.toHaveBeenCalled()
      expect(mocks.accounts).toHaveBeenCalledTimes(reads)
      expect(mocks.messengerBegin).toHaveBeenCalledTimes(1)
      await view.get(login).trigger('click')
      await flushPromises()
      expect(mocks.messengerBegin).toHaveBeenCalledTimes(2)
      expect(view.find(submit).exists()).toBe(true)
      expect(view.find(timeoutNotice).exists()).toBe(false)
    })

    it('checks the deadline on click after the browser suspends timers', async () => {
      const view = await startMessengerSelection()
      vi.setSystemTime(Date.now() + 600_001)
      await view.get(submit).trigger('click')
      await flushPromises()
      expect(mocks.messengerSelect).not.toHaveBeenCalled()
      expect(view.get(timeoutNotice).text()).toContain('Messenger setup timed out')
      expect(view.find('[data-testid="messenger-save-review"]').exists()).toBe(false)
    })

    it('respects a shorter reconnect deadline and restores the original account', async () => {
      const { view, reconnect } = await openMessengerReconnect()
      mocks.messengerReconnect.mockResolvedValueOnce({
        ...reconnectSelection('short', [reviewPage]), expires_at: new Date(Date.now() + 7_500).toISOString(),
        support_reference: 'MR-012345abcdef',
      }).mockResolvedValueOnce(reconnectSelection('fresh', [reviewPage]))
      await reconnect()
      await vi.advanceTimersByTimeAsync(7_499)
      expect(view.find(submit).exists()).toBe(true)
      await vi.advanceTimersByTimeAsync(1)
      await flushPromises()
      expect(view.get('#channel-settings-title').text()).toBe('Review Page')
      expect(view.get('[data-testid="messenger-reconnect-error"]').text()).toContain('MR-012345abcdef')
      expect(mocks.messengerReconnect).toHaveBeenCalledTimes(1)
      expect(mocks.messengerSelect).not.toHaveBeenCalled()
      await reconnect()
      expect(view.find(submit).exists()).toBe(true)
      expect(mocks.messengerReconnect).toHaveBeenCalledTimes(2)
    })

    it.each(['already expired', 'unreadable'])('rejects an %s picker on arrival', async mode => {
      const deadline = mode === 'already expired' ? new Date(Date.now() - 1).toISOString() : 'not a timestamp'
      const view = await startMessengerSelection([reviewPage], undefined, deadline)
      expect(view.find(submit).exists()).toBe(false)
      expect(view.get(timeoutNotice).text()).toContain('Messenger setup timed out')
      expect(view.find(login).exists()).toBe(true)
      expect(mocks.messengerSelect).not.toHaveBeenCalled()
    })

    it('keeps an in-flight save on the account review path when its response is lost', async () => {
      const view = await startMessengerSelection()
      const pending = deferred<void>()
      mocks.messengerSelect.mockImplementationOnce(async () => {
        await pending.promise
        throw { isAxiosError: true, response: { status: 504 } }
      })
      await view.get(submit).trigger('click')
      await vi.advanceTimersByTimeAsync(600_001)
      expect(view.get<HTMLButtonElement>(submit).element.disabled).toBe(true)
      expect(view.find(timeoutNotice).exists()).toBe(false)
      pending.resolve()
      await flushPromises()
      expect(view.find('[data-testid="messenger-save-review"]').exists()).toBe(true)
      expect(view.find(timeoutNotice).exists()).toBe(false)
      expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
    })

    it('does not reopen a dismissed picker or show its notice in a new workspace', async () => {
      const view = await startMessengerSelection()
      await view.get('[aria-labelledby="messenger-page-title"]').trigger('click')
      await flushPromises()
      expect(view.find(submit).exists()).toBe(false)
      await vi.advanceTimersByTimeAsync(600_001)
      expect(view.find(timeoutNotice).exists()).toBe(false)
      expect(view.find(login).exists()).toBe(false)
      await openFacebook(view)
      expect(view.find(submit).exists()).toBe(true)
      mocks.organizationStore.selectedOrgId = 'organization-2'
      await flushPromises()
      await vi.advanceTimersByTimeAsync(600_001)
      expect(view.find(timeoutNotice).exists()).toBe(false)
      expect(view.find(login).exists()).toBe(false)
      expect(mocks.messengerSelect).not.toHaveBeenCalled()
    })
  })

  const beforeSaveTimeout = {
    isAxiosError: true,
    response: { status: 400, data: { status: 'error', error_type: 'messenger_selection_timeout', message: 'synthetic server detail' } },
  }

  it('offers a fresh Facebook login only after a confirmed pre-save selection timeout', async () => {
    const view = await startMessengerSelection([reviewPage], 'MR-012345abcdef')
    const reads = mocks.accounts.mock.calls.length
    mocks.messengerSelect.mockRejectedValueOnce(beforeSaveTimeout)
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()
    const alert = view.get('[data-testid="messenger-authorization-error"]')
    expect(alert.text()).toContain('Messenger setup timed out')
    expect(alert.text()).toContain('Support reference MR-012345abcdef')
    expect(alert.text()).not.toContain('synthetic server detail')
    expect(view.find('[data-testid="messenger-save-review"]').exists()).toBe(false)
    expect(view.find('[data-testid="messenger-page-confirm"]').exists()).toBe(false)
    expect(mocks.accounts).toHaveBeenCalledTimes(reads)
    expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
    expect(mocks.messengerBegin).toHaveBeenCalledTimes(1)
    await view.get('[data-testid="messenger-connect-facebook"]').trigger('click')
    await flushPromises()
    expect(view.find('[data-testid="messenger-authorization-error"]').exists()).toBe(false)
    expect(mocks.messengerBegin).toHaveBeenCalledTimes(2)
    expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
    expect(view.find('[data-testid="messenger-page-confirm"]').exists()).toBe(true)
  })

  it('returns to the original Page settings when verification times out before reconnect saves', async () => {
    const { view, reconnect } = await openMessengerReconnect()
    mocks.messengerReconnect.mockResolvedValueOnce({
      ...reconnectSelection('first-attempt', [reviewPage]), support_reference: 'MR-012345abcdef',
    }).mockResolvedValueOnce(reconnectSelection('second-attempt', [reviewPage]))
    await reconnect()
    const reads = mocks.accounts.mock.calls.length
    mocks.messengerSelect.mockRejectedValueOnce(beforeSaveTimeout)
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()
    expect(view.get('#channel-settings-title').text()).toBe('Review Page')
    expect(view.get('[data-testid="messenger-reconnect-error"]').text()).toContain('Messenger setup timed out')
    expect(view.get('[data-testid="messenger-reconnect-error"]').text()).toContain('Support reference MR-012345abcdef')
    expect(view.find('[data-testid="messenger-save-review"]').exists()).toBe(false)
    expect(mocks.accounts).toHaveBeenCalledTimes(reads)
    expect(mocks.messengerReconnect).toHaveBeenCalledTimes(1)
    await reconnect()
    expect(mocks.messengerReconnect).toHaveBeenCalledTimes(2)
    expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
    expect(view.find('[data-testid="messenger-page-confirm"]').exists()).toBe(true)
  })

  it('still checks the saved account on a gateway 504 even if the response contains a selection hint', async () => {
    const view = await startMessengerSelection()
    const reads = mocks.accounts.mock.calls.length
    mocks.messengerSelect.mockRejectedValueOnce({
      ...beforeSaveTimeout, response: { ...beforeSaveTimeout.response, status: 504 },
    })
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()
    expect(mocks.accounts).toHaveBeenCalledTimes(reads + 1)
    expect(view.find('[data-testid="messenger-save-review"]').exists()).toBe(true)
    expect(view.find('[data-testid="messenger-authorization-error"]').exists()).toBe(false)
    expect(mocks.messengerBegin).toHaveBeenCalledTimes(1)
    expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
  })

  function pendingMessengerResult() {
    return {
      status: 200, data: { status: 'success', data: {
        onboarding_state: 'awaiting_health_and_approval',
        subscription_verified: true, registry_recognized: true,
        account: {
          id: 'staged-account', organization_id: 'organization-1', external_account_id: '200',
          name: 'Review Page', channel: 'messenger', provider: 'relay', status: 'pending',
          config: { meta_registry_managed: true, outbound_enabled: false, ai_reply_enabled: false },
          meta_subscription_reconciliation_required: false,
          capabilities: {}, last_health_check_at: null as string | null, last_error: '',
        },
      } },
    }
  }

  it.each([
    'empty', 'wrong workspace', 'wrong Page', 'unverified subscription', 'unknown registry',
    'already active', 'unmanaged', 'reconciliation', 'outbound on', 'AI on', 'failed response',
  ])('rechecks connections on an ambiguous Messenger save without resubmitting (%s)', async (issue) => {
    const view = await startMessengerSelection()
    const response = pendingMessengerResult()
    const result = response.data.data
    const account = result.account
    if (issue === 'wrong workspace') account.organization_id = 'organization-2'
    if (issue === 'wrong Page') account.external_account_id = '201'
    if (issue === 'unverified subscription') result.subscription_verified = false
    if (issue === 'unknown registry') result.registry_recognized = false
    if (issue === 'already active') account.status = 'active'
    if (issue === 'unmanaged') account.config.meta_registry_managed = false
    if (issue === 'reconciliation') account.meta_subscription_reconciliation_required = true
    if (issue === 'outbound on') account.config.outbound_enabled = true
    if (issue === 'AI on') account.config.ai_reply_enabled = true
    if (issue === 'failed response') response.data.status = 'error'
    mocks.messengerSelect.mockResolvedValueOnce(issue === 'empty' ? { status: 200, data: {} } : response)
    const reads = mocks.accounts.mock.calls.length
    const conversations = mocks.conversations.mock.calls.length
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()
    expect(mocks.toastSuccess).not.toHaveBeenCalled()
    expect(mocks.accounts).toHaveBeenCalledTimes(reads + 1)
    expect(mocks.conversations).toHaveBeenCalledTimes(conversations)
    expect(view.find('[data-testid="messenger-page-confirm"]').exists()).toBe(false)
    expect(view.text()).toContain('Facebook Page 200 is not listed yet')
    expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
    expect(mocks.messengerBegin).toHaveBeenCalledTimes(1)
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
    expect(mocks.testAccount).not.toHaveBeenCalled()
  })

  it('checks the original Messenger account when reconnect returns the right Page on another record', async () => {
    const { view, reconnect } = await openMessengerReconnect()
    mocks.messengerReconnect.mockResolvedValueOnce(reconnectSelection('reconnect', [reviewPage]))
    await reconnect()
    const result = pendingMessengerResult()
    result.data.data.account.id = 'different-account'
    mocks.messengerSelect.mockResolvedValueOnce(result)
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()
    expect(mocks.toastSuccess).not.toHaveBeenCalled()
    expect(view.find('[data-testid="messenger-review-settings"]').exists()).toBe(true)
    expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  it.each(['wrong account', 'timeout', 'active flag missing', 'AI enabled'])(
    'does not claim Messenger activation after an uncertain reply (%s)', async (issue) => {
      const view = await startMessengerSelection()
      const saved = pendingMessengerResult()
      const account = saved.data.data.account
      mocks.messengerSelect.mockResolvedValueOnce(saved)
      mocks.accounts.mockImplementation(async () => ({ data: { data: { accounts: [{ ...account }] } } }))
      account.last_health_check_at = new Date().toISOString()
      await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
      await flushPromises()
      mocks.toastSuccess.mockClear()
      const reads = mocks.accounts.mock.calls.length
      const active = {
        ...account, id: issue === 'wrong account' ? 'another' : account.id,
        status: 'active', config: { ...account.config, outbound_enabled: true, ai_reply_enabled: issue === 'AI enabled' },
      }
      if (issue === 'timeout') mocks.messengerApprove.mockRejectedValueOnce({ response: { status: 504 } })
      else mocks.messengerApprove.mockResolvedValueOnce({
        status: 200, data: { status: 'success', data: { account: active, activated: issue !== 'active flag missing' } },
      })
      await view.get('[data-testid="messenger-approve-activation"]').trigger('click')
      await flushPromises()
      expect(mocks.toastSuccess).not.toHaveBeenCalled()
      expect(mocks.toastError.mock.lastCall?.[0]).toContain('Check the Page status')
      expect(mocks.accounts).toHaveBeenCalledTimes(reads + 1)
      expect(mocks.messengerApprove).toHaveBeenCalledTimes(1)
      expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
    },
  )

  async function openPendingActivation(needsReconciliation = false) {
    const { conversation } = setInbox()
    mocks.messengerStatus.mockResolvedValue(true)
    const page = pendingMessengerResult().data.data.account
    page.last_health_check_at = new Date().toISOString()
    page.meta_subscription_reconciliation_required = needsReconciliation
    mocks.accounts.mockImplementation(async () => ({ data: { data: { accounts: [{ ...page }] } } }))
    const view = await mountAndSelectConversation(true)
    const activation = () => view.get('[data-testid="messenger-approve-activation"]')
    const rail = () => view.get('[data-testid="messenger-approve-activation-rail"]')
    const settings = async () => {
      await view.get('[aria-label="Manage Review Page"]').trigger('click')
      const dialog = view.get('[aria-labelledby="channel-settings-title"]')
      return dialog.findAll('button').find(button => button.text().trim() === 'Approve activation')!
    }
    return { view, page, activation, rail, settings, conversation }
  }

  it.each(['pending', 'active'])('checks the original Page before allowing another activation after a failed refresh (%s)', async (status) => {
    const { view, page, activation, rail, settings } = await openPendingActivation()
    mocks.messengerApprove.mockRejectedValueOnce({ response: { status: 504 } })
    mocks.accounts.mockRejectedValueOnce(new Error('Account check unavailable'))
    await activation().trigger('click')
    await flushPromises()
    expect(view.find('[data-testid="messenger-review-refresh"]').exists()).toBe(true)
    for (const action of [activation(), rail()]) {
      expect(action.attributes('disabled')).toBeDefined()
      await action.trigger('click')
    }
    expect(mocks.messengerApprove).toHaveBeenCalledTimes(1)
    page.status = status
    page.config.outbound_enabled = status === 'active'
    await view.get('[data-testid="messenger-review-refresh"]').trigger('click')
    await flushPromises()
    expect(view.find('[data-testid="messenger-review-refresh"]').exists()).toBe(false)
    expect(mocks.messengerApprove).toHaveBeenCalledTimes(1)
    expect(mocks.messengerSelect).not.toHaveBeenCalled()
    expect(mocks.testAccount).not.toHaveBeenCalled()
    if (status === 'pending') {
      expect(activation().attributes('disabled')).toBeUndefined()
      expect(rail().attributes('disabled')).toBeUndefined()
      expect((await settings()).attributes('disabled')).toBeUndefined()
    } else {
      expect(view.find('[data-testid="messenger-approve-activation"]').exists()).toBe(false)
      expect(view.find('[data-testid="messenger-approve-activation-rail"]').exists()).toBe(false)
    }
  })

  it('reveals Check connections after an uncertain Settings approval and keeps Test available', async () => {
    const { view, settings } = await openPendingActivation()
    mocks.messengerApprove.mockResolvedValueOnce({ status: 200, data: {} })
    mocks.accounts.mockRejectedValueOnce(new Error('Account check unavailable'))
    await (await settings()).trigger('click')
    await flushPromises()
    expect(view.find('[aria-labelledby="channel-settings-title"]').exists()).toBe(false)
    expect(view.get('[data-testid="messenger-review-refresh"]').attributes('disabled')).toBeUndefined()
    const approval = await settings()
    expect(approval.attributes('disabled')).toBeDefined()
    await approval.trigger('click')
    expect(mocks.messengerApprove).toHaveBeenCalledTimes(1)
    const test = view.get('[aria-labelledby="channel-settings-title"]').findAll('button')
      .find(button => button.text().trim() === 'Test connection')
    expect(test).toBeDefined()
    expect(test!.attributes('disabled')).toBeUndefined()
  })

  it('holds Messenger activation while a tested Page still needs subscription reconciliation', async () => {
    const { activation, rail, settings } = await openPendingActivation(true)
    for (const action of [activation(), rail(), await settings()]) {
      expect(action.attributes('disabled')).toBeDefined()
      await action.trigger('click')
    }
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
  })

  describe('confirmed Messenger Page', () => {
    it('keeps the saved Page available for testing if the first list read fails', async () => {
      const view = await startMessengerSelection()
      mocks.messengerSelect.mockResolvedValueOnce(pendingMessengerResult())
      mocks.accounts.mockRejectedValueOnce(new Error('Account list unavailable'))
      await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
      await flushPromises()

      expect(view.find('[aria-label="Test Review Page"]').exists()).toBe(true)
      expect(view.text()).toContain('Selected WhatsApp')
      expect(view.find('[data-testid="messenger-approve-activation"]').exists()).toBe(false)
      expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
      expect(mocks.testAccount).not.toHaveBeenCalled()
      expect(mocks.messengerApprove).not.toHaveBeenCalled()
    })

    it('updates the reconnected row in place if the account list is unavailable', async () => {
      const { view, reconnect } = await openMessengerReconnect()
      mocks.messengerReconnect.mockResolvedValueOnce(reconnectSelection('reconnect', [reviewPage]))
      await reconnect()
      const result = pendingMessengerResult()
      result.data.data.account.name = 'Renamed Page'
      mocks.messengerSelect.mockResolvedValueOnce(result)
      mocks.accounts.mockRejectedValueOnce(new Error('Account list unavailable'))
      await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
      await flushPromises()

      expect(view.find('[aria-label="Manage Renamed Page"]').exists()).toBe(true)
      expect(view.find('[aria-label="Manage Review Page"]').exists()).toBe(false)
      expect(mocks.messengerSelect).toHaveBeenCalledTimes(1)
      expect(mocks.messengerApprove).not.toHaveBeenCalled()
    })

    it.each(['list', 'rail', 'settings'])('removes every approval action after success from %s even if refresh fails', async source => {
      const { view, page, activation, rail, settings } = await openPendingActivation()
      const active = { ...page, status: 'active', config: { ...page.config, outbound_enabled: true } }
      mocks.messengerApprove.mockResolvedValueOnce({
        status: 200, data: { status: 'success', data: { activated: true, account: active } },
      })
      mocks.accounts.mockRejectedValueOnce(new Error('Cannot refresh accounts'))
      const action = source === 'settings' ? await settings() : source === 'rail' ? rail() : activation()
      await action.trigger('click')
      await flushPromises()

      expect(mocks.messengerApprove).toHaveBeenCalledExactlyOnceWith('staged-account', 'organization-1')
      expect(view.find('[data-testid="messenger-approve-activation"]').exists()).toBe(false)
      expect(view.find('[data-testid="messenger-approve-activation-rail"]').exists()).toBe(false)
      if (source !== 'settings') await view.get('[aria-label="Manage Review Page"]').trigger('click')
      const dialog = view.get('[aria-labelledby="channel-settings-title"]')
      expect(dialog.text()).not.toContain('Approve activation')
      expect(dialog.text()).toContain('Test connection')
    })

    it('ignores an older pending list response but accepts a later account update', async () => {
      const { view, page, activation } = await openPendingActivation()
      const pending = deferred<unknown>()
      const active = { ...page, status: 'active', config: { ...page.config, outbound_enabled: true } }
      mocks.accounts.mockReturnValueOnce(pending.promise)
      await view.get('[aria-label="Refresh omnichannel inbox"]').trigger('click')
      await flushPromises()
      mocks.messengerApprove.mockResolvedValueOnce({
        status: 200, data: { status: 'success', data: { activated: true, account: active } },
      })
      await activation().trigger('click')
      await flushPromises()
      const hiddenDuringRefresh = !view.find('[data-testid="messenger-approve-activation"]').exists()
      mocks.accounts.mockRejectedValueOnce(new Error('Next account read unavailable'))
      pending.resolve({ data: { data: { accounts: [page] } } })
      await flushPromises()
      expect(view.find('[data-testid="messenger-approve-activation"]').exists()).toBe(false)
      expect(hiddenDuringRefresh).toBe(true)
      mocks.accounts.mockResolvedValueOnce({ data: { data: { accounts: [page] } } })
      await view.get('[aria-label="Refresh omnichannel inbox"]').trigger('click')
      await flushPromises()
      expect(activation().attributes('disabled')).toBeUndefined()
      expect(mocks.messengerApprove).toHaveBeenCalledTimes(1)
    })
  })

  it('keeps Messenger activation manual after Page selection and a successful health check', async () => {
    const view = await startMessengerSelection()
    const saved = pendingMessengerResult()
    const page = saved.data.data.account
    mocks.messengerSelect.mockResolvedValueOnce(saved)
    expect(view.text()).toContain('before new messages reach Inbox and staff can reply')
    mocks.accounts.mockImplementation(async () => ({ data: { data: { accounts: [{ ...page }] } } }))
    mocks.testAccount.mockImplementation(async () => {
      page.last_health_check_at = new Date().toISOString()
      return { data: { data: { success: true } } }
    })
    await view.get('[data-testid="messenger-page-confirm"]').trigger('click')
    await flushPromises()
    expect(view.find('[data-testid="messenger-approve-activation"]').exists()).toBe(false)
    expect(mocks.testAccount).not.toHaveBeenCalled()
    expect(mocks.toastSuccess.mock.lastCall?.[0]).toBe('Page saved. Activation pending.')
    expect(mocks.toastSuccess.mock.lastCall?.[1]).toContain('before new messages reach Inbox')
    await view.get('[aria-label="Test Review Page"]').trigger('click')
    await flushPromises()
    expect(mocks.testAccount).toHaveBeenCalledExactlyOnceWith('staged-account')
    expect(mocks.toastSuccess.mock.lastCall?.[1]).toContain('Approve activation to receive new messages')
    const active = { ...page, status: 'active', config: { ...page.config, outbound_enabled: true } }
    mocks.messengerApprove.mockResolvedValueOnce({
      status: 200, data: { status: 'success', data: { activated: true, account: active } },
    })
    mocks.accounts.mockResolvedValueOnce({ data: { data: { accounts: [active] } } })
    expect(mocks.messengerApprove).not.toHaveBeenCalled()
    await view.get('[data-testid="messenger-approve-activation"]').trigger('click')
    await flushPromises()
    expect(mocks.messengerApprove).toHaveBeenCalledExactlyOnceWith('staged-account', 'organization-1')
    expect(mocks.toastSuccess.mock.lastCall?.[1]).toBe('New messages can now reach Inbox and staff can reply. AI replies are off.')
    expect(view.find('[data-testid="messenger-approve-activation"]').exists()).toBe(false)
  })

  it.each(['pending', 'loaded'] as const)(
    'renders an authorized original photo and retires a %s preview after browser identity changes',
    async (phase) => {
      const row = {
        ...forwardedAttachmentRow('reply-child', 'text'),
        customer_forwarded: false,
        reply_to_message: {
          id: 'original', direction: 'outgoing', message_type: 'image', scoped_context: true,
          content: { body: '*Back in stock* — delivery is available next week.' }, image_revision: firstAttachmentVersion,
        },
      }
      const missing = {
        ...forwardedAttachmentRow('missing-original', 'text'),
        customer_forwarded: false,
        reply_context_unavailable: true,
      }
      const ordinary = {
        ...forwardedAttachmentRow('ordinary-photo', 'text'),
        customer_forwarded: false,
        reply_to_message: {
          ...row.reply_to_message,
          scoped_context: undefined,
          content: { body: 'Ordinary quote caption' },
        },
      }
      const { createURL, revokeURL, nativeMedia } = recordForwardedAttachments([row, missing, ordinary])
      const pending = deferred<Blob>()
      const bytes = new Blob(['image bytes'], { type: 'image/jpeg' })
      if (phase === 'loaded') pending.resolve(bytes)
      const adapter = respondWithAttachment(pending.promise)
      const view = await mountAndSelectConversation()
      const quote = view.get('[data-message-id="reply-child"] [data-testid="reply-context"]')
      expect(quote.get('strong').text()).toBe('Back in stock')
      expect(quote.text()).toContain('delivery is available next week')
      expect(view.find('[data-message-id="ordinary-photo"] [data-testid="reply-context"]').exists()).toBe(false)
      expect(view.get('[data-message-id="missing-original"]').text()).toContain('chat.replyContextUnavailable')
      expect(adapter).toHaveBeenCalledTimes(1)
      const request = adapter.mock.calls[0]![0]
      expect(request.url).toBe('/conversations/conversation-1/messages/reply-child/reply-context-media')
      expect(request.headers.get('X-Organization-ID')).toBe('organization-1')
      expect(request.params).toEqual({ revision: firstAttachmentVersion })
      expect(request.responseType).toBe('blob')
      expect(request).toHaveProperty('skipAuthRefresh', true)

      const previousUser = localStorage.getItem('user')
      const replacementUser = JSON.stringify({ id: 'another-agent', organization_id: 'organization-1' })
      try {
        if (phase === 'loaded') expect(quote.get('img').attributes('src')).toBe('blob:omni-forwarded')
        localStorage.setItem('user', replacementUser)
        if (phase === 'pending') {
          // The recorded response arrives before the storage event or Pinia update.
          pending.resolve(bytes)
          await flushPromises()
          expect(createURL).not.toHaveBeenCalled()
        }
        window.dispatchEvent(new StorageEvent('storage', {
          key: 'user', oldValue: previousUser, newValue: replacementUser,
        }))
        await nextTick()
        expect(view.find('[data-testid="reply-context"] img').exists()).toBe(false)
        expect(view.text()).not.toContain('delivery is available next week')
        if (phase === 'loaded') expect(revokeURL).toHaveBeenCalledWith('blob:omni-forwarded')
        expect(nativeMedia).not.toHaveBeenCalled()
      } finally {
        if (previousUser === null) localStorage.removeItem('user')
        else localStorage.setItem('user', previousUser)
      }
    },
  )

  it('keeps the search input mounted while reading a filtered page', async () => {
    vi.useFakeTimers()
    try {
      const { conversation } = setInbox()
      const first = { data: { data: { conversations: [conversation], total: 1 } } }
      mocks.conversations.mockResolvedValue(first)
      const view = await mountAndSelectConversation()
      const search = () => view.get('input[placeholder="Search conversations"]')
      const node = search().element
      const pending = deferred<unknown>()
      mocks.conversations.mockReturnValueOnce(pending.promise)
      await search().setValue('a')
      await vi.advanceTimersByTimeAsync(300)
      expect(view.find('input[placeholder="Search conversations"]').element).toBe(node)
      expect(view.text()).toContain('Searching conversations')
      expect(view.text()).not.toContain('No matching conversations')
      await search().setValue('ab')
      pending.resolve(first)
      await flushPromises()
      expect(view.text()).not.toContain('Customer One')
      await vi.advanceTimersByTimeAsync(300)
      await flushPromises()
      expect(search().element).toBe(node)
      expect(view.text()).not.toContain('Searching conversations')
      expect(view.text()).toContain('Customer One')
    } finally {
      wrapper?.unmount()
      wrapper = null
      vi.useRealTimers()
    }
  })

  it('finishes a pending search on focus after the workspace selection settles', async () => {
    vi.useFakeTimers()
    try {
      setInbox()
      const view = await mountAndSelectConversation()
      mocks.conversations.mockClear()
      const search = view.get('input[placeholder="Search conversations"]')
      await search.setValue('customer')
      localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-2')
      await vi.advanceTimersByTimeAsync(300)
      await flushPromises()
      expect(mocks.conversations).not.toHaveBeenCalled()
      expect(view.text()).toContain('Searching conversations')
      localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-1')
      window.dispatchEvent(new Event('focus'))
      await vi.advanceTimersByTimeAsync(0)
      await flushPromises()
      expect(mocks.conversations).toHaveBeenCalledTimes(1)
      expect(mocks.conversations.mock.calls[0]![0]).toMatchObject({ search: 'customer', page: 1 })
      expect(view.get('input[placeholder="Search conversations"]').element).toBe(search.element)
      expect(view.text()).not.toContain('Searching conversations')
      expect(view.text()).toContain('Customer One')
    } finally {
      wrapper?.unmount()
      wrapper = null
      vi.useRealTimers()
    }
  })

  it('waits for the latest search when a queued filter was superseded', async () => {
    vi.useFakeTimers()
    try {
      const { conversation } = setInbox()
      const first = { data: { data: { conversations: [conversation], total: 1 } } }
      mocks.conversations.mockResolvedValue(first)
      const view = await mountAndSelectConversation()
      const search = view.get('input[placeholder="Search conversations"]')
      const pending = deferred<unknown>()
      mocks.conversations.mockReturnValueOnce(pending.promise)
      inboxActivityHandler?.({ type: 'channel_sync' })
      await vi.advanceTimersByTimeAsync(300)
      mocks.conversations.mockClear()
      await search.setValue('a')
      await vi.advanceTimersByTimeAsync(300)
      await search.setValue('ab')
      await vi.advanceTimersByTimeAsync(50)
      pending.resolve(first)
      await flushPromises()
      await vi.advanceTimersByTimeAsync(249)
      expect(mocks.conversations).not.toHaveBeenCalled()
      await vi.advanceTimersByTimeAsync(301)
      await flushPromises()
      expect(mocks.conversations.mock.calls.map(([params]) => [params.page, params.search]))
        .toEqual([[1, 'ab']])
    } finally {
      wrapper?.unmount()
      wrapper = null
      vi.useRealTimers()
    }
  })

  it('absorbs a sync before filter dispatch and preserves a later event', async () => {
    vi.useFakeTimers()
    try {
      const { conversation } = setInbox()
      const first = { data: { data: { conversations: [conversation], total: 1 } } }
      mocks.conversations.mockResolvedValue(first)
      const view = await mountAndSelectConversation()
      mocks.conversations.mockClear()
      await view.get('[data-testid="omnichannel-filter-unread"]').trigger('click')
      await vi.advanceTimersByTimeAsync(100)
      inboxActivityHandler?.({ type: 'channel_sync' })
      await vi.advanceTimersByTimeAsync(400)
      await flushPromises()
      expect(mocks.conversations).toHaveBeenCalledTimes(1)
      inboxActivityHandler?.({ type: 'channel_sync' })
      await vi.advanceTimersByTimeAsync(300)
      await flushPromises()
      expect(mocks.conversations.mock.calls.map(([params]) => [params.page, params.unread]))
        .toEqual([[1, 'true'], [1, 'true']])
    } finally {
      wrapper?.unmount()
      wrapper = null
      vi.useRealTimers()
    }
  })

  it('keeps Load more disabled until a new filter owns the list', async () => {
    vi.useFakeTimers()
    try {
      const { conversation } = setInbox()
      mocks.conversations.mockResolvedValue({
        data: { data: { conversations: [conversation], total: 3 } },
      })
      const view = await mountAndSelectConversation()
      const more = () => view.findAll('button').find(b => b.text().includes('Load more conversations'))!
      expect(more().attributes('disabled')).toBeUndefined()
      mocks.conversations.mockClear()
      inboxActivityHandler?.({ type: 'channel_sync' })
      await vi.advanceTimersByTimeAsync(100)
      await view.get('[data-testid="omnichannel-filter-unread"]').trigger('click')
      expect(more().attributes('disabled')).toBeDefined()
      await vi.advanceTimersByTimeAsync(200)
      expect(mocks.conversations).not.toHaveBeenCalled()
      await vi.advanceTimersByTimeAsync(100)
      await flushPromises()
      expect(mocks.conversations.mock.calls.map(([params]) => [params.page, params.unread]))
        .toEqual([[1, 'true']])
      expect(more().attributes('disabled')).toBeUndefined()
    } finally {
      wrapper?.unmount()
      wrapper = null
      vi.useRealTimers()
    }
  })

  it.each(['page one', 'page two', 'same total'])('keeps unread conversations reachable when the list shifts (%s)', async scenario => {
    vi.useFakeTimers()
    try {
      const { conversation } = setInbox({ unreadCount: 1 })
      const view = await mountAndSelectConversation()
      const rows = Array.from({ length: 103 }, (_, index) => ({
        ...conversation,
        id: 'conversation-' + (index + 1),
        external_conversation_id: 'external-' + (index + 1),
        contact_id: 'contact-' + (index + 1),
        contact: { ...conversation.contact, id: 'contact-' + (index + 1), profile_name: 'Reader ' + (index + 1) },
      }))
      const page = (conversations: typeof rows, total: number) => ({ data: { data: { conversations, total } } })
      const listed = () => view.findAll('[data-testid="omnichannel-conversation"]').map(b => b.attributes('data-conversation-id'))
      const more = () => view.findAll('button').find(b => b.text().includes('Load more conversations'))
      const refresh = async () => {
        inboxActivityHandler?.({ type: 'channel_sync' })
        await vi.advanceTimersByTimeAsync(300)
        await flushPromises()
      }
      const first = page(rows.slice(0, 100), 102)
      mocks.conversations.mockClear().mockResolvedValueOnce(first)
      await view.get('[data-testid="omnichannel-filter-unread"]').trigger('click')
      await vi.advanceTimersByTimeAsync(300)
      await flushPromises()
      expect(mocks.conversations.mock.calls[0]![0]).toMatchObject({ page: 1, limit: 100, unread: 'true' })
      if (scenario !== 'page one') {
        mocks.conversations.mockResolvedValueOnce(page(rows.slice(100, 102), 102)).mockResolvedValueOnce(first)
        await more()!.trigger('click')
        await flushPromises()
        await refresh()
        // An unchanged first page must not collapse an expanded list.
        expect(listed()).toEqual(rows.slice(0, 102).map(row => row.id))
        expect(more()).toBeUndefined()
      }

      // Another tab reads a row. It may have been on page two, and a new
      // arrival can hide the removal from a comparison of totals alone.
      const read = scenario === 'page two' ? rows[100]! : rows[0]!
      const current = rows.slice(0, 102).filter(row => row !== read)
      if (scenario === 'same total') current.unshift(rows[102]!)
      await view.get('[data-conversation-id="' + read.id + '"]').trigger('click')
      await flushPromises()
      const draft = () => view.get<HTMLTextAreaElement>('[data-testid="omnichannel-reply-composer"]')
      await draft().setValue('Draft for the open conversation')
      mocks.conversations.mockClear()
        .mockResolvedValueOnce(page(current.slice(0, 100), current.length))
        .mockResolvedValueOnce(page([{ ...read, unread_count: 0 }], 1))
        .mockResolvedValueOnce(page(current.slice(100), current.length))
      await refresh()
      expect(listed()).toEqual(current.slice(0, 100).map(row => row.id))
      expect(mocks.conversations.mock.calls[1]![0]).toEqual({ page: 1, limit: 1, conversation_id: read.id })
      expect(more()).toBeDefined()
      expect(draft().element.value).toBe('Draft for the open conversation')
      await more()!.trigger('click')
      await flushPromises()
      expect(mocks.conversations.mock.calls[2]![0]).toMatchObject({ page: 2, limit: 100, unread: 'true' })
      expect(listed()).toEqual(current.map(row => row.id))
      expect(more()).toBeUndefined()
      expect(view.get('[data-testid="omnichannel-message-list"]').attributes('data-conversation-id')).toBe(read.id)
      expect(draft().element.value).toBe('Draft for the open conversation')
    } finally {
      wrapper?.unmount()
      wrapper = null
      vi.useRealTimers()
    }
  })

  it.each(['direct', 'queued', 'list error', 'incomplete list', 'account error'])(
    'refreshes a replaced second unread page on request (%s)',
    async scenario => {
      vi.useFakeTimers()
      try {
        const { conversation } = setInbox({ unreadCount: 1 })
        const view = await mountAndSelectConversation()
        const rows = Array.from({ length: 103 }, (_, index) => ({
          ...conversation,
          id: 'conversation-' + (index + 1),
          external_conversation_id: 'external-' + (index + 1),
          contact_id: 'contact-' + (index + 1),
          contact: { ...conversation.contact, id: 'contact-' + (index + 1), profile_name: 'Reader ' + (index + 1) },
        }))
        const page = (conversations: typeof rows) => ({ data: { data: { conversations, total: 102 } } })
        const first = page(rows.slice(0, 100))
        const listed = () => view.findAll('[data-testid="omnichannel-conversation"]').map(b => b.attributes('data-conversation-id'))
        const more = () => view.findAll('button').find(b => b.text().includes('Load more conversations'))
        const refresh = () => view.get('[aria-label="Refresh omnichannel inbox"]').trigger('click')
        const poll = async () => {
          inboxActivityHandler?.({ type: 'channel_sync' })
          await vi.advanceTimersByTimeAsync(300)
          await flushPromises()
        }
        mocks.conversations.mockResolvedValueOnce(first).mockResolvedValueOnce(page(rows.slice(100, 102)))
        await view.get('[data-testid="omnichannel-filter-unread"]').trigger('click')
        await vi.advanceTimersByTimeAsync(300)
        await flushPromises()
        await more()!.trigger('click')
        await flushPromises()
        await view.get('[data-conversation-id="conversation-101"]').trigger('click')
        await flushPromises()
        const draft = () => view.get<HTMLTextAreaElement>('[data-testid="omnichannel-reply-composer"]')
        await draft().setValue('Still replying to 101')
        const selected = { data: { data: { conversations: [{ ...rows[100]!, unread_count: 0 }], total: 1 } } }
        const original = rows.slice(0, 102).map(row => row.id)
        expect(listed()).toEqual(original)
        expect(more()).toBeUndefined()
        // 101 was read, 103 now matches. The first 100 IDs and total have not changed.
        mocks.conversations.mockClear()
        mocks.toastError.mockClear()
        if (scenario === 'queued') {
          const pending = deferred<unknown>()
          mocks.conversations.mockReturnValueOnce(pending.promise).mockResolvedValueOnce(selected)
            .mockResolvedValueOnce(first).mockResolvedValueOnce(selected)
          await poll()
          await refresh()
          await refresh()
          await poll()
          expect(mocks.conversations).toHaveBeenCalledTimes(1)
          pending.resolve(first)
        } else {
          if (scenario !== 'direct') {
            if (scenario === 'list error') {
              mocks.conversations.mockRejectedValueOnce(new Error('List unavailable'))
            } else if (scenario === 'incomplete list') {
              mocks.conversations.mockResolvedValueOnce({ data: { data: { total: 102 } } })
            } else {
              mocks.accounts.mockRejectedValueOnce(new Error('Accounts unavailable'))
              mocks.conversations.mockResolvedValueOnce(first)
            }
            await refresh()
            await flushPromises()
            expect(listed()).toEqual(original)
            expect(draft().element.value).toBe('Still replying to 101')
            expect(mocks.toastError).toHaveBeenCalledTimes(1)
            mocks.conversations.mockClear()
          }
          // A background sync must not collapse the expansion, even after a failed refresh.
          mocks.conversations.mockResolvedValueOnce(first).mockResolvedValueOnce(selected)
          await poll()
          expect(listed()).toEqual(original)
          mocks.conversations.mockResolvedValueOnce(first).mockResolvedValueOnce(selected)
          await refresh()
        }
        await flushPromises()
        expect(mocks.conversations.mock.calls.map(([params]) => params.conversation_id ?? params.page))
          .toEqual([1, 'conversation-101', 1, 'conversation-101'])
        expect(listed()).toEqual(original.slice(0, 100))
        expect(more()).toBeDefined()
        expect(draft().element.value).toBe('Still replying to 101')
        mocks.conversations.mockResolvedValueOnce(page(rows.slice(101)))
        await more()!.trigger('click')
        await flushPromises()
        expect(mocks.conversations.mock.calls[4]![0]).toMatchObject({ page: 2, limit: 100, unread: 'true' })
        expect(listed()).toEqual([...original.slice(0, 100), 'conversation-102', 'conversation-103'])
        expect(more()).toBeUndefined()
        expect(view.get('[data-testid="omnichannel-message-list"]').attributes('data-conversation-id')).toBe('conversation-101')
        expect(draft().element.value).toBe('Still replying to 101')
      } finally {
        wrapper?.unmount()
        wrapper = null
        vi.useRealTimers()
      }
    },
  )

  it('honours Load more during a busy refresh and keeps a single trailing sync', async () => {
    vi.useFakeTimers()
    try {
      const { conversation } = setInbox()
      const first = { data: { data: { conversations: [conversation], total: 2 } } }
      const second = {
        ...conversation, id: 'second',
        contact: { ...conversation.contact, profile_name: 'Second page' },
      }
      const pending = deferred<unknown>()
      mocks.conversations.mockResolvedValue(first)
      const view = await mountAndSelectConversation()
      mocks.conversations.mockClear()
      mocks.messages.mockClear()
      mocks.conversations
        .mockReturnValueOnce(pending.promise)
        .mockResolvedValueOnce({ data: { data: { conversations: [second], total: 2 } } })

      inboxActivityHandler?.({ type: 'channel_sync' })
      await vi.advanceTimersByTimeAsync(300)
      const more = view.findAll('button').find(b => b.text().includes('Load more conversations'))!
      await more.trigger('click')
      expect(more.attributes('disabled')).toBeDefined()
      await more.trigger('click')
      for (let i = 0; i < 6; i++) {
        inboxActivityHandler?.({ type: 'channel_sync' })
        await vi.advanceTimersByTimeAsync(100)
      }
      expect(mocks.conversations).toHaveBeenCalledTimes(1)
      pending.resolve(first)
      await flushPromises()
      expect(mocks.conversations.mock.calls.map(([params]) => params.page)).toEqual([1, 2, 1])
      expect(mocks.messages).toHaveBeenCalledTimes(2)
      expect(view.text()).toContain('Second page')
      expect(view.findAll('[data-testid="omnichannel-conversation"]')).toHaveLength(2)
    } finally {
      wrapper?.unmount()
      wrapper = null
      vi.useRealTimers()
    }
  })

  it('starts the unread filter at page one when a sync is still pending', async () => {
    vi.useFakeTimers()
    try {
      const { conversation } = setInbox()
      const first = { data: { data: { conversations: [conversation], total: 3 } } }
      const other = (id: string) => ({
        data: { data: { conversations: [{
          ...conversation, id, unread_count: 1,
          contact: { ...conversation.contact, profile_name: id },
        }], total: 3 } },
      })
      const pending = deferred<unknown>()
      mocks.conversations.mockResolvedValue(first)
      const view = await mountAndSelectConversation()
      const more = () => view.findAll('button').find(b => b.text().includes('Load more conversations'))!
      mocks.conversations
        .mockResolvedValueOnce(other('Old page'))
        .mockReturnValueOnce(pending.promise)
        .mockResolvedValueOnce(other('First unread'))
        .mockResolvedValueOnce(other('Next unread'))
      await more().trigger('click')
      await flushPromises()
      expect(view.text()).toContain('Old page')
      inboxActivityHandler?.({ type: 'channel_sync' })
      await vi.advanceTimersByTimeAsync(300)
      await more().trigger('click')
      await view.get('[data-testid="omnichannel-filter-unread"]').trigger('click')
      await vi.advanceTimersByTimeAsync(300)
      pending.resolve(first)
      await flushPromises()
      expect(view.text()).toContain('First unread')
      expect(view.text()).not.toContain('Old page')
      expect(view.text()).not.toContain('Customer One')
      await more().trigger('click')
      await flushPromises()
      expect(view.text()).toContain('Next unread')
      expect(mocks.conversations.mock.calls.map(([params]) => [params.page, params.unread]))
        .toEqual([[1, undefined], [2, undefined], [1, undefined], [1, 'true'], [2, 'true']])
    } finally {
      wrapper?.unmount()
      wrapper = null
      vi.useRealTimers()
    }
  })

  it('does not reload the open transcript just to fetch another list page', async () => {
    const { conversation } = setInbox()
    mocks.conversations.mockResolvedValue({ data: { data: { conversations: [conversation], total: 2 } } })
    const view = await mountAndSelectConversation()
    mocks.messages.mockClear()
    mocks.conversations.mockResolvedValueOnce({
      data: { data: { conversations: [{ ...conversation, id: 'next-conversation' }], total: 2 } },
    })
    await view.findAll('button').find(b => b.text().includes('Load more conversations'))!.trigger('click')
    await flushPromises()
    expect(view.findAll('[data-testid="omnichannel-conversation"]')).toHaveLength(2)
    expect(mocks.messages).not.toHaveBeenCalled()
  })

  it('requests the per-user unread view only while its chip is on', async () => {
    setInbox()
    const view = await mountAndSelectConversation()
    expect(mocks.conversations.mock.calls[0][0]).not.toHaveProperty('unread')
    expect(view.findAll('[data-testid="omnichannel-conversation"]').length).toBeGreaterThan(0)
    const chip = view.get('[data-testid="omnichannel-filter-unread"]')
    expect(chip.attributes('aria-pressed')).toBe('false')

    mocks.conversations.mockClear()
    await chip.trigger('click')
    await new Promise(resolve => setTimeout(resolve, 350))
    await flushPromises()
    expect(mocks.conversations.mock.calls.at(-1)![0]).toMatchObject({ page: 1, unread: 'true' })
    expect(view.get('[data-testid="omnichannel-filter-unread"]').attributes('aria-pressed')).toBe('true')

    mocks.conversations.mockClear()
    await view.get('[data-testid="omnichannel-filter-unread"]').trigger('click')
    await new Promise(resolve => setTimeout(resolve, 350))
    await flushPromises()
    expect(mocks.conversations.mock.calls.at(-1)![0]).not.toHaveProperty('unread')
  })

  it('keeps native AI booking default-off and submits only its dedicated field', async () => {
    setInbox()
    const view = await mountAndSelectConversation()
    await view.findAll('[aria-label="Manage Selected WhatsApp"]')[0]!.trigger('click')
    const dialog = view.get('[role="dialog"]')
    const toggle = dialog.get<HTMLInputElement>('[data-testid="channel-ai-booking-enabled"]')
    expect(toggle.element.checked).toBe(false)
    expect(dialog.text()).toContain('Connecting AI does not enable booking')
    expect(dialog.text()).not.toContain('Connection name')
    expect(dialog.text()).not.toContain('Disconnect connection')
    await toggle.setValue(true)
    await dialog.get('[data-testid="channel-ai-booking-save"]').trigger('click')
    await flushPromises()
    expect(mocks.updateAccount).toHaveBeenCalledExactlyOnceWith('channel-account-selected', { ai_booking_enabled: true })
  })

  it('requires channel, AI and Booking permissions for native booking controls', async () => {
    setInbox()
    mocks.hasPermission.mockImplementation((resource: string) => resource !== 'booking.settings')
    const view = await mountAndSelectConversation()
    expect(view.find('[aria-label="Manage Selected WhatsApp"]').exists()).toBe(false)
    expect(mocks.updateAccount).not.toHaveBeenCalled()
  })

  it('keeps a booking update single-flight and shows a retryable inline error', async () => {
    setInbox()
    const pending = deferred<unknown>()
    mocks.updateAccount.mockReturnValueOnce(pending.promise)
    const view = await mountAndSelectConversation()
    await view.findAll('[aria-label="Manage Selected WhatsApp"]')[0]!.trigger('click')
    await view.get('[data-testid="channel-ai-booking-enabled"]').setValue(true)
    await view.get('[data-testid="channel-ai-booking-save"]').trigger('click')
    expect(view.get('[data-testid="channel-ai-booking-save"]').attributes('disabled')).toBeDefined()
    expect(view.get('[data-testid="channel-ai-booking-enabled"]').attributes('disabled')).toBeDefined()
    await view.get('[data-testid="channel-ai-booking-save"]').trigger('click')
    expect(mocks.updateAccount).toHaveBeenCalledTimes(1)
    pending.resolve({})
    await flushPromises()

    mocks.updateAccount.mockRejectedValueOnce(new Error('Synthetic validation conflict'))
    await view.findAll('[aria-label="Manage Selected WhatsApp"]')[0]!.trigger('click')
    await view.get('[data-testid="channel-ai-booking-save"]').trigger('click')
    await flushPromises()
    expect(view.get('[role="alert"]').text()).toContain('Synthetic validation conflict')
    expect(view.get('[data-testid="channel-ai-booking-save"]').attributes('disabled')).toBeUndefined()
    expect(view.find('[role="dialog"]').exists()).toBe(true)
  })

  it('discards a completed booking save after the tenant changes', async () => {
    setInbox()
    const pending = deferred<unknown>()
    mocks.updateAccount.mockReturnValueOnce(pending.promise)
    const view = await mountAndSelectConversation()
    await view.findAll('[aria-label="Manage Selected WhatsApp"]')[0]!.trigger('click')
    await view.get('[data-testid="channel-ai-booking-save"]').trigger('click')
    mocks.organizationStore.selectedOrgId = 'organization-2'
    await nextTick()
    await flushPromises()
    const loadsAfterSwitch = mocks.accounts.mock.calls.length
    pending.resolve({})
    await flushPromises()
    expect(view.find('[role="dialog"]').exists()).toBe(false)
    expect(mocks.accounts).toHaveBeenCalledTimes(loadsAfterSwitch)
    expect(mocks.toastSuccess).not.toHaveBeenCalled()
    expect(mocks.toastError).not.toHaveBeenCalled()
  })

  it('uses a separate managed-channel booking save and preserves ordinary settings', async () => {
    const { selectedAccount } = setInbox({ channel: 'instagram', selectedProvider: 'relay' })
    Object.assign(selectedAccount.config, {
      outbound_enabled: true, relay_url: 'https://relay.example.test/messages',
      ai_booking_enabled: false, ai_booking_revision: '11111111-1111-4111-8111-111111111111',
    })
    const view = await mountAndSelectConversation()
    await view.findAll('[aria-label="Manage Selected WhatsApp"]')[0]!.trigger('click')
    await view.get('[data-testid="channel-ai-booking-enabled"]').setValue(true)
    await view.get('[data-testid="channel-ai-booking-save"]').trigger('click')
    await flushPromises()
    expect(mocks.updateAccount).toHaveBeenLastCalledWith('channel-account-selected', { ai_booking_enabled: true })
    await view.findAll('[aria-label="Manage Selected WhatsApp"]')[0]!.trigger('click')
    await view.get('[role="dialog"] form').trigger('submit')
    await flushPromises()
    const normalUpdate = mocks.updateAccount.mock.calls[1]![1]
    expect(normalUpdate.name).toBe('Selected WhatsApp')
    expect(normalUpdate.ai_reply_enabled).toBe(true)
    expect(normalUpdate.config.relay_url).toBe('https://relay.example.test/messages')
    expect(normalUpdate.config).not.toHaveProperty('ai_booking_enabled')
    expect(normalUpdate.config).not.toHaveProperty('ai_booking_revision')
  })

  it('sends only through the conversation-scoped legacy WhatsApp endpoint', async () => {
    setInbox()
    const view = await mountAndSelectConversation()

    const composer = view.get('[data-testid="omnichannel-reply-composer"]')
    expect(composer.attributes('disabled')).toBeUndefined()
    await composer.setValue('  Hello from Omnichannel  ')
    await view.get('[data-testid="omnichannel-send-reply"]').trigger('click')
    await vi.waitFor(() => {
      expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(1)
      expect((composer.element as HTMLTextAreaElement).value).toBe('')
    })

    expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledWith(
      'conversation-1',
      {
        type: 'text',
        content: { body: 'Hello from Omnichannel' },
        idempotency_key: '00000000-0000-4000-8000-000000000001',
      },
      'organization-1',
    )
    expect(mocks.sendChannelMessage).not.toHaveBeenCalled()
    expect(view.text()).toContain('Hello from Omnichannel')
  })

  it('reuses one WhatsApp idempotency key after an ambiguous failure and clears it after success', async () => {
    vi.mocked(crypto.randomUUID)
      .mockReturnValueOnce('00000000-0000-4000-8000-000000000011')
      .mockReturnValueOnce('00000000-0000-4000-8000-000000000012')
    setInbox()
    mocks.sendLegacyWhatsAppReply.mockRejectedValueOnce(new Error('network timeout'))
    const view = await mountAndSelectConversation()
    const composer = view.get('[data-testid="omnichannel-reply-composer"]')
    const send = view.get('[data-testid="omnichannel-send-reply"]')

    await composer.setValue('Retry this exact draft')
    await send.trigger('click')
    await vi.waitFor(() => {
      expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(1)
      expect(storedLegacyReplyAttempts()).toHaveLength(1)
      expect(send.attributes('disabled')).toBeUndefined()
    })
    await send.trigger('click')
    await vi.waitFor(() => {
      expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(2)
      expect(storedLegacyReplyAttempts()).toHaveLength(0)
      expect((composer.element as HTMLTextAreaElement).value).toBe('')
    })

    expect(mocks.sendLegacyWhatsAppReply.mock.calls[0]?.[1]?.idempotency_key).toBe(
      '00000000-0000-4000-8000-000000000011',
    )
    expect(mocks.sendLegacyWhatsAppReply.mock.calls[1]?.[1]?.idempotency_key).toBe(
      '00000000-0000-4000-8000-000000000011',
    )

    // The acknowledged response clears the attempt. Re-entering the same body
    // is a new logical send and therefore receives a different key.
    await composer.setValue('Retry this exact draft')
    await send.trigger('click')
    await vi.waitFor(() => {
      expect(mocks.sendLegacyWhatsAppReply.mock.calls[2]?.[1]?.idempotency_key).toBe(
        '00000000-0000-4000-8000-000000000012',
      )
    })
  })

  it.each(['delivered', 'read'])(
    'retires an acknowledged WhatsApp attempt when the canonical response is already %s',
    async status => {
      vi.mocked(crypto.randomUUID)
        .mockReturnValueOnce('00000000-0000-4000-8000-000000000031')
        .mockReturnValueOnce('00000000-0000-4000-8000-000000000032')
      setInbox()
      mocks.sendLegacyWhatsAppReply.mockResolvedValueOnce({
        data: {
          data: {
            id: `message-${status}`,
            direction: 'outgoing',
            message_type: 'text',
            content: { body: 'Already acknowledged' },
            status,
            created_at: new Date().toISOString(),
          },
        },
      })
      const view = await mountAndSelectConversation()
      const composer = view.get('[data-testid="omnichannel-reply-composer"]')
      const send = view.get('[data-testid="omnichannel-send-reply"]')

      await composer.setValue('Already acknowledged')
      await send.trigger('click')
      await vi.waitFor(() => {
        expect(storedLegacyReplyAttempts()).toHaveLength(0)
        expect((composer.element as HTMLTextAreaElement).value).toBe('')
      })

      await composer.setValue('Already acknowledged')
      await send.trigger('click')
      await vi.waitFor(() => {
        expect(mocks.sendLegacyWhatsAppReply.mock.calls[0]?.[1]?.idempotency_key).toBe(
          '00000000-0000-4000-8000-000000000031',
        )
        expect(mocks.sendLegacyWhatsAppReply.mock.calls[1]?.[1]?.idempotency_key).toBe(
          '00000000-0000-4000-8000-000000000032',
        )
      })
    },
  )

  it('retires a confirmed sent attempt after the operator switches conversations', async () => {
    const { conversation } = setInbox()
    const secondConversation = {
      ...conversation,
      id: 'conversation-2',
      external_conversation_id: 'external-conversation-2',
      contact_id: 'contact-2',
      contact: {
        ...conversation.contact,
        id: 'contact-2',
        profile_name: 'Customer Two',
      },
    }
    mocks.conversations.mockResolvedValue({
      data: {
        data: {
          conversations: [conversation, secondConversation],
          total: 2,
        },
      },
    })
    let resolveReply!: (value: unknown) => void
    mocks.sendLegacyWhatsAppReply.mockReturnValueOnce(
      new Promise(resolve => {
        resolveReply = resolve
      }),
    )
    const view = await mountAndSelectConversation()

    await view
      .get('[data-testid="omnichannel-reply-composer"]')
      .setValue('Settled while switching')
    await view.get('[data-testid="omnichannel-send-reply"]').trigger('click')
    await vi.waitFor(() => {
      expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(1)
      expect(storedLegacyReplyAttempts()).toHaveLength(1)
    })

    const secondConversationButton = view
      .findAll('button')
      .find(button => button.text().includes('Customer Two'))
    expect(secondConversationButton).toBeDefined()
    await secondConversationButton!.trigger('click')
    await flushPromises()

    resolveReply({
      data: {
        data: {
          id: 'message-sent-after-switch',
          direction: 'outgoing',
          message_type: 'text',
          content: { body: 'Settled while switching' },
          status: 'sent',
          created_at: new Date().toISOString(),
        },
      },
    })
    await vi.waitFor(() => {
      expect(storedLegacyReplyAttempts()).toHaveLength(0)
      expect(view.text()).not.toContain('Settled while switching')
    })
  })

  it('persists an ambiguous WhatsApp attempt across remount without storing its body', async () => {
    setInbox()
    mocks.sendLegacyWhatsAppReply.mockRejectedValueOnce(new Error('network timeout'))
    const firstView = await mountAndSelectConversation()
    const body = 'Private patient follow-up details'
    await firstView.get('[data-testid="omnichannel-reply-composer"]').setValue(body)
    await firstView.get('[data-testid="omnichannel-send-reply"]').trigger('click')
    await vi.waitFor(() => {
      expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(1)
      expect(storedLegacyReplyAttempts()).toHaveLength(1)
    })

    const firstKey = mocks.sendLegacyWhatsAppReply.mock.calls[0]?.[1]?.idempotency_key
    const stored = storedLegacyReplyAttempts()
    expect(stored[0]?.value).not.toContain(body)
    expect(Object.keys(JSON.parse(stored[0]!.value)).sort()).toEqual([
      'bodySha256',
      'createdAt',
      'key',
      'randomSalt',
      'serviceWindowEndsAt',
    ])

    firstView.unmount()
    wrapper = null
    setInbox()
    const remounted = await mountAndSelectConversation()
    await remounted.get('[data-testid="omnichannel-reply-composer"]').setValue(body)
    await remounted.get('[data-testid="omnichannel-send-reply"]').trigger('click')
    await vi.waitFor(() => {
      expect(mocks.sendLegacyWhatsAppReply.mock.calls[1]?.[1]?.idempotency_key).toBe(firstKey)
      expect(storedLegacyReplyAttempts()).toHaveLength(0)
    })
  })

  it.each(['pending', 'failed'])('retains the attempt after a non-sent %s response', async status => {
    setInbox()
    mocks.sendLegacyWhatsAppReply.mockResolvedValueOnce({
      data: {
        data: {
          id: `message-${status}`,
          direction: 'outgoing',
          message_type: 'text',
          content: { body: 'Keep this attempt' },
          status,
          created_at: new Date().toISOString(),
        },
      },
    })
    const view = await mountAndSelectConversation()
    const composer = view.get('[data-testid="omnichannel-reply-composer"]')
    await composer.setValue('Keep this attempt')
    await view.get('[data-testid="omnichannel-send-reply"]').trigger('click')
    await vi.waitFor(() => {
      expect(storedLegacyReplyAttempts()).toHaveLength(1)
      expect((composer.element as HTMLTextAreaElement).value).toBe('Keep this attempt')
    })
  })

  it('reuses an unresolved WhatsApp attempt beyond fifteen minutes while the service window remains open', async () => {
    vi.mocked(crypto.randomUUID)
      .mockReturnValueOnce('00000000-0000-4000-8000-000000000041')
      .mockReturnValueOnce('00000000-0000-4000-8000-000000000042')
    setInbox()
    mocks.sendLegacyWhatsAppReply.mockRejectedValueOnce(new Error('network timeout'))
    const firstView = await mountAndSelectConversation()
    await firstView.get('[data-testid="omnichannel-reply-composer"]').setValue('Expired draft')
    await firstView.get('[data-testid="omnichannel-send-reply"]').trigger('click')
    await flushPromises()

    await vi.waitFor(() => expect(storedLegacyReplyAttempts()).toHaveLength(1))
    const [stored] = storedLegacyReplyAttempts()
    const record = JSON.parse(stored!.value)
    record.createdAt = Date.now() - 16 * 60 * 1000
    sessionStorage.setItem(stored!.key, JSON.stringify(record))
    firstView.unmount()
    wrapper = null
    setInbox()
    const remounted = await mountAndSelectConversation()
    await remounted.get('[data-testid="omnichannel-reply-composer"]').setValue('Expired draft')
    await remounted.get('[data-testid="omnichannel-send-reply"]').trigger('click')
    await flushPromises()

    await vi.waitFor(() => {
      expect(mocks.sendLegacyWhatsAppReply.mock.calls[0]?.[1]?.idempotency_key).toBe(
        '00000000-0000-4000-8000-000000000041',
      )
      expect(mocks.sendLegacyWhatsAppReply.mock.calls[1]?.[1]?.idempotency_key).toBe(
        '00000000-0000-4000-8000-000000000041',
      )
    })
  })

  it('fails closed without calling the reply endpoint when secure retry storage is unavailable', async () => {
    setInbox()
    const view = await mountAndSelectConversation()
    const sessionStorageGetter = vi
      .spyOn(window, 'sessionStorage', 'get')
      .mockReturnValue(
        sessionStorageWith({
          setItem: () => {
            throw new DOMException('quota', 'QuotaExceededError')
          },
        }),
      )

    try {
      await view.get('[data-testid="omnichannel-reply-composer"]').setValue('Do not send')
      await view.get('[data-testid="omnichannel-send-reply"]').trigger('click')
      await flushPromises()

      expect(mocks.sendLegacyWhatsAppReply).not.toHaveBeenCalled()
      expect(mocks.sendChannelMessage).not.toHaveBeenCalled()
      expect(mocks.toastError).toHaveBeenCalledWith(
        'WhatsApp reply unavailable',
        'Secure retry storage is unavailable. No message was sent; open native Chat to reply safely.',
      )
    } finally {
      sessionStorageGetter.mockRestore()
    }
  })

  it('does not reuse a persisted WhatsApp attempt for another organization', async () => {
    vi.mocked(crypto.randomUUID)
      .mockReturnValueOnce('00000000-0000-4000-8000-000000000051')
      .mockReturnValueOnce('00000000-0000-4000-8000-000000000052')
    setInbox()
    mocks.sendLegacyWhatsAppReply.mockRejectedValueOnce(new Error('network timeout'))
    const firstView = await mountAndSelectConversation()
    await firstView.get('[data-testid="omnichannel-reply-composer"]').setValue('Scoped draft')
    await firstView.get('[data-testid="omnichannel-send-reply"]').trigger('click')
    await vi.waitFor(() => {
      expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(1)
      expect(storedLegacyReplyAttempts()).toHaveLength(1)
    })

    firstView.unmount()
    wrapper = null
    localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-2')
    mocks.organizationStore.selectedOrgId = 'organization-2'
    setInbox()
    const remounted = await mountAndSelectConversation()
    await remounted.get('[data-testid="omnichannel-reply-composer"]').setValue('Scoped draft')
    await remounted.get('[data-testid="omnichannel-send-reply"]').trigger('click')
    await vi.waitFor(() => {
      expect(mocks.sendLegacyWhatsAppReply.mock.calls[0]?.[1]?.idempotency_key).toBe(
        '00000000-0000-4000-8000-000000000051',
      )
      expect(mocks.sendLegacyWhatsAppReply.mock.calls[1]?.[1]?.idempotency_key).toBe(
        '00000000-0000-4000-8000-000000000052',
      )
    })
  })

  it('uses a new WhatsApp idempotency key after the draft changes', async () => {
    vi.mocked(crypto.randomUUID)
      .mockReturnValueOnce('00000000-0000-4000-8000-000000000021')
      .mockReturnValueOnce('00000000-0000-4000-8000-000000000022')
    setInbox()
    mocks.sendLegacyWhatsAppReply.mockRejectedValueOnce(new Error('network timeout'))
    const view = await mountAndSelectConversation()
    const composer = view.get('[data-testid="omnichannel-reply-composer"]')
    const send = view.get('[data-testid="omnichannel-send-reply"]')

    await composer.setValue('Original draft')
    await send.trigger('click')
    await flushPromises()
    await vi.waitFor(() => {
      expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(1)
      expect(send.attributes('disabled')).toBeUndefined()
    })
    await composer.setValue('Edited draft')
    await send.trigger('click')
    await flushPromises()
    await vi.waitFor(() => expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(2))

    expect(mocks.sendLegacyWhatsAppReply.mock.calls[0]?.[1]).toMatchObject({
      content: { body: 'Original draft' },
      idempotency_key: '00000000-0000-4000-8000-000000000021',
    })
    expect(mocks.sendLegacyWhatsAppReply.mock.calls[1]?.[1]).toMatchObject({
      content: { body: 'Edited draft' },
      idempotency_key: '00000000-0000-4000-8000-000000000022',
    })
  })

  describe('Inbox draft ownership', () => {
    const input = (view: VueWrapper) => view.get<HTMLTextAreaElement>('[data-testid="omnichannel-reply-composer"]')
    const send = (view: VueWrapper) => view.get('[data-testid="omnichannel-send-reply"]')
    const sent = (body: string) => ({ data: { data: {
      id: 'original-reply', direction: 'outgoing', message_type: 'text', content: { body },
      status: 'sent', created_at: new Date().toISOString(),
    } } })

    async function twoCustomers(localize = false) {
      const { conversation } = setInbox()
      const other = {
        ...conversation, id: 'conversation-2', external_conversation_id: 'external-2', contact_id: 'contact-2',
        contact: { ...conversation.contact, id: 'contact-2', profile_name: 'Customer Two' },
      }
      mocks.conversations.mockResolvedValue({ data: { data: { conversations: [conversation, other], total: 2 } } })
      const view = await mountAndSelectConversation(localize)
      const open = async (customer: string) => {
        const button = view.findAll('button').find(item => item.text().includes(customer))
        expect(button).toBeDefined()
        await button!.trigger('click')
        await flushPromises()
      }
      return { view, open }
    }

    const review = (view: VueWrapper) => view.find('[data-testid="inbox-reply-review"]')
    const back = async (view: VueWrapper) => {
      await view.get('[aria-label="Back to conversations"]').trigger('click')
      await flushPromises()
    }
    const pageOf = (conversations: unknown[], total = conversations.length) =>
      ({ data: { data: { conversations, total } } })

    const shortcut = (view: VueWrapper) => view.find('[data-testid="omnichannel-reply-shortcut"]')
    async function localizedChannel(
      channel: 'threads' | 'messenger' | 'tiktok',
      options: { target?: boolean; enabled?: boolean; text?: boolean } = {},
    ) {
      const { conversation, selectedAccount } = setInbox()
      const account = {
        ...selectedAccount, channel, provider: channel === 'threads' ? 'threads' : 'relay',
        config: {
          outbound_enabled: options.enabled ?? true, engagement_mode: 'public_replies_mentions',
          direct_messages_supported: false,
        },
        capabilities: {
          text: options.text ?? true, replies: true, public_replies: true, reply_target_required: true,
          mentions: true, business_initiation: false, direct_messages: false,
        },
      }
      mocks.accounts.mockResolvedValue({ data: { data: { accounts: [account] } } })
      mocks.conversations.mockResolvedValue(pageOf([{
        ...conversation, channel, metadata: { engagement_type: options.target === false ? 'direct_message' : 'mention' },
      }]))
      return mountAndSelectConversation(true)
    }

    it.each([
      'active', 'chat permission', 'conversation permission', 'provider', 'routing', 'inactive', 'capability', 'closed',
    ])('localizes WhatsApp help and the contact link for %s', async variant => {
      const saved = i18n.global.locale.value
      const { selectedAccount } = setInbox({
        selectedProvider: variant === 'provider' ? 'relay' : 'meta_legacy',
        legacyReplyEndpoint: variant !== 'capability',
        serviceWindowEndsAt: variant === 'closed' ? '2000-01-01T00:00:00.000Z' : undefined,
        includeOtherLegacyAccount: true,
      })
      const missing = variant === 'chat permission' ? 'chat' : 'conversations'
      if (variant.endsWith('permission')) {
        mocks.hasPermission.mockImplementation((resource: string, action: string) =>
          resource !== missing || action !== 'write',
        )
      }
      if (variant === 'routing') selectedAccount.config.reply_route = 'unsupported'
      if (variant === 'inactive') selectedAccount.status = 'inactive'
      const key = variant.endsWith('permission') ? 'permission' : variant
      const view = await mountAndSelectConversation(true)
      const writable = variant === 'active'
      try {
        if (writable) await input(view).setValue('Synthetic draft')
        for (const language of ['es', 'ar', 'ta', 'hi', 'en'] as const) {
          i18n.global.locale.value = language
          await nextTick()
          const banner = view.get('[data-testid="whatsapp-direct-reply-notice"]')
          const text = i18n.global.t('chat.composer.whatsappHelp.' + key)
          const label = i18n.global.t('chat.composer.whatsappHelp.open')
          expect(banner.get('p').text()).toBe(text)
          expect(banner.get('p').attributes('dir')).toBe('auto')
          expect(banner.findAll('a')).toHaveLength(1)
          expect(banner.get('a').attributes('to')).toBe('/chat/contact-1')
          expect(banner.get('a').text()).toBe(label)
          expect(banner.find('button').exists()).toBe(false)
          if (language === 'es') expect(label).toBe('Abrir WhatsApp')
          expect(view.find('[data-testid="omnichannel-reply-composer"]').exists()).toBe(writable)
          expect(view.find('[data-testid="omnichannel-send-reply"]').exists()).toBe(writable)
          if (writable) expect(input(view).element.value).toBe('Synthetic draft')
          expect(mocks.sendLegacyWhatsAppReply).not.toHaveBeenCalled()
          expect(mocks.sendChannelMessage).not.toHaveBeenCalled()
        }
      } finally {
        i18n.global.locale.value = saved
      }
    })

    it('translates search and the WhatsApp shortcut while preserving the draft', async () => {
      setInbox()
      const saved = i18n.global.locale.value
      const view = await mountAndSelectConversation(true)
      try {
        await input(view).setValue('Synthetic draft')
        for (const language of ['es', 'ar', 'ta', 'hi', 'en'] as const) {
          i18n.global.locale.value = language
          await nextTick()
          const search = view.find('[data-testid="omnichannel-conversation-search"]')
          expect(search.exists()).toBe(true)
          expect(search.attributes('placeholder')).toBe(i18n.global.t('chat.composer.inbox.search'))
          expect(search.attributes('aria-label')).toBe(search.attributes('placeholder'))
          expect(input(view).attributes('placeholder')).toBe(i18n.global.t('chat.composer.inbox.whatsapp'))
          expect(input(view).attributes('aria-label')).toBe(input(view).attributes('placeholder'))
          expect(input(view).attributes('aria-describedby')).toBe(shortcut(view).attributes('id'))
          expect(shortcut(view).text()).toBe(i18n.global.t('chat.composer.inbox.shortcut'))
          expect(send(view).attributes('aria-label')).toBe(i18n.global.t('chat.composer.inbox.sendWhatsApp'))
          expect(send(view).attributes('aria-keyshortcuts')).toBe('Control+Enter')
          expect(input(view).element.value).toBe('Synthetic draft')
          expect(mocks.sendLegacyWhatsAppReply).not.toHaveBeenCalled()
        }
        expect(view.get('[data-testid="omnichannel-conversation-search"]').attributes('placeholder')).toBe('Search conversations')
        await input(view).trigger('keydown', { key: 'Enter', ctrlKey: true })
        await vi.waitFor(() => expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(1))
        await flushPromises()
        expect(mocks.sendLegacyWhatsAppReply.mock.calls[0]?.[1]?.content).toEqual({ body: 'Synthetic draft' })
        expect(input(view).element.value).toBe('')
        expect(send(view).attributes('disabled')).toBeDefined()
        expect(mocks.sendChannelMessage).not.toHaveBeenCalled()
      } finally {
        i18n.global.locale.value = saved
      }
    })

    it('uses existing localized controls for a writable Messenger conversation', async () => {
      const saved = i18n.global.locale.value
      const view = await localizedChannel('messenger')
      try {
        i18n.global.locale.value = 'hi'
        await nextTick()
        expect(input(view).attributes('placeholder')).toBe(i18n.global.t('chat.typeMessage'))
        expect(input(view).attributes('aria-label')).toBe(i18n.global.t('chat.typeMessage'))
        expect(input(view).element.disabled).toBe(false)
        expect(send(view).attributes('aria-label')).toBe(i18n.global.t('chat.send'))
        expect(send(view).attributes('aria-keyshortcuts')).toBe('Control+Enter')
        expect(shortcut(view).text()).toBe('भेजने के लिए Ctrl+Enter दबाएँ')
        expect(mocks.sendChannelMessage).not.toHaveBeenCalled()
      } finally {
        i18n.global.locale.value = saved
      }
    })

    it('identifies the public Threads destination after changing language', async () => {
      const saved = i18n.global.locale.value
      const view = await localizedChannel('threads')
      try {
        i18n.global.locale.value = 'en'
        await nextTick()
        expect(input(view).attributes('placeholder')).toBe('Write a public Threads reply...')
        expect(send(view).attributes('aria-label')).toBe('Send public Threads reply')
        await input(view).setValue('Public draft')
        i18n.global.locale.value = 'es'
        await nextTick()
        expect(input(view).attributes('placeholder')).toBe('Escribe una respuesta pública en Threads...')
        expect(send(view).attributes('aria-label')).toBe('Enviar respuesta pública en Threads')
        expect(send(view).attributes('disabled')).toBeUndefined()
        expect(shortcut(view).text()).toBe('Ctrl+Enter para enviar')
        expect(input(view).element.value).toBe('Public draft')
        expect(mocks.sendChannelMessage).not.toHaveBeenCalled()
      } finally {
        i18n.global.locale.value = saved
      }
    })

    it.each(['Threads target', 'Threads account', 'TikTok', 'Messenger approval', 'unsupported text'])(
      'keeps the %s reply control disabled without a shortcut', async variant => {
        const saved = i18n.global.locale.value
        const threads = variant.startsWith('Threads')
        const view = await localizedChannel(threads ? 'threads' : variant === 'TikTok' ? 'tiktok' : 'messenger', {
          target: variant !== 'Threads target', enabled: !['Threads account', 'Messenger approval'].includes(variant),
          text: variant !== 'unsupported text',
        })
        try {
          i18n.global.locale.value = 'es'
          await nextTick()
          const prompts: Record<string, string> = {
            'Threads target': 'Selecciona una respuesta o mención pública de Threads',
            'Threads account': 'Las respuestas públicas en Threads no están disponibles en esta conexión',
            'TikTok': 'Para responder en TikTok se necesita aprobación',
            'Messenger approval': 'El envío de mensajes requiere aprobación explícita',
            'unsupported text': 'Esta conexión no admite respuestas de texto',
          }
          expect(input(view).element.disabled).toBe(true)
          expect(input(view).attributes('placeholder')).toBe(prompts[variant])
          expect(input(view).attributes('aria-label')).toBe(prompts[variant])
          expect(input(view).attributes('aria-describedby')).toBeUndefined()
          expect(send(view).attributes('aria-label')).toBe(
            threads ? 'No se puede responder en Threads' : variant === 'TikTok' ? 'No se puede responder en TikTok' : 'Enviar',
          )
          expect(send(view).attributes('disabled')).toBeDefined()
          expect(send(view).attributes('aria-keyshortcuts')).toBeUndefined()
          expect(shortcut(view).exists()).toBe(false)
          expect(mocks.sendChannelMessage).not.toHaveBeenCalled()
          expect(mocks.sendLegacyWhatsAppReply).not.toHaveBeenCalled()
        } finally {
          i18n.global.locale.value = saved
        }
      },
    )

    it('updates the reply review language while preserving the original, next draft and retry record', async () => {
      setInbox()
      const saved = i18n.global.locale.value
      const view = await mountAndSelectConversation(true)
      try {
        i18n.global.locale.value = 'es'
        mocks.sendLegacyWhatsAppReply.mockRejectedValueOnce(new Error('Synthetic timeout'))
        const original = 'Original 01 {untouched}'
        await input(view).setValue(original)
        await send(view).trigger('click')
        await vi.waitFor(() => expect(review(view).exists()).toBe(true))
        await input(view).setValue('Draft 02')
        const attempts = storedLegacyReplyAttempts()
        expect(attempts).toHaveLength(1)
        expect(mocks.toastError).toHaveBeenCalledWith('Entrega sin confirmar', 'Synthetic timeout')
        for (const [language, action] of [
          ['ar', 'تمت المراجعة'], ['es', 'Revisada'], ['hi', 'जाँच लिया'],
          ['ta', 'சரிபார்த்தேன்'], ['en', 'Reviewed'],
        ] as const) {
          i18n.global.locale.value = language
          await nextTick()
          for (const key of ['label', 'notSent', 'checkFirst', 'unconfirmed', 'reviewed', 'failedTitle', 'uncertainTitle']) {
            expect(i18n.global.te('chat.composer.replyReview.' + key, language)).toBe(true)
          }
          expect(review(view).attributes('aria-label')).toBe(i18n.global.t('chat.composer.replyReview.label'))
          expect(review(view).text()).toContain(i18n.global.t('chat.composer.replyReview.unconfirmed'))
          expect(review(view).get('button').text()).toBe(action)
          expect(review(view).text()).toContain(original)
          expect(input(view).element.value).toBe('Draft 02')
          expect(storedLegacyReplyAttempts()).toEqual(attempts)
        }
        expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(1)
      } finally {
        i18n.global.locale.value = saved
      }
    })

    it('distinguishes a reply that never left the browser in Arabic', async () => {
      setInbox()
      const saved = i18n.global.locale.value
      const view = await mountAndSelectConversation(true)
      try {
        i18n.global.locale.value = 'ar'
        await input(view).setValue('Local draft')
        vi.mocked(crypto.randomUUID).mockImplementationOnce(() => { throw new Error('Synthetic interruption') })
        await send(view).trigger('click')
        await vi.waitFor(() => expect(review(view).exists()).toBe(true))
        expect(review(view).text()).toContain('لم يتم إرسال الرد.')
        expect(review(view).attributes('dir')).toBe('auto')
        expect(mocks.toastError).toHaveBeenCalledWith('لم يتم إرسال الرسالة', 'Synthetic interruption')
        expect(review(view).get('button').text()).toBe('تمت المراجعة')
        expect(input(view).element.value).toBe('Local draft')
        expect(storedLegacyReplyAttempts()).toHaveLength(0)
        expect(mocks.sendLegacyWhatsAppReply).not.toHaveBeenCalled()
      } finally {
        i18n.global.locale.value = saved
      }
    })

    it('associates each localized review control with its own status and original reply', async () => {
      setInbox()
      const saved = i18n.global.locale.value
      const view = await mountAndSelectConversation(true)
      try {
        i18n.global.locale.value = 'hi'
        vi.mocked(crypto.randomUUID)
          .mockReturnValueOnce('00000000-0000-4000-8000-000000000031')
          .mockReturnValueOnce('00000000-0000-4000-8000-000000000032')
        for (const body of ['First original', 'Second original']) {
          mocks.sendLegacyWhatsAppReply.mockRejectedValueOnce(new Error('Synthetic timeout'))
          await input(view).setValue(body)
          await send(view).trigger('click')
          await vi.waitFor(() => expect(review(view).text()).toContain(body))
        }
        const panel = review(view)
        const actions = panel.findAll('button')
        expect(actions).toHaveLength(2)
        expect(panel.text()).toContain('पहले यह चैट जाँचें।')
        function description(index: number) {
          const button = panel.findAll('button')[index]!
          const ids = button.attributes('aria-describedby')?.split(' ') ?? []
          expect(ids).toHaveLength(2)
          return ids.map(id => {
            const rows = panel.findAll('#' + id)
            expect(rows).toHaveLength(1)
            return rows[0]!.text()
          })
        }
        expect(description(0)).toEqual([i18n.global.t('chat.composer.replyReview.checkFirst'), 'First original'])
        expect(description(1)).toEqual([i18n.global.t('chat.composer.replyReview.unconfirmed'), 'Second original'])
        await input(view).setValue('Next edit')
        await actions[0]!.trigger('click')
        expect(panel.findAll('button')).toHaveLength(1)
        expect(description(0)).toEqual([i18n.global.t('chat.composer.replyReview.unconfirmed'), 'Second original'])
        expect(input(view).element.value).toBe('Next edit')
        expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(2)
      } finally {
        i18n.global.locale.value = saved
      }
    })

    it('preserves both unsent replies through Back and reopens the correct customer', async () => {
      const { view, open } = await twoCustomers()
      await input(view).setValue('First draft')
      await open('Customer Two')
      await input(view).setValue('Second draft')
      await back(view)
      await open('Customer One')
      expect(input(view).element.value).toBe('First draft')
      await open('Customer Two')
      expect(input(view).element.value).toBe('Second draft')
      expect(mocks.sendLegacyWhatsAppReply).not.toHaveBeenCalled()
    })

    it('preserves drafts through a search that hides both conversations', async () => {
      const { view, open } = await twoCustomers()
      await input(view).setValue('Keep this draft')
      await open('Customer Two')
      await input(view).setValue('Keep this other draft')
      mocks.conversations.mockResolvedValueOnce(pageOf([]))
      const search = view.get('[placeholder="Search conversations"]')
      await search.setValue('No matching rows')
      await vi.waitFor(() => expect(mocks.conversations).toHaveBeenCalledTimes(2))
      await flushPromises()
      expect(view.findAll('[data-testid="omnichannel-conversation"]')).toHaveLength(0)
      expect(mocks.conversations.mock.calls[1]?.[0]).toMatchObject({ search: 'No matching rows' })
      // A non-silent load remounts the list and its input.
      const nextSearch = view.get<HTMLInputElement>('[placeholder="Search conversations"]')
      expect(nextSearch.element.value).toBe('No matching rows')
      await nextSearch.setValue('')
      await vi.waitFor(() => expect(mocks.conversations).toHaveBeenCalledTimes(3))
      expect(mocks.conversations.mock.calls[2]?.[0]).not.toHaveProperty('search')
      await flushPromises()
      await open('Customer Two')
      expect(input(view).element.value).toBe('Keep this other draft')
      await open('Customer One')
      expect(input(view).element.value).toBe('Keep this draft')
      expect(mocks.sendLegacyWhatsAppReply).not.toHaveBeenCalled()
    })

    it('keeps parked text off the first page but forgets a confirmed removal', async () => {
      const { conversation } = setInbox()
      const other = {
        ...conversation, id: 'conversation-2', contact_id: 'contact-2', external_conversation_id: 'external-2',
        contact: { ...conversation.contact, id: 'contact-2', profile_name: 'Customer Two' },
      }
      const view = await mountAndSelectConversation()
      const refresh = async (rows: unknown[], total: number) => {
        const count = mocks.conversations.mock.calls.length
        mocks.conversations.mockResolvedValueOnce(pageOf(rows, total))
        window.dispatchEvent(new Event('focus'))
        await vi.waitFor(() => expect(mocks.conversations.mock.calls.length).toBe(count + 1))
        await flushPromises()
      }
      const open = async () => {
        await view.get('[data-conversation-id="conversation-1"]').trigger('click')
        await flushPromises()
      }
      await input(view).setValue('Page two draft')
      await back(view)
      await refresh([other], 2)
      await refresh([conversation, other], 2)
      await open()
      expect(input(view).element.value).toBe('Page two draft')
      await back(view)
      await refresh([other], 1)
      await refresh([conversation, other], 2)
      await open()
      expect(input(view).element.value).toBe('')
      expect(mocks.sendLegacyWhatsAppReply).not.toHaveBeenCalled()
    })

    it('retires a stale row and its unsent text after an exact conversation lookup returns empty', async () => {
      const { conversation } = setInbox()
      const other = {
        ...conversation, id: 'conversation-2', contact_id: 'contact-2', external_conversation_id: 'external-2',
        contact: { ...conversation.contact, id: 'contact-2', profile_name: 'Customer Two' },
      }
      const view = await mountAndSelectConversation()
      await input(view).setValue('Do not resurface')
      mocks.conversations.mockResolvedValueOnce(pageOf([other], 2)).mockResolvedValueOnce(pageOf([]))
      window.dispatchEvent(new Event('focus'))
      await vi.waitFor(() => expect(mocks.conversations).toHaveBeenCalledTimes(3))
      await flushPromises()
      expect(view.find('[data-conversation-id="conversation-1"]').exists()).toBe(false)
      window.dispatchEvent(new Event('focus'))
      await vi.waitFor(() => expect(mocks.conversations).toHaveBeenCalledTimes(4))
      await flushPromises()
      await view.get('[data-conversation-id="conversation-1"]').trigger('click')
      await flushPromises()
      expect(input(view).element.value).toBe('')
    })

    it('keeps a late WhatsApp timeout and the next edit apart in the originating chat', async () => {
      const late = deferred<void>()
      mocks.sendLegacyWhatsAppReply.mockReturnValueOnce(late.promise.then(() => { throw new Error('timeout') }))
      const { view, open } = await twoCustomers(true)
      await input(view).setValue('First body for One')
      await send(view).trigger('click')
      await vi.waitFor(() => expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(1))
      await input(view).setValue('Newer draft for One')
      await open('Customer Two')
      await input(view).setValue('Separate reply for Two')
      late.resolve()
      await flushPromises()
      expect(review(view).exists()).toBe(false)
      expect(mocks.toastError).not.toHaveBeenCalled()
      expect(input(view).element.value).toBe('Separate reply for Two')
      await open('Customer One')
      expect(review(view).exists()).toBe(true)
      expect(review(view).text()).toContain('Delivery unconfirmed')
      expect(review(view).text()).toContain('First body for One')
      expect(input(view).element.value).toBe('Newer draft for One')
      const attempts = storedLegacyReplyAttempts()
      expect(attempts).toHaveLength(1)
      expect(JSON.stringify(attempts)).not.toContain('First body for One')
      await review(view).get('button').trigger('click')
      expect(review(view).exists()).toBe(false)
      expect(input(view).element.value).toBe('Newer draft for One')
      expect(storedLegacyReplyAttempts()).toEqual(attempts)
      await open('Customer Two')
      expect(input(view).element.value).toBe('Separate reply for Two')
      expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(1)
    })

    it('requires review before sending the same uncertain WhatsApp text with a replaced key', async () => {
      setInbox()
      const view = await mountAndSelectConversation(true)
      vi.mocked(crypto.randomUUID)
        .mockReturnValueOnce('00000000-0000-4000-8000-000000000091')
        .mockReturnValueOnce('00000000-0000-4000-8000-000000000092')
      mocks.sendLegacyWhatsAppReply.mockRejectedValueOnce(new Error('timeout'))
      await input(view).setValue('Unconfirmed reply')
      await send(view).trigger('click')
      await vi.waitFor(() => expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(1))
      await flushPromises()
      await input(view).setValue('A different reply')
      await send(view).trigger('click')
      await vi.waitFor(() => expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(2))
      await flushPromises()
      await input(view).setValue('Unconfirmed reply')
      expect(send(view).attributes('disabled')).toBeDefined()
      expect(review(view).text()).toContain('Check this chat first')
      await input(view).trigger('keydown', { key: 'Enter', ctrlKey: true })
      await flushPromises()
      expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(2)
      await review(view).get('button').trigger('click')
      expect(input(view).element.value).toBe('Unconfirmed reply')
      expect(send(view).attributes('disabled')).toBeUndefined()
      expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(2)
    })

    describe('Messenger retry confirmations', () => {
      const key = '00000000-0000-4000-8000-000000000091'
      const nextKey = '00000000-0000-4000-8000-000000000092'
      const message = {
        id: '00000000-0000-4000-8000-000000000093', organization_id: 'organization-1',
        inbox_conversation_id: 'conversation-1', direction: 'outgoing', message_type: 'text',
        content: 'Original reply', status: 'sent', created_at: '2026-12-15T03:45:00Z',
      }
      const job = {
        organization_id: 'organization-1', channel_account_id: 'channel-account-selected',
        conversation_id: 'conversation-1', message_id: message.id, idempotency_key: key,
      }
      const arrival = {
        ...message, id: 'incoming-later', direction: 'incoming', content: 'New arrival',
        status: 'received', created_at: '2026-12-15T03:46:00Z',
      }
      const replay = (row: unknown = message, saved = job) => ({
        data: { data: { message: row, outbox_job: saved, idempotent: true } },
      })
      beforeEach(() => {
        vi.useFakeTimers()
      })
      afterEach(() => {
        mocks.sendChannelMessage.mockReset()
        vi.useRealTimers()
      })
      async function prepare(existing = false, total = existing ? 2 : 1) {
        const { conversation, selectedAccount } = setInbox()
        const account = {
          ...selectedAccount, channel: 'messenger', provider: 'relay', config: { outbound_enabled: true, ai_reply_enabled: true },
        }
        mocks.accounts.mockResolvedValue({ data: { data: { accounts: [account] } } })
        mocks.conversations.mockResolvedValue(pageOf([{
          ...conversation, channel: 'messenger', ai_paused: false, last_message_preview: arrival.content, last_message_at: arrival.created_at,
        }]))
        const rows = existing ? [arrival, { ...message, status: 'read' }] : [arrival]
        mocks.messages.mockResolvedValue({ data: { data: { messages: rows.map(row => ({ message: row })), total } } })
        const view = await mountAndSelectConversation()
        vi.mocked(crypto.randomUUID).mockReturnValueOnce(key).mockReturnValueOnce(nextKey)
        await input(view).setValue(message.content)
        return view
      }
      async function submit(view: VueWrapper) {
        await send(view).trigger('click')
        await flushPromises()
      }
      const calls = () => mocks.sendChannelMessage.mock.calls.map(args => args[1].idempotency_key)
      const ids = (view: VueWrapper) => view.findAll('[data-testid="omnichannel-message"]')
        .map(row => row.attributes('data-message-id'))
      function latest(view: VueWrapper) {
        expect(view.get('[data-testid="omnichannel-conversation"]').text()).toContain(arrival.content)
        expect(view.get('[data-testid="conversation-ai-toggle"]').attributes('aria-pressed')).toBe('false')
      }

      it.each([500, 409])('keeps one reply after HTTP %i and an empty replay from the previous server', async status => {
        const view = await prepare()
        const vacant = {
          id: '00000000-0000-0000-0000-000000000000',
          organization_id: '00000000-0000-0000-0000-000000000000',
          direction: '', message_type: '', content: '', status: '', created_at: '0001-01-01T00:00:00Z',
        }
        // A nil message reference is omitted on the wire. A failed read can also
        // return the empty row even when the saved job contains a reference.
        const saved: Partial<typeof job> = { ...job }
        if (status === 500) delete saved.message_id
        mocks.sendChannelMessage.mockRejectedValueOnce({ response: { status } })
          .mockResolvedValueOnce({ data: { data: { message: vacant, outbox_job: saved, idempotent: true } } })
          .mockResolvedValueOnce(replay())
        const request = [job.conversation_id, {
          idempotency_key: key, purpose: 'service', parts: [{ type: 'text', text: message.content }],
        }]
        for (let i = 0; i < 2; i++) {
          await submit(view)
          expect(mocks.sendChannelMessage).toHaveBeenCalledTimes(i + 1)
          expect(input(view).element.value).toBe(message.content)
          expect(review(view).exists()).toBe(true)
          expect(ids(view)).toEqual([arrival.id])
          latest(view)
        }
        await submit(view)
        expect(mocks.sendChannelMessage.mock.calls).toEqual([request, request, request])
        expect(input(view).element.value).toBe('')
        expect(review(view).exists()).toBe(false)
        expect(ids(view)).toEqual([message.id, arrival.id])
        latest(view)
      })

      it('keeps the draft and key through unavailable, missing and zero replay messages', async () => {
        const view = await prepare()
        mocks.sendChannelMessage.mockRejectedValueOnce({ response: { status: 503 } })
          .mockResolvedValueOnce(replay(null))
          .mockResolvedValueOnce(replay({
            id: '00000000-0000-0000-0000-000000000000', direction: '', content: '', status: '',
            created_at: '0001-01-01T00:00:00Z',
          }))
          .mockResolvedValueOnce(replay())
        for (let i = 0; i < 3; i++) {
          await submit(view)
          expect(input(view).element.value).toBe(message.content)
          expect(review(view).exists()).toBe(true)
          expect(ids(view)).toEqual([arrival.id])
          latest(view)
        }
        await submit(view)
        expect(calls()).toEqual([key, key, key, key])
        expect(input(view).element.value).toBe('')
        expect(review(view).exists()).toBe(false)
        expect(ids(view)).toEqual([message.id, arrival.id])
        latest(view)
      })

      it('rejects mismatched message and job identities without replacing the original key', async () => {
        const view = await prepare()
        const mismatches = [
          replay({ ...message, organization_id: 'other' }),
          replay({ ...message, inbox_conversation_id: 'conversation-2' }),
          replay({ ...message, direction: 'incoming' }),
          replay({ ...message, id: 'invalid' }, { ...job, message_id: 'invalid' }),
          replay({ ...message, created_at: '' }),
          replay(message, { ...job, conversation_id: 'conversation-2' }),
          replay(message, { ...job, channel_account_id: 'other' }),
          replay(message, { ...job, idempotency_key: nextKey }),
          replay(message, { ...job, message_id: arrival.id }),
        ]
        for (const result of mismatches) {
          mocks.sendChannelMessage.mockResolvedValueOnce(result)
          await submit(view)
          expect(input(view).element.value).toBe(message.content)
          expect(review(view).exists()).toBe(true)
          expect(ids(view)).toEqual([arrival.id])
          latest(view)
        }
        expect(calls()).toEqual(mismatches.map(() => key))
      })

      it('keeps a newer preview and resumed AI when a confirmed retry cannot refresh', async () => {
        const view = await prepare()
        mocks.sendChannelMessage.mockRejectedValueOnce(new Error('timeout')).mockResolvedValueOnce(replay())
        await submit(view)
        mocks.conversations.mockRejectedValueOnce(new Error('list unavailable'))
        await submit(view)
        expect(calls()).toEqual([key, key])
        expect(ids(view)).toEqual([message.id, arrival.id])
        expect(input(view).element.value).toBe('')
        expect(review(view).exists()).toBe(false)
        latest(view)
        await vi.advanceTimersByTimeAsync(1)
        await flushPromises()
        expect(mocks.conversations).toHaveBeenCalledTimes(2)
        latest(view)
        expect(ids(view)).toEqual([message.id, arrival.id])
      })

      it('does not rewind an already visible delivery status or create a duplicate on replay', async () => {
        const view = await prepare(true)
        mocks.sendChannelMessage.mockResolvedValueOnce(replay())
        await submit(view)
        expect(ids(view)).toEqual([message.id, arrival.id])
        expect(view.get('[data-message-id="' + message.id + '"]').text()).toContain('read')
        latest(view)
      })

      it('leaves the oldest visible cursor unchanged for a replay beyond the loaded page', async () => {
        const view = await prepare(false, 150)
        mocks.sendChannelMessage.mockResolvedValueOnce(replay())
        await submit(view)
        expect(input(view).element.value).toBe('')
        expect(ids(view)).toEqual([arrival.id])
        latest(view)
      })

      describe('Delayed first acceptance', () => {
        function accepted(row = message) {
          return { status: 202, data: { data: { message: row, outbox_job: job, idempotent: false } } }
        }

        it('keeps a live read, newer preview and resumed AI when the first HTTP 202 arrives late', async () => {
          const { conversation, selectedAccount } = setInbox()
          const account = {
            ...selectedAccount, channel: 'messenger', provider: 'relay',
            config: { outbound_enabled: true, ai_reply_enabled: true },
          }
          const original = { ...conversation, channel: 'messenger', ai_paused: false }
          mocks.accounts.mockResolvedValue({ data: { data: { accounts: [account] } } })
          mocks.conversations.mockResolvedValue(pageOf([original]))
          const view = await mountAndSelectConversation()
          expect(ids(view)).toEqual([])
          const held = deferred<unknown>()
          vi.mocked(crypto.randomUUID).mockReturnValueOnce(key)
          mocks.sendChannelMessage.mockReturnValueOnce(held.promise)
          await input(view).setValue(message.content)
          await submit(view)
          expect(calls()).toEqual([key])
          await input(view).setValue('Unsent later edit')

          // The queue committed this send. Its HTTP response has not reached the browser yet.
          mocks.conversations.mockResolvedValueOnce(pageOf([{
            ...original, last_message_preview: arrival.content, last_message_at: arrival.created_at,
          }]))
          mocks.messages.mockResolvedValueOnce({ data: { data: {
            messages: [{ message: arrival }, { message: { ...message, status: 'read' } }], total: 2,
          } } })
          inboxActivityHandler?.({ type: 'new_message' })
          await vi.advanceTimersByTimeAsync(300)
          await flushPromises()
          const assertCurrent = () => {
            expect(ids(view)).toEqual([message.id, arrival.id])
            expect(input(view).element.value).toBe('Unsent later edit')
            expect(review(view).exists()).toBe(false)
            expect({
              read: view.get('[data-message-id="' + message.id + '"]').text().includes('read'),
              preview: view.get('[data-testid="omnichannel-conversation"]').text().includes(arrival.content),
              paused: view.get('[data-testid="conversation-ai-toggle"]').attributes('aria-pressed'),
            }).toEqual({ read: true, preview: true, paused: 'false' })
          }
          assertCurrent()
          const before = mocks.conversations.mock.calls.length
          mocks.conversations.mockRejectedValueOnce(new Error('list unavailable'))
          held.resolve({ status: 202, data: { data: {
            idempotent: false, outbox_job: job, message: { ...message, status: 'pending' },
          } } })
          await flushPromises()
          assertCurrent()
          await vi.advanceTimersByTimeAsync(1)
          await flushPromises()
          expect(mocks.conversations).toHaveBeenCalledTimes(before + 1)
          expect(calls()).toEqual([key])
          assertCurrent()
        })

        it('preserves the refreshed list when the transcript fails during the first send', async () => {
          const { conversation, selectedAccount } = setInbox()
          const account = {
            ...selectedAccount, channel: 'messenger', provider: 'relay',
            config: { outbound_enabled: true, ai_reply_enabled: true },
          }
          const original = { ...conversation, channel: 'messenger', ai_paused: false }
          mocks.accounts.mockResolvedValue({ data: { data: { accounts: [account] } } })
          mocks.conversations.mockResolvedValue(pageOf([original]))
          const view = await mountAndSelectConversation()
          expect(ids(view)).toEqual([])
          const held = deferred<unknown>()
          vi.mocked(crypto.randomUUID).mockReturnValueOnce(key)
          mocks.sendChannelMessage.mockReturnValueOnce(held.promise)
          await input(view).setValue(message.content)
          await submit(view)
          expect(calls()).toEqual([key])
          await input(view).setValue('Unsent later edit')

          // The queue committed this send. Its HTTP response has not reached the browser yet.
          mocks.conversations.mockResolvedValueOnce(pageOf([{
            ...original, last_message_preview: arrival.content, last_message_at: arrival.created_at,
          }]))
          mocks.messages.mockRejectedValueOnce(new Error('transcript unavailable'))
          inboxActivityHandler?.({ type: 'new_message' })
          await vi.advanceTimersByTimeAsync(300)
          await flushPromises()
          latest(view)
          expect(ids(view)).toEqual([])
          mocks.conversations.mockRejectedValueOnce(new Error('list unavailable'))
          held.resolve(accepted())
          await flushPromises()
          expect(ids(view)).toEqual([message.id])
          latest(view)
          await vi.advanceTimersByTimeAsync(1)
          await flushPromises()
          expect(input(view).element.value).toBe('Unsent later edit')
          latest(view)
        })

        it('keeps the staff AI choice when a previous list request finishes late', async () => {
          const view = await prepare()
          const previous = structuredClone(await mocks.conversations.mock.results[0].value)
          const held = deferred<unknown>()
          mocks.conversations.mockReturnValueOnce(held.promise)
          inboxActivityHandler?.({ type: 'new_message' })
          await vi.advanceTimersByTimeAsync(300)
          await flushPromises()
          expect(mocks.conversations).toHaveBeenCalledTimes(2)
          mocks.setAIState.mockResolvedValueOnce({
            data: { data: {
              conversation_id: job.conversation_id, ai_paused: true,
              identity_review_ai_state: { known: true, ai_allowed: false, blocked: false, open_hold_count: 0 },
            } },
          })
          const toggle = () => view.get('[data-testid="conversation-ai-toggle"]')
          await toggle().trigger('click')
          await flushPromises()
          expect(toggle().attributes('aria-pressed')).toBe('true')
          mocks.conversations.mockRejectedValueOnce(new Error('list unavailable'))
          held.resolve(previous)
          await flushPromises()
          expect(toggle().attributes('aria-pressed')).toBe('true')
          expect(mocks.conversations).toHaveBeenCalledTimes(3)
        })

        it('keeps a visible read receipt when the first acceptance arrives late', async () => {
          const view = await prepare(true)
          const held = deferred<unknown>()
          mocks.sendChannelMessage.mockReturnValueOnce(held.promise)
          await submit(view)
          held.resolve(accepted())
          await flushPromises()
          expect(ids(view)).toEqual([message.id, arrival.id])
          expect(view.get('[data-message-id="' + message.id + '"]').text()).toContain('read')
          expect(input(view).element.value).toBe('')
          latest(view)
        })

        it('fills a missing earlier reply without replacing the latest arrival if refresh fails', async () => {
          const view = await prepare()
          const held = deferred<unknown>()
          mocks.sendChannelMessage.mockReturnValueOnce(held.promise)
          await submit(view)
          mocks.conversations.mockRejectedValueOnce(new Error('list unavailable'))
          held.resolve(accepted())
          await flushPromises()
          await vi.advanceTimersByTimeAsync(1)
          await flushPromises()
          expect(mocks.conversations).toHaveBeenCalledTimes(2)
          expect(calls()).toEqual([key])
          expect(ids(view)).toEqual([message.id, arrival.id])
          latest(view)
        })

        it('leaves an older reply outside the loaded page until paging reaches it', async () => {
          const view = await prepare(false, 150)
          mocks.sendChannelMessage.mockResolvedValueOnce(accepted())
          await submit(view)
          expect(input(view).element.value).toBe('')
          expect(ids(view)).toEqual([arrival.id])
          latest(view)
        })

        it('respects a staff decision to resume AI while a new reply is pending', async () => {
          const view = await prepare()
          const held = deferred<unknown>()
          mocks.sendChannelMessage.mockReturnValueOnce(held.promise)
          await submit(view)
          for (const paused of [true, false]) {
            mocks.setAIState.mockResolvedValueOnce({
              data: { data: {
                conversation_id: job.conversation_id, ai_paused: paused,
                identity_review_ai_state: { known: true, ai_allowed: !paused, blocked: false, open_hold_count: 0 },
              } },
            })
            await view.get('[data-testid="conversation-ai-toggle"]').trigger('click')
            await flushPromises()
            expect(view.get('[data-testid="conversation-ai-toggle"]').attributes('aria-pressed')).toBe(String(paused))
          }
          held.resolve(accepted({ ...message, created_at: '2026-12-15T03:47:00Z' }))
          await flushPromises()
          expect(ids(view)).toEqual([arrival.id, message.id])
          expect(view.get('[data-testid="omnichannel-conversation"]').text()).toContain(message.content)
          expect(view.get('[data-testid="conversation-ai-toggle"]').attributes('aria-pressed')).toBe('false')
        })
      })

      it('retires only the replayed edit and still updates preview and AI for a new send', async () => {
        const view = await prepare()
        const held = deferred<unknown>()
        const fresh = { ...message, id: 'fresh', content: 'New edit', created_at: '2026-12-15T03:47:00Z' }
        mocks.sendChannelMessage.mockReturnValueOnce(held.promise)
          .mockResolvedValueOnce({ data: { data: { message: fresh, idempotent: false } } })
        await submit(view)
        await input(view).setValue(fresh.content)
        held.resolve(replay())
        await flushPromises()
        expect(input(view).element.value).toBe(fresh.content)
        latest(view)
        await submit(view)
        expect(calls()).toEqual([key, nextKey])
        expect(input(view).element.value).toBe('')
        expect(ids(view)).toEqual([message.id, arrival.id, fresh.id])
        expect(view.get('[data-testid="omnichannel-conversation"]').text()).toContain(fresh.content)
        expect(view.get('[data-testid="conversation-ai-toggle"]').attributes('aria-pressed')).toBe('true')
      })
    })

    describe('Delivery progress during replies', () => {
      const reply = {
        ...sent('Still here').data.data, content: 'Still here', created_at: '2026-12-15T03:45:00Z',
      }
      const newer = {
        ...reply, id: 'next-incoming', content: 'A later question', direction: 'incoming',
        status: 'received', created_at: '2026-12-15T03:46:00Z',
      }

      function transcript(rows: typeof reply[], total = rows.length) {
        return { data: { data: { messages: rows.map(message => ({ message })), total } } }
      }

      async function open(rows: typeof reply[], total = rows.length) {
        const { conversation } = setInbox()
        mocks.conversations.mockResolvedValue(pageOf([{
          ...conversation, last_message_preview: newer.content, last_message_at: newer.created_at,
        }]))
        mocks.messages.mockResolvedValue(transcript(rows, total))
        return mountAndSelectConversation()
      }

      function status(value: string) {
        inboxActivityHandler?.({ type: 'status_update', payload: { message_id: reply.id, status: value } })
      }

      const row = (view: VueWrapper) => view.get('[data-message-id="original-reply"]')

      async function acknowledge(view: VueWrapper) {
        const held = deferred<ReturnType<typeof sent>>()
        mocks.sendLegacyWhatsAppReply.mockReturnValueOnce(held.promise)
        await input(view).setValue(reply.content)
        await send(view).trigger('click')
        await vi.waitFor(() => expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(1))
        mocks.conversations.mockRejectedValueOnce(new Error('No follow-up'))
        const response = sent(reply.content)
        response.data.data.created_at = reply.created_at
        held.resolve(response)
        await vi.waitFor(() => expect(input(view).element.value).toBe(''))
        expect(storedLegacyReplyAttempts()).toHaveLength(0)
      }

      it('keeps the read status and newer preview after a late WhatsApp acknowledgement', async () => {
        const view = await open([newer, { ...reply, status: 'read' }])
        await acknowledge(view)
        expect(row(view).text()).toContain('read')
        expect(view.get('[data-testid="omnichannel-conversation"]').text()).toContain(newer.content)
        expect(view.findAll('[data-testid="omnichannel-message"]')).toHaveLength(2)
      })

      it('keeps a WhatsApp acknowledgement beyond the loaded page outside its cursor', async () => {
        const view = await open([newer], 125)
        await acknowledge(view)
        expect(view.find('[data-message-id="original-reply"]').exists()).toBe(false)
        expect(view.get('[data-testid="omnichannel-conversation"]').text()).toContain(newer.content)
      })

      it('ignores older receipt events without hiding a failed delivery', async () => {
        const view = await open([reply])
        status('read')
        status('delivered')
        await nextTick()
        expect(row(view).text()).toContain('read')
        status('failed')
        await nextTick()
        expect(row(view).text()).toContain('failed')
      })

      it('keeps read progress but accepts updated content from a slow transcript', async () => {
        vi.useFakeTimers()
        try {
          const view = await open([reply])
          const held = deferred<ReturnType<typeof transcript>>()
          mocks.messages.mockReturnValueOnce(held.promise)
          inboxActivityHandler?.({ type: 'new_message' })
          await vi.advanceTimersByTimeAsync(300)
          await flushPromises()
          expect(mocks.messages).toHaveBeenCalledTimes(2)
          status('read')
          await nextTick()
          expect(row(view).text()).toContain('read')
          held.resolve(transcript([{ ...reply, content: 'Corrected reply' }]))
          await flushPromises()
          expect(row(view).text()).toContain('Corrected reply')
          expect(row(view).text()).toContain('read')
        } finally {
          vi.useRealTimers()
        }
      })
    })

    describe('Recipient and reply refresh', () => {
      beforeEach(() => {
        vi.useFakeTimers()
      })
      afterEach(() => {
        mocks.sendChannelMessage.mockReset()
        vi.useRealTimers()
      })

      function relayConversation() {
        const { conversation, selectedAccount } = setInbox()
        const account = {
          ...selectedAccount, channel: 'messenger', provider: 'relay',
          config: { outbound_enabled: true, ai_reply_enabled: true },
        }
        mocks.accounts.mockResolvedValue({ data: { data: { accounts: [account] } } })
        return { ...conversation, channel: 'messenger' }
      }

      async function refreshRecipient(row: unknown) {
        const before = mocks.messages.mock.calls.length
        mocks.conversations.mockResolvedValueOnce(pageOf([row]))
        window.dispatchEvent(new Event('focus'))
        await vi.advanceTimersByTimeAsync(1)
        await flushPromises()
        expect(mocks.messages).toHaveBeenCalledTimes(before + 1)
      }

      async function checkRecipientChange(original: unknown, renamed: unknown, changed: unknown) {
        mocks.conversations.mockResolvedValue(pageOf([original]))
        const view = await mountAndSelectConversation()
        mocks.sendChannelMessage.mockRejectedValueOnce(new Error('confirmation unavailable'))
        await input(view).setValue('Reply for the original recipient')
        await send(view).trigger('click')
        await flushPromises()
        expect(review(view).text()).toContain('Reply for the original recipient')
        await input(view).setValue('Another draft for the same recipient')

        await refreshRecipient(renamed)
        expect(view.get('[data-testid="omnichannel-conversation"]').text()).toContain('Renamed customer')
        expect(input(view).element.value).toBe('Another draft for the same recipient')
        expect(review(view).text()).toContain('Reply for the original recipient')

        const state = () => ({ draft: input(view).element.value, review: review(view).exists() })
        await refreshRecipient(changed)
        const afterChange = state()
        await refreshRecipient(original)
        expect([afterChange, state()]).toEqual([
          { draft: '', review: false },
          { draft: '', review: false },
        ])
        expect(mocks.sendChannelMessage).toHaveBeenCalledTimes(1)
      }

      it('keeps a renamed recipient but retires the draft and retry when the address changes in place', async () => {
        const row = relayConversation()
        const identity = { display_name: 'First name', external_id: 'recipient-A', address: 'one@example.invalid' }
        const renamed = { ...identity, display_name: 'Renamed customer' }
        await checkRecipientChange(
          { ...row, contact_identity: identity },
          { ...row, contact_identity: renamed },
          { ...row, contact_identity: { ...renamed, address: 'two@example.invalid' } },
        )
      })

      it('retires the draft and retry when the effective external recipient changes on the same conversation', async () => {
        const row = relayConversation()
        const identity = { display_name: 'First name', external_id: 'recipient-A', address: 'one@example.invalid' }
        const renamed = { ...identity, display_name: 'Renamed customer' }
        await checkRecipientChange(
          { ...row, contact_identity: identity },
          { ...row, contact_identity: renamed },
          { ...row, contact_identity: { ...renamed, external_id: 'recipient-B' } },
        )
      })

      it('retires the draft and retry when the fallback phone changes without a new contact ID', async () => {
        const row = relayConversation()
        const renamed = { ...row.contact, profile_name: 'Renamed customer' }
        await checkRecipientChange(
          row,
          { ...row, contact: renamed },
          { ...row, contact: { ...renamed, phone_number: '+12025550173' } },
        )
      })

      it('keeps the newly accepted preview and human pause when a pre-send list finishes after HTTP 202', async () => {
        const row = {
          ...relayConversation(), ai_paused: false,
          last_message_preview: 'Before the reply', last_message_at: '2026-12-15T03:45:00Z',
        }
        const stale = pageOf([structuredClone(row)])
        mocks.conversations.mockResolvedValue(pageOf([row]))
        const view = await mountAndSelectConversation()
        const held = deferred<unknown>()
        mocks.conversations.mockReturnValueOnce(held.promise)
        inboxActivityHandler?.({ type: 'new_message' })
        await vi.advanceTimersByTimeAsync(300)
        await flushPromises()
        expect(mocks.conversations).toHaveBeenCalledTimes(2)

        const key = '00000000-0000-4000-8000-000000000097'
        const message = {
          id: '00000000-0000-4000-8000-000000000098', organization_id: row.organization_id,
          inbox_conversation_id: row.id, direction: 'outgoing', message_type: 'text',
          content: 'Freshly accepted reply', status: 'pending', created_at: '2026-12-15T03:46:00Z',
        }
        vi.mocked(crypto.randomUUID).mockReturnValueOnce(key)
        mocks.sendChannelMessage.mockResolvedValueOnce({ status: 202, data: { data: {
          message, idempotent: false,
          outbox_job: {
            organization_id: row.organization_id, channel_account_id: row.channel_account_id,
            conversation_id: row.id, message_id: message.id, idempotency_key: key,
          },
        } } })
        await input(view).setValue(message.content)
        await send(view).trigger('click')
        await flushPromises()
        const current = () => ({
          preview: view.get('[data-testid="omnichannel-conversation"]').text().includes(message.content),
          paused: view.get('[data-testid="conversation-ai-toggle"]').attributes('aria-pressed'),
        })
        expect(current()).toEqual({ preview: true, paused: 'true' })
        await input(view).setValue('Next edit')
        mocks.conversations.mockRejectedValueOnce(new Error('follow-up list unavailable'))
        await vi.advanceTimersByTimeAsync(1)
        held.resolve(stale)
        await flushPromises()
        await vi.advanceTimersByTimeAsync(1)
        await flushPromises()
        expect(mocks.conversations).toHaveBeenCalledTimes(3)
        expect(current()).toEqual({ preview: true, paused: 'true' })
        expect(input(view).element.value).toBe('Next edit')
        expect(view.findAll('[data-message-id="' + message.id + '"]')).toHaveLength(1)
        expect(mocks.sendChannelMessage).toHaveBeenCalledTimes(1)
      })
    })

    it('reuses the unresolved Messenger key through a deliberate retry and retires it on confirmation', async () => {
      const { conversation, selectedAccount } = setInbox()
      const account = {
        ...selectedAccount, channel: 'messenger', provider: 'relay', config: { outbound_enabled: true },
      }
      mocks.accounts.mockResolvedValue({ data: { data: { accounts: [account] } } })
      mocks.conversations.mockResolvedValue(pageOf([{ ...conversation, channel: 'messenger' }]))
      const view = await mountAndSelectConversation()
      vi.mocked(crypto.randomUUID)
        .mockReturnValueOnce('00000000-0000-4000-8000-000000000081')
        .mockReturnValueOnce('00000000-0000-4000-8000-000000000082')
      const message = { ...sent('Confirm once').data.data, content: 'Confirm once' }
      mocks.sendChannelMessage.mockRejectedValueOnce(new Error('timeout'))
        .mockResolvedValueOnce({ data: { data: { message } } })
        .mockResolvedValueOnce({ data: { data: { message: { ...message, id: 'next-reply' } } } })
      try {
        await input(view).setValue('Confirm once')
        await send(view).trigger('click')
        await flushPromises()
        const seen = review(view).exists()
        await send(view).trigger('click')
        await flushPromises()
        expect(review(view).exists()).toBe(false)
        expect(input(view).element.value).toBe('')
        await input(view).setValue('Confirm once')
        await send(view).trigger('click')
        await flushPromises()
        expect(mocks.sendChannelMessage.mock.calls.map(args => args[1].idempotency_key)).toEqual([
          '00000000-0000-4000-8000-000000000081',
          '00000000-0000-4000-8000-000000000081',
          '00000000-0000-4000-8000-000000000082',
        ])
        expect(seen).toBe(true)
        expect(storedLegacyReplyAttempts()).toHaveLength(0)
      } finally {
        mocks.sendChannelMessage.mockReset()
      }
    })

    it('does not revive an old edit or failure when the channel is revoked and restored', async () => {
      const { selectedAccount } = setInbox()
      const late = deferred<void>()
      mocks.sendLegacyWhatsAppReply.mockReturnValueOnce(late.promise.then(() => { throw new Error('timeout') }))
      const view = await mountAndSelectConversation()
      await input(view).setValue('Reply before suspension')
      await send(view).trigger('click')
      await vi.waitFor(() => expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(1))
      await input(view).setValue('Local edit before suspension')
      mocks.accounts.mockResolvedValueOnce({ data: { data: { accounts: [{ ...selectedAccount, status: 'suspended' }] } } })
      window.dispatchEvent(new Event('focus'))
      await vi.waitFor(() => expect(mocks.accounts).toHaveBeenCalledTimes(2))
      await flushPromises()
      expect(view.find('[data-testid="omnichannel-reply-composer"]').exists()).toBe(false)
      window.dispatchEvent(new Event('focus'))
      await vi.waitFor(() => expect(mocks.accounts).toHaveBeenCalledTimes(3))
      await flushPromises()
      late.resolve()
      await flushPromises()
      expect(input(view).element.value).toBe('')
      expect(review(view).exists()).toBe(false)
      expect(mocks.toastError).not.toHaveBeenCalled()
      expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(1)
    })

    it('keeps a new WhatsApp draft typed before confirmation', async () => {
      setInbox()
      const delivery = deferred<unknown>()
      mocks.sendLegacyWhatsAppReply.mockReturnValueOnce(delivery.promise)
      const view = await mountAndSelectConversation()
      await input(view).setValue('First reply')
      await send(view).trigger('click')
      await vi.waitFor(() => expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(1))
      await input(view).setValue('Next reply')
      delivery.resolve(sent('First reply'))
      await flushPromises()
      expect(storedLegacyReplyAttempts()).toHaveLength(0)
      expect(input(view).element.value).toBe('Next reply')
      expect(send(view).attributes('disabled')).toBeUndefined()
    })

    it('preserves independently retyped Messenger text even when it matches the submitted body', async () => {
      const { conversation, selectedAccount } = setInbox()
      const account = {
        ...selectedAccount, channel: 'messenger', provider: 'relay', config: { outbound_enabled: true },
      }
      mocks.accounts.mockResolvedValue({ data: { data: { accounts: [account] } } })
      mocks.conversations.mockResolvedValue({ data: { data: {
        conversations: [{ ...conversation, channel: 'messenger' }], total: 1,
      } } })
      const delivery = deferred<unknown>()
      mocks.sendChannelMessage.mockReturnValueOnce(delivery.promise)
      const view = await mountAndSelectConversation()
      await input(view).setValue('Thanks')
      await send(view).trigger('click')
      expect(mocks.sendChannelMessage).toHaveBeenCalledTimes(1)
      await input(view).setValue('')
      await input(view).setValue('Thanks')
      delivery.resolve({ data: { data: { message: { ...sent('Thanks').data.data, content: 'Thanks' } } } })
      await flushPromises()
      expect(input(view).element.value).toBe('Thanks')
      expect(send(view).attributes('disabled')).toBeUndefined()
      expect(mocks.toastError).not.toHaveBeenCalled()
    })

    it.each(['success', 'timeout'])('owns a slow WhatsApp %s through switching away and back', async outcome => {
      const delivery = deferred<boolean>()
      mocks.sendLegacyWhatsAppReply.mockReturnValueOnce(delivery.promise.then(ok => {
        if (!ok) throw new Error('network timeout')
        return sent('Private reply for One')
      }))
      const { view, open } = await twoCustomers()
      await input(view).setValue('Private reply for One')
      await send(view).trigger('click')
      await vi.waitFor(() => expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(1))
      const attempt = storedLegacyReplyAttempts()
      expect(attempt).toHaveLength(1)
      expect(JSON.stringify(attempt)).not.toContain('Private reply for One')
      await open('Customer Two')
      const previous = input(view).element.value
      await input(view).setValue('For Two')
      expect(send(view).attributes('disabled')).toBeUndefined()
      await open('Customer One')
      const restored = input(view).element.value
      const locked = send(view).attributes('disabled')
      if (locked !== undefined) await input(view).trigger('keydown', { key: 'Enter', ctrlKey: true })
      delivery.resolve(outcome === 'success')
      await flushPromises()
      expect(previous).toBe('')
      expect(restored).toBe('Private reply for One')
      expect(locked).toBeDefined()
      expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(1)
      if (outcome === 'success') {
        expect(input(view).element.value).toBe('')
        expect(storedLegacyReplyAttempts()).toHaveLength(0)
      } else {
        expect(input(view).element.value).toBe('Private reply for One')
        expect(storedLegacyReplyAttempts()).toEqual(attempt)
        expect(send(view).attributes('disabled')).toBeUndefined()
        await send(view).trigger('click')
        await vi.waitFor(() => expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(2))
        expect(mocks.sendLegacyWhatsAppReply.mock.calls[1]?.[1]?.idempotency_key)
          .toBe(mocks.sendLegacyWhatsAppReply.mock.calls[0]?.[1]?.idempotency_key)
        expect(storedLegacyReplyAttempts()).toHaveLength(0)
      }
      await open('Customer Two')
      expect(input(view).element.value).toBe('For Two')
    })

    it('keeps edits through an ordinary refresh and drops them when the same row changes contact', async () => {
      const { conversation } = setInbox()
      const view = await mountAndSelectConversation()
      await input(view).setValue('For the original contact only')
      async function refresh(contactId: string, calls: number) {
        const row = { ...conversation, contact_id: contactId, contact: { ...conversation.contact, id: contactId } }
        mocks.conversations.mockResolvedValue({ data: { data: { conversations: [row], total: 1 } } })
        window.dispatchEvent(new Event('focus'))
        await vi.waitFor(() => expect(mocks.messages).toHaveBeenCalledTimes(calls))
        await flushPromises()
      }
      await refresh(conversation.contact_id, 2)
      expect(input(view).element.value).toBe('For the original contact only')
      await refresh('contact-2', 3)
      expect(input(view).element.value).toBe('')
      await refresh(conversation.contact_id, 4)
      expect(input(view).element.value).toBe('')
    })

    it('retires active and parked drafts on a shared workspace change', async () => {
      const { view, open } = await twoCustomers()
      await input(view).setValue('First draft')
      await open('Customer Two')
      await input(view).setValue('Second draft')
      window.dispatchEvent(new StorageEvent('storage', {
        key: SELECTED_ORGANIZATION_STORAGE_KEY, oldValue: 'organization-1', newValue: 'organization-2',
      }))
      await nextTick()
      expect(input(view).element.value).toBe('')
      await open('Customer One')
      expect(input(view).element.value).toBe('')
      expect(mocks.sendLegacyWhatsAppReply).not.toHaveBeenCalled()
    })
  })

  it('uses a new WhatsApp idempotency key after the conversation changes', async () => {
    vi.mocked(crypto.randomUUID)
      .mockReturnValueOnce('00000000-0000-4000-8000-000000000031')
      .mockReturnValueOnce('00000000-0000-4000-8000-000000000032')
    const { conversation } = setInbox()
    const secondConversation = {
      ...conversation,
      id: 'conversation-2',
      external_conversation_id: 'external-conversation-2',
      contact_id: 'contact-2',
      contact: {
        ...conversation.contact,
        id: 'contact-2',
        profile_name: 'Customer Two',
      },
    }
    mocks.conversations.mockResolvedValue({
      data: {
        data: {
          conversations: [conversation, secondConversation],
          total: 2,
        },
      },
    })
    mocks.sendLegacyWhatsAppReply.mockRejectedValueOnce(new Error('network timeout'))
    const view = await mountAndSelectConversation()
    const composer = view.get('[data-testid="omnichannel-reply-composer"]')

    await composer.setValue('Same body, different destination')
    await view.get('[data-testid="omnichannel-send-reply"]').trigger('click')
    await flushPromises()
    await vi.waitFor(() => expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(1))
    expect((composer.element as HTMLTextAreaElement).value).toBe('Same body, different destination')
    const secondConversationButton = view
      .findAll('button')
      .find(button => button.text().includes('Customer Two'))
    expect(secondConversationButton).toBeDefined()
    await secondConversationButton!.trigger('click')
    await flushPromises()
    const next = view.get<HTMLTextAreaElement>('[data-testid="omnichannel-reply-composer"]')
    expect(next.element.value).toBe('')
    expect(view.get('[data-testid="omnichannel-send-reply"]').attributes('disabled')).toBeDefined()
    await next.trigger('keydown', { key: 'Enter', ctrlKey: true })
    expect(mocks.sendLegacyWhatsAppReply).toHaveBeenCalledTimes(1)
    await next.setValue('Same body, different destination')
    await view.get('[data-testid="omnichannel-send-reply"]').trigger('click')
    await flushPromises()

    await vi.waitFor(() => {
      expect(mocks.sendLegacyWhatsAppReply.mock.calls[0]?.[0]).toBe('conversation-1')
      expect(mocks.sendLegacyWhatsAppReply.mock.calls[0]?.[1]?.idempotency_key).toBe(
        '00000000-0000-4000-8000-000000000031',
      )
      expect(mocks.sendLegacyWhatsAppReply.mock.calls[1]?.[0]).toBe('conversation-2')
      expect(mocks.sendLegacyWhatsAppReply.mock.calls[1]?.[1]?.idempotency_key).toBe(
        '00000000-0000-4000-8000-000000000032',
      )
    })
  })

  it('reports a server without the fail-closed reply endpoint and never falls back', async () => {
    setInbox()
    mocks.sendLegacyWhatsAppReply.mockRejectedValueOnce({
      isAxiosError: true,
      response: { status: 404, data: { message: 'Not found' } },
    })
    const view = await mountAndSelectConversation()

    await view.get('[data-testid="omnichannel-reply-composer"]').setValue('Hello')
    await view.get('[data-testid="omnichannel-send-reply"]').trigger('click')
    await flushPromises()

    await vi.waitFor(() => {
      expect(mocks.toastError).toHaveBeenCalledWith(
        'WhatsApp reply unavailable',
        'Omnichannel direct reply is not enabled on this server. No message was sent.',
      )
    })
    expect(mocks.sendChannelMessage).not.toHaveBeenCalled()
  })

  it('shows a service-window conflict from the authoritative endpoint', async () => {
    setInbox()
    mocks.sendLegacyWhatsAppReply.mockRejectedValueOnce({
      isAxiosError: true,
      response: { status: 409, data: { message: 'WhatsApp service window is closed' } },
    })
    const view = await mountAndSelectConversation()

    await view.get('[data-testid="omnichannel-reply-composer"]').setValue('Hello')
    await view.get('[data-testid="omnichannel-send-reply"]').trigger('click')
    await flushPromises()

    await vi.waitFor(() => {
      expect(mocks.toastWarning).toHaveBeenCalledWith(
        'WhatsApp reply unavailable',
        'WhatsApp service window is closed',
      )
    })
    expect(mocks.sendChannelMessage).not.toHaveBeenCalled()
  })

  it('does not fall back when the selected account lacks the additive endpoint capability', async () => {
    setInbox({ legacyReplyEndpoint: false, includeOtherLegacyAccount: true })
    const view = await mountAndSelectConversation()

    expect(
      view.find('[data-testid="omnichannel-reply-composer"]').exists(),
    ).toBe(false)
    expect(view.find('[data-testid="omnichannel-send-reply"]').exists()).toBe(
      false,
    )
    expect(mocks.sendLegacyWhatsAppReply).not.toHaveBeenCalled()
  })

  it('blocks direct replies without chat write permission', async () => {
    mocks.hasPermission.mockImplementation(
      (resource: string, action: string) =>
        resource === 'conversations' && action === 'write',
    )
    setInbox()
    const view = await mountAndSelectConversation()

    expect(
      view.find('[data-testid="omnichannel-reply-composer"]').exists(),
    ).toBe(false)
    expect(mocks.sendLegacyWhatsAppReply).not.toHaveBeenCalled()
  })

  it('blocks free-text replies after the WhatsApp service window closes', async () => {
    setInbox({
      serviceWindowEndsAt: new Date(Date.now() - 60_000).toISOString(),
    })
    const view = await mountAndSelectConversation()

    expect(
      view.find('[data-testid="omnichannel-reply-composer"]').exists(),
    ).toBe(false)
    expect(
      view.get('[data-testid="whatsapp-direct-reply-notice"]').text(),
    ).toContain('service window is closed')
    expect(mocks.sendLegacyWhatsAppReply).not.toHaveBeenCalled()
  })

  it('opens a selected conversation at its newest message', async () => {
    const scrollHeight = vi
      .spyOn(HTMLElement.prototype, 'scrollHeight', 'get')
      .mockReturnValue(640)
    try {
      setInbox()
      const view = await mountAndSelectConversation()

      expect(
        (
          view.get('[data-testid="omnichannel-message-viewport"]')
            .element as HTMLElement
        ).scrollTop,
      ).toBe(640)
    } finally {
      scrollHeight.mockRestore()
    }
  })

  it('exposes stable conversation and message identity selectors', async () => {
    setInbox()
    mocks.messages.mockResolvedValue({
      data: {
        data: {
          messages: [{
            message: {
              id: 'message-selector-1',
              direction: 'incoming',
              message_type: 'text',
              content: 'Selector-bound message',
              status: 'received',
              created_at: '2026-08-24T04:00:00Z',
            },
          }],
          total: 1,
        },
      },
    })

    const view = await mountAndSelectConversation()
    const conversation = view.get('[data-testid="omnichannel-conversation"]')
    expect(conversation.attributes('data-conversation-id')).toBe('conversation-1')
    expect(conversation.attributes('data-contact-id')).toBe('contact-1')

    const transcript = view.get('[data-testid="omnichannel-message-list"]')
    expect(transcript.attributes('data-conversation-id')).toBe('conversation-1')
    const message = transcript.get('[data-testid="omnichannel-message"]')
    expect(message.attributes('data-message-id')).toBe('message-selector-1')
    expect(message.attributes('data-message-direction')).toBe('incoming')
  })

  it('polls a newly arriving identity hold into the selected conversation', async () => {
    vi.useFakeTimers()
    try {
      const { conversation } = setInbox()
      const view = await mountAndSelectConversation()
      expect(view.find('[data-testid="channel-identity-review"]').exists()).toBe(false)

      mocks.conversations.mockResolvedValue({
        data: {
          data: {
            conversations: [{
              ...conversation,
              identity_review_ai_state: {
                known: true,
                ai_allowed: false,
                blocked: true,
                open_hold_count: 1,
                reason: 'identity_review_open',
                latest_hold_id: 'hold-new',
              },
            }],
            total: 1,
          },
        },
      })

      inboxActivityHandler?.({ type: 'new_message' })
      await vi.advanceTimersByTimeAsync(300)
      await flushPromises()

      expect(view.get('[data-testid="channel-identity-review"]').text())
        .toContain('Identity review')
      expect(view.get('[data-testid="omnichannel-message-list"]')
        .attributes('data-conversation-id')).toBe('conversation-1')
    } finally {
      wrapper?.unmount()
      wrapper = null
      vi.useRealTimers()
    }
  })

  it('keeps and reconciles the canonical off-page selection when the visible total shrinks', async () => {
    vi.useFakeTimers()
    try {
      const { conversation } = setInbox()
      const secondConversation = {
        ...conversation,
        id: 'conversation-2',
        contact_id: 'contact-2',
        external_conversation_id: 'external-conversation-2',
        contact: {
          id: 'contact-2',
          profile_name: 'Customer Two',
          phone_number: '+60222222222',
        },
      }
      mocks.conversations
        .mockResolvedValueOnce({
          data: { data: { conversations: [conversation], total: 2 } },
        })
        .mockResolvedValueOnce({
          data: { data: { conversations: [secondConversation], total: 2 } },
        })
        .mockResolvedValueOnce({
          data: { data: { conversations: [conversation], total: 1 } },
        })
        .mockResolvedValueOnce({
          data: {
            data: {
              conversations: [{
                ...secondConversation,
                contact_id: 'canonical-contact-2',
                contact: {
                  id: 'canonical-contact-2',
                  profile_name: 'Canonical Customer Two',
                  phone_number: '+60222222222',
                },
                identity_review_ai_state: {
                  known: true,
                  ai_allowed: false,
                  blocked: true,
                  open_hold_count: 1,
                  reason: 'identity_review_open',
                  latest_hold_id: 'hold-off-page',
                },
              }],
              total: 1,
            },
          },
        })
      const view = await mountAndSelectConversation()

      const loadMore = view.findAll('button')
        .find(button => button.text().includes('Load more conversations'))
      expect(loadMore).toBeDefined()
      await loadMore!.trigger('click')
      await flushPromises()
      const secondButton = view.findAll('button')
        .find(button => button.text().includes('Customer Two'))
      expect(secondButton).toBeDefined()
      await secondButton!.trigger('click')
      await flushPromises()

      await (view.vm as any).load(true)
      await flushPromises()

      expect(mocks.conversations).toHaveBeenNthCalledWith(4, {
        conversation_id: 'conversation-2',
        page: 1,
        limit: 1,
      }, expect.objectContaining({ organizationId: 'organization-1' }))
      expect((view.vm as any).conversationTotal).toBe(1)
      expect((view.vm as any).conversations.map((item: { id: string }) => item.id))
        .toEqual(['conversation-1'])
      expect((view.vm as any).selectedConversation.id).toBe('conversation-2')
      expect((view.vm as any).selectedConversation.contact_id).toBe('canonical-contact-2')
      expect((view.vm as any).selectedConversation.contact.id).toBe('canonical-contact-2')
      expect((view.vm as any).selectedConversation.identity_review_ai_state.latest_hold_id)
        .toBe('hold-off-page')
      expect(view.get('[data-testid="channel-identity-review"]').text())
        .toContain('Identity review')
    } finally {
      wrapper?.unmount()
      wrapper = null
      vi.useRealTimers()
    }
  })

  it('blocks a stale AI decision when the canonical Inbox refresh returns another workspace', async () => {
    const { conversation } = setInbox()
    const view = await mountAndSelectConversation()
    const foreign = { ...conversation, organization_id: 'organization-2', last_message_preview: 'Foreign preview' }
    mocks.conversations
      .mockResolvedValueOnce({ data: { data: { conversations: [], total: 0 } } })
      .mockResolvedValueOnce({ data: { data: { conversations: [foreign], total: 1 } } })
    await (view.vm as any).load(true)
    expect((view.vm as any).selectedConversation.last_message_preview).not.toBe('Foreign preview')
    expect((view.vm as any).selectedConversation.identity_review_ai_state).toMatchObject({
      known: false, ai_allowed: false, blocked: true, reason: 'identity_review_state_unavailable',
    })
  })

  it('retains an off-page selection fail-closed when its canonical lookup fails', async () => {
    setInbox()
    const view = await mountAndSelectConversation()
    const resizeObserver = mocks.resizeObservers[0]
    expect(resizeObserver).toBeDefined()
    mocks.conversations
      .mockResolvedValueOnce({
        data: { data: { conversations: [], total: 0 } },
      })
      .mockRejectedValueOnce(new Error('canonical conversation unavailable'))

    await (view.vm as any).load(true)
    await flushPromises()

    expect(mocks.conversations).toHaveBeenNthCalledWith(3, {
      conversation_id: 'conversation-1',
      page: 1,
      limit: 1,
    }, expect.objectContaining({ organizationId: 'organization-1' }))
    expect((view.vm as any).selectedConversation.id).toBe('conversation-1')
    expect((view.vm as any).selectedConversation.identity_review_ai_state).toEqual({
      known: false,
      ai_allowed: false,
      blocked: true,
      open_hold_count: 0,
      reason: 'identity_review_state_unavailable',
    })
    expect(resizeObserver.disconnect).not.toHaveBeenCalled()
    expect(view.find('[data-testid="omnichannel-message-list"]').exists()).toBe(true)
  })

  it('keeps a resolved identity state ahead of an older in-flight list response', async () => {
    const { selectedAccount, conversation } = setInbox({ channel: 'instagram', selectedProvider: 'relay' })
    const view = await mountAndSelectConversation()
    // Reviewers get the workspace-level held-message entry point.
    expect(view.get('[data-testid="staged-identity-review-notice-stub"]').attributes('data-can-view')).toBe('true')
    const oldAccounts = deferred<unknown>()
    const oldConversations = deferred<unknown>()
    const canonicalAccounts = deferred<unknown>()
    const canonicalConversations = deferred<unknown>()
    const resolvedState = {
      known: true,
      ai_allowed: false,
      blocked: true,
      open_hold_count: 1,
      latest_generation: 8,
      reason: 'identity_review_open',
    }
    const staleConversation = {
      ...conversation,
      identity_review_ai_state: {
        known: true,
        ai_allowed: true,
        blocked: false,
        open_hold_count: 0,
        reason: 'no_open_identity_review',
      },
    }
    mocks.accounts
      .mockReturnValueOnce(oldAccounts.promise)
      .mockReturnValueOnce(canonicalAccounts.promise)
    mocks.conversations
      .mockReturnValueOnce(oldConversations.promise)
      .mockReturnValueOnce(canonicalConversations.promise)

    void (view.vm as any).load(true)
    await Promise.resolve()

    view.findComponent({ name: 'ContactIdentityReviewDialog' }).vm.$emit('resolved', resolvedState)
    await nextTick()

    expect(view.get('[data-testid="channel-identity-review"]').text()).toContain('Identity review')
    expect((view.vm as any).selectedConversation.identity_review_ai_state).toEqual(resolvedState)
    oldAccounts.resolve({ data: { data: { accounts: [selectedAccount] } } })
    oldConversations.resolve({
      data: {
        data: {
          conversations: [staleConversation],
          total: 1,
        },
      },
    })
    await flushPromises()

    expect(mocks.conversations).toHaveBeenCalledTimes(3)
    expect((view.vm as any).selectedConversation.identity_review_ai_state).toEqual(resolvedState)
    expect(view.get('[data-testid="channel-identity-review"]').text()).toContain('Identity review')

    canonicalAccounts.resolve({ data: { data: { accounts: [selectedAccount] } } })
    canonicalConversations.resolve({
      data: {
        data: {
          conversations: [{ ...conversation, identity_review_ai_state: resolvedState }],
          total: 1,
        },
      },
    })
    await flushPromises()
    expect((view.vm as any).selectedConversation.identity_review_ai_state).toEqual(resolvedState)
  })

  it('labels unavailable AI state without presenting an unusable review action', async () => {
    setInbox({
      channel: 'instagram',
      selectedProvider: 'relay',
      effectiveAIState: {
        known: false,
        ai_allowed: false,
        blocked: true,
        open_hold_count: 0,
        reason: 'identity_review_read_failed',
      },
    })
    const view = await mountAndSelectConversation()

    expect(view.text()).toContain('AI status unavailable')
    expect(view.find('[data-testid="channel-identity-review"]').exists()).toBe(false)
  })

  it('forwards local review invalidation without projecting a decision into the conversation', async () => {
    setInbox()
    const view = await mountAndSelectConversation()
    const before = (view.vm as any).selectedConversation.identity_review_ai_state
    const scope = { organizationId: 'organization-1', userId: 'agent-1', session: 'captured-session', identity: {}, permissions: '[true,true,true]', key: 'conversation-query', generation: 1 }
    view.findComponent({ name: 'ContactIdentityReviewDialog' }).vm.$emit('queue-invalidated', scope)
    await nextTick()
    expect(view.findComponent({ name: 'StagedIdentityReviewNotice' }).props('invalidation')).toEqual(scope)
    expect((view.vm as any).selectedConversation.identity_review_ai_state).toBe(before)
  })

  it('withholds identity-review affordances without the dedicated review permission', async () => {
    mocks.hasPermission.mockImplementation((resource: string, action: string) =>
      (action === 'write' && resource === 'contacts')
      || (action === 'read' && resource === 'conversations'),
    )
    setInbox({
      channel: 'instagram',
      selectedProvider: 'relay',
      effectiveAIState: {
        known: true,
        ai_allowed: false,
        blocked: true,
        open_hold_count: 1,
        reason: 'identity_review_open',
      },
    })
    const view = await mountAndSelectConversation()

    expect(view.find('[data-testid="channel-identity-review"]').exists()).toBe(false)
    expect(view.findComponent({ name: 'ContactIdentityReviewDialog' }).props('canReview')).toBe(false)
    expect(view.get('[data-testid="staged-identity-review-notice-stub"]').attributes('data-can-view')).toBe('false')
  })

  it('invalidates colliding old-workspace responses and clears protected conversation state', async () => {
    const blockedState = {
      known: true,
      ai_allowed: false,
      blocked: true,
      open_hold_count: 1,
      latest_generation: 3,
      reason: 'identity_review_open',
    }
    const { selectedAccount, conversation } = setInbox({ effectiveAIState: blockedState })
    const view = await mountAndSelectConversation()
    await view.get('[data-testid="channel-identity-review"]').trigger('click')
    expect(view.get('[data-testid="identity-review-dialog-stub"]').attributes('data-open')).toBe('true')

    const oldAccounts = deferred<unknown>()
    const oldConversations = deferred<unknown>()
    mocks.accounts
      .mockReturnValueOnce(oldAccounts.promise)
      .mockResolvedValue({ data: { data: { accounts: [{ ...selectedAccount, organization_id: 'organization-2', name: 'New workspace account' }] } } })
    mocks.conversations
      .mockReturnValueOnce(oldConversations.promise)
      .mockResolvedValue({
        data: {
          data: {
            conversations: [{
              ...conversation,
              organization_id: 'organization-2',
              contact: { ...conversation.contact, profile_name: 'New workspace customer' },
            }],
            total: 1,
          },
        },
      })

    void (view.vm as any).load(true)
    await Promise.resolve()
    localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-2')
    mocks.organizationStore.selectedOrgId = 'organization-2'
    await nextTick()

    expect(view.find('[data-testid="omnichannel-message-list"]').exists()).toBe(false)
    expect(view.get('[data-testid="identity-review-dialog-stub"]').attributes('data-open')).toBe('false')

    oldAccounts.resolve({
      data: { data: { accounts: [{ ...selectedAccount, name: 'Old workspace account' }] } },
    })
    oldConversations.resolve({
      data: {
        data: {
          conversations: [{
            ...conversation,
            contact: { ...conversation.contact, profile_name: 'Old workspace customer' },
          }],
          total: 1,
        },
      },
    })
    await flushPromises()

    expect(mocks.conversations).toHaveBeenCalledTimes(3)
    expect(view.text()).toContain('New workspace customer')
    expect(view.text()).not.toContain('Old workspace customer')
    expect(view.find('[data-testid="omnichannel-message-list"]').exists()).toBe(false)
  })

  it('does not claim AI resumed when the control response remains identity-blocked', async () => {
    setInbox({
      channel: 'instagram',
      selectedProvider: 'relay',
      aiPaused: true,
      effectiveAIState: {
        known: true,
        ai_allowed: false,
        blocked: true,
        open_hold_count: 1,
        reason: 'identity_review_open',
        latest_hold_id: 'hold-1',
      },
    })
    mocks.setAIState.mockResolvedValue({
      data: {
        data: {
          conversation_id: 'conversation-1',
          ai_paused: false,
          identity_review_ai_state: {
            known: true,
            ai_allowed: false,
            blocked: true,
            open_hold_count: 1,
            reason: 'identity_review_open',
            latest_hold_id: 'hold-1',
          },
        },
      },
    })
    const view = await mountAndSelectConversation()
    mocks.toastSuccess.mockClear()
    mocks.toastWarning.mockClear()

    expect(view.get('[data-testid="conversation-ai-toggle"]').attributes('aria-label'))
      .toBe('End conversation pause')

    await view.get('[data-testid="conversation-ai-toggle"]').trigger('click')
    await flushPromises()

    expect(mocks.setAIState).toHaveBeenCalledWith('conversation-1', false)
    expect(mocks.toastSuccess).not.toHaveBeenCalledWith(
      'AI replies resumed',
      expect.anything(),
    )
    expect(mocks.toastWarning).toHaveBeenCalledWith(
      'Conversation pause removed',
      expect.stringContaining('identity review'),
    )
  })

  it('follows late transcript reflow only while the reader remains at the bottom', async () => {
    setInbox()
    const view = await mountAndSelectConversation()
    const resizeObserver = mocks.resizeObservers[0]
    expect(resizeObserver).toBeDefined()

    const content = view.get('[data-testid="omnichannel-message-list"]').element
    expect(resizeObserver.observe).toHaveBeenCalledWith(content)
    const viewport = view.get('[data-testid="omnichannel-message-viewport"]')
      .element as HTMLElement
    let scrollHeight = 400
    Object.defineProperties(viewport, {
      scrollHeight: { configurable: true, get: () => scrollHeight },
      clientHeight: { configurable: true, value: 300 },
    })

    viewport.scrollTop = 100
    viewport.dispatchEvent(new Event('scroll'))
    scrollHeight = 600
    resizeObserver.callback([{
      target: content,
      contentRect: { height: 600 },
    } as ResizeObserverEntry], {} as ResizeObserver)
    await nextTick()
    await nextTick()
    expect(viewport.scrollTop).toBe(600)

    viewport.scrollTop = 50
    viewport.dispatchEvent(new Event('scroll'))
    scrollHeight = 800
    resizeObserver.callback([{
      target: content,
      contentRect: { height: 800 },
    } as ResizeObserverEntry], {} as ResizeObserver)
    await nextTick()
    await nextTick()
    expect(viewport.scrollTop).toBe(50)

    view.unmount()
    wrapper = null
    expect(resizeObserver.disconnect).toHaveBeenCalledTimes(1)
  })

  it('continues following when a queued bottom scroll arrives after the next reflow', async () => {
    setInbox()
    const view = await mountAndSelectConversation()
    const observer = mocks.resizeObservers[0]
    const content = view.get('[data-testid="omnichannel-message-list"]').element
    const viewport = view.get('[data-testid="omnichannel-message-viewport"]').element as HTMLElement
    const viewportHeight = 300
    let contentHeight = 400
    let top = 100
    Object.defineProperties(viewport, {
      clientHeight: { configurable: true, value: viewportHeight },
      scrollHeight: { configurable: true, get: () => contentHeight },
      scrollTop: {
        configurable: true,
        get: () => top,
        set: (requested: number) => {
          top = Math.max(0, Math.min(requested, contentHeight - viewportHeight))
        },
      },
    })
    const deliverResize = async () => {
      observer.callback([{
        target: content,
        contentRect: { height: contentHeight },
      } as ResizeObserverEntry], {} as ResizeObserver)
      await flushPromises()
    }

    viewport.dispatchEvent(new Event('scroll'))
    contentHeight = 600
    await deliverResize()
    expect(top).toBe(300)

    // The browser queues a scroll event for the write above. Narrowing can
    // rewrap the messages before that event and its ResizeObserver run.
    contentHeight = 900
    viewport.dispatchEvent(new Event('scroll'))
    await deliverResize()
    expect(top).toBe(600)

    viewport.scrollTop = 240
    viewport.dispatchEvent(new Event('scroll'))
    contentHeight = 1100
    await deliverResize()
    expect(top).toBe(240)
  })

  it('disconnects transcript observation when a refresh removes the selected conversation', async () => {
    vi.useFakeTimers()
    try {
      setInbox()
      const view = await mountAndSelectConversation()
      const resizeObserver = mocks.resizeObservers[0]
      expect(resizeObserver).toBeDefined()

      mocks.conversations.mockResolvedValue({
        data: { data: { conversations: [], total: 0 } },
      })
      inboxActivityHandler?.({ type: 'new_message' })
      await vi.advanceTimersByTimeAsync(300)
      await flushPromises()

      expect(resizeObserver.disconnect).toHaveBeenCalledTimes(1)
      expect(view.find('[data-testid="omnichannel-message-list"]').exists()).toBe(false)
    } finally {
      wrapper?.unmount()
      wrapper = null
      vi.useRealTimers()
    }
  })

  it('renders and scrolls an unread conversation before its cursor POST settles', async () => {
    const scrollHeight = vi
      .spyOn(HTMLElement.prototype, 'scrollHeight', 'get')
      .mockReturnValue(720)
    const pendingRead = deferred<unknown>()
    try {
      const { conversation } = setInbox({ unreadCount: 1 })
      const secondConversation = {
        ...conversation,
        id: 'conversation-2',
        contact_id: 'contact-2',
        external_conversation_id: 'external-conversation-2',
        unread_count: 0,
        contact: {
          ...conversation.contact,
          id: 'contact-2',
          profile_name: 'Customer Two',
        },
      }
      mocks.conversations.mockResolvedValue({
        data: {
          data: {
            conversations: [conversation, secondConversation],
            total: 2,
          },
        },
      })
      mocks.messages.mockImplementation((conversationId: string) => Promise.resolve({
        data: {
          data: conversationId === conversation.id
            ? {
                messages: [{
                  message: {
                    id: 'message-visible-before-read-response',
                    direction: 'incoming',
                    message_type: 'text',
                    content: 'Visible before the read POST returns',
                    status: 'received',
                    created_at: '2026-08-24T04:00:00Z',
                  },
                }],
                total: 1,
              }
            : { messages: [], total: 0 },
        },
      }))
      mocks.markRead.mockReturnValueOnce(pendingRead.promise)

      const view = await mountAndSelectConversation()

      expect(mocks.markRead).toHaveBeenCalledWith('conversation-1', {
        last_visible_message_id: 'message-visible-before-read-response',
      }, 'organization-1')
      expect(
        (view.get('[data-testid="omnichannel-message-viewport"]').element as HTMLElement)
          .scrollTop,
      ).toBe(720)
      expect(view.text()).toContain('Visible before the read POST returns')

      const secondConversationButton = view
        .findAll('button')
        .find(button => button.text().includes('Customer Two'))
      expect(secondConversationButton).toBeDefined()
      await secondConversationButton!.trigger('click')
      await flushPromises()
      mocks.refreshUnread.mockClear()

      pendingRead.resolve({ data: { data: { unread_count: 0 } } })
      await flushPromises()
      expect(mocks.refreshUnread).toHaveBeenCalledWith('organization-1', 'agent-1')
      expect(view.text()).not.toContain('Visible before the read POST returns')
    } finally {
      scrollHeight.mockRestore()
    }
  })

  it('does not acknowledge a transcript when the tab becomes hidden during its fetch', async () => {
    const visibility = vi
      .spyOn(document, 'visibilityState', 'get')
      .mockReturnValue('visible')
    const pendingMessages = deferred<unknown>()
    setInbox({ unreadCount: 1 })
    mocks.messages.mockReturnValueOnce(pendingMessages.promise)

    wrapper = mount(ChannelsView, {
      global: {
        stubs: {
          CustomerRevenueWorkspace: true,
          RouterLink: { template: '<a><slot /></a>' },
          Sheet: { template: '<div><slot /></div>' },
          SheetContent: { template: '<div><slot /></div>' },
          SheetDescription: true,
          SheetTitle: true,
        },
      },
    })
    await flushPromises()
    const conversationButton = wrapper
      .findAll('button')
      .find(button => button.text().includes('Customer One'))
    expect(conversationButton).toBeDefined()

    const selection = conversationButton!.trigger('click')
    await Promise.resolve()
    visibility.mockReturnValue('hidden')
    pendingMessages.resolve({
      data: {
        data: {
          messages: [{
            message: {
              id: 'message-loaded-after-hide',
              direction: 'incoming',
              message_type: 'text',
              content: 'Loaded after the tab was hidden',
              status: 'received',
              created_at: '2026-08-24T04:00:00Z',
            },
          }],
          total: 1,
        },
      },
    })
    await selection
    await flushPromises()

    expect(wrapper.text()).toContain('Loaded after the tab was hidden')
    expect(mocks.markRead).not.toHaveBeenCalled()
    expect(mocks.refreshUnread).not.toHaveBeenCalled()
  })

  it('clears the navbar unread marker after an unread conversation is opened', async () => {
    setInbox({ unreadCount: 1 })
    mocks.messages.mockResolvedValue({
      data: {
        data: {
          messages: [{
            message: {
              id: 'message-visible-on-open',
              direction: 'incoming',
              message_type: 'text',
              content: 'Visible unread message',
              status: 'received',
              created_at: '2026-08-24T04:00:00Z',
            },
          }],
          total: 1,
        },
      },
    })

    await mountAndSelectConversation()

    expect(mocks.markRead).toHaveBeenCalledTimes(1)
    expect(mocks.markRead).toHaveBeenCalledWith('conversation-1', {
      last_visible_message_id: 'message-visible-on-open',
    }, 'organization-1')
    expect(mocks.refreshUnread).toHaveBeenCalledWith('organization-1', 'agent-1')
  })

  it('keeps an unread conversation marked when updating its read cursor fails', async () => {
    setInbox({ unreadCount: 1 })
    mocks.messages.mockResolvedValue({
      data: {
        data: {
          messages: [{
            message: {
              id: 'message-visible-after-read-failure',
              direction: 'incoming',
              message_type: 'text',
              content: 'The message still loads',
              status: 'received',
              created_at: '2026-08-24T04:00:00Z',
            },
          }],
          total: 1,
        },
      },
    })
    mocks.markRead.mockRejectedValueOnce(new Error('read cursor unavailable'))

    const view = await mountAndSelectConversation()

    expect(view.text()).toContain('The message still loads')
    expect(mocks.refreshUnread).not.toHaveBeenCalled()
    expect(mocks.toastError).toHaveBeenCalledWith(
      'Read state could not be updated',
      'read cursor unavailable',
    )
  })

  it('lets a conversation reader acknowledge their own visible unread cursor', async () => {
    mocks.hasPermission.mockImplementation((_resource, action) => action === 'read')
    setInbox({ unreadCount: 1 })
    mocks.messages.mockResolvedValue({
      data: {
        data: {
          messages: [{
            message: {
              id: 'message-visible-to-reader',
              direction: 'incoming',
              message_type: 'text',
              content: 'Reader-visible message',
              status: 'received',
              created_at: '2026-08-24T04:00:00Z',
            },
          }],
          total: 1,
        },
      },
    })

    await mountAndSelectConversation()

    expect(mocks.markRead).toHaveBeenCalledWith('conversation-1', {
      last_visible_message_id: 'message-visible-to-reader',
    }, 'organization-1')
  })

  it('marks new activity in the open conversation read only while the tab is focused', async () => {
    vi.useFakeTimers()
    const hasFocus = vi.spyOn(document, 'hasFocus').mockReturnValue(true)

    try {
      const { selectedAccount, conversation } = setInbox()
      mocks.conversations
        .mockResolvedValueOnce({
          data: { data: { conversations: [conversation], total: 1 } },
        })
        .mockResolvedValueOnce({
          data: {
            data: {
              conversations: [{ ...conversation, unread_count: 1 }],
              total: 1,
            },
          },
        })
        .mockResolvedValueOnce({
          data: {
            data: {
              conversations: [{ ...conversation, unread_count: 1 }],
              total: 1,
            },
          },
        })
        .mockResolvedValueOnce({
          data: {
            data: {
              conversations: [{ ...conversation, unread_count: 1 }],
              total: 1,
            },
          },
        })
      mocks.accounts.mockResolvedValue({
        data: { data: { accounts: [selectedAccount] } },
      })
      mocks.messages
        .mockResolvedValueOnce({
          data: {
            data: {
              messages: [{
                message: {
                  id: 'message-initial-visible',
                  direction: 'incoming',
                  message_type: 'text',
                  content: 'Initial visible message',
                  status: 'received',
                  created_at: '2026-08-24T03:00:00Z',
                },
              }],
              total: 1,
            },
          },
        })
        .mockResolvedValueOnce({
          data: {
            data: {
              messages: [{
                message: {
                  id: 'message-live-visible',
                  direction: 'incoming',
                  message_type: 'text',
                  content: 'Live visible message',
                  status: 'received',
                  created_at: '2026-08-24T04:00:00Z',
                },
              }],
              total: 2,
            },
          },
        })
        .mockResolvedValueOnce({
          data: {
            data: {
              messages: [{
                message: {
                  id: 'message-live-unfocused',
                  direction: 'incoming',
                  message_type: 'text',
                  content: 'Live unfocused message',
                  status: 'received',
                  created_at: '2026-08-24T05:00:00Z',
                },
              }],
              total: 3,
            },
          },
        })
        .mockResolvedValueOnce({
          data: {
            data: {
              messages: [{
                message: {
                  id: 'message-live-unfocused',
                  direction: 'incoming',
                  message_type: 'text',
                  content: 'Live unfocused message',
                  status: 'received',
                  created_at: '2026-08-24T05:00:00Z',
                },
              }],
              total: 3,
            },
          },
        })

      await mountAndSelectConversation()
      mocks.markRead.mockClear()
      mocks.refreshUnread.mockClear()

      inboxActivityHandler?.({ type: 'new_message' })
      await vi.advanceTimersByTimeAsync(300)
      await flushPromises()

      expect(mocks.markRead).toHaveBeenCalledWith('conversation-1', {
        last_visible_message_id: 'message-live-visible',
      }, 'organization-1')
      expect(mocks.refreshUnread).toHaveBeenCalledWith('organization-1', 'agent-1')

      mocks.markRead.mockClear()
      mocks.refreshUnread.mockClear()
      hasFocus.mockReturnValue(false)
      inboxActivityHandler?.({ type: 'new_message' })
      await vi.advanceTimersByTimeAsync(300)
      await flushPromises()

      expect(mocks.markRead).not.toHaveBeenCalled()
      expect(mocks.refreshUnread).not.toHaveBeenCalled()

      hasFocus.mockReturnValue(true)
      window.dispatchEvent(new Event('focus'))
      await vi.advanceTimersByTimeAsync(0)
      await flushPromises()

      expect(mocks.markRead).toHaveBeenCalledWith('conversation-1', {
        last_visible_message_id: 'message-live-unfocused',
      }, 'organization-1')
      expect(mocks.refreshUnread).toHaveBeenCalledWith('organization-1', 'agent-1')
    } finally {
      wrapper?.unmount()
      wrapper = null
      hasFocus.mockRestore()
      vi.useRealTimers()
    }
  })

  it('applies delivery statuses locally without refetching unread state or transcripts', async () => {
    setInbox()
    mocks.messages.mockResolvedValue({
      data: {
        data: {
          messages: [{
            message: {
              id: 'message-status-local',
              direction: 'outgoing',
              message_type: 'text',
              content: 'Status-only message',
              status: 'sent',
              created_at: '2026-08-24T04:00:00Z',
            },
          }],
          total: 1,
        },
      },
    })
    const view = await mountAndSelectConversation()
    mocks.accounts.mockClear()
    mocks.conversations.mockClear()
    mocks.messages.mockClear()
    mocks.refreshUnread.mockClear()

    inboxActivityHandler?.({
      type: 'status_update',
      payload: { message_id: 'message-status-local', status: 'delivered' },
    })
    await nextTick()

    expect(view.text()).toContain('delivered')
    expect(mocks.accounts).not.toHaveBeenCalled()
    expect(mocks.conversations).not.toHaveBeenCalled()
    expect(mocks.messages).not.toHaveBeenCalled()
    expect(mocks.refreshUnread).not.toHaveBeenCalled()
  })

  describe('opening transcript', () => {
    const page = (content: string) => ({
      data: { data: { messages: [{ message: {
        id: 'from-phone', direction: 'incoming', message_type: 'text',
        content, status: 'received', created_at: '2026-12-15T03:45:00Z',
      } }], total: 1 } },
    })

    beforeEach(() => {
      vi.useFakeTimers()
      vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    })

    afterEach(() => {
      vi.useRealTimers()
    })

    async function overlap() {
      setInbox({ unreadCount: 1 })
      const opening = deferred<unknown>()
      mocks.messages.mockReturnValueOnce(opening.promise)
      const view = await mountAndSelectConversation()
      expect(view.find('[data-testid="omnichannel-message-viewport"]').exists()).toBe(false)
      mocks.messages.mockResolvedValueOnce(page('Arrived during opening'))
      inboxActivityHandler?.({ type: 'new_message' })
      await vi.advanceTimersByTimeAsync(300)
      await flushPromises()
      expect(mocks.messages).toHaveBeenCalledTimes(2)
      return { opening, view }
    }

    it('shows a completed live read before acknowledging its visible cursor', async () => {
      let visibleAtRead = false
      mocks.markRead.mockImplementationOnce(async () => {
        visibleAtRead = wrapper?.find('[data-testid="omnichannel-message-viewport"]').exists() === true
          && wrapper.get('[data-testid="omnichannel-message-viewport"]').text().includes('Arrived during opening')
        return { data: { data: { read_at: '2026-12-15T03:46:00Z' } } }
      })
      const { opening, view } = await overlap()
      const shown = view.find('[data-testid="omnichannel-message-viewport"]').exists()
      opening.resolve({ data: { data: { messages: [], total: 0 } } })
      await flushPromises()
      expect(shown).toBe(true)
      expect(visibleAtRead).toBe(true)
      expect(mocks.markRead).toHaveBeenCalledTimes(1)
      expect(mocks.markRead).toHaveBeenCalledWith('conversation-1', {
        last_visible_message_id: 'from-phone',
      }, 'organization-1')
    })

    it('does not erase a newly arrived message when the earlier empty response finishes last', async () => {
      const { opening, view } = await overlap()
      opening.resolve({ data: { data: { messages: [], total: 0 } } })
      await flushPromises()
      expect(view.get('[data-testid="omnichannel-message-viewport"]').text()).toContain('Arrived during opening')
    })

    it('keeps the edited text when the first response brings an older version of the same message', async () => {
      const { opening, view } = await overlap()
      opening.resolve(page('Superseded text'))
      await flushPromises()
      const transcript = view.get('[data-testid="omnichannel-message-viewport"]').text()
      expect(transcript).toContain('Arrived during opening')
      expect(transcript).not.toContain('Superseded text')
      expect(mocks.markRead).toHaveBeenCalledTimes(1)
    })

    it('does not report an obsolete opening error after the live read succeeded', async () => {
      const { opening, view } = await overlap()
      opening.resolve(Promise.reject(new Error('Late timeout')))
      await flushPromises()
      expect(view.get('[data-testid="omnichannel-message-viewport"]').text()).toContain('Arrived during opening')
      expect(mocks.toastError).not.toHaveBeenCalled()
    })

    async function delayedReadCount(beforeMessages: boolean) {
      const firstCursor = deferred<unknown>()
      mocks.markRead.mockReturnValueOnce(firstCursor.promise)
      const { opening, view } = await overlap()
      expect(mocks.markRead).toHaveBeenCalledTimes(1)

      // A distinct list snapshot represents the later server read.
      setInbox({ unreadCount: 1 })
      const later = page('A second message')
      later.data.data.messages[0]!.message.id = 'second-from-phone'
      later.data.data.messages[0]!.message.created_at = '2026-12-15T03:45:01Z'
      later.data.data.total = 2
      const transcript = deferred<unknown>()
      mocks.messages.mockReturnValueOnce(transcript.promise)
      inboxActivityHandler?.({ type: 'new_message' })
      await vi.advanceTimersByTimeAsync(300)
      await flushPromises()
      if (!beforeMessages) {
        transcript.resolve(later)
        await flushPromises()
      }
      expect(mocks.markRead).toHaveBeenCalledTimes(1)

      firstCursor.resolve({ data: { data: { unread_count: 0 } } })
      await flushPromises()
      if (beforeMessages) {
        transcript.resolve(later)
        await flushPromises()
      }
      await vi.advanceTimersByTimeAsync(32)
      await flushPromises()
      opening.resolve(page('Obsolete opening'))
      await flushPromises()

      expect(view.get('[data-testid="omnichannel-message-viewport"]').text()).toContain('A second message')
      expect(mocks.markRead).toHaveBeenCalledTimes(2)
      expect(mocks.markRead).toHaveBeenLastCalledWith('conversation-1', {
        last_visible_message_id: 'second-from-phone',
      }, 'organization-1')
      expect(view.text()).not.toContain('Obsolete opening')
    }

    it('acknowledges the newer message when a delayed zero count lands after its transcript', async () => {
      await delayedReadCount(false)
    })

    it('preserves unread activity when an older zero count arrives between list and transcript', async () => {
      await delayedReadCount(true)
    })

    it('rejects a superseded opening when two workspaces share a conversation ID', async () => {
      const { opening, view } = await overlap()
      expect(mocks.markRead).toHaveBeenCalledTimes(1)
      localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-2')
      mocks.organizationStore.selectedOrgId = 'organization-2'
      const second = setInbox({ unreadCount: 1 })
      second.conversation.contact.profile_name = 'Second workspace only'
      await nextTick()
      await flushPromises()

      const current = deferred<unknown>()
      mocks.messages.mockReturnValueOnce(current.promise)
      const button = view.findAll('button').find(b => b.text().includes('Second workspace only'))
      expect(button).toBeDefined()
      await button!.trigger('click')
      await flushPromises()
      opening.resolve(page('Old workspace answer'))
      await flushPromises()
      expect(view.find('[data-testid="omnichannel-message-viewport"]').exists()).toBe(false)
      expect(view.text()).not.toContain('Old workspace answer')
      expect(mocks.markRead).toHaveBeenCalledTimes(1)
      current.resolve(page('Second workspace transcript'))
      await flushPromises()
      expect(view.text()).toContain('Second workspace transcript')
      expect(mocks.markRead).toHaveBeenCalledTimes(2)
      expect(mocks.markRead).toHaveBeenLastCalledWith('conversation-1', {
        last_visible_message_id: 'from-phone',
      }, 'organization-2')
    })

    it('waits for focus before acknowledging the winning live transcript', async () => {
      vi.mocked(document.hasFocus).mockReturnValue(false)
      const { opening, view } = await overlap()
      expect(view.text()).toContain('Arrived during opening')
      expect(mocks.markRead).not.toHaveBeenCalled()
      opening.resolve(page('Obsolete opening'))
      await flushPromises()
      expect(mocks.markRead).not.toHaveBeenCalled()
      mocks.messages.mockResolvedValueOnce(page('Still current'))
      vi.mocked(document.hasFocus).mockReturnValue(true)
      window.dispatchEvent(new Event('focus'))
      await vi.advanceTimersByTimeAsync(1)
      await flushPromises()
      expect(mocks.markRead).toHaveBeenCalledTimes(1)
      expect(view.text()).toContain('Still current')
    })

    it('keeps one trailing read for activity arriving during an opening refresh', async () => {
      setInbox()
      const opening = deferred<unknown>()
      const live = deferred<unknown>()
      mocks.messages.mockReturnValueOnce(opening.promise).mockReturnValueOnce(live.promise)
      const view = await mountAndSelectConversation()
      inboxActivityHandler?.({ type: 'new_message' })
      await vi.advanceTimersByTimeAsync(300)
      await flushPromises()
      expect(mocks.messages).toHaveBeenCalledTimes(2)
      for (let i = 0; i < 6; i++) {
        inboxActivityHandler?.({ type: 'channel_sync' })
        await vi.advanceTimersByTimeAsync(100)
      }
      expect(mocks.messages).toHaveBeenCalledTimes(2)
      mocks.messages.mockResolvedValueOnce(page('Trailing read'))
      live.resolve(page('First live read'))
      await flushPromises()
      opening.resolve(page('Obsolete opening'))
      await vi.advanceTimersByTimeAsync(500)
      await flushPromises()
      expect(mocks.messages).toHaveBeenCalledTimes(3)
      expect(view.get('[data-testid="omnichannel-message-viewport"]').text()).toContain('Trailing read')
      expect(mocks.markRead).not.toHaveBeenCalled()
    })

    it('does not publish a non-WhatsApp opening after the shared workspace has changed', async () => {
      setInbox({ channel: 'instagram', selectedProvider: 'relay', unreadCount: 1 })
      const opening = deferred<unknown>()
      mocks.messages.mockReturnValueOnce(opening.promise)
      const view = await mountAndSelectConversation()
      expect(mocks.messages).toHaveBeenCalledTimes(1)
      const scope = mocks.messages.mock.calls[0]![2]
      // A second tab has already written the shared workspace. This tab has
      // not processed the corresponding storage event or Pinia update yet.
      localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-2')
      opening.resolve(page('Old workspace message'))
      await flushPromises()
      expect(view.text()).not.toContain('Old workspace message')
      expect(mocks.markRead).not.toHaveBeenCalled()
      expect(mocks.refreshUnread).not.toHaveBeenCalled()
      expect(typeof scope === 'string' ? scope : scope?.organizationId).toBe('organization-1')
    })

    it('drops a delayed older page after the workspace changes in another tab', async () => {
      setInbox({ channel: 'instagram', selectedProvider: 'relay' })
      const first = page('Current page')
      first.data.data.total = 2
      const older = deferred<unknown>()
      mocks.messages.mockResolvedValueOnce(first).mockReturnValueOnce(older.promise)
      const view = await mountAndSelectConversation()
      const more = view.findAll('button').find(button => button.text().includes('Load older messages'))
      expect(more).toBeDefined()
      await more!.trigger('click')
      await flushPromises()
      expect(mocks.messages).toHaveBeenCalledTimes(2)
      localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-2')
      const prior = page('Older workspace message')
      prior.data.data.messages[0]!.message.id = 'earlier'
      prior.data.data.messages[0]!.message.created_at = '2026-12-15T03:44:00Z'
      prior.data.data.total = 2
      older.resolve(prior)
      await flushPromises()
      expect(view.text()).not.toContain('Older workspace message')
      const scope = mocks.messages.mock.calls[1]![2]
      expect(typeof scope === 'string' ? scope : scope?.organizationId).toBe('organization-1')
    })

    it('keeps a confirmed local reply when the opening page predates it and the follow-up fails', async () => {
      const { conversation } = setInbox({ unreadCount: 1 })
      const account = savedPageResponse().data.data.accounts[1]!
      mocks.accounts.mockResolvedValue({ data: { data: { accounts: [{
        ...account, id: conversation.channel_account_id, status: 'active',
        config: { ...account.config, outbound_enabled: true }, capabilities: { text: true },
        last_error: '', meta_subscription_reconciliation_required: false,
      }] } } })
      mocks.conversations.mockResolvedValue({ data: { data: {
        conversations: [{ ...conversation, channel: 'messenger' }], total: 1,
      } } })
      const opening = deferred<unknown>()
      mocks.messages.mockReturnValueOnce(opening.promise)
        .mockRejectedValueOnce(new Error('Post-send refresh unavailable'))
      const original = page('Before opening')
      const reply = { message: {
        id: 'staff-reply', direction: 'outgoing', message_type: 'text',
        content: 'Sent while opening', status: 'sent', created_at: '2026-12-15T03:47:00Z',
      } }
      mocks.sendChannelMessage.mockResolvedValueOnce({ data: { data: reply } })

      try {
        const view = await mountAndSelectConversation()
        const rendered = () => view.findAll('[data-testid="omnichannel-message"]')
          .map(row => row.attributes('data-message-id'))
        expect(view.find('[data-testid="omnichannel-message-viewport"]').exists()).toBe(false)
        const composer = view.get('[data-testid="omnichannel-reply-composer"]')
        expect(composer.attributes('disabled')).toBeUndefined()
        await composer.setValue(reply.message.content)
        await view.get('[data-testid="omnichannel-send-reply"]').trigger('click')
        await flushPromises()
        expect(mocks.sendChannelMessage).toHaveBeenCalledExactlyOnceWith('conversation-1', expect.objectContaining({
          parts: [{ type: 'text', text: reply.message.content }],
        }))
        await vi.advanceTimersByTimeAsync(1)
        await flushPromises()
        expect(mocks.messages).toHaveBeenCalledTimes(2)
        expect(mocks.markRead).not.toHaveBeenCalled()

        opening.resolve(original)
        await flushPromises()
        expect(rendered()).toEqual(['from-phone', 'staff-reply'])
        await view.get('[data-testid="omnichannel-message-viewport"]').trigger('scroll')
        await vi.advanceTimersByTimeAsync(32)
        await flushPromises()
        expect(mocks.markRead).not.toHaveBeenCalled()

        // A successful transcript read fills the gap and includes the reply exactly once.
        const incoming = { message: {
          ...original.data.data.messages[0]!.message, id: 'during-open',
          content: 'Between requests', created_at: '2026-12-15T03:46:00Z',
        } }
        mocks.messages.mockResolvedValueOnce({ data: { data: {
          messages: [reply, incoming, ...original.data.data.messages], total: 3,
        } } })
        window.dispatchEvent(new Event('focus'))
        await vi.advanceTimersByTimeAsync(1)
        await flushPromises()
        expect(rendered()).toEqual(['from-phone', 'during-open', 'staff-reply'])
        expect(mocks.markRead).toHaveBeenCalledExactlyOnceWith('conversation-1', {
          last_visible_message_id: 'staff-reply',
        }, 'organization-1')
      } finally {
        mocks.accounts.mockReset()
        mocks.messages.mockReset()
        mocks.sendChannelMessage.mockReset()
      }
    })

    it('accepts the first response when the newer refresh failed', async () => {
      setInbox()
      const opening = deferred<unknown>()
      mocks.messages.mockReturnValueOnce(opening.promise)
      const view = await mountAndSelectConversation()
      mocks.messages.mockRejectedValueOnce(new Error('Sync failed'))
      inboxActivityHandler?.({ type: 'new_message' })
      await vi.advanceTimersByTimeAsync(300)
      await flushPromises()
      opening.resolve(page('Original conversation'))
      await flushPromises()
      expect(view.get('[data-testid="omnichannel-message-viewport"]').text()).toContain('Original conversation')
    })
  })

  describe('Messenger history gap', () => {
    const uid = (n: number) => '00000000-0000-4000-8000-' + String(n).padStart(12, '0')
    const ids = (first: number, last: number) =>
      Array.from({ length: last - first + 1 }, (_, index) => uid(first + index))
    // The API counts the whole conversation, then applies the exclusive before cursor.
    function transcript(last: number, total: number) {
      const messages = Array.from({ length: Math.min(100, last) }, (_, index) => {
        const n = last - index
        const timestamp = new Date(Date.UTC(2026, 11, 15, 4, 0, n)).toISOString()
        return { message: {
          id: uid(n), content: 'Page arrival ' + n, status: 'received',
          direction: 'incoming', message_type: 'text', ingested_at: timestamp, created_at: timestamp,
        } }
      })
      return { data: { data: { messages, total } } }
    }
    const rendered = () => wrapper!.findAll('[data-testid="omnichannel-message"]')
      .map(row => row.attributes('data-message-id'))

    beforeEach(() => {
      vi.useFakeTimers()
      vi.spyOn(document, 'hasFocus').mockReturnValue(true)
      mocks.messages.mockReset()
    })

    afterEach(() => {
      mocks.messages.mockReset()
      mocks.markRead.mockReset()
      vi.useRealTimers()
    })

    async function focusInbox() {
      window.dispatchEvent(new Event('focus'))
      await vi.advanceTimersByTimeAsync(1)
      await flushPromises()
    }

    async function missArrivals(initial: number, count: number, mode: 'hold' | 'fail' | 'repeat' | 'normal') {
      const { conversation } = setInbox()
      const account = {
        ...savedPageResponse().data.data.accounts[1],
        id: conversation.channel_account_id,
        last_error: '', meta_subscription_reconciliation_required: false,
      }
      const last = initial + count
      const wait = deferred<unknown>()
      const atReceipt: Array<Array<string | undefined>> = []
      const cursors: Array<string | null> = []
      mocks.accounts.mockResolvedValue({ data: { data: { accounts: [account] } } })
      const list = (unread: number) => ({ data: { data: {
        conversations: [{ ...conversation, channel: 'messenger', unread_count: unread }], total: 1,
      } } })
      mocks.conversations.mockResolvedValue(list(0))
      mocks.messages.mockResolvedValue(transcript(initial, initial))
      mocks.markRead.mockImplementation(async () => {
        atReceipt.push(rendered())
        return { data: { data: { unread_count: 0 } } }
      })
      const view = await mountAndSelectConversation()
      expect(rendered()).toEqual(ids(Math.max(1, initial - 99), initial))
      expect(mocks.markRead).not.toHaveBeenCalled()

      mocks.conversations.mockResolvedValue(list(count))
      let firstCursor = true
      mocks.messages.mockClear().mockImplementation(async (_id: string, query: { before?: string }) => {
        const before = query.before ?? null
        cursors.push(before)
        // Even a broken implementation cannot spin forever against a repeating page.
        if (cursors.length > 8) throw new Error('Unbounded history requests')
        if (!before) return transcript(last, last)
        if (mode === 'repeat') return transcript(last, last)
        if (firstCursor) {
          firstCursor = false
          if (mode === 'hold') return wait.promise
          if (mode === 'fail') throw new Error('History page unavailable')
        }
        const n = Number(before.slice(-12))
        if (!Number.isSafeInteger(n) || n <= 0 || before !== uid(n)) throw new Error('Invalid message cursor')
        return transcript(n - 1, last)
      })
      await focusInbox()
      return {
        view, cursors, atReceipt,
        release: async () => {
          wait.resolve(transcript(last - 100, last))
          await flushPromises()
        },
      }
    }

    function expectAcknowledged(last: number) {
      expect(mocks.markRead).toHaveBeenCalledTimes(1)
      expect(mocks.markRead).toHaveBeenCalledWith(
        'conversation-1', { last_visible_message_id: uid(last) }, 'organization-1',
      )
    }

    it('reads every missing page and renders the full interval before acknowledging the newest arrival', async () => {
      const { cursors, atReceipt, release } = await missArrivals(1, 201, 'hold')
      expect(cursors).toEqual([null, uid(103)])
      expect(mocks.markRead).not.toHaveBeenCalled()
      await release()
      expect(cursors).toEqual([null, uid(103), uid(3)])
      for (const [conversationId, query, workspace] of mocks.messages.mock.calls) {
        expect([conversationId, query.limit, workspace]).toEqual(['conversation-1', 100, 'organization-1'])
      }
      expect(rendered()).toEqual(ids(1, 202))
      expect(atReceipt).toEqual([ids(1, 202)])
      expectAcknowledged(202)
    })

    it('stops at the first overlap and keeps manual paging anchored to the oldest loaded message', async () => {
      const { view, cursors } = await missArrivals(250, 101, 'normal')
      expect(cursors).toEqual([null, uid(252)])
      expect(rendered()).toEqual(ids(151, 351))
      expectAcknowledged(351)
      const more = view.findAll('button').find(button => button.text().includes('Load older messages'))
      expect(more).toBeDefined()
      await more!.trigger('click')
      await flushPromises()
      expect(cursors).toEqual([null, uid(252), uid(151)])
      expect(rendered()).toEqual(ids(51, 351))
      expectAcknowledged(351)
    })

    it('drops a pending history page when another workspace uses the same conversation ID', async () => {
      const { view, cursors, release } = await missArrivals(1, 201, 'hold')
      expect(cursors).toEqual([null, uid(103)])
      localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-2')
      mocks.organizationStore.selectedOrgId = 'organization-2'
      const next = setInbox()
      next.conversation.contact.profile_name = 'Other workspace contact'
      await nextTick()
      await release()
      expect(mocks.messages).toHaveBeenCalledTimes(2)
      expect(mocks.markRead).not.toHaveBeenCalled()
      expect(view.text()).not.toContain('Page arrival')
      expect(view.text()).toContain('Other workspace contact')
    })

    it('stops fetching before the local tab receives a shared workspace change', async () => {
      const { cursors, release } = await missArrivals(1, 201, 'hold')
      expect(cursors).toEqual([null, uid(103)])
      const beforeSwitch = rendered()
      localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-2')
      await release()
      expect(cursors).toEqual([null, uid(103)])
      expect(rendered()).toEqual(beforeSwitch)
      expect(mocks.markRead).not.toHaveBeenCalled()
    })

    it('preserves unread activity through a failed page and repairs the gap on a later focus', async () => {
      const { cursors, atReceipt, view } = await missArrivals(1, 101, 'fail')
      expect(cursors).toEqual([null, uid(3)])
      expect(mocks.markRead).not.toHaveBeenCalled()
      await view.get('[data-testid="omnichannel-message-viewport"]').trigger('scroll')
      await vi.advanceTimersByTimeAsync(32)
      await flushPromises()
      expect(mocks.markRead).not.toHaveBeenCalled()
      await focusInbox()
      expect(cursors.filter(cursor => cursor === uid(3))).toHaveLength(2)
      expect(rendered()).toEqual(ids(1, 102))
      expect(atReceipt).toEqual([ids(1, 102)])
      expectAcknowledged(102)
    })

    it('keeps a local Messenger reply from acknowledging a missing arrival during history catch-up', async () => {
      const page = savedPageResponse().data.data.accounts[1]!
      const active = { data: { data: { accounts: [{
        ...page, id: 'channel-account-selected', status: 'active',
        config: { ...page.config, outbound_enabled: true }, capabilities: { text: true },
        last_error: '', meta_subscription_reconciliation_required: false,
      }] } } }
      // The opening and focus reads must both allow the normal Messenger composer.
      mocks.accounts.mockResolvedValueOnce(active).mockResolvedValueOnce(active)
      try {
        const { view, cursors, release, atReceipt } = await missArrivals(1, 201, 'hold')
        expect(cursors).toEqual([null, uid(103)])
        mocks.accounts.mockResolvedValue(active)

        // The first refresh has fetched through 202. The next incoming row (203)
        // is still missing when the server returns the staff member's reply (204).
        const current = transcript(204, 204)
        const reply = { message: {
          ...current.data.data.messages[0]!.message,
          direction: 'outgoing', status: 'sent', content: 'Staff reply during catch-up',
        } }
        current.data.data.messages[0] = reply
        mocks.sendChannelMessage.mockResolvedValueOnce({ data: { data: reply } })
        const fresh = deferred<unknown>()
        // Finish the previous interval before 3, then hold the scheduled send refresh.
        mocks.messages.mockResolvedValueOnce(transcript(2, 202)).mockReturnValueOnce(fresh.promise)
        const composer = view.get('[data-testid="omnichannel-reply-composer"]')
        expect(composer.attributes('disabled')).toBeUndefined()
        await composer.setValue(reply.message.content)
        await view.get('[data-testid="omnichannel-send-reply"]').trigger('click')
        await flushPromises()
        expect(mocks.sendChannelMessage).toHaveBeenCalledExactlyOnceWith('conversation-1', expect.objectContaining({
          parts: [{ type: 'text', text: reply.message.content }],
        }))
        expect(rendered()).toContain(uid(204))
        await vi.advanceTimersByTimeAsync(1)
        await flushPromises()
        expect(mocks.messages).toHaveBeenCalledTimes(2)
        expect(mocks.markRead).not.toHaveBeenCalled()

        await release()
        expect(mocks.messages).toHaveBeenNthCalledWith(
          3, 'conversation-1', { before: uid(3), limit: 100 }, 'organization-1',
        )
        expect(mocks.messages).toHaveBeenNthCalledWith(
          4, 'conversation-1', { limit: 100 }, 'organization-1',
        )
        expect(rendered()).toEqual([...ids(1, 202), uid(204)])
        await view.get('[data-testid="omnichannel-message-viewport"]').trigger('scroll')
        await vi.advanceTimersByTimeAsync(32)
        await flushPromises()
        expect(mocks.markRead).not.toHaveBeenCalled()

        fresh.resolve(current)
        await flushPromises()
        expect(rendered()).toEqual(ids(1, 204))
        expect(atReceipt).toEqual([ids(1, 204)])
        expectAcknowledged(204)
      } finally {
        mocks.accounts.mockReset()
        mocks.sendChannelMessage.mockReset()
      }
    })

    it('rejects a repeated page without another request or a read receipt', async () => {
      const { cursors, view } = await missArrivals(1, 101, 'repeat')
      expect(cursors).toEqual([null, uid(3)])
      await view.get('[data-testid="omnichannel-message-viewport"]').trigger('scroll')
      await vi.advanceTimersByTimeAsync(350)
      await flushPromises()
      expect(cursors).toEqual([null, uid(3)])
      expect(mocks.markRead).not.toHaveBeenCalled()
      expect(new Set(rendered()).size).toBe(rendered().length)
    })
  })

  it('refreshes the open Messenger chat during sustained workspace activity', async () => {
    vi.useFakeTimers()
    try {
      const { conversation } = setInbox()
      const account = {
        ...savedPageResponse().data.data.accounts[1],
        id: conversation.channel_account_id,
        last_error: '', meta_subscription_reconciliation_required: false,
      }
      mocks.accounts.mockResolvedValue({ data: { data: { accounts: [account] } } })
      mocks.conversations.mockResolvedValue({
        data: { data: { conversations: [{ ...conversation, channel: 'messenger' }], total: 1 } },
      })
      const view = await mountAndSelectConversation()
      mocks.messages.mockClear()
      mocks.messages.mockResolvedValue({
        data: { data: { messages: [{ message: {
          id: 'page-burst', direction: 'incoming', message_type: 'text',
          content: 'Page message during the burst', status: 'received',
          created_at: '2026-12-15T02:00:00Z',
        } }], total: 1 } },
      })

      for (let i = 0; i < 3; i++) {
        inboxActivityHandler?.({ type: 'channel_sync' })
        await vi.advanceTimersByTimeAsync(100)
      }
      await flushPromises()
      const transcript = view.get('[data-testid="omnichannel-message-viewport"]')
      expect(transcript.text()).toContain('Page message during the burst')
      expect(mocks.messages).toHaveBeenCalledTimes(1)

      for (let i = 0; i < 6; i++) {
        inboxActivityHandler?.({ type: 'new_message', payload: { direction: 'incoming' } })
        await vi.advanceTimersByTimeAsync(100)
      }
      await vi.advanceTimersByTimeAsync(300)
      await flushPromises()
      expect(mocks.messages).toHaveBeenCalledTimes(3)
      expect(transcript.text().match(/Page message during the burst/g)).toHaveLength(1)
    } finally {
      wrapper?.unmount()
      wrapper = null
      vi.useRealTimers()
    }
  })

  it('does not postpone an immediate focus catch-up when another sync arrives', async () => {
    vi.useFakeTimers()
    try {
      setInbox()
      await mountAndSelectConversation()
      mocks.messages.mockClear()
      inboxActivityHandler?.({ type: 'new_message' })
      await vi.advanceTimersByTimeAsync(100)
      window.dispatchEvent(new Event('focus'))
      inboxActivityHandler?.({ type: 'channel_sync' })
      await vi.advanceTimersByTimeAsync(0)
      await flushPromises()
      expect(mocks.messages).toHaveBeenCalledTimes(1)
      await vi.advanceTimersByTimeAsync(300)
      expect(mocks.messages).toHaveBeenCalledTimes(1)
    } finally {
      wrapper?.unmount()
      wrapper = null
      vi.useRealTimers()
    }
  })

  it('coalesces an unexpired sync into the trailing read after a slow transcript', async () => {
    vi.useFakeTimers()
    try {
      setInbox()
      const view = await mountAndSelectConversation()
      const first = deferred<unknown>()
      const second = deferred<unknown>()
      mocks.accounts.mockClear()
      mocks.conversations.mockClear()
      mocks.messages.mockClear().mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise)

      inboxActivityHandler?.({ type: 'new_message' })
      await vi.advanceTimersByTimeAsync(300)
      await flushPromises()
      inboxActivityHandler?.({ type: 'channel_sync' })
      await vi.advanceTimersByTimeAsync(350)
      // One sync is now queued. The next event starts a second timer.
      inboxActivityHandler?.({ type: 'channel_sync' })
      await vi.advanceTimersByTimeAsync(50)
      first.resolve({ data: { data: { messages: [], total: 0 } } })
      await flushPromises()
      expect(mocks.messages).toHaveBeenCalledTimes(2)
      // The trailing request covers both events and outlasts the old timer.
      await vi.advanceTimersByTimeAsync(660)
      second.resolve({
        data: { data: { messages: [{ message: {
          id: 'latest-before-read', direction: 'incoming', message_type: 'text',
          content: 'Already in this response', status: 'received',
          created_at: '2026-12-15T03:00:00Z',
        } }], total: 1 } },
      })
      await flushPromises()
      await vi.advanceTimersByTimeAsync(600)
      expect(view.get('[data-testid="omnichannel-message-viewport"]').text())
        .toContain('Already in this response')
      expect(mocks.accounts).toHaveBeenCalledTimes(2)
      expect(mocks.conversations).toHaveBeenCalledTimes(2)
      expect(mocks.messages).toHaveBeenCalledTimes(2)
    } finally {
      wrapper?.unmount()
      wrapper = null
      vi.useRealTimers()
    }
  })

  it('coalesces a pending event into manual refresh without swallowing the next event', async () => {
    vi.useFakeTimers()
    try {
      setInbox()
      const view = await mountAndSelectConversation()
      mocks.accounts.mockClear()
      mocks.conversations.mockClear()
      mocks.messages.mockClear()
      inboxActivityHandler?.({ type: 'channel_sync' })
      await vi.advanceTimersByTimeAsync(100)
      await view.get('[aria-label="Refresh omnichannel inbox"]').trigger('click')
      await flushPromises()
      expect(mocks.messages).toHaveBeenCalledTimes(1)
      await vi.advanceTimersByTimeAsync(350)
      expect(mocks.accounts).toHaveBeenCalledTimes(1)
      expect(mocks.conversations).toHaveBeenCalledTimes(1)
      expect(mocks.messages).toHaveBeenCalledTimes(1)

      const next = deferred<unknown>()
      mocks.messages.mockReturnValueOnce(next.promise)
      inboxActivityHandler?.({ type: 'channel_sync' })
      await view.get('[aria-label="Refresh omnichannel inbox"]').trigger('click')
      await flushPromises()
      inboxActivityHandler?.({ type: 'new_message' })
      await vi.advanceTimersByTimeAsync(350)
      expect(mocks.messages).toHaveBeenCalledTimes(2)
      next.resolve({ data: { data: { messages: [], total: 0 } } })
      await flushPromises()
      await vi.advanceTimersByTimeAsync(600)
      expect(mocks.accounts).toHaveBeenCalledTimes(3)
      expect(mocks.conversations).toHaveBeenCalledTimes(3)
      expect(mocks.messages).toHaveBeenCalledTimes(3)
    } finally {
      wrapper?.unmount()
      wrapper = null
      vi.useRealTimers()
    }
  })

  it('allows one catch-up for a covered event on failure and none after a workspace change', async () => {
    vi.useFakeTimers()
    try {
      setInbox()
      const view = await mountAndSelectConversation()
      const refresh = () => view.get('[aria-label="Refresh omnichannel inbox"]').trigger('click')
      mocks.accounts.mockClear().mockRejectedValueOnce(new Error('Account read unavailable'))
        .mockRejectedValueOnce(new Error('Still unavailable'))
      mocks.conversations.mockClear()
      mocks.messages.mockClear()
      inboxActivityHandler?.({ type: 'channel_sync' })
      await refresh()
      await flushPromises()
      await vi.advanceTimersByTimeAsync(1200)
      await flushPromises()
      expect(mocks.accounts).toHaveBeenCalledTimes(2)
      expect(mocks.conversations).toHaveBeenCalledTimes(2)
      expect(mocks.messages).not.toHaveBeenCalled()

      const pending = deferred<unknown>()
      mocks.accounts.mockReturnValueOnce(pending.promise)
      inboxActivityHandler?.({ type: 'channel_sync' })
      await refresh()
      await flushPromises()
      expect(mocks.accounts).toHaveBeenCalledTimes(3)
      mocks.organizationStore.selectedOrgId = 'organization-2'
      localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-2')
      const next = setInbox()
      next.conversation.contact.profile_name = 'Second workspace contact'
      await nextTick()
      pending.resolve(Promise.reject(new Error('Former workspace unavailable')))
      await flushPromises()
      const afterSwitch = mocks.accounts.mock.calls.length
      expect(afterSwitch).toBe(4)
      expect(view.text()).toContain('Second workspace contact')
      await vi.advanceTimersByTimeAsync(1200)
      await flushPromises()
      expect(mocks.accounts).toHaveBeenCalledTimes(afterSwitch)
      expect(mocks.messages).not.toHaveBeenCalled()
      expect(view.text()).not.toContain('Customer One')
    } finally {
      wrapper?.unmount()
      wrapper = null
      vi.useRealTimers()
    }
  })

  it('keeps the pending transcript sync when loading a list page', async () => {
    vi.useFakeTimers()
    try {
      const { conversation } = setInbox()
      const first = { data: { data: { conversations: [conversation], total: 2 } } }
      mocks.conversations.mockResolvedValue(first)
      const view = await mountAndSelectConversation()
      mocks.conversations.mockClear().mockResolvedValueOnce({
        data: { data: { conversations: [{ ...conversation, id: 'next' }], total: 2 } },
      })
      mocks.messages.mockClear()
      inboxActivityHandler?.({ type: 'channel_sync' })
      await vi.advanceTimersByTimeAsync(100)
      await view.findAll('button').find(b => b.text().includes('Load more conversations'))!.trigger('click')
      await flushPromises()
      expect(mocks.messages).not.toHaveBeenCalled()
      await vi.advanceTimersByTimeAsync(500)
      await flushPromises()
      expect(mocks.conversations.mock.calls.map(([params]) => params.page)).toEqual([2, 1])
      expect(mocks.messages).toHaveBeenCalledTimes(1)
    } finally {
      wrapper?.unmount()
      wrapper = null
      vi.useRealTimers()
    }
  })

  async function exerciseSlowInboxReceipt(channel: 'whatsapp' | 'messenger', mode: 'live' | 'manual' | 'blur' | 'retry' | 'switch') {
    vi.useFakeTimers()
    const pending = deferred<unknown>()
    const focus = vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    try {
      const { conversation } = setInbox()
      if (channel === 'messenger') {
        const page = {
          ...savedPageResponse().data.data.accounts[1],
          id: conversation.channel_account_id,
          last_error: '', meta_subscription_reconciliation_required: false,
        }
        mocks.accounts.mockResolvedValue({ data: { data: { accounts: [page] } } })
      }
      function publish(count: number) {
        mocks.conversations.mockResolvedValue({
          data: { data: { conversations: [{ ...conversation, channel, unread_count: count }], total: 1 } },
        })
        const messages = Array.from({ length: count }, (_, index) => ({ message: {
          id: 'arrival-' + (index + 1), direction: 'incoming', message_type: 'text',
          content: 'Live arrival ' + (index + 1), status: 'received',
          created_at: '2026-12-16T03:00:0' + index + 'Z',
        } }))
        mocks.messages.mockResolvedValue({ data: { data: { messages, total: count } } })
      }
      publish(0)
      const view = await mountAndSelectConversation()
      const transcript = view.get('[data-testid="omnichannel-message-viewport"]')
      const refresh = () => view.get('[aria-label="Refresh omnichannel inbox"]').trigger('click')
      mocks.messages.mockClear()
      expect(mocks.markRead).not.toHaveBeenCalled()
      mocks.markRead.mockReturnValueOnce(pending.promise)
      publish(1)
      inboxActivityHandler?.({ type: 'channel_sync' })
      if (mode === 'live' || mode === 'blur') await vi.advanceTimersByTimeAsync(300)
      else await refresh()
      await flushPromises()
      expect(transcript.text()).toContain('Live arrival 1')
      expect(mocks.markRead).toHaveBeenCalledTimes(1)
      expect(mocks.markRead).toHaveBeenLastCalledWith('conversation-1', {
        last_visible_message_id: 'arrival-1',
      }, 'organization-1')

      if (mode === 'switch') {
        mocks.organizationStore.selectedOrgId = 'organization-2'
        localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-2')
        setInbox()
        await flushPromises()
        pending.resolve(Promise.reject(new Error('Previous workspace')))
        await flushPromises()
        await vi.advanceTimersByTimeAsync(900)
        expect(view.text()).not.toContain('Live arrival 1')
        expect(mocks.markRead).toHaveBeenCalledTimes(1)
        expect(mocks.messages).toHaveBeenCalledTimes(1)
      } else if (mode === 'retry') {
        mocks.markRead.mockRejectedValueOnce(new Error('Still unavailable'))
        pending.resolve(Promise.reject(new Error('Read receipt unavailable')))
        await flushPromises()
        await vi.advanceTimersByTimeAsync(1200)
        await flushPromises()
        expect(mocks.messages).toHaveBeenCalledTimes(2)
        expect(mocks.markRead).toHaveBeenCalledTimes(2)
      } else {
        publish(2)
        if (mode === 'manual') await refresh()
        else {
          inboxActivityHandler?.({ type: 'new_message' })
          await vi.advanceTimersByTimeAsync(300)
        }
        await flushPromises()
        // The user sees the next message before the first read request finishes.
        expect(transcript.text()).toContain('Live arrival 2')
        expect(mocks.markRead).toHaveBeenCalledTimes(1)
        if (mode === 'blur') focus.mockReturnValue(false)
        pending.resolve(channel === 'messenger' || mode === 'manual'
          ? Promise.reject(new Error('Receipt timed out'))
          : { data: { data: { unread_count: 0 } } })
        await flushPromises()
        await vi.advanceTimersByTimeAsync(900)
        await flushPromises()
        expect(transcript.text()).toContain('Live arrival 1')
        expect(transcript.text()).toContain('Live arrival 2')
        expect(mocks.messages).toHaveBeenCalledTimes(2)
        expect(mocks.markRead).toHaveBeenCalledTimes(mode === 'blur' ? 1 : 2)
        if (mode !== 'blur') {
          expect(mocks.markRead).toHaveBeenLastCalledWith('conversation-1', {
            last_visible_message_id: 'arrival-2',
          }, 'organization-1')
        }
      }
      expect(mocks.toastError).not.toHaveBeenCalled()
    } finally {
      wrapper?.unmount()
      wrapper = null
      pending.resolve(undefined)
      await flushPromises()
      focus.mockRestore()
      vi.useRealTimers()
    }
  }

  it('shows the next WhatsApp arrival while the previous receipt is pending', async () => {
    await exerciseSlowInboxReceipt('whatsapp', 'live')
  })

  it('shows the next Messenger arrival before an earlier receipt timeout', async () => {
    await exerciseSlowInboxReceipt('messenger', 'live')
  })

  it('allows manual refresh during a held receipt without an extra catch-up on failure', async () => {
    await exerciseSlowInboxReceipt('whatsapp', 'manual')
  })

  it('shows the second arrival but defers its receipt when the tab loses focus', async () => {
    await exerciseSlowInboxReceipt('whatsapp', 'blur')
  })

  it('keeps one recovery read after a covered event and a failed receipt', async () => {
    await exerciseSlowInboxReceipt('whatsapp', 'retry')
  })

  it('does not re-read an old conversation after a workspace switch and a failed receipt', async () => {
    await exerciseSlowInboxReceipt('whatsapp', 'switch')
  })

  type ReceiptSwitch = 'rapid' | 'badge' | 'newer' | 'shared' | 'frame' | 'hidden' | 'workspace'

  async function switchDuringReceipt(mode: ReceiptSwitch) {
    vi.useFakeTimers()
    const first = deferred<unknown>()
    vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
    try {
      const { conversation, selectedAccount } = setInbox()
      const page = {
        ...savedPageResponse().data.data.accounts[1], id: 'review-page',
        last_error: '', meta_subscription_reconciliation_required: false,
      }
      const other = { ...selectedAccount, id: 'other-phone', name: 'Other phone' }
      mocks.accounts.mockResolvedValue({ data: { data: { accounts: [selectedAccount, page, other] } } })
      function publish(count: number) {
        const rows = [selectedAccount, page, other].map((account, index) => ({
          ...conversation,
          id: 'conversation-' + (index + 1),
          channel: account.channel, channel_account_id: account.id,
          unread_count: index === 0 ? count : Number(mode === 'rapid'),
          contact_id: 'contact-' + (index + 1),
          contact: { ...conversation.contact, id: 'contact-' + (index + 1), profile_name: 'Reader ' + (index + 1) },
        }))
        mocks.conversations.mockResolvedValue({ data: { data: { conversations: rows, total: rows.length } } })
        mocks.messages.mockImplementation((id: string) => {
          const length = id === conversation.id ? count : 1
          const messages = Array.from({ length }, (_, i) => ({ message: {
            id: id + '-item-' + (i + 1), direction: 'incoming', message_type: 'text',
            content: 'Visible ' + id + ' item ' + (i + 1), status: 'received',
            created_at: '2026-12-16T04:00:0' + i + 'Z',
          } }))
          return Promise.resolve({ data: { data: { messages, total: length } } })
        })
      }
      publish(0)
      const view = await mountAndSelectConversation()
      const row = (n: number) => view.get('[data-testid="omnichannel-conversation"][data-conversation-id="conversation-' + n + '"]')
      const badge = (n: number) => row(1).findAll('span').some(s => s.text() === String(n))
      const open = async (n: number) => {
        await row(n).trigger('click')
        await flushPromises()
        expect(view.get('[data-testid="omnichannel-message-viewport"]').text()).toContain('Visible conversation-' + n)
      }
      const arrival = async (count: number) => {
        publish(count)
        inboxActivityHandler?.({ type: 'new_message' })
        await vi.advanceTimersByTimeAsync(300)
        await flushPromises()
      }
      const read = { data: { data: { unread_count: 0 } } }
      mocks.markRead.mockReturnValueOnce(first.promise).mockResolvedValue(read)
      await arrival(1)
      expect(badge(1)).toBe(true)
      expect(mocks.markRead).toHaveBeenCalledExactlyOnceWith('conversation-1', {
        last_visible_message_id: 'conversation-1-item-1',
      }, 'organization-1')
      if (mode === 'rapid' || mode === 'badge' || mode === 'newer') {
        await open(2)
        if (mode === 'rapid') await open(3)
        if (mode === 'newer') await arrival(2)
        first.resolve(read)
        await flushPromises()
        await vi.advanceTimersByTimeAsync(50)
        if (mode === 'rapid') {
          expect(mocks.markRead.mock.calls).toEqual([1, 2, 3].map(n => [
            'conversation-' + n, { last_visible_message_id: 'conversation-' + n + '-item-1' }, 'organization-1',
          ]))
        } else {
          expect(badge(1)).toBe(false)
          if (mode === 'newer') expect(badge(2)).toBe(true)
          expect(mocks.markRead).toHaveBeenCalledTimes(1)
        }
      } else {
        if (mode !== 'shared') await arrival(2)
        expect(mocks.markRead).toHaveBeenCalledTimes(1)
        if (mode === 'hidden') visibility.mockReturnValue('hidden')
        if (mode === 'workspace' || mode === 'shared') localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-2')
        if (mode === 'workspace') {
          mocks.organizationStore.selectedOrgId = 'organization-2'
          setInbox()
          await flushPromises()
        }
        first.resolve(read)
        await flushPromises()
        // The other tab can change storage after the cursor settles but before the next frame.
        if (mode === 'frame') localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, 'organization-2')
        await vi.advanceTimersByTimeAsync(50)
        await flushPromises()
        expect(mocks.markRead).toHaveBeenCalledTimes(1)
        if (mode === 'hidden') {
          visibility.mockReturnValue('visible')
          document.dispatchEvent(new Event('visibilitychange'))
          await vi.advanceTimersByTimeAsync(1)
          await flushPromises()
          expect(mocks.markRead).toHaveBeenCalledTimes(2)
          expect(mocks.markRead).toHaveBeenLastCalledWith('conversation-1', {
            last_visible_message_id: 'conversation-1-item-2',
          }, 'organization-1')
        }
        if (mode === 'shared' || mode === 'workspace') expect(mocks.refreshUnread).not.toHaveBeenCalled()
        if (mode === 'workspace') expect(view.text()).not.toContain('Visible conversation-1')
      }
      expect(mocks.toastError).not.toHaveBeenCalled()
    } finally {
      wrapper?.unmount()
      wrapper = null
      first.resolve(undefined)
      await flushPromises()
      vi.useRealTimers()
    }
  }

  it('posts the visible Messenger boundary when switching rapidly between two WhatsApp accounts', async () => {
    await switchDuringReceipt('rapid')
  })

  it('clears the unchanged original row after switching away before its receipt settles', async () => {
    await switchDuringReceipt('badge')
  })

  it('does not refresh the previous workspace after another tab changes the saved selection', async () => {
    await switchDuringReceipt('shared')
  })

  it('checks the saved workspace again before a queued receipt runs on the next frame', async () => {
    await switchDuringReceipt('frame')
  })

  it('keeps a newer unread count on a different thread after the original receipt succeeds', async () => {
    await switchDuringReceipt('newer')
  })

  it('defers the newest receipt while hidden and resumes on visibility change', async () => {
    await switchDuringReceipt('hidden')
  })

  it('drops the queued receipt after selecting a different workspace', async () => {
    await switchDuringReceipt('workspace')
  })

  it('queues just one follow-up when sustained activity overlaps a slow message read', async () => {
    vi.useFakeTimers()
    try {
      setInbox()
      await mountAndSelectConversation()
      const pending = deferred<unknown>()
      mocks.messages.mockClear().mockImplementationOnce(() => pending.promise)
      inboxActivityHandler?.({ type: 'new_message' })
      await vi.advanceTimersByTimeAsync(300)
      await flushPromises()
      expect(mocks.messages).toHaveBeenCalledTimes(1)

      for (let i = 0; i < 9; i++) {
        inboxActivityHandler?.({ type: 'channel_sync' })
        await vi.advanceTimersByTimeAsync(100)
      }
      expect(mocks.messages).toHaveBeenCalledTimes(1)
      pending.resolve({ data: { data: { messages: [], total: 0 } } })
      await flushPromises()
      expect(mocks.messages).toHaveBeenCalledTimes(2)
      await vi.advanceTimersByTimeAsync(300)
      expect(mocks.messages).toHaveBeenCalledTimes(2)
    } finally {
      wrapper?.unmount()
      wrapper = null
      vi.useRealTimers()
    }
  })

  it('refreshes on inbox activity, follows the bottom only when the reader is already near it', async () => {
    vi.useFakeTimers()
    const hasFocus = vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    const scrollHeight = vi
      .spyOn(HTMLElement.prototype, 'scrollHeight', 'get')
      .mockReturnValue(400)
    const clientHeight = vi
      .spyOn(HTMLElement.prototype, 'clientHeight', 'get')
      .mockReturnValue(300)

    try {
      const { conversation } = setInbox()
      mocks.conversations
        .mockResolvedValueOnce({
          data: { data: { conversations: [conversation], total: 1 } },
        })
        .mockResolvedValue({
          data: {
            data: {
              conversations: [{ ...conversation, unread_count: 1 }],
              total: 1,
            },
          },
        })
      mocks.messages
        .mockResolvedValueOnce({
          data: {
            data: {
              messages: [
                {
                  message: {
                    id: 'message-initial',
                    direction: 'incoming',
                    message_type: 'text',
                    content: 'Initial message',
                    status: 'received',
                    ingested_at: '2026-08-24T10:00:00Z',
                    created_at: '2026-08-23T09:00:00Z',
                  },
                },
              ],
              total: 1,
            },
          },
        })
        .mockResolvedValueOnce({
          data: {
            data: {
              messages: [
                {
                  message: {
                    id: 'message-live-z',
                    direction: 'incoming',
                    message_type: 'text',
                    content: 'Live near-bottom message',
                    status: 'received',
                    ingested_at: '2026-08-24T11:00:00.000100Z',
                    created_at: '2026-08-20T10:00:00Z',
                  },
                },
                {
                  message: {
                    id: 'message-live-a',
                    direction: 'incoming',
                    message_type: 'text',
                    content: 'Live tie-break predecessor',
                    status: 'received',
                    ingested_at: '2026-08-24T11:00:00.000900Z',
                    created_at: '2026-08-19T10:00:00Z',
                  },
                },
              ],
              total: 3,
            },
          },
        })
        .mockResolvedValueOnce({
          data: {
            data: {
              messages: [
                {
                  message: {
                    id: 'message-live-while-reading',
                    direction: 'incoming',
                    message_type: 'text',
                    content: 'Live while reading older chat',
                    status: 'received',
                    ingested_at: '2026-08-24T12:00:00Z',
                    created_at: '2026-08-23T11:00:00Z',
                  },
                },
              ],
              total: 4,
            },
          },
        })

      const view = await mountAndSelectConversation()
      const viewport = view.get('[data-testid="omnichannel-message-viewport"]')
        .element as HTMLElement
      const scrollTo = vi.mocked(HTMLElement.prototype.scrollTo)

      viewport.scrollTop = 95
      scrollHeight.mockReset()
      scrollHeight.mockReturnValueOnce(400).mockReturnValue(600)
      scrollTo.mockClear()
      inboxActivityHandler?.({ type: 'new_message' })
      await vi.advanceTimersByTimeAsync(300)
      await flushPromises()

      expect(view.text()).toContain('Live near-bottom message')
      expect(view.text()).toContain('Live tie-break predecessor')
      expect(scrollTo).not.toHaveBeenCalled()
      expect(viewport.scrollTop).toBe(600)
      expect(mocks.markRead).toHaveBeenCalledWith('conversation-1', {
        last_visible_message_id: 'message-live-a',
      }, 'organization-1')

      viewport.scrollTop = 10
      scrollHeight.mockReset()
      scrollHeight.mockReturnValue(800)
      scrollTo.mockClear()
      mocks.markRead.mockClear()
      mocks.refreshUnread.mockClear()
      inboxActivityHandler?.({ type: 'new_message', payload: { direction: 'incoming' } })
      await vi.advanceTimersByTimeAsync(300)
      await flushPromises()

      expect(view.text()).toContain('Live while reading older chat')
      expect(scrollTo).not.toHaveBeenCalled()
      expect(mocks.markRead).not.toHaveBeenCalled()
      expect(mocks.refreshUnread).not.toHaveBeenCalled()

      viewport.scrollTop = 500
      viewport.dispatchEvent(new Event('scroll'))
      await vi.advanceTimersByTimeAsync(20)
      await flushPromises()

      expect(mocks.markRead).toHaveBeenCalledTimes(1)
      expect(mocks.markRead).toHaveBeenCalledWith('conversation-1', {
        last_visible_message_id: 'message-live-while-reading',
      }, 'organization-1')
      expect(mocks.refreshUnread).toHaveBeenCalledWith('organization-1', 'agent-1')
    } finally {
      wrapper?.unmount()
      wrapper = null
      scrollHeight.mockRestore()
      clientHeight.mockRestore()
      hasFocus.mockRestore()
      vi.useRealTimers()
    }
  })

  it('ignores a late response from a previously selected conversation', async () => {
    const { conversation } = setInbox()
    const secondConversation = {
      ...conversation,
      id: 'conversation-2',
      contact_id: 'contact-2',
      external_conversation_id: 'external-conversation-2',
      contact: {
        id: 'contact-2',
        profile_name: 'Customer Two',
        phone_number: '+60222222222',
      },
    }
    mocks.conversations.mockResolvedValue({
      data: {
        data: {
          conversations: [conversation, secondConversation],
          total: 2,
        },
      },
    })

    let resolveFirstConversation!: (value: unknown) => void
    const firstConversationMessages = new Promise<unknown>((resolve) => {
      resolveFirstConversation = resolve
    })
    mocks.messages.mockImplementation((conversationID: string) => {
      if (conversationID === conversation.id) return firstConversationMessages
      return Promise.resolve({
        data: {
          data: {
            messages: [
              {
                message: {
                  id: 'message-second',
                  direction: 'incoming',
                  message_type: 'text',
                  content: 'Latest message for Customer Two',
                  status: 'received',
                  created_at: '2026-08-23T10:00:00Z',
                },
              },
            ],
            total: 1,
          },
        },
      })
    })

    wrapper = mount(ChannelsView, {
      global: {
        stubs: {
          CustomerRevenueWorkspace: true,
          RouterLink: { template: '<a><slot /></a>' },
          Sheet: { template: '<div><slot /></div>' },
          SheetContent: { template: '<div><slot /></div>' },
          SheetDescription: true,
          SheetTitle: true,
        },
      },
    })
    await flushPromises()

    const firstButton = wrapper
      .findAll('button')
      .find((button) => button.text().includes('Customer One'))
    const secondButton = wrapper
      .findAll('button')
      .find((button) => button.text().includes('Customer Two'))
    expect(firstButton).toBeDefined()
    expect(secondButton).toBeDefined()
    await firstButton!.trigger('click')
    await secondButton!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Latest message for Customer Two')

    resolveFirstConversation({
      data: {
        data: {
          messages: [
            {
              message: {
                id: 'message-first-stale',
                direction: 'incoming',
                message_type: 'text',
                content: 'Stale message for Customer One',
                status: 'received',
                created_at: '2026-08-23T11:00:00Z',
              },
            },
          ],
          total: 1,
        },
      },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('Latest message for Customer Two')
    expect(wrapper.text()).not.toContain('Stale message for Customer One')
  })

  it('preserves the visible message position when older messages are prepended', async () => {
    let viewportHeight = 400
    const scrollHeight = vi
      .spyOn(HTMLElement.prototype, 'scrollHeight', 'get')
      .mockImplementation(() => viewportHeight)
    let resolveOlderMessages!: (value: unknown) => void
    const olderMessages = new Promise<unknown>((resolve) => {
      resolveOlderMessages = resolve
    })

    try {
      setInbox()
      mocks.messages
        .mockResolvedValueOnce({
          data: {
            data: {
              messages: [
                {
                  message: {
                    id: 'message-newest',
                    direction: 'incoming',
                    message_type: 'text',
                    content: 'Newest message',
                    status: 'received',
                    created_at: '2026-08-23T10:00:00Z',
                  },
                },
              ],
              total: 2,
            },
          },
        })
        .mockReturnValueOnce(olderMessages)

      const view = await mountAndSelectConversation()
      const viewport = view.get('[data-testid="omnichannel-message-viewport"]')
        .element as HTMLElement
      viewport.scrollTop = 125

      const loadOlderButton = view
        .findAll('button')
        .find((button) => button.text().includes('Load older messages'))
      expect(loadOlderButton).toBeDefined()
      await loadOlderButton!.trigger('click')

      viewportHeight = 600
      resolveOlderMessages({
        data: {
          data: {
            messages: [
              {
                message: {
                  id: 'message-older',
                  direction: 'incoming',
                  message_type: 'text',
                  content: 'Older message',
                  status: 'received',
                  created_at: '2026-08-23T09:00:00Z',
                },
              },
            ],
            total: 2,
          },
        },
      })
      await flushPromises()

      expect(viewport.scrollTop).toBe(325)
    } finally {
      scrollHeight.mockRestore()
    }
  })
})
