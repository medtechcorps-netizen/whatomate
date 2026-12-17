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
  const conversationButton = wrapper
    .findAll('button')
    .find((button) => button.text().includes('Customer One'))
  expect(conversationButton).toBeDefined()
  await conversationButton!.trigger('click')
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
    expect(panel().text()).not.toContain('administrator must enable')
    expect(view.find('[data-testid="messenger-connect-facebook"]').exists()).toBe(false)
    expect(mocks.messengerStatus).toHaveBeenCalledExactlyOnceWith('organization-1')
    await panel().get('[data-testid="messenger-retry-status"]').trigger('click')
    expect(panel().text()).toContain('Checking Messenger setup')
    expect(view.find('[data-testid="messenger-retry-status"]').exists()).toBe(false)
    expect(mocks.messengerStatus.mock.calls).toEqual([['organization-1'], ['organization-1']])
    retry.resolve(true)
    await flushPromises()
    expect(view.get('[data-testid="messenger-connect-facebook"]').text()).toContain('Continue with Facebook')
    expect(mocks.messengerBegin).not.toHaveBeenCalled()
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
  })

  it('shows an unavailable workspace when Messenger status returns 404', async () => {
    setInbox()
    mocks.messengerStatus.mockRejectedValueOnce({ isAxiosError: true, response: { status: 404 } })
    const view = await mountAndSelectConversation(true)
    await openMessengerSetup(view)
    expect(view.get('[data-testid="messenger-onboarding-unavailable"]').text()).toContain('unavailable for this workspace')
    expect(view.find('[data-testid="messenger-connect-facebook"]').exists()).toBe(false)
    expect(mocks.messengerBegin).not.toHaveBeenCalled()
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
    setInbox()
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
    return { view, page, activation, rail, settings }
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
    const secondConversationButton = view
      .findAll('button')
      .find(button => button.text().includes('Customer Two'))
    expect(secondConversationButton).toBeDefined()
    await secondConversationButton!.trigger('click')
    await flushPromises()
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
