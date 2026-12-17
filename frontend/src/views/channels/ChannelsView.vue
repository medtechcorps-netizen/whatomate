<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import { useMediaQuery } from '@vueuse/core'
import { onBeforeRouteLeave } from 'vue-router'
import {
  AtSign,
  Bot,
  CheckCircle2,
  AlertCircle,
  ArrowLeft,
  Facebook,
  Globe2,
  Inbox,
  Instagram,
  Loader2,
  Mail,
  MessageCircle,
  PauseCircle,
  Play,
  Plus,
  PanelRightOpen,
  RefreshCw,
  Send,
  Settings2,
  Smartphone,
  Unplug,
} from 'lucide-vue-next'
import PageHeader from '@/components/shared/PageHeader.vue'
import { Button, buttonVariants } from '@/components/ui/button'
import { cn } from '@/lib/utils'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetTitle,
} from '@/components/ui/sheet'
import WhatsAppText from '@/components/chat/WhatsAppText.vue'
import ProtectedMessageMedia, { type ScopedMessageMediaSource } from '@/components/chat/ProtectedMessageMedia.vue'
import { currentTabSession } from '@/lib/tabSession'
import { AUTH_SESSION_EVENT } from '@/lib/authSessionEvent'
import { readSelectedOrganizationId, SELECTED_ORGANIZATION_STORAGE_KEY } from '@/lib/browserIdentity'
import { LOGICAL_SESSION_STORAGE_KEY, readWorkspaceIdentity, SESSION_ENDING_EVENT } from '@/composables/useChatAttachments'
import CustomerRevenueWorkspace from '@/components/chat/CustomerRevenueWorkspace.vue'
import ContactIdentityReviewDialog from '@/components/chat/ContactIdentityReviewDialog.vue'
import StagedIdentityReviewNotice from '@/components/chat/StagedIdentityReviewNotice.vue'
import type { IdentityReviewScope } from '@/composables/useIdentityReviewObservation'
import { useAppToast } from '@/composables/useAppToast'
import { useAuthStore } from '@/stores/auth'
import { useOrganizationsStore } from '@/stores/organizations'
import { useOmnichannelUnreadStore } from '@/stores/omnichannelUnread'
import { i18n } from '@/i18n'
import { getErrorMessage, unwrapItemResponse, unwrapListResponse, unwrapResponse } from '@/lib/api-utils'
import {
  effectiveAIIsAllowed,
  type ContactIdentityReviewEffectiveState,
} from '@/services/api'
import { compareMessageIngestionOrder } from '@/lib/messageOrdering'
import {
  clearLegacyWhatsAppReplyAttempt,
  getOrCreateLegacyWhatsAppReplyAttempt,
  LegacyWhatsAppReplyAttemptStorageError,
} from '@/lib/legacyWhatsAppReplyAttempts'
import {
  threadsPublicEngagementAccountReady,
  threadsPublicEngagementTarget,
} from '@/lib/threadsPublicEngagement'
import {
  isInboxContentRefreshActivity,
  wsService,
  type InboxActivityEvent,
  type WebSocketConnectionState,
} from '@/services/websocket'
import {
  messengerSupportDetail,
  validMessengerSupportReference,
  metaMessengerOnboarding,
  MetaMessengerAuthorizationCancelledError,
  MetaMessengerOrganizationChangedError,
  type MetaMessengerPage,
  type MetaMessengerSelection,
} from '@/services/metaMessengerOnboarding'
import {
  type MetaInstagramAvailabilityState,
  metaInstagramOAuthAvailable,
  metaInstagramOnboarding,
  metaInstagramReconciliationAvailable,
  metaInstagramStaticCreationAvailable,
  metaInstagramTeardownAvailable,
  MetaInstagramOffPilotError,
  MetaInstagramOrganizationChangedError,
  type MetaInstagramStatus,
} from '@/services/metaInstagramOnboarding'
import {
  channelsService,
  type ChannelAccount,
  type ChannelType,
  type InboxConversation,
} from '@/services/productSuite'

interface InboxMessage {
  id: string
  direction: 'incoming' | 'outgoing'
  message_type: string
  content: string
  status: string
  ingested_at?: string
  created_at: string
  replyContext?: {
    body: string
    type: 'image' | 'text' | 'unavailable'
    organizationId: string
    isCurrent: () => boolean
    image?: ScopedMessageMediaSource
  }
}

interface InboxMessageEnvelope {
  message: InboxMessage
  reply_to_message?: unknown
  reply_context_unavailable?: boolean
  parts?: Array<{
    type: string
    text?: string
    caption?: string
  }>
}

interface ChannelSendResult extends InboxMessageEnvelope {
  idempotent?: boolean
  message: InboxMessage & { organization_id?: string; inbox_conversation_id?: string }
  outbox_job?: {
    organization_id: string
    channel_account_id: string
    conversation_id: string
    message_id?: string
    idempotency_key: string
  }
}

function confirmsPreviousSend(
  result: ChannelSendResult,
  conversation: InboxConversation,
  organizationId: string,
  key: string,
) {
  const { message, outbox_job: job } = result
  // A saved job can outlive a failed lookup of its message. Keep the key
  // until both identify the same outgoing reply in this conversation.
  return typeof message?.id === 'string' && /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i.test(message.id)
    && message.id !== '00000000-0000-0000-0000-000000000000'
    && message.organization_id === organizationId
    && message.inbox_conversation_id === conversation.id
    && message.direction === 'outgoing' && message.message_type === 'text'
    && typeof message.content === 'string' && message.content.trim().length > 0
    && typeof message.created_at === 'string' && Number.isFinite(Date.parse(message.created_at))
    && ['pending', 'sent', 'delivered', 'read', 'failed'].includes(message.status)
    && job?.organization_id === organizationId && job.channel_account_id === conversation.channel_account_id
    && job.conversation_id === conversation.id && job.message_id === message.id && job.idempotency_key === key
}

interface LegacyWhatsAppMessage {
  id: string
  direction: 'incoming' | 'outgoing'
  message_type: string
  content: string | { body?: string } | null
  status: string
  ingested_at?: string
  created_at: string
}

const acknowledgedLegacyWhatsAppStatuses = new Set(['sent', 'delivered', 'read'])

interface CreatedConnection {
  account: ChannelAccount
  inbound_secret: string
  webhook_path: string
}

const toast = useAppToast()
const authStore = useAuthStore()
const organizationsStore = useOrganizationsStore()
const omnichannelUnreadStore = useOmnichannelUnreadStore()
const loading = ref(true)
const workspaceReadUnavailable = ref(false)
const loadingMessages = ref(false)
const loadingMore = ref(false)
const filtering = ref(false)
const loadingOlderMessages = ref(false)
const aiStateUpdating = ref(false)
const isIdentityReviewOpen = ref(false)
const showConnect = ref(false)
const accounts = ref<ChannelAccount[]>([])
const conversations = ref<InboxConversation[]>([])
const selectedConversation = ref<InboxConversation | null>(null)
const isWorkspaceOpen = ref(false)
const isWorkspaceRail = useMediaQuery('(min-width: 1280px)')
const messages = ref<InboxMessage[]>([])
const replyContextGeneration = ref(0)
let quoteRequests = new AbortController()
let endingInboxSession: string | null = null
let quoteSession = currentTabSession()
const replyContextImages = computed(() => new Map(
  messages.value.map(message => [message.id, message.replyContext?.image]),
))
const messagesViewport = ref<HTMLElement | null>(null)
const messagesContent = ref<HTMLElement | null>(null)
const channelFilter = ref<ChannelType | 'all'>('all')
// Per-user unread view (GET /api/conversations?unread=true). Off by default so
// the default list is unchanged.
const unreadOnly = ref(false)
const search = ref('')
const createdConnection = ref<CreatedConnection | null>(null)
const metaMessengerSelection = ref<MetaMessengerSelection | null>(null)
const selectedMetaMessengerPageKey = ref('')
const metaMessengerBusy = ref(false)
const messengerLoginError = ref<{ title: string; detail: string } | null>(null)
const metaMessengerMissingPage = ref(false)
const messengerReconnectError = ref<string | null>(null)
const messengerSaveReview = ref<{
  recheckLater?: boolean
  activation?: true
  confirmedSubscription?: 'subscribed' | 'unsubscribed'
  supportReference?: string
  pageId: string
  reconnectAccountId?: string
  state: 'checking' | 'unknown' | 'checked'
} | null>(null)
function needsMessengerSaveCheck(account?: ChannelAccount) {
  const review = messengerSaveReview.value
  if (!review || (review.state === 'checked' && !review.recheckLater)) return false
  // First login has no known target. Reconciliation belongs to one linked Page.
  return !account || !review.reconnectAccountId || review.reconnectAccountId === account.id
}
const reviewedMessengerAccount = computed(() => {
  const review = messengerSaveReview.value
  return review?.state === 'checked'
    ? accounts.value.find(row =>
        isManagedMetaMessenger(row) && row.external_account_id === review.pageId &&
        (review.reconnectAccountId === undefined || row.id === review.reconnectAccountId),
      )
    : undefined
})
// Account checks and normal Inbox reads can overlap in either order.
// Retain the most recent successful snapshot. Failed requests do not supersede it.
let accountRequestSequence = 0
let accountListRevision = 0
// Inbox reads are serialized. Keep the affected approval tied to the in-flight
// read so closing the review cannot allow another click on the old pending row.
const inboxAccountRead = ref<{ revision: number; approvalId?: string }>()
const metaMessengerReconnectTarget = ref<Pick<ChannelAccount, 'id' | 'name'> | null>(null)
const metaMessengerAvailability = ref<'loading' | 'ready' | 'unavailable' | 'error'>('loading')
const metaMessengerOnboardingReady = computed(() => metaMessengerAvailability.value === 'ready')
const metaMessengerSelectionOrganizationId = ref('')
const metaMessengerAuthorizationController = shallowRef<AbortController | null>(null)
const metaInstagramBusy = ref(false)
const metaInstagramState = ref<MetaInstagramAvailabilityState>({
  availability: 'loading',
  organizationId: '',
  status: null,
})
const settingsAccount = ref<ChannelAccount | null>(null)
const bookingSettingsSaving = ref(false)
const bookingSettingsError = ref('')
let bookingSettingsRequest = 0
const conversationPage = ref(1)
let firstPageSize = 0
const conversationTotal = ref(0)
const messageTotal = ref(0)
const newAccount = reactive({
  channel: 'instagram' as ChannelType,
  name: '',
  external_account_id: '',
  relay_url: '',
})
const canManageAccounts = computed(() => authStore.hasPermission('channel_accounts', 'write'))
const canManageAIBooking = computed(() => canManageAccounts.value
  && authStore.hasPermission('chatbot.ai', 'write')
  && authStore.hasPermission('booking.settings', 'write'))
const canDeleteAccounts = computed(() => authStore.hasPermission('channel_accounts', 'delete'))
const canManageIntegrations = computed(() => authStore.hasPermission('settings.integrations', 'write'))
const canManageMetaMessenger = computed(
  () => canManageAccounts.value && canManageIntegrations.value,
)
const messengerAdapterLabel = computed(() => {
  if (!canManageMetaMessenger.value) return i18n.global.t('accounts.messengerPagePicker.setupPermission')
  if (needsMessengerSaveCheck()) return i18n.global.t('accounts.messengerPagePicker.checkConnections')
  switch (metaMessengerAvailability.value) {
    case 'ready': return 'Facebook Login for Business'
    case 'loading': return i18n.global.t('accounts.messengerPagePicker.checking')
    case 'error': return i18n.global.t('accounts.messengerPagePicker.setupFailed')
    default: return i18n.global.t('accounts.messengerPagePicker.setupUnavailable')
  }
})
const canReconcileMetaMessenger = computed(
  () => canManageMetaMessenger.value && canDeleteAccounts.value,
)
const canManageMetaInstagram = computed(
  () => canManageAccounts.value && canManageIntegrations.value,
)
const canReconcileMetaInstagram = computed(
  () => canManageMetaInstagram.value && canDeleteAccounts.value,
)
const canReadConversations = computed(() => authStore.hasPermission('conversations', 'read'))
const canReadReplyContexts = computed(() => canReadConversations.value && authStore.hasPermission('chat', 'read'))
const canManageConversations = computed(() => authStore.hasPermission('conversations', 'write'))
const canReviewContactIdentity = computed(() =>
  authStore.hasPermission('contacts', 'write')
  && authStore.hasPermission('contacts.identity_review', 'write')
)
const canViewStagedContactIdentity = computed(() =>
  canReviewContactIdentity.value
)
const threadsPublicEngagementEntitlement = 'threads.public_engagement.enabled'
const absoluteWebhookURL = computed(() => {
  if (!createdConnection.value) return ''
  return new URL(createdConnection.value.webhook_path, window.location.origin).toString()
})
const accountSettingsDraft = reactive({
  name: '',
  relay_url: '',
  outbound_secret: '',
  ai_reply_enabled: false,
  ai_booking_enabled: false,
})
const connectionState = ref<WebSocketConnectionState>(wsService.getConnectionState())
let stopInboxActivity: (() => void) | null = null
let stopConnectionState: (() => void) | null = null
let pollTimer: number | null = null
let syncDebounceTimer: number | null = null
const filterDebounceTimer = ref<number | null>(null)
let refreshInFlight = false
type RefreshSource = 'background' | 'manual'
let refreshQueued: RefreshSource | false = false
let appendQueued = false
let reloadQueued = false
let viewMounted = false
let conversationViewSequence = 0
// A local send can append a message without fetching the preceding arrivals.
let lastTranscriptMessageID: string | undefined
let transcriptGapSequence: number | null = null
let conversationProjectionGeneration = 0
let organizationGeneration = 0
let messageViewportScrollFrame: number | null = null
let messagesContentResizeObserver: ResizeObserver | null = null
let messagesContentObservedHeight = 0
let messageViewportFollowingBottom = true
let pendingBottomScroll: { viewport: HTMLElement; top: number } | null = null
// Serialize each conversation's receipts independently. A delayed response in one
// thread must not suppress a visible read in a different thread.
const pendingReadCursors = new Map<string, { recheck: boolean }>()
let metaMessengerContextVersion = 0
let metaMessengerStatusSequence = 0
let metaInstagramStatusSequence = 0
const metaMessengerSwitchLockOwner = 'meta-messenger-onboarding'
const metaMessengerSwitchLockMessage =
  'Finish the managed Meta connection before switching workspaces.'
const messageBottomThreshold = 80

const activeOrganizationId = computed(
  () => organizationsStore.selectedOrgId || authStore.organizationId || null,
)

interface OrganizationRequestContext {
  generation: number
  organizationId: string | null
}

function captureOrganizationContext(): OrganizationRequestContext {
  return {
    generation: organizationGeneration,
    organizationId: activeOrganizationId.value,
  }
}

function isCurrentOrganizationContext(context: OrganizationRequestContext): boolean {
  return (
    context.generation === organizationGeneration
    && context.organizationId === activeOrganizationId.value
  )
}
const metaInstagramAvailability = computed(() =>
  metaInstagramState.value.organizationId === (activeOrganizationId.value ?? '')
    ? metaInstagramState.value.availability
    : 'loading',
)
const metaInstagramStatus = computed<MetaInstagramStatus | null>(() =>
  metaInstagramAvailability.value === 'managed'
    ? metaInstagramState.value.status
    : null,
)
const metaInstagramStaticConnectionAvailable = computed(() =>
  metaInstagramStaticCreationAvailable(
    metaInstagramState.value,
    activeOrganizationId.value,
  ),
)
const metaMessengerWorkspaceLocked = computed(
  () => metaMessengerBusy.value || metaMessengerSelection.value !== null || metaInstagramBusy.value,
)
const metaInstagramOnboardingReady = computed(() =>
  metaInstagramOAuthAvailable(metaInstagramStatus.value),
)
const metaInstagramTeardownReady = computed(() =>
  metaInstagramTeardownAvailable(metaInstagramStatus.value),
)

function isCurrentConversationView(
  sequence: number,
  conversationId: string,
  organizationContext: OrganizationRequestContext,
) {
  return (
    isCurrentOrganizationContext(organizationContext) &&
    sequence === conversationViewSequence &&
    selectedConversation.value?.id === conversationId
  )
}

function refreshOmnichannelUnread(organizationId: string | null, userId: string | undefined) {
  if (
    !organizationId
    || !userId
    || activeOrganizationId.value !== organizationId
    || authStore.user?.id !== userId
  ) return
  void omnichannelUnreadStore.refresh(organizationId, userId)
}

async function markOpenConversationRead(
  conversation: InboxConversation,
  viewSequence: number,
  organizationContext: OrganizationRequestContext,
) {
  const lastVisibleMessageID = messages.value.at(-1)?.id
  if (
    conversation.unread_count <= 0
    || !canReadConversations.value
    || !lastVisibleMessageID
    // A reply may already be visible while an earlier arrival is still in flight.
    || lastVisibleMessageID !== lastTranscriptMessageID
    || transcriptGapSequence === viewSequence
    || !isCurrentConversationView(viewSequence, conversation.id, organizationContext)
  ) return

  // A queued animation frame can run after another tab changes the workspace.
  const owner = captureChannelReadOwner(organizationContext)
  if (!owner?.ownsRow(conversation)) return
  const pending = pendingReadCursors.get(conversation.id)
  if (pending) {
    pending.recheck = true
    return
  }

  const { organizationId } = owner
  const userId = authStore.user?.id
  const postedSnapshot = selectedConversation.value
  const request = { recheck: false }
  pendingReadCursors.set(conversation.id, request)
  try {
    const response = await channelsService.markRead(conversation.id, {
      last_visible_message_id: lastVisibleMessageID,
    }, organizationId)
    if (!owner.isCurrent() || !canReadConversations.value) return
    // A no-op cursor advance emits no websocket event.
    refreshOmnichannelUnread(organizationId, userId)
    const selected = selectedConversation.value
    if (selected?.id === conversation.id && (
      !isCurrentConversationView(viewSequence, conversation.id, organizationContext)
      || selected !== postedSnapshot || messages.value.at(-1)?.id !== lastVisibleMessageID
    )) return
    const payload = response?.data?.data ?? response?.data
    if (Number.isSafeInteger(payload?.unread_count) && payload.unread_count >= 0) {
      const unreadCount = payload.unread_count as number
      // After navigation only the exact row we posted can accept the count.
      // A new list can arrive before its transcript, even for the same ID.
      const listed = conversations.value.find(item => item.id === conversation.id)
      if (listed && listed === postedSnapshot) listed.unread_count = unreadCount
      if (selected && selected === postedSnapshot) selected.unread_count = unreadCount
    }
  } finally {
    if (pendingReadCursors.get(conversation.id) === request) {
      pendingReadCursors.delete(conversation.id)
      if (request.recheck && viewMounted && owner.isCurrent() && selectedConversation.value?.id === conversation.id) {
        scheduleMessageViewportReadCheck()
      }
    }
  }
}

const supportedChannels: Array<{
  key: ChannelType
  label: string
  icon: any
  provider: string
  gated: boolean
  connectable: boolean
  entitlement?: string
}> = [
  { key: 'whatsapp', label: 'WhatsApp', icon: MessageCircle, provider: 'meta', gated: false, connectable: false },
  { key: 'instagram', label: 'Instagram', icon: Instagram, provider: 'relay', gated: true, connectable: true },
  { key: 'messenger', label: 'Messenger', icon: Facebook, provider: 'relay', gated: true, connectable: true },
  {
    key: 'threads',
    label: 'Threads public replies',
    icon: AtSign,
    provider: 'threads',
    gated: true,
    connectable: false,
    entitlement: threadsPublicEngagementEntitlement,
  },
  { key: 'email', label: 'Email', icon: Mail, provider: 'relay', gated: true, connectable: true },
  { key: 'webchat', label: 'Web chat', icon: Globe2, provider: 'relay', gated: true, connectable: true },
  { key: 'tiktok', label: 'TikTok', icon: Smartphone, provider: 'tiktok', gated: true, connectable: false },
]

const visibleChannels = computed(() =>
  supportedChannels.filter(
    channel =>
      !channel.entitlement || authStore.hasProductEntitlement(channel.entitlement),
  ),
)
const connectableChannels = computed(() =>
  visibleChannels.value.filter(channel => channel.connectable),
)
const filteredConversations = computed(() => conversations.value)
const hasOlderMessages = computed(() => messages.value.length < messageTotal.value)
const inboxGridClass = computed(() =>
  isWorkspaceOpen.value && isWorkspaceRail.value
    ? 'lg:grid-cols-[320px_minmax(0,1fr)] xl:grid-cols-[320px_minmax(0,1fr)_400px] 2xl:grid-cols-[250px_340px_minmax(0,1fr)_400px]'
    : 'lg:grid-cols-[320px_minmax(0,1fr)] 2xl:grid-cols-[250px_340px_minmax(0,1fr)]',
)

const selectedAccount = computed(() =>
  selectedConversation.value
    ? accounts.value.find((account) => account.id === selectedConversation.value?.channel_account_id)
    : undefined,
)
const whatsappServiceWindowOpen = computed(() => {
  const end = selectedConversation.value?.service_window_ends_at
  if (!end) return false
  const endTime = Date.parse(end)
  return Number.isFinite(endTime) && endTime > Date.now()
})
const canSendWhatsAppText = computed(
  () =>
    selectedConversation.value?.channel === 'whatsapp' &&
    Boolean(activeOrganizationId.value) &&
    canManageConversations.value &&
    authStore.hasPermission('chat', 'write') &&
    selectedAccount.value?.status === 'active' &&
    selectedAccount.value?.provider === 'meta_legacy' &&
    selectedAccount.value?.config?.reply_route === 'chat' &&
    selectedAccount.value?.config?.legacy_read_only === true &&
    selectedAccount.value?.config?.outbound_enabled === false &&
    selectedAccount.value?.capabilities?.legacy_text_reply_endpoint === true &&
    selectedAccount.value?.capabilities?.text === true &&
    selectedAccount.value?.capabilities?.replies === true &&
    selectedAccount.value?.capabilities?.service_window === true &&
    whatsappServiceWindowOpen.value,
)
const openWhatsAppLabel = computed(() => i18n.global.t('chat.composer.whatsappHelp.open'))
const whatsappReplyHelp = computed(() => {
  if (canSendWhatsAppText.value) return i18n.global.t('chat.composer.whatsappHelp.active')
  if (!canManageConversations.value || !authStore.hasPermission('chat', 'write')) {
    return i18n.global.t('chat.composer.whatsappHelp.permission')
  }
  if (selectedAccount.value?.provider !== 'meta_legacy') {
    return i18n.global.t('chat.composer.whatsappHelp.provider')
  }
  if (
    selectedAccount.value?.config?.reply_route !== 'chat' ||
    selectedAccount.value?.config?.legacy_read_only !== true ||
    selectedAccount.value?.config?.outbound_enabled !== false
  ) {
    return i18n.global.t('chat.composer.whatsappHelp.routing')
  }
  if (selectedAccount.value?.status !== 'active') {
    return i18n.global.t('chat.composer.whatsappHelp.inactive')
  }
  if (
    selectedAccount.value?.capabilities?.legacy_text_reply_endpoint !== true ||
    selectedAccount.value?.capabilities?.text !== true ||
    selectedAccount.value?.capabilities?.replies !== true ||
    selectedAccount.value?.capabilities?.service_window !== true
  ) {
    return i18n.global.t('chat.composer.whatsappHelp.capability')
  }
  if (!whatsappServiceWindowOpen.value) {
    return i18n.global.t('chat.composer.whatsappHelp.closed')
  }
  return i18n.global.t('chat.composer.whatsappHelp.unavailable')
})
const canControlConversationAI = computed(
  () =>
    canManageConversations.value &&
    ['instagram', 'messenger'].includes(selectedConversation.value?.channel ?? '') &&
    selectedAccount.value?.config?.ai_reply_enabled === true,
)
const selectedConversationAIBlocked = computed(() =>
  !effectiveAIIsAllowed(selectedConversation.value?.identity_review_ai_state)
)
const selectedConversationHasOpenIdentityReview = computed(() =>
  identityReviewIsOpen(selectedConversation.value?.identity_review_ai_state)
)
const conversationAIControlLabel = computed(() => {
  if (!selectedConversation.value?.ai_paused) {
    return aiStateUpdating.value ? 'Pausing AI' : 'Pause AI'
  }
  if (selectedConversationAIBlocked.value) {
    return aiStateUpdating.value ? 'Ending conversation pause' : 'End conversation pause'
  }
  return aiStateUpdating.value ? 'Resuming AI' : 'Resume AI'
})

const selectedThreadsTarget = computed(() =>
  threadsPublicEngagementTarget(selectedConversation.value),
)
// Keep unsent text in this mounted Inbox only. A refreshed row is still the
// same destination until its account, contact or provider target changes.
function replyDestination(row: InboxConversation) {
  return JSON.stringify([
    row.organization_id, row.id, row.channel, row.channel_account_id, row.contact_id,
    row.external_conversation_id, threadsPublicEngagementTarget(row)?.engagementType,
    // Match the fallback order used by contactExternalID and contactAddress.
    row.contact_identity?.external_id || row.contact?.phone_number || '',
    row.contact_identity?.address || row.contact?.phone_number || '',
  ])
}
const destination = computed(() => selectedConversation.value ? replyDestination(selectedConversation.value) : '')
interface ReplyReview {
  text: string
  status: 'unconfirmed' | 'not-sent' | 'check-first'
  requestKey?: string
}
interface InboxDraft {
  conversationId: string
  accountId: string
  edit?: { text: string }
  review: Map<string, ReplyReview>
}
const drafts = reactive(new Map<string, InboxDraft>())
const currentDraft = computed(() => drafts.get(destination.value))
const composer = computed({
  get: () => currentDraft.value?.edit?.text ?? '',
  set(text: string) {
    const row = selectedConversation.value
    if (!row) return
    if (!currentDraft.value) {
      if (!text) return
      drafts.set(destination.value, {
        conversationId: row.id, accountId: row.channel_account_id, review: new Map(),
      })
    }
    // A fresh object distinguishes editing and retyping the exact same text.
    currentDraft.value!.edit = text ? { text } : undefined
  },
})
const replyReviews = computed(() => Array.from(currentDraft.value?.review.values() ?? []))
const checkBeforeResending = computed(() =>
  currentDraft.value?.review.get(composer.value.trim())?.status === 'check-first',
)

// Back, search, filters and partial pages do not prove that a conversation
// disappeared. Drop a draft on removal, changed recipient or revoked access.
function reconcileDrafts(rows: InboxConversation[], complete: boolean, confirmingId?: string) {
  if (!drafts.size) return
  const found = new Map(rows.map(row => [row.id, row]))
  for (const [key, draft] of drafts) {
    const row = found.get(draft.conversationId)
    if (row ? replyDestination(row) !== key : complete && draft.conversationId !== confirmingId) drafts.delete(key)
  }
}
function forgetAccountDrafts(id: string) {
  for (const [key, draft] of drafts) {
    if (draft.accountId === id) drafts.delete(key)
  }
}
watch([activeOrganizationId, () => authStore.user?.id, canReadConversations, canManageConversations,
  () => authStore.user?.role?.id ?? authStore.user?.role_id,
  () => authStore.hasPermission('chat', 'write'), () => authStore.hasPermission('contacts', 'read')],
  () => drafts.clear(), { flush: 'sync' })

// Keep one flight per retry scope, including when a customer is reselected.
const inFlight = reactive(new Set<string>())
const sendScope = computed(() => JSON.stringify([activeOrganizationId.value, selectedConversation.value?.id]))
const sending = computed(() => inFlight.has(sendScope.value))

const threadsPublicReplyReady = computed(() =>
  threadsPublicEngagementAccountReady(
    selectedAccount.value,
    selectedThreadsTarget.value,
  ),
)
const canSendText = computed(() => {
  const conversation = selectedConversation.value
  if (!canManageConversations.value || !conversation) return false
  if (conversation.channel === 'whatsapp') return canSendWhatsAppText.value
  if (conversation.channel === 'tiktok') return false
  if (conversation.channel === 'threads') return threadsPublicReplyReady.value
  return (
    selectedAccount.value?.status === 'active' &&
    selectedAccount.value?.config?.outbound_enabled === true &&
    selectedAccount.value?.capabilities?.text !== false
  )
})
const conversationSearchLabel = computed(() => i18n.global.t('chat.composer.inbox.search'))
const replyShortcut = computed(() => i18n.global.t('chat.composer.inbox.shortcut'))
const replyEntryLabel = computed(() => {
  switch (selectedConversation.value?.channel) {
    case 'whatsapp':
      return i18n.global.t('chat.composer.inbox.whatsapp')
    case 'threads':
      if (threadsPublicReplyReady.value) return i18n.global.t('chat.composer.inbox.publicThread')
      return selectedThreadsTarget.value
        ? i18n.global.t('chat.composer.inbox.unsupportedThread')
        : i18n.global.t('chat.composer.inbox.selectThread')
    case 'tiktok':
      return i18n.global.t('chat.composer.inbox.tiktokNeedsApproval')
    default:
      if (canSendText.value) return i18n.global.t('chat.typeMessage')
      return selectedAccount.value?.config?.outbound_enabled !== true
        ? i18n.global.t('chat.composer.inbox.approvalRequired')
        : i18n.global.t('chat.composer.inbox.unsupportedText')
  }
})
const sendReplyLabel = computed(() => {
  switch (selectedConversation.value?.channel) {
    case 'whatsapp':
      return i18n.global.t('chat.composer.inbox.sendWhatsApp')
    case 'threads':
      return threadsPublicReplyReady.value
        ? i18n.global.t('chat.composer.inbox.sendPublic')
        : i18n.global.t('chat.composer.inbox.threadUnavailable')
    case 'tiktok':
      return i18n.global.t('chat.composer.inbox.tiktokUnavailable')
    default:
      return i18n.global.t('chat.send')
  }
})
const activeCount = computed(() => accounts.value.filter(accountReadyForOutbound).length)
const attentionCount = computed(() =>
  accounts.value.filter(
    (account) =>
      ['degraded', 'suspended'].includes(account.status) ||
      account.outbox_failed > 0 ||
      (account.provider === 'relay' &&
        account.status === 'active' &&
        account.config?.outbound_enabled !== true),
  ).length,
)
const connectionLabel = computed(() => {
  switch (connectionState.value) {
    case 'connected':
      return 'Live'
    case 'connecting':
      return 'Connecting'
    case 'reconnecting':
      return 'Reconnecting'
    default:
      return 'Offline'
  }
})
const connectionBadgeClass = computed(() =>
  connectionState.value === 'connected'
    ? 'border-emerald-400/20 text-emerald-300 light:border-emerald-300 light:text-emerald-700'
    : connectionState.value === 'disconnected'
      ? 'border-rose-400/20 text-rose-300 light:border-rose-300 light:text-rose-700'
      : 'border-amber-400/20 text-amber-300 light:border-amber-300 light:text-amber-700',
)

function accountReadyForOutbound(account: ChannelAccount) {
  if (account.status !== 'active') return false
  if (account.provider === 'meta_legacy') return true
  return account.config?.outbound_enabled === true
}

function isManagedMetaMessenger(account: ChannelAccount) {
  return (
    account.channel === 'messenger' &&
    account.provider === 'relay' &&
    (account.config?.meta_registry_managed === true ||
      account.config?.meta_management_mode === 'platform_oauth')
  )
}

function isManagedMetaInstagram(account: ChannelAccount) {
  return (
    account.channel === 'instagram' &&
    account.provider === 'relay' &&
    account.config?.instagram_api_mode === 'instagram_login' &&
    (account.config?.meta_registry_managed === true ||
      account.config?.meta_management_mode === 'platform_oauth')
  )
}

function isManagedMetaAccount(account: ChannelAccount) {
  return isManagedMetaMessenger(account) || isManagedMetaInstagram(account)
}

function managedMetaLifecycleReady(account: ChannelAccount) {
  if (isManagedMetaMessenger(account)) return metaMessengerOnboardingReady.value
  if (isManagedMetaInstagram(account)) return metaInstagramOnboardingReady.value
  return true
}

function managedMetaTeardownReady(account: ChannelAccount) {
  if (isManagedMetaMessenger(account)) return metaMessengerOnboardingReady.value
  if (isManagedMetaInstagram(account)) return metaInstagramTeardownReady.value
  return true
}

function managedMetaActionBusy(account: ChannelAccount) {
  if (isManagedMetaMessenger(account)) return metaMessengerBusy.value
  if (isManagedMetaInstagram(account)) return metaInstagramBusy.value
  return false
}

function managedMetaActivationDisabled(account: ChannelAccount) {
  if (managedMetaActionBusy(account)) return true
  if (!isManagedMetaMessenger(account)) return false
  // The last known healthy row can predate an approval that already committed.
  return inboxAccountRead.value?.approvalId === account.id ||
    needsMessengerSaveCheck(account) || Boolean(metaMessengerNeedsSubscriptionReconciliation(account))
}

function approveManagedMeta(account: ChannelAccount) {
  if (isManagedMetaMessenger(account)) return approveMetaMessenger(account)
  if (isManagedMetaInstagram(account)) return approveMetaInstagram(account)
}

function metaMessengerPageKey(page: MetaMessengerPage) {
  return `${page.business_id ?? ''}:${page.page_id}`
}

function canSelectMessengerPage(page: MetaMessengerPage) {
  return page.selectable && !!page.business_id
}

const unavailableMessengerPages = computed(() =>
  metaMessengerSelection.value?.pages.filter(page => !canSelectMessengerPage(page)) ?? [],
)
const hasEligibleMessengerPage = computed(() => metaMessengerSelection.value?.pages.some(canSelectMessengerPage))
const messengerPickerReference = computed(() =>
  validMessengerSupportReference(metaMessengerSelection.value?.support_reference),
)

function messengerPageGuidance(reason: MetaMessengerPage['disabled_reason']) {
  switch (reason) {
    case 'client_access_only': return i18n.global.t('accounts.messengerPagePicker.clientAccess')
    case 'ownership_not_verified': return i18n.global.t('accounts.messengerPagePicker.unverifiedOwner')
    case 'system_user_assignment_missing': return i18n.global.t('accounts.messengerPagePicker.assignmentMissing')
    case 'page_token_missing': return i18n.global.t('accounts.messengerPagePicker.missingPageAccess')
    case 'permission_target_mismatch': return i18n.global.t('accounts.messengerPagePicker.permissionsMismatch')
    case 'required_page_tasks_missing': return i18n.global.t('accounts.messengerPagePicker.missingTasks')
    default: return i18n.global.t('accounts.messengerPagePicker.accessUnknown')
  }
}

const selectedMetaMessengerPage = computed(() =>
  metaMessengerSelection.value?.pages.find(
    page => metaMessengerPageKey(page) === selectedMetaMessengerPageKey.value,
  ),
)

function accountConnectionLabel(account: ChannelAccount) {
  if (isManagedMetaAccount(account) && account.status === 'pending') {
    if (metaMessengerNeedsSubscriptionReconciliation(account)) return 'Subscription needs reconciliation'
    return account.last_health_check_at && !account.last_error
      ? 'Awaiting admin approval'
      : 'Test connection to continue'
  }
  if (accountReadyForOutbound(account)) return 'Outbound ready'
  if (account.status === 'active') return 'Awaiting outbound approval'
  return account.status
}

function channelMeta(channel: ChannelType) {
  return supportedChannels.find((item) => item.key === channel) ?? supportedChannels[0]
}

function conversationName(conversation: InboxConversation) {
  return (
    conversation.contact_identity?.display_name ||
    conversation.contact?.profile_name ||
    conversation.contact_identity?.external_id ||
    conversation.contact?.phone_number ||
    'Unknown contact'
  )
}

// A second tab can switch the shared workspace while this tab still has its
// previous Pinia selection. Check both before dispatch and before publishing,
// including for an empty list, where no row can identify the workspace.
function captureChannelReadOwner(organizationContext: OrganizationRequestContext) {
  const { organizationId } = organizationContext
  const userId = authStore.user?.id
  const homeOrganization = authStore.organizationId
  const session = currentTabSession()
  const storedOrganization = readSelectedOrganizationId()
  const browserIdentity = readWorkspaceIdentity(homeOrganization, userId)
  if (!organizationId || !userId || session === null || session === endingInboxSession
    || (storedOrganization || homeOrganization) !== organizationId
    || browserIdentity !== JSON.stringify([organizationId, homeOrganization ?? '', userId])) return
  return {
    organizationId,
    isCurrent: () => isCurrentOrganizationContext(organizationContext)
      && session !== endingInboxSession
      && authStore.user?.id === userId
      && currentTabSession() === session
      && (readSelectedOrganizationId() || authStore.organizationId) === organizationId
      && readWorkspaceIdentity(authStore.organizationId, authStore.user?.id) === browserIdentity,
    ownsRow: (row: ChannelAccount | InboxConversation) => Boolean(row?.id && row.organization_id === organizationId),
  }
}

function captureReplyContext() {
  const conversation = selectedConversation.value
  const organizationId = activeOrganizationId.value
  const storedOrganization = readSelectedOrganizationId()
  const actor = authStore.user?.id
  const session = currentTabSession()
  if (!conversation || !organizationId || !actor || session === null) return
  // Compare live shared storage as well as reactive selection. Another tab
  // can change the selected workspace before the storage event reaches us.
  if ((storedOrganization || authStore.organizationId) !== organizationId) return
  const { id, channel_account_id, contact_id } = conversation
  const viewSequence = conversationViewSequence
  const generation = replyContextGeneration.value
  const organizationContext = captureOrganizationContext()
  const quoteReadOwner = captureChannelReadOwner(organizationContext)
  const isCurrent = () => viewMounted
    && generation === replyContextGeneration.value
    && isCurrentConversationView(viewSequence, id, organizationContext)
    && selectedConversation.value?.channel === 'whatsapp'
    && selectedConversation.value.channel_account_id === channel_account_id
    && selectedConversation.value.contact_id === contact_id
    && selectedAccount.value?.provider === 'meta_legacy'
    && canReadReplyContexts.value
    && authStore.user?.id === actor
    && currentTabSession() === session
    && readSelectedOrganizationId() === storedOrganization
  if (!isCurrent() || !quoteReadOwner?.isCurrent()) return
  return {
    organizationId,
    conversationId: id,
    key: [organizationId, id, channel_account_id, contact_id, actor, session, viewSequence, generation],
    signal: quoteRequests.signal,
    isCurrent: () => isCurrent() && quoteReadOwner?.isCurrent() === true,
  }
}

function normalizeMessage(
  envelope: InboxMessageEnvelope,
  owner?: ReturnType<typeof captureReplyContext>,
): InboxMessage {
  const part = envelope.parts?.find(item => item.text || item.caption)
  const { id, direction, message_type, content, status, ingested_at, created_at } = envelope.message
  const message: InboxMessage = {
    id, direction, message_type, status, ingested_at, created_at,
    content: content || part?.text || part?.caption || '',
  }
  if (owner?.isCurrent()) {
    const { organizationId, conversationId, isCurrent } = owner
    const quote = envelope.reply_to_message as {
      id?: unknown
      message_type?: unknown
      content?: { body?: unknown } | null
      scoped_context?: unknown
      image_revision?: unknown
    } | undefined
    const type = quote?.message_type
    const body = quote?.content?.body
    if (envelope.reply_context_unavailable === true) {
      message.replyContext = { body: '', type: 'unavailable', organizationId, isCurrent }
    } else if (quote?.scoped_context === true && typeof quote.id === 'string' && quote.id && typeof body === 'string' &&
      (type === 'image' || (type === 'text' && body.trim()))) {
      message.replyContext = { body, type, organizationId, isCurrent }
      const revision = quote.image_revision
      if (type === 'image' && typeof revision === 'string' && /^[a-f0-9]{64}$/.test(revision)) {
        const key = JSON.stringify([...owner.key, id, quote.id, revision])
        const ownsImage = () => isCurrent() && replyContextImages.value.get(id)?.key === key
        message.replyContext.image = {
          key,
          isCurrent: ownsImage,
          load: ({ signal, onProgress }) => channelsService.replyContextMedia(
            conversationId, id, revision, { organizationId, signal, isCurrent: ownsImage }, onProgress,
          ),
        }
      }
    }
  }
  return message
}

function normalizeLegacyWhatsAppMessage(message: LegacyWhatsAppMessage): InboxMessage {
  const content =
    typeof message.content === 'string'
      ? message.content
      : typeof message.content?.body === 'string'
        ? message.content.body
        : ''
  return { ...message, content }
}

const outboundProgress = ['pending', 'sent', 'delivered', 'read']

function deliveryStatus(current: InboxMessage, next: string) {
  const rank = outboundProgress.indexOf(next)
  if (current.direction === 'outgoing' && rank >= 0 && outboundProgress.indexOf(current.status) > rank) {
    return current.status
  }
  return next
}

function mergeTranscriptRow(current: InboxMessage | undefined, row: InboxMessage) {
  if (current && row.direction === 'outgoing') row.status = deliveryStatus(current, row.status)
  return row
}

function upsertInboxMessage(message: InboxMessage) {
  const existing = messages.value.find(item => item.id === message.id)
  if (existing) {
    existing.status = deliveryStatus(existing, message.status)
  } else {
    messages.value.push(message)
    messageTotal.value = Math.max(messageTotal.value + 1, messages.value.length)
  }
  messages.value.sort(compareMessageIngestionOrder)
}

function isMessageViewportNearBottom() {
  const viewport = messagesViewport.value
  if (!viewport) return true
  return (
    viewport.scrollHeight - viewport.scrollTop - viewport.clientHeight <= messageBottomThreshold
  )
}

function prefersReducedMotion() {
  return window.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true
}

async function scrollMessagesToBottom(
  smooth = false,
  shouldScroll: () => boolean = () => true,
) {
  await nextTick()
  if (!shouldScroll()) return
  const viewport = messagesViewport.value
  if (!viewport) return
  if (smooth && !prefersReducedMotion() && typeof viewport.scrollTo === 'function') {
    pendingBottomScroll = null
    viewport.scrollTo({ top: viewport.scrollHeight, behavior: 'smooth' })
    messageViewportFollowingBottom = true
    return
  }
  const previousTop = viewport.scrollTop
  viewport.scrollTop = viewport.scrollHeight
  if (viewport.scrollTop !== previousTop) {
    pendingBottomScroll = { viewport, top: viewport.scrollTop }
  }
  messageViewportFollowingBottom = true
}

function stopMessagesContentResizeObserver() {
  messagesContentResizeObserver?.disconnect()
  messagesContentResizeObserver = null
  messagesContentObservedHeight = 0
}

function startMessagesContentResizeObserver(
  sequence: number,
  conversationId: string,
  organizationContext: OrganizationRequestContext,
) {
  stopMessagesContentResizeObserver()
  const content = messagesContent.value
  if (!content || typeof ResizeObserver === 'undefined') return

  messagesContentObservedHeight = content.getBoundingClientRect().height
  const observer = new ResizeObserver(entries => {
    if (
      messagesContentResizeObserver !== observer
      || messagesContent.value !== content
      || !isCurrentConversationView(sequence, conversationId, organizationContext)
    ) return

    const entry = entries.find(candidate => candidate.target === content)
    const nextHeight = entry?.contentRect.height ?? content.getBoundingClientRect().height
    const contentGrew = nextHeight > messagesContentObservedHeight + 0.5
    messagesContentObservedHeight = nextHeight
    if (!contentGrew || !messageViewportFollowingBottom) return

    // Media, fonts, and rich previews may resize after the transcript first
    // renders. Preserve bottom-following for an operator already at the
    // newest message without pulling a scrolled-up reader away from history.
    void scrollMessagesToBottom(false, () =>
      messagesContentResizeObserver === observer
      && messagesContent.value === content
      && isCurrentConversationView(sequence, conversationId, organizationContext)
      && messageViewportFollowingBottom,
    )
  })
  messagesContentResizeObserver = observer
  observer.observe(content)
}

// Only overlay a reply on a request that started before its confirmation.
// Leave the rest of a filtered or paginated response intact.
const repliesDuringRefresh = new Map<string, { message: InboxMessage, paused: boolean }>()

function withConfirmedReply(row: InboxConversation) {
  const change = repliesDuringRefresh.get(replyDestination(row))
  if (!change) return row
  const { message, paused } = change
  if (row.last_message_at && compareMessageIngestionOrder(
    { id: message.id, created_at: row.last_message_at }, message,
  ) > 0) return row
  return {
    ...row,
    last_message_preview: message.content,
    last_message_at: message.created_at,
    ...(paused ? { ai_paused: true, ai_pause_reason: 'human_reply' } : {}),
  }
}

function acceptReply(conversation: InboxConversation, message: InboxMessage, replay: boolean, paused: boolean) {
  const alreadyVisible = messages.value.some(item => item.id === message.id)
  const oldest = messages.value[0]
  const latest = messages.value[messages.value.length - 1]
  const outsidePage = hasOlderMessages.value && oldest && compareMessageIngestionOrder(message, oldest) < 0
  const behindLatest = latest && compareMessageIngestionOrder(message, latest) < 0
  const current = selectedConversation.value
  const previewChanged = current !== conversation && (
    current?.last_message_at !== conversation.last_message_at ||
    current?.last_message_preview !== conversation.last_message_preview
  )
  if (!outsidePage && (!alreadyVisible || conversation.channel === 'whatsapp')) upsertInboxMessage(message)
  if (replay || alreadyVisible || behindLatest || previewChanged || outsidePage) return false
  updateLocalConversationPreview(conversation.id, message)
  if (paused) updateLocalConversationAIState(conversation.id, true, 'human_reply')
  if (refreshInFlight) repliesDuringRefresh.set(replyDestination(conversation), { message, paused })
  return true
}

function updateLocalConversationPreview(conversationId: string, message: InboxMessage) {
  const apply = (conversation: InboxConversation) => {
    conversation.last_message_preview = message.content
    conversation.last_message_at = message.created_at
  }
  const listed = conversations.value.find(conversation => conversation.id === conversationId)
  if (listed) apply(listed)
  if (selectedConversation.value?.id === conversationId && selectedConversation.value !== listed) {
    apply(selectedConversation.value)
  }
}

function totalFromResponse(response: any) {
  const payload = response?.data?.data ?? response?.data
  return typeof payload?.total === 'number' ? payload.total : 0
}

function unavailableIdentityReviewState(): ContactIdentityReviewEffectiveState {
  return {
    known: false,
    ai_allowed: false,
    blocked: true,
    open_hold_count: 0,
    reason: 'identity_review_state_unavailable',
  }
}

function identityReviewIsOpen(
  state: ContactIdentityReviewEffectiveState | null | undefined,
): boolean {
  return state?.known === true
    && state.blocked === true
    && state.open_hold_count > 0
    && state.reason === 'identity_review_open'
}

function updateLocalConversationIdentityReviewState(
  conversationId: string,
  state: ContactIdentityReviewEffectiveState,
) {
  const selected = selectedConversation.value
  if (selected?.id === conversationId) selected.identity_review_ai_state = state
  const listed = conversations.value.find(conversation => conversation.id === conversationId)
  if (listed && listed !== selected) listed.identity_review_ai_state = state
}

function replaceLocalConversationSnapshot(
  conversationId: string,
  snapshot: InboxConversation,
) {
  reconcileDrafts([snapshot], false)
  const index = conversations.value.findIndex(conversation => conversation.id === conversationId)
  if (index >= 0) conversations.value[index] = snapshot
  if (selectedConversation.value?.id === conversationId) selectedConversation.value = snapshot
}

function publishChannelAccounts(rows: ChannelAccount[], revision: number) {
  if (revision < accountListRevision) return
  accountListRevision = revision
  const current = new Map(rows.map(row => [row.id, row]))
  for (const previous of accounts.value) {
    const next = current.get(previous.id)
    if (!next || next.channel !== previous.channel || next.provider !== previous.provider
      || next.external_account_id !== previous.external_account_id
      || ['suspended', 'disconnected'].includes(next.status)
      || (previous.config?.outbound_enabled === true && next.config?.outbound_enabled === false)
      || (previous.capabilities?.legacy_text_reply_endpoint === true && next.capabilities?.legacy_text_reply_endpoint === false)) {
      forgetAccountDrafts(previous.id)
    }
  }
  accounts.value = rows
  if (settingsAccount.value) {
    settingsAccount.value = rows.find(account => account.id === settingsAccount.value?.id) ?? null
  }
}

async function checkSavedMessengerPage(manual = false) {
  const review = messengerSaveReview.value
  if (!review || review.state === 'checking' || !canManageMetaMessenger.value) return
  const context = captureOrganizationContext()
  const owner = captureChannelReadOwner(context)
  if (!owner) {
    if (manual) toast.error('Check the active workspace', 'Return to this workspace and reload before checking connections.')
    return
  }
  const accountRevision = ++accountRequestSequence
  review.state = 'checking'
  try {
    // Selection and reconciliation can both commit before the response reaches us.
    // Only read the account list here. Transcript availability is unrelated.
    const response = await channelsService.accounts(owner)
    if (!owner.isCurrent() || messengerSaveReview.value !== review || !canManageMetaMessenger.value) return
    const rows = unwrapItemResponse<{ accounts?: ChannelAccount[] }>(response)?.accounts
    if (!Array.isArray(rows) || !rows.every(owner.ownsRow)) return
    publishChannelAccounts(rows, accountRevision)
    if (review.confirmedSubscription) {
      // A newer Inbox read may already have supplied the current subscription status.
      const current = accounts.value.find(row => row.id === review.reconnectAccountId)
      if (!current) {
        if (review.confirmedSubscription === 'unsubscribed') messengerSaveReview.value = null
        return
      }
      if (current.external_account_id !== review.pageId || !isManagedMetaMessenger(current)) return
      // If the first read still shows the warning, request an explicit refresh
      // before offering to repeat an operation that just succeeded.
      if (current.meta_subscription_reconciliation_required === false) {
        messengerSaveReview.value = null
        return
      }
      if (!manual || current.meta_subscription_reconciliation_required !== true) return
      delete review.confirmedSubscription
    }
    const inbox = inboxAccountRead.value
    if (review.activation && review.reconnectAccountId && inbox && inbox.revision > accountRevision) {
      inbox.approvalId = review.reconnectAccountId
    }
    review.state = 'checked'
    if (manual) review.recheckLater = false
  } catch {
    // Keep the read-only retry visible until a fresh account list is available.
  } finally {
    if (review.state === 'checking') review.state = 'unknown'
  }
}

async function load(silent = false, append = false, source: RefreshSource = 'background') {
  if (silent && filterDebounceTimer.value !== null) return
  if (refreshInFlight) {
    // Realtime events can arrive while the canonical fetch is in flight. Keep
    // one trailing refresh instead of silently dropping the newest state.
    // Background activity must not downgrade a queued staff refresh.
    if (!append && refreshQueued !== 'manual') refreshQueued = source
    return
  }
  const organizationContext = captureOrganizationContext()
  const owner = captureChannelReadOwner(organizationContext)
  if (!owner) {
    // A tab can be waiting for another workspace selection to settle.
    if (loading.value) workspaceReadUnavailable.value = true
    return
  }
  // A focus or poll refresh can be the first valid read after a switch.
  const openingWorkspace = loading.value
  const resumesWorkspace = workspaceReadUnavailable.value
  workspaceReadUnavailable.value = false
  const projectionGeneration = conversationProjectionGeneration
  const accountRevision = ++accountRequestSequence
  inboxAccountRead.value = { revision: accountRevision }
  refreshInFlight = true
  // Focus or polling may be the first read after a workspace selection settles.
  // Finish a waiting search as a fresh first page, even on that recovery path.
  const filterRead = !append && filtering.value
  if (filterRead) silent = false
  // A full read dispatched after a committed event already covers that event.
  // Appending a page doesn't refresh page one or the selected transcript.
  const coversPendingSync = silent && !append && syncDebounceTimer !== null
  let syncComplete = false
  if ((filterRead || coversPendingSync) && syncDebounceTimer !== null) {
    window.clearTimeout(syncDebounceTimer)
    syncDebounceTimer = null
  }
  if (!silent && !filterRead) loading.value = true
  if (append) loadingMore.value = true
  try {
    const page = append ? conversationPage.value + 1 : 1
    const conversationParams: Record<string, string | number> = { page, limit: 100 }
    if (channelFilter.value !== 'all') conversationParams.channel = channelFilter.value
    if (unreadOnly.value) conversationParams.unread = 'true'
    if (search.value.trim()) conversationParams.search = search.value.trim()
    // A Page may already be linked even if the conversation list is unavailable.
    const [accountResult, conversationResult] = await Promise.allSettled([
      channelsService.accounts(owner),
      channelsService.conversations(conversationParams, owner),
    ])
    if (!owner.isCurrent()) return
    // A change to the conversation filter cannot supersede a Page status check.
    if (accountResult.status === 'rejected') {
      if (projectionGeneration !== conversationProjectionGeneration) return
      throw accountResult.reason
    }
    if (accountRevision > accountListRevision) {
      // A missing list is not a verified empty list. Keep the last known Page in that case.
      const payload = unwrapResponse<ChannelAccount[] | { accounts?: ChannelAccount[] }>(accountResult.value)
      const rows = Array.isArray(payload) ? payload : payload?.accounts
      if (!Array.isArray(rows) || !rows.every(owner.ownsRow)) return
      publishChannelAccounts(rows, accountRevision)
    }
    inboxAccountRead.value = undefined
    if (projectionGeneration !== conversationProjectionGeneration) return
    if (conversationResult.status === 'rejected') {
      if (!silent || source === 'manual') {
        toast.error('Conversations could not be loaded', getErrorMessage(conversationResult.reason))
      }
      return
    }
    const conversationResponse = conversationResult.value
    if (source === 'manual') {
      const payload = unwrapResponse<{ conversations?: InboxConversation[], total?: number }>(conversationResponse)
      if (!Array.isArray(payload?.conversations) || typeof payload.total !== 'number'
        || !Number.isSafeInteger(payload.total) || payload.total < 0) {
        toast.error('Conversations could not be loaded', 'The conversation list was incomplete. Please refresh again.')
        return
      }
    }
    const receivedRows = unwrapListResponse<InboxConversation>(conversationResponse, 'conversations')
    if (!receivedRows.every(owner.ownsRow)) return
    const incoming = receivedRows.map(withConfirmedReply)
    const incomingIDs = new Set(incoming.map((item) => item.id))
    const previousTotal = conversationTotal.value
    conversationTotal.value = totalFromResponse(conversationResponse)
    const total = conversationResponse?.data?.data?.total ?? conversationResponse?.data?.total
    const complete = !append && !conversationParams.channel && !conversationParams.search && !conversationParams.unread
      && Number.isSafeInteger(total) && total === incoming.length && total === incomingIDs.size
    reconcileDrafts(incoming, complete, silent ? selectedConversation.value?.id : undefined)
    if (append) {
      conversations.value = [
        ...conversations.value.filter((item) => !incomingIDs.has(item.id)),
        ...incoming,
      ]
      conversationPage.value = page
    } else {
      // A row missing from page one may no longer match the search or Unread.
      // Only keep pages actually loaded at the same boundary. Otherwise an
      // obsolete row can fill the last slot and hide Load more.
      // A manual refresh starts a fresh list. Later pages can change even
      // when the first page and total are identical. Preserve the open chat.
      const keepLaterPages = silent && source === 'background' && conversationPage.value > 1
        && previousTotal === conversationTotal.value && firstPageSize === incoming.length
        && conversations.value.slice(0, firstPageSize).every(row => incomingIDs.has(row.id))
      if (keepLaterPages) {
        conversations.value = [...incoming, ...conversations.value.slice(firstPageSize)]
      } else {
        conversations.value = incoming
        conversationPage.value = 1
      }
      firstPageSize = incoming.length
    }

    let incompleteDetail = false
    if (selectedConversation.value) {
      const selectedConversationId = selectedConversation.value.id
      const refreshedSelection = conversations.value.find(item => item.id === selectedConversationId)
      // A filtered list need not include the open conversation. The page-one
      // sync checks it by ID below. Loading another page must keep that selection.
      if (refreshedSelection) {
        selectedConversation.value = refreshedSelection
      } else if (!silent) {
        selectedConversation.value = null
        stopMessagesContentResizeObserver()
        messageViewportFollowingBottom = true
      }
    }
    if (
      silent
      && !append
      && selectedConversation.value
      && !incomingIDs.has(selectedConversation.value.id)
    ) {
      const conversationId = selectedConversation.value.id
      const viewSequence = conversationViewSequence
      let canonicalConversation: InboxConversation | null = null
      let canonicalLookupSucceeded = false
      try {
        const selectedResponse = await channelsService.conversations({
          conversation_id: conversationId,
          page: 1,
          limit: 1,
        }, owner)
        const selectedRows = unwrapListResponse<InboxConversation>(selectedResponse, 'conversations')
        if (selectedRows.every(owner.ownsRow)) {
          canonicalConversation = selectedRows.length === 1 && selectedRows[0]?.id === conversationId
            ? selectedRows[0]
            : null
          canonicalLookupSucceeded = true
        }
      } catch {
        // A selected conversation outside page one must never retain a stale
        // allow decision when its canonical projection cannot be refreshed.
      }
      if (
        !owner.isCurrent() || !isCurrentConversationView(viewSequence, conversationId, organizationContext)
        || projectionGeneration !== conversationProjectionGeneration
      ) return
      if (canonicalConversation) {
        replaceLocalConversationSnapshot(conversationId, withConfirmedReply(canonicalConversation))
      } else if (canonicalLookupSucceeded) {
        drafts.delete(destination.value)
        conversations.value = conversations.value.filter(row => row.id !== conversationId)
        selectedConversation.value = null
        stopMessagesContentResizeObserver()
        messageViewportFollowingBottom = true
      } else {
        incompleteDetail = true
        updateLocalConversationIdentityReviewState(conversationId, unavailableIdentityReviewState())
      }
    }
    // Pagination extends the list only. A queued sync owns the transcript read.
    if (silent && !append && selectedConversation.value) {
      const conversationId = selectedConversation.value.id
      const viewSequence = conversationViewSequence
      const quoteOwner = captureReplyContext()
      const messageResponse = await channelsService.messages(conversationId, { limit: 100 }, quoteOwner ?? owner.organizationId)
      if (!owner.isCurrent() || (quoteOwner && !quoteOwner.isCurrent())) return
      if (
        !isCurrentConversationView(viewSequence, conversationId, organizationContext)
        || projectionGeneration !== conversationProjectionGeneration
      ) return
      const latest = unwrapListResponse<InboxMessageEnvelope>(messageResponse, 'messages')
        .map(row => normalizeMessage(row, quoteOwner))
        .sort(compareMessageIngestionOrder)
      // A busy thread can move by more than one page while the tab is hidden.
      // Keep the visible transcript intact until we reach its last confirmed row.
      const total = totalFromResponse(messageResponse)
      const anchor = lastTranscriptMessageID
      const received = new Map(latest.map(message => [message.id, message]))
      if (anchor && latest.length === 100 && !received.has(anchor)) {
        transcriptGapSequence = viewSequence
        let cursor = latest[0]
        while (cursor && !received.has(anchor) && received.size < total) {
          const page = await channelsService.messages(conversationId, {
            before: cursor.id,
            limit: 100,
          }, quoteOwner ?? owner.organizationId)
          if (
            !owner.isCurrent() || (quoteOwner && !quoteOwner.isCurrent())
            || !isCurrentConversationView(viewSequence, conversationId, organizationContext)
            || projectionGeneration !== conversationProjectionGeneration
          ) return
          const older = unwrapListResponse<InboxMessageEnvelope>(page, 'messages')
          if (!older.length || older.length > 100) return
          for (const row of older) {
            const message = normalizeMessage(row, quoteOwner)
            // The before cursor is exclusive. A repeated or out-of-order page
            // must not trigger a loop or advance the conversation's read cursor.
            if (received.has(message.id) || compareMessageIngestionOrder(message, cursor) >= 0) return
            received.set(message.id, message)
            cursor = message
          }
        }
        if (!received.has(anchor)) return
      }
      const shouldFollowLatestMessage = isMessageViewportNearBottom()
      const merged = new Map(messages.value.map(message => [message.id, message]))
      for (const message of received.values()) {
        merged.set(message.id, mergeTranscriptRow(merged.get(message.id), message))
      }
      messageTotal.value = total
      messages.value = [...merged.values()].sort(compareMessageIngestionOrder)
      lastTranscriptMessageID = latest.at(-1)?.id ?? anchor
      transcriptGapSequence = null
      // A live read can finish before the request that opened this conversation.
      // Show the newer snapshot now and leave the older response superseded.
      if (loadingMessages.value) {
        loadingMessages.value = false
        await presentOpeningTranscript(selectedConversation.value, viewSequence, organizationContext)
        syncComplete = !incompleteDetail
        return
      }
      if (shouldFollowLatestMessage) {
        // A smooth scroll returns before the viewport reaches its destination.
        // Use an immediate positioning step whenever this refresh may advance
        // the read cursor, then verify the boundary again below.
        const willAcknowledge = selectedConversation.value.unread_count > 0
          && document.visibilityState === 'visible'
          && document.hasFocus()
        await scrollMessagesToBottom(!willAcknowledge)
      }
      if (
        shouldFollowLatestMessage
        && owner.isCurrent()
        && document.visibilityState === 'visible'
        && document.hasFocus()
        && isMessageViewportNearBottom()
      ) {
        // A slow read receipt must not hold the Inbox refresh queue. The cursor
        // helper serializes writes and rechecks the latest visible boundary.
        const snapshot = selectedConversation.value
        void markOpenConversationRead(snapshot, viewSequence, organizationContext).catch(() => {
          // Keep the covered event's one recovery read only for this snapshot.
          if (
            coversPendingSync && viewMounted && owner.isCurrent()
            && projectionGeneration === conversationProjectionGeneration
            && isCurrentConversationView(viewSequence, conversationId, organizationContext)
            && selectedConversation.value === snapshot
            && !refreshInFlight && !refreshQueued && !reloadQueued && syncDebounceTimer === null
          ) scheduleChannelRefresh()
        })
      }
    }
    syncComplete = !incompleteDetail
  } catch (error) {
    if ((!silent || source === 'manual') && owner.isCurrent() && projectionGeneration === conversationProjectionGeneration) {
      toast.error('Channels could not be loaded', getErrorMessage(error))
    }
  } finally {
    // Only the current workspace can finish its initial load. A new selection
    // may still be waiting for the shared browser selection to catch up.
    if ((!silent || resumesWorkspace) && isCurrentOrganizationContext(organizationContext)) {
      // Keep Retry until the first account list is usable. A newer Page
      // confirmation or a conversation-only outage must leave connections visible.
      const missingAccounts = accountListRevision < accountRevision
      workspaceReadUnavailable.value = openingWorkspace && (!owner.isCurrent() || missingAccounts)
      loading.value = workspaceReadUnavailable.value
    }
    if (filterRead && !reloadQueued && filterDebounceTimer.value === null) filtering.value = false
    const nextPage = appendQueued
    appendQueued = false
    loadingMore.value = false
    inboxAccountRead.value = undefined
    repliesDuringRefresh.clear()
    refreshInFlight = false
    // Keep one catch-up if the covering request failed. Its own timer is
    // consumed before load starts, so a second failure cannot retry itself.
    if (
      coversPendingSync && !syncComplete && viewMounted && owner.isCurrent()
      && projectionGeneration === conversationProjectionGeneration
      && !refreshQueued && !reloadQueued && syncDebounceTimer === null
    ) scheduleChannelRefresh()
    if (reloadQueued && viewMounted && activeOrganizationId.value) {
      reloadQueued = false
      refreshQueued = false
      // If the user kept typing, the newest timer owns the next request.
      if (filterDebounceTimer.value === null) void load()
    } else if (
      nextPage && viewMounted && owner.isCurrent()
      && conversations.value.length < conversationTotal.value
    ) {
      // A queued page-one sync still runs when this user-requested page settles.
      void load(true, true)
    } else if (refreshQueued && viewMounted) {
      const queued = refreshQueued
      refreshQueued = false
      void load(true, false, queued)
    }
  }
}

function loadMoreConversations() {
  if (loadingMore.value || filterDebounceTimer.value !== null) return
  if (refreshInFlight) {
    appendQueued = true
    loadingMore.value = true
    return
  }
  void load(true, true)
}

function scheduleChannelRefresh(delay = 300) {
  if (document.visibilityState !== 'visible') return
  if (syncDebounceTimer !== null) {
    // Let the first event set the deadline, even on a continuously busy Inbox.
    // Focus, reconnect, polling and send completion can still bring it forward.
    if (delay > 0) return
    window.clearTimeout(syncDebounceTimer)
  }
  syncDebounceTimer = window.setTimeout(() => {
    syncDebounceTimer = null
    void load(true)
  }, delay)
}

function scheduleMessageViewportReadCheck() {
  if (messageViewportScrollFrame !== null) return
  messageViewportScrollFrame = window.requestAnimationFrame(() => {
    messageViewportScrollFrame = null
    const conversation = selectedConversation.value
    const viewSequence = conversationViewSequence
    const organizationContext = captureOrganizationContext()
    if (
      !conversation
      || document.visibilityState !== 'visible'
      || !document.hasFocus()
      || !isMessageViewportNearBottom()
    ) return
    void markOpenConversationRead(conversation, viewSequence, organizationContext).catch(() => {
      // Preserve the unread marker. Focus, realtime, polling, or another
      // bottom scroll will retry the exact visible boundary.
    })
  })
}

function handleMessageViewportScroll() {
  const viewport = messagesViewport.value
  // A resize can rewrap the transcript before the browser delivers the scroll
  // event from our last move to the bottom. Its original position still counts.
  const completedBottomScroll = pendingBottomScroll !== null
    && pendingBottomScroll.viewport === viewport
    && pendingBottomScroll.top === viewport.scrollTop
  pendingBottomScroll = null
  messageViewportFollowingBottom = completedBottomScroll || isMessageViewportNearBottom()
  scheduleMessageViewportReadCheck()
}

function applyInboxMessageStatus(event: InboxActivityEvent) {
  const isStatusActivity = event.type === 'status_update'
    || (event.type === 'realtime_sync' && event.payload?.kind === 'message_status_changed')
  if (!isStatusActivity) return false

  const messageID = event.payload?.message_id
  const status = event.payload?.status
  if (typeof messageID === 'string' && typeof status === 'string') {
    const message = messages.value.find(item => item.id === messageID)
    if (message) message.status = deliveryStatus(message, status)
  }
  return true
}

function handleInboxActivity(event: InboxActivityEvent) {
  if (applyInboxMessageStatus(event)) return
  if (isInboxContentRefreshActivity(event)) scheduleChannelRefresh()
}

function catchUpInbox() {
  if (document.visibilityState !== 'visible') return
  void wsService.connect()
  scheduleChannelRefresh(0)
}

function handleOnline() {
  void wsService.connect()
  if (document.visibilityState === 'visible') scheduleChannelRefresh(0)
}

async function selectConversation(conversation: InboxConversation) {
  const organizationContext = captureOrganizationContext()
  const owner = captureChannelReadOwner(organizationContext)
  if (!owner?.ownsRow(conversation)) return
  const viewSequence = ++conversationViewSequence
  lastTranscriptMessageID = undefined
  transcriptGapSequence = null
  stopMessagesContentResizeObserver()
  messageViewportFollowingBottom = true
  selectedConversation.value = conversation
  messages.value = []
  messageTotal.value = 0
  loadingOlderMessages.value = false
  aiStateUpdating.value = false
  if (isWorkspaceRail.value) isWorkspaceOpen.value = true
  loadingMessages.value = true
  let loaded = false
  try {
    const quoteOwner = captureReplyContext()
    const response = await channelsService.messages(conversation.id, { limit: 100 }, quoteOwner ?? owner.organizationId)
    if (!owner.isCurrent() || !loadingMessages.value || (quoteOwner && !quoteOwner.isCurrent())) return
    if (!isCurrentConversationView(viewSequence, conversation.id, organizationContext)) return
    const opening = unwrapListResponse<InboxMessageEnvelope>(response, 'messages')
      .map(row => normalizeMessage(row, quoteOwner))
      .sort(compareMessageIngestionOrder)
    // The composer stays active while opening. Keep any confirmed replies absent
    // from this snapshot, but only the fetched page can establish a read boundary.
    const merged = new Map(opening.map(message => [message.id, message]))
    const fetchedCount = merged.size
    for (const reply of messages.value) {
      const fetched = merged.get(reply.id)
      merged.set(reply.id, fetched ? mergeTranscriptRow(reply, fetched) : reply)
    }
    messages.value = [...merged.values()].sort(compareMessageIngestionOrder)
    messageTotal.value = totalFromResponse(response) + (merged.size - fetchedCount)
    lastTranscriptMessageID = opening.at(-1)?.id
    loaded = true
  } catch (error) {
    if (owner.isCurrent() && loadingMessages.value && isCurrentConversationView(viewSequence, conversation.id, organizationContext)) {
      toast.error('Messages could not be loaded', getErrorMessage(error))
    }
  } finally {
    if (isCurrentConversationView(viewSequence, conversation.id, organizationContext)) {
      loadingMessages.value = false
    }
  }

  if (!loaded || !isCurrentConversationView(viewSequence, conversation.id, organizationContext)) return
  await presentOpeningTranscript(conversation, viewSequence, organizationContext)
}

async function presentOpeningTranscript(
  conversation: InboxConversation,
  viewSequence: number,
  organizationContext: OrganizationRequestContext,
) {
  await scrollMessagesToBottom(false, () =>
    isCurrentConversationView(viewSequence, conversation.id, organizationContext),
  )
  if (!isCurrentConversationView(viewSequence, conversation.id, organizationContext)) return
  startMessagesContentResizeObserver(viewSequence, conversation.id, organizationContext)

  // A tab switch can happen while the transcript request is in flight. Keep
  // the viewport ready at the latest message, but do not acknowledge anything
  // until this document is actually active and the bottom boundary is proven.
  if (
    document.visibilityState !== 'visible'
    || !document.hasFocus()
    || !messagesViewport.value
    || !isMessageViewportNearBottom()
  ) return

  // Rendering and positioning the transcript must never wait on the cursor
  // mutation. The exact visible boundary is posted only after the scroll.
  void markOpenConversationRead(conversation, viewSequence, organizationContext).catch(error => {
    if (isCurrentConversationView(viewSequence, conversation.id, organizationContext)) {
      toast.error('Read state could not be updated', getErrorMessage(error))
    }
  })
}

function closeMobileConversation() {
  conversationViewSequence += 1
  stopMessagesContentResizeObserver()
  messageViewportFollowingBottom = true
  selectedConversation.value = null
  isWorkspaceOpen.value = false
  messages.value = []
  messageTotal.value = 0
  loadingMessages.value = false
  loadingOlderMessages.value = false
  aiStateUpdating.value = false
}

function resetOrganizationScopedInboxState(organizationId: string | null) {
  bookingSettingsRequest += 1
  bookingSettingsSaving.value = false
  bookingSettingsError.value = ''
  conversationProjectionGeneration += 1
  conversationViewSequence += 1
  stopMessagesContentResizeObserver()
  messageViewportFollowingBottom = true
  accounts.value = []
  inboxAccountRead.value = undefined
  messengerSaveReview.value = null
  conversations.value = []
  selectedConversation.value = null
  messages.value = []
  settingsAccount.value = null
  createdConnection.value = null
  isWorkspaceOpen.value = false
  isIdentityReviewOpen.value = false
  showConnect.value = false
  conversationPage.value = 1
  conversationTotal.value = 0
  messageTotal.value = 0
  drafts.clear()
  workspaceReadUnavailable.value = false
  loading.value = Boolean(organizationId)
  filtering.value = false
  loadingMessages.value = false
  loadingMore.value = false
  loadingOlderMessages.value = false
  aiStateUpdating.value = false
  pendingReadCursors.clear()
}

async function loadOlderMessages() {
  const conversation = selectedConversation.value
  const oldest = messages.value[0]
  if (!conversation || !oldest || loadingOlderMessages.value || !hasOlderMessages.value) return
  const organizationContext = captureOrganizationContext()
  const owner = captureChannelReadOwner(organizationContext)
  if (!owner?.ownsRow(conversation)) return
  const viewSequence = conversationViewSequence
  const viewport = messagesViewport.value
  const previousScrollHeight = viewport?.scrollHeight ?? 0
  const previousScrollTop = viewport?.scrollTop ?? 0
  loadingOlderMessages.value = true
  try {
    const quoteOwner = captureReplyContext()
    const response = await channelsService.messages(conversation.id, {
      before: oldest.id,
      limit: 100,
    }, quoteOwner ?? owner.organizationId)
    if (!owner.isCurrent() || (quoteOwner && !quoteOwner.isCurrent())) return
    if (!isCurrentConversationView(viewSequence, conversation.id, organizationContext)) return
    const older = unwrapListResponse<InboxMessageEnvelope>(response, 'messages')
      .map(row => normalizeMessage(row, quoteOwner))
      .reverse()
    messageTotal.value = totalFromResponse(response)
    const existingIDs = new Set(messages.value.map((message) => message.id))
    messages.value = [
      ...older.filter((message) => !existingIDs.has(message.id)),
      ...messages.value,
    ]
    await nextTick()
    if (
      isCurrentConversationView(viewSequence, conversation.id, organizationContext) &&
      viewport &&
      messagesViewport.value === viewport
    ) {
      viewport.scrollTop = previousScrollTop + (viewport.scrollHeight - previousScrollHeight)
    }
  } catch (error) {
    if (owner.isCurrent() && isCurrentConversationView(viewSequence, conversation.id, organizationContext)) {
      toast.error('Older messages could not be loaded', getErrorMessage(error))
    }
  } finally {
    if (isCurrentConversationView(viewSequence, conversation.id, organizationContext)) {
      loadingOlderMessages.value = false
    }
  }
}

async function sendMessage() {
  const conversation = selectedConversation.value
  const messageText = composer.value.trim()
  if (!conversation || !messageText || sending.value) return
  const threadsTarget =
    conversation.channel === 'threads'
      ? threadsPublicEngagementTarget(conversation)
      : null
  if (conversation.channel === 'threads' && !threadsTarget) {
    toast.warning(
      'Select an existing public Threads reply or mention before replying.',
    )
    return
  }
  if (!canSendText.value) return
  const organizationContext = captureOrganizationContext()
  const viewSequence = conversationViewSequence
  const owner = captureChannelReadOwner(organizationContext)
  if (!owner?.ownsRow(conversation)) return
  const scope = sendScope.value
  const target = destination.value
  const state = drafts.get(target)
  if (!state?.edit || checkBeforeResending.value) return
  const submitted = state.edit
  const prior = state.review.get(messageText)
  let requestKey: string | undefined
  const ownsDraft = () => owner.isCurrent() && drafts.get(target) === state
  const stillSelected = () => ownsDraft() && destination.value === target
  const rememberReply = (status: ReplyReview['status']) => {
    if (!ownsDraft()) return
    // An interrupted retry cannot make the original attempt less ambiguous.
    if (prior && status === 'not-sent') return
    state.review.set(messageText, { text: messageText, status, requestKey })
  }
  const sameView = () => stillSelected() && isCurrentConversationView(viewSequence, conversation.id, organizationContext)
  const acknowledgeDraft = () => {
    if (!ownsDraft()) return
    state.review.delete(messageText)
    if (state.edit === submitted) state.edit = undefined
    // The original response cannot be inserted into a reopened transcript.
    if (stillSelected() && !sameView()) scheduleChannelRefresh(0)
  }
  inFlight.add(scope)
  try {
    if (conversation.channel === 'whatsapp') {
      const organizationId = organizationContext.organizationId
      const serviceWindowEndsAt = conversation.service_window_ends_at
      if (!organizationId || !serviceWindowEndsAt) return
      const attempt = await getOrCreateLegacyWhatsAppReplyAttempt({
        organizationId,
        conversationId: conversation.id,
        body: messageText,
        serviceWindowEndsAt,
      })
      // The legacy endpoint keeps one retry key per conversation. Once that
      // key changes, the older text must be checked before a fresh send.
      for (const notice of state.review.values()) {
        if (notice.requestKey && notice.requestKey !== attempt.key) notice.status = 'check-first'
      }
      if (!sameView() || !canSendText.value || prior?.status === 'check-first') {
        // A newly-created key has not reached the server and is safe to drop.
        // A reused key represents an earlier ambiguous request and must remain.
        if (!attempt.reused) {
          clearLegacyWhatsAppReplyAttempt(
            { organizationId, conversationId: conversation.id },
            attempt.key,
          )
        }
        rememberReply('not-sent')
        return
      }
      requestKey = attempt.key
      const response = await channelsService.replyLegacyWhatsApp(conversation.id, {
        type: 'text',
        content: { body: messageText },
        idempotency_key: attempt.key,
      }, organizationId)
      const result = unwrapItemResponse<LegacyWhatsAppMessage>(response)
      const message = normalizeLegacyWhatsAppMessage(result)
      const replyAcknowledged = acknowledgedLegacyWhatsAppStatuses.has(message.status)
      let acknowledgedAttemptCleanupFailed = false
      if (replyAcknowledged) {
        try {
          clearLegacyWhatsAppReplyAttempt(
            { organizationId, conversationId: conversation.id },
            attempt.key,
          )
        } catch (error) {
          if (error instanceof LegacyWhatsAppReplyAttemptStorageError) {
            acknowledgedAttemptCleanupFailed = true
          } else {
            throw error
          }
        }
      }
      // A settled response belongs to the original conversation even if the
      // operator switched away while it was in flight. Retire its retry key
      // before applying the view guard, otherwise a later same-body send could
      // replay the already-sent backend row. Retire only that exact draft.
      if (replyAcknowledged) acknowledgeDraft()
      else rememberReply('unconfirmed')
      if (!sameView()) return
      const follow = acceptReply(conversation, message, attempt.reused, false)
      if (replyAcknowledged) {
        if (acknowledgedAttemptCleanupFailed) {
          toast.warning(
            'WhatsApp reply sent',
            'The server confirmed the reply, but secure retry state could not be cleared. Open native Chat before sending another reply.',
          )
        }
      }
      if (follow) void scrollMessagesToBottom(true, sameView)
      scheduleChannelRefresh(0)
      return
    }

    // The outbox verifies the destination and payload on a repeated key.
    requestKey = prior?.requestKey ?? crypto.randomUUID()
    const payload: Record<string, unknown> = {
      idempotency_key: requestKey,
      purpose: 'service',
      parts: [{ type: 'text', text: messageText }],
    }
    if (threadsTarget) {
      payload.reply_to_external_id = threadsTarget.externalId
    }
    const decisionAtSend = conversationProjectionGeneration
    const response = await channelsService.send(conversation.id, payload)
    const result = unwrapItemResponse<ChannelSendResult>(response)
    if (result.idempotent === true && !confirmsPreviousSend(result, conversation, owner.organizationId, requestKey)) {
      throw new Error('The previous reply could not be confirmed.')
    }
    const message = normalizeMessage(result)
    acknowledgeDraft()
    if (!sameView()) return
    const pause = conversationProjectionGeneration === decisionAtSend && selectedConversation.value === conversation
    if (acceptReply(conversation, message, result.idempotent === true, pause)) {
      void scrollMessagesToBottom(true, sameView)
    }
    scheduleChannelRefresh(0)
  } catch (error) {
    const status = (error as { response?: { status?: number } })?.response?.status
    const notSent = !requestKey || (conversation.channel === 'whatsapp' && (status === 404 || status === 409))
    rememberReply(notSent ? 'not-sent' : 'unconfirmed')
    if (sameView() || (stillSelected() && state.edit === submitted)) {
      if (
        conversation.channel === 'whatsapp' &&
        error instanceof LegacyWhatsAppReplyAttemptStorageError
      ) {
        toast.error(
          'WhatsApp reply unavailable',
          'Secure retry storage is unavailable. No message was sent; open native Chat to reply safely.',
        )
      } else if (conversation.channel === 'whatsapp' && status === 404) {
        toast.error(
          'WhatsApp reply unavailable',
          'Omnichannel direct reply is not enabled on this server. No message was sent.',
        )
      } else if (conversation.channel === 'whatsapp' && status === 409) {
        toast.warning('WhatsApp reply unavailable', getErrorMessage(error))
      } else {
        const title = notSent
          ? i18n.global.t('chat.composer.replyReview.failedTitle')
          : i18n.global.t('chat.composer.replyReview.uncertainTitle')
        toast.error(title, getErrorMessage(error))
      }
    }
  } finally {
    inFlight.delete(scope)
  }
}

function updateLocalConversationAIState(
  conversationId: string,
  paused: boolean,
  reason = '',
  effectiveAIState?: ContactIdentityReviewEffectiveState,
) {
  const selected = selectedConversation.value
  if (selected?.id === conversationId) {
    selected.ai_paused = paused
    selected.ai_pause_reason = reason || undefined
    if (effectiveAIState) selected.identity_review_ai_state = effectiveAIState
  }
  const listed = conversations.value.find(conversation => conversation.id === conversationId)
  if (listed && listed !== selected) {
    listed.ai_paused = paused
    listed.ai_pause_reason = reason || undefined
    if (effectiveAIState) listed.identity_review_ai_state = effectiveAIState
  }
}

async function toggleConversationAI() {
  const conversation = selectedConversation.value
  if (!conversation || !canControlConversationAI.value || aiStateUpdating.value) return
  const organizationContext = captureOrganizationContext()
  const viewSequence = conversationViewSequence
  const paused = !conversation.ai_paused
  aiStateUpdating.value = true
  try {
    const response = await channelsService.setAIState(conversation.id, paused)
    const state = unwrapItemResponse<{
      conversation_id: string
      ai_paused: boolean
      ai_pause_reason?: string
      identity_review_ai_state: ContactIdentityReviewEffectiveState
    }>(response)
    if (!isCurrentConversationView(viewSequence, conversation.id, organizationContext)) return
    conversationProjectionGeneration += 1
    if (refreshInFlight) void load(true)
    updateLocalConversationAIState(
      conversation.id,
      state.ai_paused,
      state.ai_pause_reason,
      state.identity_review_ai_state,
    )
    if (state.ai_paused) {
      toast.success('AI replies paused', 'Only human replies will be sent in this conversation.')
    } else if (effectiveAIIsAllowed(state.identity_review_ai_state)) {
      toast.success('AI replies resumed', 'The next eligible customer message can receive an automatic reply.')
    } else {
      toast.warning(
        'Conversation pause removed',
        'Automated replies remain blocked until the identity review is resolved.',
      )
    }
  } catch (error) {
    if (isCurrentConversationView(viewSequence, conversation.id, organizationContext)) {
      toast.error('AI reply state was not changed', getErrorMessage(error))
    }
  } finally {
    if (isCurrentConversationView(viewSequence, conversation.id, organizationContext)) {
      aiStateUpdating.value = false
    }
  }
}

const identityReviewInvalidation = ref<IdentityReviewScope | null>(null)

async function refreshAfterIdentityReview(state: ContactIdentityReviewEffectiveState) {
  const conversationID = selectedConversation.value?.id
  if (conversationID) {
    // Invalidate any older same-organization list response before projecting
    // the durable decision. The queued canonical refresh may then replace it.
    conversationProjectionGeneration += 1
    const selected = selectedConversation.value
    if (selected?.id === conversationID) selected.identity_review_ai_state = state
    const listed = conversations.value.find(conversation => conversation.id === conversationID)
    if (listed) listed.identity_review_ai_state = state
  }
  await load(true)
}

async function connectAccount() {
  if (newAccount.channel === 'messenger') {
    toast.warning('Messenger must be connected through managed Facebook authorization')
    return
  }
  if (newAccount.channel === 'instagram' && !metaInstagramStaticConnectionAvailable.value) {
    toast.warning(
      metaInstagramAvailability.value === 'managed'
        ? 'This workspace connects Instagram through managed Instagram authorization'
        : 'Instagram connection policy is not available yet',
    )
    return
  }
  if (
    !newAccount.name.trim() ||
    !newAccount.external_account_id.trim() ||
    !newAccount.relay_url.trim()
  ) {
    toast.warning('Connection name, external account ID and HTTPS relay URL are required')
    return
  }
  try {
    const meta = connectableChannels.value.find(channel => channel.key === newAccount.channel)
    if (!meta) {
      toast.warning('This channel is not included in the active workspace plan')
      return
    }
    const response = await channelsService.createAccount({
      channel: newAccount.channel,
      provider: meta.provider,
      name: newAccount.name.trim(),
      external_account_id: newAccount.external_account_id.trim(),
      config: {
        relay_url: newAccount.relay_url.trim(),
      },
    })
    const created = unwrapItemResponse<CreatedConnection>(response)
    createdConnection.value = created
    showConnect.value = false
    newAccount.name = ''
    newAccount.external_account_id = ''
    newAccount.relay_url = ''
    toast.success('Connection created', 'Copy the one-time signing secret now; it will not be shown again.')
    await load()
  } catch (error) {
    toast.error('Connection was not created', getErrorMessage(error))
  }
}

function isMetaMessengerContextCurrent(organizationId: string, version: number) {
  return (
    organizationId.length > 0 &&
    activeOrganizationId.value === organizationId &&
    metaMessengerContextVersion === version
  )
}

function metaMessengerNeedsSubscriptionReconciliation(account: ChannelAccount) {
  return (
    isManagedMetaMessenger(account) &&
    account.meta_subscription_reconciliation_required
  )
}

function metaInstagramNeedsSubscriptionReconciliation(account: ChannelAccount) {
  return (
    isManagedMetaInstagram(account) &&
    account.meta_subscription_reconciliation_required
  )
}

function metaInstagramCanReconcile(account: ChannelAccount) {
  if (!metaInstagramNeedsSubscriptionReconciliation(account)) return false
  return metaInstagramReconciliationAvailable(
    metaInstagramStatus.value,
    account.meta_subscription_reconciliation_desired_state,
  )
}

function setMetaMessengerSelection(
  selection: MetaMessengerSelection,
  organizationId: string,
  reconnectTarget: Pick<ChannelAccount, 'id' | 'name'> | null = null,
) {
  if (selection.workspace.organization_id !== organizationId) {
    throw new MetaMessengerOrganizationChangedError()
  }
  metaMessengerSelection.value = selection
  metaMessengerSelectionOrganizationId.value = organizationId
  metaMessengerReconnectTarget.value = reconnectTarget
  const eligible = selection.pages.filter(canSelectMessengerPage)
  selectedMetaMessengerPageKey.value = eligible.length === 1 ? metaMessengerPageKey(eligible[0]) : ''
}

// Keep first-login guidance beside the action. A top-right toast covers
// the Facebook button on desktop and can stay open under the pointer.
watch(
  [showConnect, () => newAccount.channel, activeOrganizationId, () => authStore.user?.id,
    canManageMetaMessenger, metaMessengerOnboardingReady],
  () => { messengerLoginError.value = null },
  { flush: 'sync' },
)

async function connectMetaMessenger() {
  if (
    needsMessengerSaveCheck() ||
    !canManageMetaMessenger.value ||
    !metaMessengerOnboardingReady.value ||
    metaMessengerBusy.value
  ) return
  const organizationId = activeOrganizationId.value
  if (!organizationId) {
    toast.error('Select a workspace before connecting Messenger')
    return
  }
  const contextVersion = metaMessengerContextVersion
  const controller = new AbortController()
  const isCurrent = () => !controller.signal.aborted && isMetaMessengerContextCurrent(organizationId, contextVersion)
    && metaMessengerOnboardingReady.value
    && showConnect.value && newAccount.channel === 'messenger' && canManageMetaMessenger.value
  messengerSaveReview.value = null
  messengerLoginError.value = null
  // The login belongs to this opening of the Connect panel, even if the user returns immediately.
  const stopWatching = watch(
    [showConnect, () => newAccount.channel, canManageMetaMessenger, metaMessengerOnboardingReady],
    () => controller.abort(),
    { flush: 'sync' },
  )
  metaMessengerAuthorizationController.value?.abort()
  metaMessengerAuthorizationController.value = controller
  metaMessengerBusy.value = true
  try {
    const selection = await metaMessengerOnboarding.begin(
      organizationId,
      isCurrent,
      controller.signal,
    )
    if (!isCurrent()) return
    stopWatching()
    setMetaMessengerSelection(selection, organizationId)
    showConnect.value = false
  } catch (error) {
    if (
      isCurrent() &&
      !(error instanceof MetaMessengerAuthorizationCancelledError) &&
      !(error instanceof MetaMessengerOrganizationChangedError)
    ) {
      messengerLoginError.value = {
        title: i18n.global.t('accounts.messengerPagePicker.authorizationFailed'),
        detail: getErrorMessage(error),
      }
    }
  } finally {
    stopWatching()
    if (metaMessengerAuthorizationController.value === controller) {
      metaMessengerAuthorizationController.value = null
    }
    if (isMetaMessengerContextCurrent(organizationId, contextVersion)) {
      metaMessengerBusy.value = false
    }
  }
}

// Keep the error next to the retry control until this account is closed,
// the staff context changes or a fresh attempt begins.
watch(
  [() => settingsAccount.value?.id, () => settingsAccount.value?.external_account_id,
    activeOrganizationId, () => authStore.user?.id, canManageMetaMessenger, metaMessengerOnboardingReady],
  () => { messengerReconnectError.value = null },
  { flush: 'sync' },
)

async function reconnectMetaMessenger(account: ChannelAccount) {
  if (
    needsMessengerSaveCheck(account) ||
    !canManageMetaMessenger.value ||
    !metaMessengerOnboardingReady.value ||
    !isManagedMetaMessenger(account) ||
    metaMessengerBusy.value
  ) return
  const organizationId = activeOrganizationId.value
  if (!organizationId) return
  const contextVersion = metaMessengerContextVersion
  const pageId = account.external_account_id
  const controller = new AbortController()
  const isCurrent = () => {
    const current = settingsAccount.value
    return !controller.signal.aborted && isMetaMessengerContextCurrent(organizationId, contextVersion)
      && canManageMetaMessenger.value && metaMessengerOnboardingReady.value
      && current?.id === account.id && current.external_account_id === pageId
      && isManagedMetaMessenger(current)
  }
  messengerReconnectError.value = null
  if (messengerSaveReview.value?.pageId === pageId && !needsMessengerSaveCheck()) {
    messengerSaveReview.value = null
  }
  metaMessengerMissingPage.value = false
  metaMessengerAuthorizationController.value?.abort()
  metaMessengerAuthorizationController.value = controller
  metaMessengerBusy.value = true
  // Closing settings ends this attempt even if the same account is immediately reopened.
  // Refreshing an open account with unchanged IDs must not interrupt Facebook login.
  const stopWatching = watch(
    [() => settingsAccount.value?.id, () => settingsAccount.value?.external_account_id],
    () => controller.abort(),
    { flush: 'sync' },
  )
  try {
    const selection = await metaMessengerOnboarding.reconnect(
      account.id,
      organizationId,
      isCurrent,
      controller.signal,
    )
    if (!isCurrent()) return
    // Facebook can return other owned Pages. Reconnect can only rotate the saved Page.
    const pages = selection.pages.filter(page => pageId && page.page_id === pageId)
    if (!pages.length) {
      metaMessengerMissingPage.value = true
      return
    }
    setMetaMessengerSelection({ ...selection, pages }, organizationId, { id: account.id, name: account.name })
    stopWatching()
    settingsAccount.value = null
  } catch (error) {
    if (
      isCurrent() &&
      !(error instanceof MetaMessengerAuthorizationCancelledError) &&
      !(error instanceof MetaMessengerOrganizationChangedError)
    ) {
      messengerReconnectError.value = getErrorMessage(error)
    }
  } finally {
    stopWatching()
    if (metaMessengerAuthorizationController.value === controller) {
      metaMessengerAuthorizationController.value = null
    }
    if (isMetaMessengerContextCurrent(organizationId, contextVersion)) {
      metaMessengerBusy.value = false
    }
  }
}

function cancelMetaMessengerAuthorization() {
  if (!metaMessengerAuthorizationController.value) return
  metaMessengerAuthorizationController.value.abort()
  metaMessengerAuthorizationController.value = null
  metaMessengerContextVersion += 1
  metaMessengerBusy.value = false
  closeMetaMessengerSelection()
  toast.error('Messenger authorization was cancelled')
}

function closeMetaMessengerSelection() {
  metaMessengerSelection.value = null
  metaMessengerSelectionOrganizationId.value = ''
  selectedMetaMessengerPageKey.value = ''
  metaMessengerReconnectTarget.value = null
}

// A fulfilled request alone cannot prove a Page was saved or activated.
// Never use a response for a different workspace, Page or linked record.
function applyConfirmedMessengerResult(
  response: { status: number; data: { status?: string; data?: {
    account?: ChannelAccount & { organization_id?: string }
    onboarding_state?: string
    registry_recognized?: boolean
    subscription_verified?: boolean
    activated?: boolean
  } } },
  organizationId: string,
  pageId: string | undefined,
  accountId: string | undefined,
  phase: 'save' | 'activate',
) {
  const result = response?.data?.data
  const account = result?.account
  if (
    response?.status !== 200 || response.data?.status !== 'success' || !result || !account ||
    typeof account.id !== 'string' || !account.id.trim() || account.organization_id !== organizationId ||
    !pageId || account.external_account_id !== pageId || !isManagedMetaMessenger(account) ||
    (accountId !== undefined && account.id !== accountId) ||
    account.meta_subscription_reconciliation_required !== false || account.config?.ai_reply_enabled !== false
  ) return false
  const confirmed = phase === 'activate'
    ? result.activated === true && account.status === 'active' && account.config.outbound_enabled === true
    : result.onboarding_state === 'awaiting_health_and_approval' &&
      result.registry_recognized === true && result.subscription_verified === true &&
      account.status === 'pending' && account.config.outbound_enabled === false
  if (!confirmed || typeof account.name !== 'string' || !account.name.trim()) return false

  // The write returned the committed Page. A failed refresh must not hide it
  // or bring back an approval that already succeeded. Only the list query
  // computes outbox counts, so retain those until its next successful read.
  const rows = [...accounts.value]
  const index = rows.findIndex(row => row.id === account.id)
  if (index === -1) {
    rows.unshift(account)
  } else {
    const previous = rows[index]!
    if (previous.external_account_id !== pageId || !isManagedMetaMessenger(previous)) return false
    rows[index] = { ...account, outbox_pending: previous.outbox_pending, outbox_failed: previous.outbox_failed }
  }
  publishChannelAccounts(rows, ++accountRequestSequence)
  return true
}

// Both a local expiry before submission and a confirmed pre-save timeout
// can offer a new login. Ambiguous responses must still check the account.
function retryMessengerSelection(selection: MetaMessengerSelection, pageId: string, reconnectAccountId?: string) {
  const detail = messengerSupportDetail(
    i18n.global.t('accounts.messengerPagePicker.setupTimeout'), selection.support_reference,
  )
  const title = i18n.global.t('accounts.messengerPagePicker.authorizationFailed')
  if (!reconnectAccountId && newAccount.channel === 'messenger') {
    showConnect.value = true
    messengerLoginError.value = { title, detail }
    return
  }
  const original = accounts.value.find(row =>
    row.id === reconnectAccountId && row.external_account_id === pageId && isManagedMetaMessenger(row),
  )
  if (original && !settingsAccount.value && !bookingSettingsSaving.value) {
    openAccountSettings(original)
    messengerReconnectError.value = detail
  } else {
    toast.error(title, detail)
  }
}

function remainingMessengerSelectionTime(selection: MetaMessengerSelection) {
  const deadline = Date.parse(selection.expires_at)
  return Number.isFinite(deadline) ? Math.max(0, deadline - Date.now()) : 0
}

function expireMessengerSelection(selection: MetaMessengerSelection) {
  if (metaMessengerSelection.value !== selection || metaMessengerBusy.value) return
  const target = metaMessengerReconnectTarget.value
  const current = activeOrganizationId.value === metaMessengerSelectionOrganizationId.value
  closeMetaMessengerSelection()
  if (!current || !canManageMetaMessenger.value || !metaMessengerOnboardingReady.value) return
  // Reconnect was limited to the saved Page when this picker opened.
  retryMessengerSelection(selection, selection.pages[0]?.page_id, target?.id)
}

watch([metaMessengerSelection, metaMessengerBusy], ([selection, busy], _, onCleanup) => {
  if (!selection || busy || !selection.pages.some(canSelectMessengerPage)) return
  // Leave read-only explanations open for staff. Stop the timer as soon
  // as a save begins, when the picker closes or when the view unmounts.
  let timer: number | undefined
  const check = () => {
    const remaining = remainingMessengerSelectionTime(selection)
    if (!remaining) return expireMessengerSelection(selection)
    timer = window.setTimeout(check, Math.min(remaining, 2_147_483_647))
  }
  onCleanup(() => window.clearTimeout(timer))
  check()
})

async function confirmMetaMessengerPage() {
  const selection = metaMessengerSelection.value
  const page = selectedMetaMessengerPage.value
  if (
    !canManageMetaMessenger.value ||
    !metaMessengerOnboardingReady.value ||
    !selection ||
    !page?.business_id ||
    !page.selectable ||
    metaMessengerBusy.value
  ) return
  const organizationId = metaMessengerSelectionOrganizationId.value
  const contextVersion = metaMessengerContextVersion
  if (!isMetaMessengerContextCurrent(organizationId, contextVersion)) {
    closeMetaMessengerSelection()
    return
  }
  // A suspended tab may deliver this click before its expiry timer.
  if (!remainingMessengerSelectionTime(selection)) {
    expireMessengerSelection(selection)
    return
  }
  // Capture only the original login reference and Page identity before
  // closing the picker. A lost response can outlive the notification.
  const reconnectAccountId = metaMessengerReconnectTarget.value?.id
  const checkSelection = () => {
    messengerSaveReview.value = {
      pageId: page.page_id,
      reconnectAccountId,
      supportReference: validMessengerSupportReference(selection.support_reference),
      state: 'unknown',
    }
    return checkSavedMessengerPage()
  }
  metaMessengerBusy.value = true
  try {
    const response = await metaMessengerOnboarding.select(
      organizationId,
      selection.session_id,
      page.business_id,
      page.page_id,
    )
    if (!isMetaMessengerContextCurrent(organizationId, contextVersion)) return
    closeMetaMessengerSelection()
    if (!applyConfirmedMessengerResult(response, organizationId, page.page_id, reconnectAccountId, 'save')) {
      await checkSelection()
      return
    }
    messengerSaveReview.value = null
    toast.success(
      i18n.global.t('accounts.messengerPagePicker.savedPending'),
      i18n.global.t('accounts.messengerPagePicker.pending'),
    )
    await load()
  } catch (error) {
    if (!isMetaMessengerContextCurrent(organizationId, contextVersion)) return
    const response = (error as {
      response?: { status?: number; data?: { status?: string; error_type?: string } }
    })?.response
    const status = response?.status
    if (status === 401 || status === 403 || status === 429) {
      toast.error('Messenger Page selection is unavailable', getErrorMessage(error))
      return
    }
    // Selection is single-use. A Page can already be saved even if its subscription failed.
    closeMetaMessengerSelection()
    // Only the server can confirm that verification stopped before saving.
    // An ordinary gateway timeout can still mean the Page was saved.
    if (
      status === 400 && response?.data?.status === 'error' &&
      response.data.error_type === 'messenger_selection_timeout'
    ) {
      retryMessengerSelection(selection, page.page_id, reconnectAccountId)
      return
    }
    const detail = status === 504
      ? i18n.global.t('accounts.messengerPagePicker.saveUnknown', { id: page.page_id })
      : getErrorMessage(error)
    toast.error(
      'Check channel connections before starting Facebook authorization again',
      messengerSupportDetail(detail, selection.support_reference),
    )
    if (!status || status === 409 || status >= 500) {
      await checkSelection()
    } else {
      await load()
    }
  } finally {
    if (isMetaMessengerContextCurrent(organizationId, contextVersion)) {
      metaMessengerBusy.value = false
    }
  }
}

async function connectMetaInstagram() {
  if (
    !canManageMetaInstagram.value ||
    !metaInstagramOnboardingReady.value ||
    metaInstagramBusy.value
  ) return
  const organizationId = activeOrganizationId.value
  if (!organizationId) {
    toast.error('Select a workspace before connecting Instagram')
    return
  }
  const contextVersion = metaMessengerContextVersion
  metaInstagramBusy.value = true
  try {
    const start = await metaInstagramOnboarding.begin(organizationId)
    if (!isMetaMessengerContextCurrent(organizationId, contextVersion)) {
      throw new MetaInstagramOrganizationChangedError()
    }
    window.location.assign(start.authorization_url)
  } catch (error) {
    if (
      isMetaMessengerContextCurrent(organizationId, contextVersion) &&
      !(error instanceof MetaInstagramOrganizationChangedError)
    ) {
      toast.error('Instagram authorization did not start', getErrorMessage(error))
    }
    metaInstagramBusy.value = false
  }
}

async function reconnectMetaInstagram(account: ChannelAccount) {
  if (
    !canManageMetaInstagram.value ||
    !metaInstagramOnboardingReady.value ||
    !isManagedMetaInstagram(account) ||
    metaInstagramBusy.value
  ) return
  const organizationId = activeOrganizationId.value
  if (!organizationId) return
  const contextVersion = metaMessengerContextVersion
  metaInstagramBusy.value = true
  try {
    const start = await metaInstagramOnboarding.reconnect(account.id, organizationId)
    if (!isMetaMessengerContextCurrent(organizationId, contextVersion)) {
      throw new MetaInstagramOrganizationChangedError()
    }
    settingsAccount.value = null
    window.location.assign(start.authorization_url)
  } catch (error) {
    if (
      isMetaMessengerContextCurrent(organizationId, contextVersion) &&
      !(error instanceof MetaInstagramOrganizationChangedError)
    ) {
      toast.error('Instagram reconnect did not start', getErrorMessage(error))
    }
    metaInstagramBusy.value = false
  }
}

async function copyConnectionValue(label: string, value: string) {
  try {
    await navigator.clipboard.writeText(value)
    toast.success(`${label} copied`)
  } catch {
    toast.error(`${label} was not copied`, 'Select the value and copy it manually.')
  }
}

async function testAccount(account: ChannelAccount) {
  try {
    const response = await channelsService.testAccount(account.id)
    const result = unwrapItemResponse<{
      success: boolean
      error?: string
    }>(response)
    if (!result.success) {
      toast.error(`${account.name} needs attention`, result.error || 'The adapter test failed')
      await load()
      return
    }
    toast.success(
      `${account.name} is reachable`,
      isManagedMetaMessenger(account)
        ? account.status === 'pending' && !metaMessengerNeedsSubscriptionReconciliation(account)
          ? i18n.global.t('accounts.messengerPagePicker.testedPending')
          : undefined
        : account.provider === 'relay'
          ? 'Review the result, then explicitly approve outbound delivery.'
          : undefined,
    )
    await load()
  } catch (error) {
    toast.error(`${account.name} needs attention`, getErrorMessage(error))
  }
}

async function approveOutbound(account: ChannelAccount) {
  try {
    await channelsService.updateAccount(account.id, { outbound_enabled: true })
    toast.success(
      `${account.name} outbound approved`,
      'Agents may now send through this tested relay.',
    )
    await load()
  } catch (error) {
    toast.error('Outbound approval was not changed', getErrorMessage(error))
  }
}

async function approveMetaMessenger(account: ChannelAccount) {
  if (
    !canManageMetaMessenger.value ||
    !metaMessengerOnboardingReady.value ||
    !isManagedMetaMessenger(account) ||
    managedMetaActivationDisabled(account)
  ) return
  const organizationId = activeOrganizationId.value
  if (!organizationId) return
  const contextVersion = metaMessengerContextVersion
  const pageId = account.external_account_id
  const checkActivation = async () => {
    toast.error(i18n.global.t('accounts.messengerPagePicker.checkActivation'))
    if (!pageId) return
    // Surface Check connections without closing settings for a different Page.
    if (settingsAccount.value?.id === account.id && settingsAccount.value.external_account_id === pageId) {
      settingsAccount.value = null
    }
    messengerSaveReview.value = { pageId, reconnectAccountId: account.id, state: 'unknown', activation: true }
    await checkSavedMessengerPage()
  }
  metaMessengerBusy.value = true
  try {
    const response = await metaMessengerOnboarding.approve(account.id, organizationId)
    if (!isMetaMessengerContextCurrent(organizationId, contextVersion)) return
    if (!applyConfirmedMessengerResult(response, organizationId, pageId, account.id, 'activate')) {
      await checkActivation()
      return
    }
    messengerSaveReview.value = null
    toast.success(
      `${account.name} activated`,
      i18n.global.t('accounts.messengerPagePicker.activated'),
    )
    await load()
  } catch (error) {
    if (!isMetaMessengerContextCurrent(organizationId, contextVersion)) return
    const status = (error as { response?: { status?: number } })?.response?.status
    if (!status || status >= 500) {
      await checkActivation()
    } else {
      toast.error('Messenger activation was not approved', getErrorMessage(error))
    }
  } finally {
    if (isMetaMessengerContextCurrent(organizationId, contextVersion)) {
      metaMessengerBusy.value = false
    }
  }
}

async function approveMetaInstagram(account: ChannelAccount) {
  if (
    !canManageMetaInstagram.value ||
    !metaInstagramOnboardingReady.value ||
    !isManagedMetaInstagram(account) ||
    metaInstagramBusy.value
  ) return
  const organizationId = activeOrganizationId.value
  if (!organizationId) return
  const contextVersion = metaMessengerContextVersion
  metaInstagramBusy.value = true
  try {
    await metaInstagramOnboarding.approve(account.id, organizationId)
    if (!isMetaMessengerContextCurrent(organizationId, contextVersion)) return
    toast.success(
      `${account.name} activated`,
      'Agent replies are enabled. Automatic AI replies remain off until you opt in.',
    )
    await load()
  } catch (error) {
    if (isMetaMessengerContextCurrent(organizationId, contextVersion)) {
      toast.error('Instagram activation was not approved', getErrorMessage(error))
    }
  } finally {
    if (isMetaMessengerContextCurrent(organizationId, contextVersion)) {
      metaInstagramBusy.value = false
    }
  }
}

async function reconcileMetaMessenger(account: ChannelAccount) {
  if (
    !canReconcileMetaMessenger.value ||
    !metaMessengerOnboardingReady.value ||
    !metaMessengerNeedsSubscriptionReconciliation(account) ||
    needsMessengerSaveCheck(account) ||
    metaMessengerBusy.value
  ) return
  const organizationId = activeOrganizationId.value
  const pageId = account.external_account_id
  if (!organizationId || !pageId) return
  const contextVersion = metaMessengerContextVersion
  if (!window.confirm(
    `Reconcile ${account.name}? ReReply will repeat only the already-recorded Meta subscription operation and verify its exact result.`,
  )) return
  const desired = account.meta_subscription_reconciliation_desired_state
  const refreshSubscription = async (confirmed = false, recheckLater = false) => {
    if (settingsAccount.value?.id === account.id && settingsAccount.value.external_account_id === pageId) {
      settingsAccount.value = null
    }
    // Reconciliation returns an acknowledgement, not an up-to-date account.
    // Discard reads that started before this response and fetch only the accounts.
    accountListRevision = ++accountRequestSequence
    messengerSaveReview.value = {
      pageId, reconnectAccountId: account.id, state: 'unknown', recheckLater,
      confirmedSubscription: confirmed ? desired : undefined,
    }
    await checkSavedMessengerPage()
  }
  metaMessengerBusy.value = true
  try {
    const response = await metaMessengerOnboarding.reconcile(account.id, organizationId)
    if (!isMetaMessengerContextCurrent(organizationId, contextVersion) || !canReconcileMetaMessenger.value) return
    const result = response?.data?.data
    const confirmed = response?.status === 200 && response.data?.status === 'success' &&
      result?.reconciled === true && result.account_id === account.id &&
      (desired === 'subscribed' || desired === 'unsubscribed') && result.subscription_state === desired
    if (confirmed) {
      toast.success(
        'Messenger subscription reconciled',
        'The recorded operation was verified. Run Test and approve activation if the account is pending.',
      )
    }
    await refreshSubscription(confirmed)
  } catch (error) {
    if (!isMetaMessengerContextCurrent(organizationId, contextVersion) || !canReconcileMetaMessenger.value) return
    const response = (error as { response?: { status?: number; data?: { error_type?: string } } })?.response
    const status = response?.status
    if (!status || status === 409 || status >= 500) {
      await refreshSubscription(false, status === 409 && response?.data?.error_type === 'messenger_subscription_in_progress')
    } else {
      toast.error('Messenger subscription was not reconciled', getErrorMessage(error))
    }
  } finally {
    if (isMetaMessengerContextCurrent(organizationId, contextVersion)) {
      metaMessengerBusy.value = false
    }
  }
}

async function reconcileMetaInstagram(account: ChannelAccount) {
  if (
    !canReconcileMetaInstagram.value ||
    !metaInstagramCanReconcile(account) ||
    metaInstagramBusy.value
  ) return
  const organizationId = activeOrganizationId.value
  if (!organizationId) return
  const contextVersion = metaMessengerContextVersion
  if (!window.confirm(
    `Reconcile ${account.name}? ReReply will repeat only the recorded Instagram subscription operation and verify its exact result.`,
  )) return
  metaInstagramBusy.value = true
  try {
    await metaInstagramOnboarding.reconcile(account.id, organizationId)
    if (!isMetaMessengerContextCurrent(organizationId, contextVersion)) return
    settingsAccount.value = null
    toast.success(
      'Instagram subscription reconciled',
      'The recorded operation was verified. Run Test and approve activation if the account is pending.',
    )
    await load()
  } catch (error) {
    if (isMetaMessengerContextCurrent(organizationId, contextVersion)) {
      toast.error('Instagram subscription was not reconciled', getErrorMessage(error))
    }
  } finally {
    if (isMetaMessengerContextCurrent(organizationId, contextVersion)) {
      metaInstagramBusy.value = false
    }
  }
}

function openAccountSettings(account: ChannelAccount) {
  if (bookingSettingsSaving.value) return
  settingsAccount.value = account
  metaMessengerMissingPage.value = false
  bookingSettingsError.value = ''
  accountSettingsDraft.name = account.name
  accountSettingsDraft.relay_url =
    typeof account.config?.relay_url === 'string' ? account.config.relay_url : ''
  accountSettingsDraft.outbound_secret = ''
  accountSettingsDraft.ai_reply_enabled = account.config?.ai_reply_enabled === true
  accountSettingsDraft.ai_booking_enabled = account.config?.ai_booking_enabled === true
}

function supportsAIBooking(account: ChannelAccount) {
  return (account.channel === 'whatsapp' && account.provider === 'meta_legacy')
    || (['instagram', 'messenger'].includes(account.channel) && account.provider === 'relay')
}

function canEnableAIBooking(account: ChannelAccount) {
  return account.status === 'active' && (account.provider === 'meta_legacy'
    || (account.config?.outbound_enabled === true && account.config?.ai_reply_enabled === true))
}

async function saveAIBookingSettings() {
  const account = settingsAccount.value
  const organizationId = activeOrganizationId.value
  if (!account || !organizationId || !canManageAIBooking.value || bookingSettingsSaving.value
    || !supportsAIBooking(account)
    || (accountSettingsDraft.ai_booking_enabled && !canEnableAIBooking(account))) return
  const generation = organizationGeneration
  const request = ++bookingSettingsRequest
  const isCurrent = () => request === bookingSettingsRequest
    && generation === organizationGeneration && organizationId === activeOrganizationId.value
    && settingsAccount.value?.id === account.id
  bookingSettingsSaving.value = true
  bookingSettingsError.value = ''
  try {
    // Native shadows accept this dedicated field only: never submit a name,
    // raw config, profile setting, routing value or generic outbound approval.
    await channelsService.updateAccount(account.id, {
      ai_booking_enabled: accountSettingsDraft.ai_booking_enabled,
    })
    if (!isCurrent()) return
    settingsAccount.value = null
    toast.success('AI booking setting saved', 'Only this channel was changed. Customers must explicitly confirm an offered scheduled slot.')
    await load()
  } catch (error) {
    if (!isCurrent()) return
    bookingSettingsError.value = getErrorMessage(error)
    toast.error('AI booking setting was not saved', bookingSettingsError.value)
  } finally {
    if (request === bookingSettingsRequest) bookingSettingsSaving.value = false
  }
}

async function saveAccountSettings() {
  const account = settingsAccount.value
  if (!account || account.provider === 'meta_legacy' || bookingSettingsSaving.value
    || !canManageAccounts.value || !accountSettingsDraft.name.trim()) return
  const managedMeta = isManagedMetaAccount(account)
  if (
    account.provider === 'relay' &&
    !managedMeta &&
    !accountSettingsDraft.relay_url.trim()
  ) {
    toast.warning('A signed-relay URL is required')
    return
  }
  try {
    const update: Record<string, unknown> = {
      name: accountSettingsDraft.name.trim(),
    }
    if (account.provider === 'relay' && !managedMeta) {
      const config: Record<string, unknown> = {
        ...account.config,
        relay_url: accountSettingsDraft.relay_url.trim(),
      }
      for (const key of ['ai_booking_enabled', 'ai_booking_revision', 'ai_booking_enabled_at', 'ai_booking_route_sha256']) {
        delete config[key]
      }
      update.config = config
    }
    if (!managedMeta && accountSettingsDraft.outbound_secret.trim()) {
      update.outbound_secret = accountSettingsDraft.outbound_secret
    }
    if (['instagram', 'messenger'].includes(account.channel)) {
      update.ai_reply_enabled = accountSettingsDraft.ai_reply_enabled
    }
    await channelsService.updateAccount(account.id, update)
    settingsAccount.value = null
    accountSettingsDraft.outbound_secret = ''
    toast.success('Channel settings saved', 'Run Test again after changing the relay URL or signing credential.')
    await load()
  } catch (error) {
    toast.error('Channel settings were not saved', getErrorMessage(error))
  }
}

async function disableOutbound() {
  const account = settingsAccount.value
  if (!account || !canManageAccounts.value) return
  try {
    await channelsService.updateAccount(account.id, { outbound_enabled: false })
    settingsAccount.value = null
    toast.success('Outbound delivery disabled', 'Queued work will remain visible while new agent replies are blocked.')
    await load()
  } catch (error) {
    toast.error('Outbound delivery was not disabled', getErrorMessage(error))
  }
}

async function disconnectAccount() {
  const account = settingsAccount.value
  if (!account || !canDeleteAccounts.value || metaMessengerBusy.value || metaInstagramBusy.value) return
  if (isManagedMetaAccount(account) && !canManageIntegrations.value) return
  const organizationId = activeOrganizationId.value
  const contextVersion = metaMessengerContextVersion
  if (!organizationId) return
  const confirmed = window.confirm(
    isManagedMetaMessenger(account)
      ? `Disconnect ${account.name}? ReReply will unsubscribe this exact Facebook Page and revoke both credential versions. Existing CRM history remains.`
      : isManagedMetaInstagram(account)
        ? `Disconnect ${account.name}? ReReply will unsubscribe this exact Instagram profile and revoke both credential versions. Existing CRM history remains.`
        : `Disconnect ${account.name}? New inbound and outbound traffic for this relay will stop. Existing CRM history remains.`,
  )
  if (!confirmed) return
  if (isManagedMetaMessenger(account)) metaMessengerBusy.value = true
  if (isManagedMetaInstagram(account)) metaInstagramBusy.value = true
  try {
    if (isManagedMetaMessenger(account)) {
      if (!metaMessengerOnboardingReady.value) {
        throw new Error('Managed Messenger lifecycle is unavailable')
      }
      if (!account.external_account_id) {
        throw new Error('The managed Messenger Page ID is missing')
      }
      await metaMessengerOnboarding.disconnect(
        account.id,
        account.external_account_id,
        organizationId,
      )
    } else if (isManagedMetaInstagram(account)) {
      if (!metaInstagramTeardownReady.value) {
        throw new Error('Managed Instagram lifecycle is unavailable')
      }
      if (!account.external_account_id) {
        throw new Error('The managed Instagram profile ID is missing')
      }
      await metaInstagramOnboarding.disconnect(
        account.id,
        account.external_account_id,
        organizationId,
      )
    } else {
      await channelsService.disconnectAccount(account.id)
    }
    if (!isMetaMessengerContextCurrent(organizationId, contextVersion)) return
    settingsAccount.value = null
    forgetAccountDrafts(account.id)
    if (selectedConversation.value?.channel_account_id === account.id) {
      closeMobileConversation()
    }
    toast.success('Channel disconnected')
    await load()
  } catch (error) {
    if (isMetaMessengerContextCurrent(organizationId, contextVersion)) {
      toast.error('Channel was not disconnected', getErrorMessage(error))
    }
  } finally {
    if (
      isManagedMetaMessenger(account) &&
      isMetaMessengerContextCurrent(organizationId, contextVersion)
    ) {
      metaMessengerBusy.value = false
    }
    if (
      isManagedMetaInstagram(account) &&
      isMetaMessengerContextCurrent(organizationId, contextVersion)
    ) {
      metaInstagramBusy.value = false
    }
  }
}

function formatTime(value?: string) {
  if (!value) return ''
  const date = new Date(value)
  const today = new Date()
  if (date.toDateString() === today.toDateString()) {
    return new Intl.DateTimeFormat('en-MY', { hour: '2-digit', minute: '2-digit' }).format(date)
  }
  return new Intl.DateTimeFormat('en-MY', { day: 'numeric', month: 'short' }).format(date)
}

async function loadMetaMessengerOnboardingStatus() {
  const organizationId = activeOrganizationId.value
  const requestSequence = ++metaMessengerStatusSequence
  metaMessengerAvailability.value = organizationId ? 'loading' : 'unavailable'
  if (!organizationId) return
  try {
    const enabled = await metaMessengerOnboarding.status(organizationId)
    if (
      requestSequence === metaMessengerStatusSequence &&
      activeOrganizationId.value === organizationId
    ) {
      metaMessengerAvailability.value = enabled ? 'ready' : 'unavailable'
    }
  } catch (error) {
    if (
      requestSequence === metaMessengerStatusSequence &&
      activeOrganizationId.value === organizationId
    ) {
      const status = (error as { response?: { status?: number } })?.response?.status
      metaMessengerAvailability.value = status === 404 ? 'unavailable' : 'error'
    }
  }
}

async function loadMetaInstagramOnboardingStatus() {
  const organizationId = activeOrganizationId.value
  const requestSequence = ++metaInstagramStatusSequence
  metaInstagramState.value = {
    availability: organizationId ? 'loading' : 'error',
    organizationId: organizationId ?? '',
    status: null,
  }
  if (!organizationId) return
  try {
    const status = await metaInstagramOnboarding.status(organizationId)
    if (
      requestSequence === metaInstagramStatusSequence &&
      activeOrganizationId.value === organizationId
    ) {
      metaInstagramState.value = {
        availability: 'managed',
        organizationId,
        status,
      }
    }
  } catch (error) {
    if (
      requestSequence === metaInstagramStatusSequence &&
      activeOrganizationId.value === organizationId
    ) {
      metaInstagramState.value = {
        availability: error instanceof MetaInstagramOffPilotError ? 'off_pilot' : 'error',
        organizationId,
        status: null,
      }
    }
  }
}

function consumeMetaInstagramCallbackResult() {
  const currentURL = new URL(window.location.href)
  const result = currentURL.searchParams.get('managed_instagram')
  if (!result) return
  currentURL.searchParams.delete('managed_instagram')
  window.history.replaceState(
    {},
    '',
    `${currentURL.pathname}${currentURL.search}${currentURL.hash}`,
  )
  switch (result) {
    case 'pending':
      toast.success(
        'Instagram profile connected safely',
        'It remains pending. Run Test, review the result, then approve activation.',
      )
      void load()
      break
    case 'reconcile':
      toast.error(
        'Instagram subscription needs reconciliation',
        'Open connection settings and reconcile the recorded provider operation.',
      )
      void load()
      break
    case 'cancelled':
      toast.warning('Instagram authorization was cancelled')
      break
    default:
      toast.error('Instagram authorization did not finish')
  }
}

function retireReplyContexts() {
  replyContextGeneration.value++
  quoteRequests.abort()
  quoteRequests = new AbortController()
}

function onReplySessionEnding() {
  endingInboxSession = currentTabSession() ?? endingInboxSession
  drafts.clear()
  retireReplyContexts()
}

function onReplySessionChange() {
  const session = currentTabSession()
  if (session === quoteSession) return
  quoteSession = session
  drafts.clear()
  retireReplyContexts()
}

function onReplyStorage(event: StorageEvent) {
  if (event.storageArea && event.storageArea !== window.localStorage) return
  const recordIdentity = (record: string | null) => readWorkspaceIdentity(authStore.organizationId, authStore.user?.id, record)
  if (event.key === null ||
    (event.key === SELECTED_ORGANIZATION_STORAGE_KEY && event.oldValue !== event.newValue) ||
    (event.key === LOGICAL_SESSION_STORAGE_KEY && event.oldValue !== event.newValue) ||
    (event.key === 'user' && recordIdentity(event.oldValue) !== recordIdentity(event.newValue))) {
    drafts.clear()
    retireReplyContexts()
  }
}

watch([
  activeOrganizationId,
  () => authStore.user?.id,
  () => authStore.user?.role?.id ?? authStore.user?.role_id,
  () => authStore.user?.is_super_admin,
  canReadReplyContexts,
  // Losing full contact visibility can tighten assignment and history rules
  // even when both attachment read grants remain in place.
  () => authStore.hasPermission('contacts', 'read'),
  () => selectedConversation.value?.id,
  () => selectedConversation.value?.contact_id,
  () => selectedConversation.value?.channel_account_id,
  () => selectedConversation.value?.channel,
  () => selectedAccount.value?.provider,
], retireReplyContexts, { flush: 'sync' })

onMounted(() => {
  viewMounted = true
  window.addEventListener(SESSION_ENDING_EVENT, onReplySessionEnding)
  window.addEventListener(AUTH_SESSION_EVENT, onReplySessionChange)
  window.addEventListener('storage', onReplyStorage)
  window.addEventListener('beforeunload', guardMetaMessengerNavigation)
  document.addEventListener('visibilitychange', catchUpInbox)
  window.addEventListener('focus', catchUpInbox)
  window.addEventListener('online', handleOnline)
  void load()
  void loadMetaMessengerOnboardingStatus()
  void loadMetaInstagramOnboardingStatus()
  consumeMetaInstagramCallbackResult()
  stopInboxActivity = wsService.onInboxActivity(handleInboxActivity)
  stopConnectionState = wsService.onConnectionStateChange(state => {
    connectionState.value = state
  })
  void wsService.connect()
  pollTimer = window.setInterval(() => {
    if (document.visibilityState === 'visible') scheduleChannelRefresh(0)
  }, 30000)
})

watch(metaMessengerWorkspaceLocked, locked => {
  if (locked) {
    organizationsStore.blockOrganizationSwitch(
      metaMessengerSwitchLockOwner,
      metaMessengerSwitchLockMessage,
    )
  } else {
    organizationsStore.unblockOrganizationSwitch(metaMessengerSwitchLockOwner)
  }
})

watch(activeOrganizationId, (organizationId, previousOrganizationId) => {
  organizationGeneration += 1
  resetOrganizationScopedInboxState(organizationId)
  if (syncDebounceTimer !== null) {
    window.clearTimeout(syncDebounceTimer)
    syncDebounceTimer = null
  }
  if (filterDebounceTimer.value !== null) {
    window.clearTimeout(filterDebounceTimer.value)
    filterDebounceTimer.value = null
  }
  refreshQueued = false
  appendQueued = false
  if (viewMounted && organizationId) {
    if (refreshInFlight) reloadQueued = true
    else void load()
  } else {
    reloadQueued = false
  }
  metaMessengerAuthorizationController.value?.abort()
  metaMessengerAuthorizationController.value = null
  metaMessengerContextVersion += 1
  metaMessengerStatusSequence += 1
  metaInstagramStatusSequence += 1
  const detached = Boolean(
    previousOrganizationId &&
    previousOrganizationId !== organizationId &&
    (metaMessengerBusy.value || metaMessengerSelection.value || metaInstagramBusy.value),
  )
  metaMessengerBusy.value = false
  metaInstagramBusy.value = false
  metaInstagramState.value = {
    availability: organizationId ? 'loading' : 'error',
    organizationId: organizationId ?? '',
    status: null,
  }
  closeMetaMessengerSelection()
  if (detached) {
    toast.error('Managed Meta onboarding was detached because the active workspace changed')
  }
  void loadMetaMessengerOnboardingStatus()
  void loadMetaInstagramOnboardingStatus()
})

watch([search, channelFilter, unreadOnly], () => {
  conversationProjectionGeneration += 1
  appendQueued = false
  if (filterDebounceTimer.value !== null) window.clearTimeout(filterDebounceTimer.value)
  filterDebounceTimer.value = window.setTimeout(() => {
    filterDebounceTimer.value = null
    closeMobileConversation()
    filtering.value = true
    // Never merge the new first page with the previous search or its page number.
    conversations.value = []
    conversationPage.value = 1
    conversationTotal.value = 0
    if (refreshInFlight) reloadQueued = true
    else void load()
  }, 300)
})

watch(
  connectableChannels,
  channels => {
    if (!channels.some(channel => channel.key === newAccount.channel) && channels[0]) {
      newAccount.channel = channels[0].key
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  viewMounted = false
  window.removeEventListener(SESSION_ENDING_EVENT, onReplySessionEnding)
  drafts.clear()
  window.removeEventListener(AUTH_SESSION_EVENT, onReplySessionChange)
  window.removeEventListener('storage', onReplyStorage)
  retireReplyContexts()
  refreshQueued = false
  appendQueued = false
  reloadQueued = false
  organizationGeneration += 1
  metaMessengerAuthorizationController.value?.abort()
  metaMessengerAuthorizationController.value = null
  conversationViewSequence += 1
  stopMessagesContentResizeObserver()
  metaMessengerContextVersion += 1
  metaMessengerStatusSequence += 1
  metaInstagramStatusSequence += 1
  metaMessengerBusy.value = false
  metaInstagramBusy.value = false
  metaInstagramState.value = {
    availability: 'loading',
    organizationId: '',
    status: null,
  }
  closeMetaMessengerSelection()
  window.removeEventListener('beforeunload', guardMetaMessengerNavigation)
  document.removeEventListener('visibilitychange', catchUpInbox)
  window.removeEventListener('focus', catchUpInbox)
  window.removeEventListener('online', handleOnline)
  if (messageViewportScrollFrame !== null) {
    window.cancelAnimationFrame(messageViewportScrollFrame)
    messageViewportScrollFrame = null
  }
  pendingReadCursors.clear()
  organizationsStore.unblockOrganizationSwitch(metaMessengerSwitchLockOwner)
  stopInboxActivity?.()
  stopConnectionState?.()
  if (pollTimer !== null) window.clearInterval(pollTimer)
  if (syncDebounceTimer !== null) window.clearTimeout(syncDebounceTimer)
  if (filterDebounceTimer.value !== null) window.clearTimeout(filterDebounceTimer.value)
})

onBeforeRouteLeave(() => {
  if (!metaMessengerWorkspaceLocked.value) return true
  toast.error(metaMessengerSwitchLockMessage)
  return false
})

function guardMetaMessengerNavigation(event: BeforeUnloadEvent) {
  if (!metaMessengerWorkspaceLocked.value) return
  event.preventDefault()
  event.returnValue = ''
}
</script>

<template>
  <div class="flex h-full flex-col bg-[#08090a] light:bg-slate-100">
    <PageHeader
      title="Omnichannel inbox"
      description="One conversation layer across WhatsApp, social, email and web chat."
      :icon="Inbox"
      icon-gradient="bg-gradient-to-br from-sky-400 to-indigo-700 shadow-sky-500/20"
      compact-actions
    >
      <template #actions>
        <div class="flex items-center gap-2">
          <Badge
            data-testid="omnichannel-live-state"
            role="status"
            aria-live="polite"
            variant="outline"
            class="gap-1.5"
            :class="connectionBadgeClass"
          >
            <span
              class="h-1.5 w-1.5 rounded-full"
              :class="
                connectionState === 'connected'
                  ? 'bg-emerald-300'
                  : connectionState === 'disconnected'
                    ? 'bg-rose-300'
                    : 'bg-amber-300 animate-pulse'
              "
            />
            {{ connectionLabel }}
          </Badge>
          <Badge variant="outline" class="hidden gap-1.5 border-emerald-400/20 text-emerald-300 light:border-emerald-300 light:text-emerald-700 lg:flex">
            <CheckCircle2 class="h-3.5 w-3.5" />
            {{ activeCount }} active
          </Badge>
          <Badge v-if="attentionCount" variant="outline" class="hidden gap-1.5 border-amber-400/20 text-amber-300 light:border-amber-300 light:text-amber-700 lg:flex">
            <AlertCircle class="h-3.5 w-3.5" />
            {{ attentionCount }} attention
          </Badge>
          <Button variant="outline" size="icon" aria-label="Refresh omnichannel inbox" @click="load(true, false, 'manual')">
            <RefreshCw class="h-4 w-4" />
          </Button>
          <Button v-if="canManageAccounts" class="hidden bg-sky-400 text-black hover:bg-sky-300 lg:inline-flex" @click="showConnect = !showConnect">
            <Plus class="mr-2 h-4 w-4" />
            Connect
          </Button>
        </div>
      </template>
    </PageHeader>

    <div
      v-if="messengerSaveReview && canManageMetaMessenger"
      data-testid="messenger-save-review"
      role="status"
      class="flex flex-wrap items-center gap-2 border-b border-sky-400/20 px-5 py-3 text-sm"
    >
      <span v-if="messengerSaveReview.confirmedSubscription">{{ $t('accounts.messengerPagePicker.subscriptionUpdated', { id: messengerSaveReview.pageId }) }}</span>
      <span v-else-if="messengerSaveReview.reconnectAccountId && !reviewedMessengerAccount">{{ $t('accounts.messengerPagePicker.checkOriginal', { id: messengerSaveReview.pageId }) }}</span>
      <span v-else-if="messengerSaveReview.state !== 'checked'">{{ $t('accounts.messengerPagePicker.saveUnknown', { id: messengerSaveReview.pageId }) }}</span>
      <span v-else-if="reviewedMessengerAccount">{{ $t('accounts.messengerPagePicker.saveListed', { id: messengerSaveReview.pageId }) }}</span>
      <span v-else>{{ $t('accounts.messengerPagePicker.saveMissing', { id: messengerSaveReview.pageId }) }}</span>
      <span v-if="messengerSaveReview.supportReference" class="select-text break-words font-medium" dir="auto">
        {{ $t('accounts.messengerPagePicker.supportReference', { reference: messengerSaveReview.supportReference }) }}
      </span>
      <span v-if="messengerSaveReview.recheckLater">{{ $t('accounts.messengerPagePicker.subscriptionInProgress') }}</span>
      <Button
        v-if="reviewedMessengerAccount"
        data-testid="messenger-review-settings"
        size="sm"
        @click="reviewedMessengerAccount && openAccountSettings(reviewedMessengerAccount)"
      >
        {{ $t('accounts.messengerPagePicker.reviewSettings') }}
      </Button>
      <Button
        v-if="!reviewedMessengerAccount || messengerSaveReview.recheckLater"
        data-testid="messenger-review-refresh"
        size="sm"
        :disabled="messengerSaveReview.state === 'checking' || metaMessengerBusy"
        @click="checkSavedMessengerPage(true)"
      >
        <Loader2 v-if="messengerSaveReview.state === 'checking'" class="mr-2 h-4 w-4 animate-spin" />
        {{ $t('accounts.messengerPagePicker.checkConnections') }}
      </Button>
      <Button v-if="!needsMessengerSaveCheck()" variant="outline" size="sm" @click="messengerSaveReview = null">
        {{ $t('common.close') }}
      </Button>
    </div>

    <div
      v-if="showConnect"
      class="grid gap-3 border-b border-sky-400/20 bg-sky-400/[0.04] px-5 py-4 md:grid-cols-2 xl:grid-cols-[.75fr_1fr_1fr_1.4fr_auto]"
    >
      <select
        v-model="newAccount.channel"
        data-testid="channel-connect-type"
        class="h-10 rounded-md border border-white/10 bg-[#0d0f10] px-3 text-sm text-white light:border-gray-200 light:bg-white light:text-gray-900"
      >
        <option
          v-for="channel in connectableChannels"
          :key="channel.key"
          :value="channel.key"
        >
          {{ channel.label }}
        </option>
      </select>
      <template v-if="newAccount.channel === 'messenger'">
        <template v-if="metaMessengerOnboardingReady && canManageMetaMessenger">
          <div class="md:col-span-1 xl:col-span-3">
            <p class="text-sm font-medium text-white light:text-slate-950">Connect a Facebook Page</p>
            <p class="mt-1 text-xs leading-5 text-white/45 light:text-slate-600">
              Sign in with Facebook, complete Meta's steps, and click Finish in the Meta window. Keep both windows open; authorization can take several minutes. Then choose an owned Page here, test it, and approve activation.
            </p>
          </div>
          <div class="flex gap-2">
            <Button
              data-testid="messenger-connect-facebook"
              :aria-describedby="messengerLoginError ? 'messenger-authorization-error' : undefined"
              class="bg-[#1877f2] text-white hover:bg-[#166fe5]"
              :disabled="metaMessengerBusy || needsMessengerSaveCheck()"
              @click="connectMetaMessenger"
            >
              <Loader2 v-if="metaMessengerBusy" class="mr-2 h-4 w-4 animate-spin" />
              <Facebook v-else class="mr-2 h-4 w-4" />
              {{ metaMessengerBusy ? 'Waiting for Meta…' : 'Continue with Facebook' }}
            </Button>
            <Button
              v-if="metaMessengerAuthorizationController"
              type="button"
              variant="outline"
              data-testid="messenger-cancel-facebook"
              @click="cancelMetaMessengerAuthorization"
            >
              Cancel
            </Button>
          </div>
          <div
            v-if="messengerLoginError"
            id="messenger-authorization-error"
            data-testid="messenger-authorization-error"
            role="alert"
            class="min-w-0 break-words rounded-lg border border-amber-400/30 bg-amber-400/10 px-3 py-2 text-sm text-amber-100 light:text-amber-950 md:col-span-2 xl:col-span-5"
          >
            <p class="font-medium">{{ messengerLoginError.title }}</p>
            <p class="mt-1">{{ messengerLoginError.detail }}</p>
          </div>
          <p
            v-if="metaMessengerAuthorizationController"
            data-testid="messenger-facebook-wait-guidance"
            role="status"
            aria-live="polite"
            class="rounded-lg border border-[#1877f2]/25 bg-[#1877f2]/10 px-3 py-2 text-xs leading-5 text-blue-100 light:border-blue-200 light:bg-blue-50 light:text-blue-900 md:col-span-2 xl:col-span-4"
          >
            Waiting for Meta. Complete the steps in the Meta window and click Finish. Do not close either window while it is loading.
          </p>
        </template>
        <div
          v-else
          data-testid="messenger-onboarding-unavailable"
          class="md:col-span-1 xl:col-span-4"
        >
          <p role="status" class="text-sm font-medium text-white light:text-slate-950">
            <template v-if="!canManageMetaMessenger">{{ $t('accounts.messengerPagePicker.permission') }}</template>
            <template v-else-if="metaMessengerAvailability === 'loading'">{{ $t('accounts.messengerPagePicker.checking') }}</template>
            <template v-else-if="metaMessengerAvailability === 'error'">{{ $t('accounts.messengerPagePicker.checkFailed') }}</template>
            <template v-else>{{ $t('accounts.messengerPagePicker.unavailable') }}</template>
          </p>
          <p class="mt-1 text-xs leading-5 text-white/45 light:text-slate-600">
            {{ $t('accounts.messengerPagePicker.managedOnly') }}
          </p>
          <Button
            v-if="canManageMetaMessenger && activeOrganizationId && metaMessengerAvailability !== 'loading'"
            type="button"
            variant="outline"
            size="sm"
            class="mt-2"
            data-testid="messenger-retry-status"
            @click="loadMetaMessengerOnboardingStatus"
          >
            {{ $t('common.retry') }}
          </Button>
        </div>
      </template>
      <template
        v-else-if="
          newAccount.channel === 'instagram' && !metaInstagramStaticConnectionAvailable
        "
      >
        <div
          v-if="metaInstagramAvailability === 'loading'"
          data-testid="instagram-onboarding-loading"
          class="md:col-span-1 xl:col-span-4"
        >
          <p class="text-sm font-medium text-white light:text-slate-950">
            Checking Instagram connection options
          </p>
          <p class="mt-1 text-xs leading-5 text-white/45 light:text-slate-600">
            Static Instagram setup stays unavailable until this workspace policy is confirmed.
          </p>
        </div>
        <div
          v-else-if="metaInstagramAvailability === 'error'"
          data-testid="instagram-onboarding-error"
          class="md:col-span-1 xl:col-span-4"
        >
          <p class="text-sm font-medium text-white light:text-slate-950">
            Instagram connection status is unavailable
          </p>
          <p class="mt-1 text-xs leading-5 text-white/45 light:text-slate-600">
            No Instagram connection can be created until the workspace policy can be loaded.
          </p>
        </div>
        <template
          v-else-if="
            metaInstagramStatus && metaInstagramOnboardingReady && canManageMetaInstagram
          "
        >
          <div class="md:col-span-1 xl:col-span-3">
            <div class="flex items-center gap-2">
              <p class="text-sm font-medium text-white light:text-slate-950">
                Connect an Instagram professional profile
              </p>
              <Badge
                variant="outline"
                class="border-rose-300/20 text-[9px] uppercase tracking-wider text-rose-200 light:text-rose-700"
              >
                {{
                  metaInstagramStatus.quarantine_only
                    ? 'Quarantine only'
                    : metaInstagramStatus.app_review_status === 'approved'
                      ? 'App reviewed'
                      : 'Development role'
                }}
              </Badge>
            </div>
            <p class="mt-1 text-xs leading-5 text-white/45 light:text-slate-600">
              Instagram verifies the exact Business or Creator profile. ReReply then confirms the
              messages subscription before creating a pending connection.
            </p>
          </div>
          <Button
            data-testid="instagram-connect-managed"
            class="bg-gradient-to-r from-[#f58529] via-[#dd2a7b] to-[#8134af] text-white shadow-lg shadow-[#dd2a7b]/15 hover:brightness-110"
            :disabled="metaInstagramBusy"
            @click="connectMetaInstagram"
          >
            <Loader2 v-if="metaInstagramBusy" class="mr-2 h-4 w-4 animate-spin" />
            <Instagram v-else class="mr-2 h-4 w-4" />
            Continue with Instagram
          </Button>
        </template>
        <div
          v-else
          data-testid="instagram-onboarding-unavailable"
          class="md:col-span-1 xl:col-span-4"
        >
          <p class="text-sm font-medium text-white light:text-slate-950">
            Managed Instagram connection is not available
          </p>
          <p class="mt-1 text-xs leading-5 text-white/45 light:text-slate-600">
            {{
              metaInstagramStatus && metaInstagramOnboardingReady
                ? 'You need both channel and integration administrator permission.'
                : metaInstagramStatus?.quarantine_only
                  ? 'The deployment is in quarantine-only mode. OAuth, reconnect, testing, and activation are disabled; teardown remains available on existing connections.'
                  : 'Deployment-owned App Review or development app-role evidence is not ready.'
            }}
            Workspace administrators cannot supply or override that evidence.
          </p>
        </div>
      </template>
      <template v-else>
        <Input v-model="newAccount.name" placeholder="Connection name" />
        <Input v-model="newAccount.external_account_id" placeholder="External account ID" />
        <Input v-model="newAccount.relay_url" type="url" placeholder="HTTPS signed-relay URL" />
        <Button
          data-testid="channel-connect-submit"
          class="bg-sky-400 text-black hover:bg-sky-300"
          @click="connectAccount"
        >
          Create
        </Button>
      </template>
    </div>

    <div
      v-if="createdConnection"
      class="border-b border-amber-300/20 bg-amber-300/[0.06] px-5 py-4 text-sm text-amber-50"
    >
      <div class="mx-auto flex max-w-6xl flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
        <div>
          <p class="font-semibold">Save this signing secret now</p>
          <p class="mt-1 text-xs text-amber-50/60">
            Configure the relay to sign inbound payloads with this secret. ReReply will not show it again.
          </p>
          <dl class="mt-3 grid gap-2 font-mono text-xs">
            <div>
              <dt class="text-amber-50/45">Absolute webhook URL</dt>
              <dd class="mt-1 flex items-start gap-2">
                <span class="min-w-0 flex-1 break-all select-all">{{ absoluteWebhookURL }}</span>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  class="h-7 shrink-0"
                  @click="copyConnectionValue('Webhook URL', absoluteWebhookURL)"
                >
                  Copy
                </Button>
              </dd>
            </div>
            <div>
              <dt class="text-amber-50/45">Signing secret</dt>
              <dd class="mt-1 flex items-start gap-2">
                <span class="min-w-0 flex-1 break-all select-all">{{ createdConnection.inbound_secret }}</span>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  class="h-7 shrink-0"
                  @click="copyConnectionValue('Signing secret', createdConnection.inbound_secret)"
                >
                  Copy
                </Button>
              </dd>
            </div>
          </dl>
        </div>
        <Button variant="outline" size="sm" @click="createdConnection = null">I saved it</Button>
      </div>
    </div>

    <details
      v-if="!loading"
      class="group hidden shrink-0 border-b border-white/[0.08] bg-[#0b0c0d] light:border-slate-300 light:bg-slate-50 lg:block 2xl:hidden"
    >
      <summary
        class="flex cursor-pointer list-none items-center justify-between gap-3 px-4 py-3 text-xs font-semibold text-white light:text-slate-950"
      >
        <span>Channel connections</span>
        <span class="rounded-full bg-white/[0.06] px-2 py-1 text-[10px] text-white/45 light:bg-slate-200 light:text-slate-700">
          {{ accounts.length }} configured · open to test or approve
        </span>
      </summary>
      <div class="max-h-60 space-y-2 overflow-y-auto border-t border-white/[0.06] p-3 light:border-slate-300">
        <div
          v-for="account in accounts"
          :key="`compact-${account.id}`"
          class="flex flex-wrap items-center gap-3 rounded-xl border border-white/[0.07] bg-white/[0.025] p-3 light:border-slate-300 light:bg-white"
        >
          <button
            type="button"
            class="flex min-w-0 flex-1 items-center gap-3 text-left"
            @click="channelFilter = account.channel"
          >
            <span class="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-white/[0.04] text-white/55 light:bg-slate-100 light:text-slate-700">
              <component :is="channelMeta(account.channel).icon" class="h-4 w-4" />
            </span>
            <span class="min-w-0">
              <span class="block truncate text-xs font-medium text-white light:text-slate-950">{{ account.name }}</span>
              <span
                class="mt-0.5 block text-[10px]"
                :class="accountReadyForOutbound(account) ? 'text-emerald-300 light:text-emerald-700' : 'text-amber-300 light:text-amber-700'"
              >
                {{ accountConnectionLabel(account) }}
                <span v-if="account.outbox_pending"> · {{ account.outbox_pending }} queued</span>
                <span v-if="account.outbox_failed" class="text-red-300 light:text-red-700"> · {{ account.outbox_failed }} failed</span>
              </span>
            </span>
          </button>
          <Button
            v-if="
              canManageAccounts &&
              account.provider === 'relay' &&
              !isManagedMetaAccount(account) &&
              account.status === 'active' &&
              account.config?.outbound_enabled !== true
            "
            size="sm"
            class="h-8 bg-emerald-300 text-black hover:bg-emerald-200"
            @click="approveOutbound(account)"
          >
            Approve outbound
          </Button>
          <Button
            v-if="
              canManageAccounts &&
              canManageIntegrations &&
              managedMetaLifecycleReady(account) &&
              isManagedMetaAccount(account) &&
              account.status === 'pending' &&
              Boolean(account.last_health_check_at) &&
              !account.last_error
            "
            :data-testid="
              isManagedMetaInstagram(account)
                ? 'instagram-approve-activation'
                : 'messenger-approve-activation'
            "
            size="sm"
            class="h-8 bg-emerald-300 text-black hover:bg-emerald-200"
            :disabled="managedMetaActivationDisabled(account)"
            @click="approveManagedMeta(account)"
          >
            Approve activation
          </Button>
          <Button
            v-if="canManageAccounts && (!isManagedMetaAccount(account) || managedMetaLifecycleReady(account))"
            variant="outline"
            size="sm"
            class="h-8"
            :aria-label="`Test ${account.name}`"
            @click="testAccount(account)"
          >
            <RefreshCw class="mr-1.5 h-3.5 w-3.5" />
            Test
          </Button>
          <RouterLink
            v-if="(canManageAccounts || canDeleteAccounts) && account.provider === 'threads'"
            to="/settings/integrations"
            data-testid="threads-manage-in-integrations"
          >
            <Button variant="outline" size="sm" class="h-8">
              <Settings2 class="mr-1.5 h-3.5 w-3.5" />
              Integrations
            </Button>
          </RouterLink>
          <Button
            v-else-if="account.provider === 'meta_legacy' ? canManageAIBooking : (canManageAccounts || canDeleteAccounts)"
            variant="outline"
            size="sm"
            class="h-8"
            :aria-label="`Manage ${account.name}`"
            @click="openAccountSettings(account)"
          >
            <Settings2 class="mr-1.5 h-3.5 w-3.5" />
            Settings
          </Button>
        </div>
        <div v-if="accounts.length === 0" class="rounded-xl border border-dashed border-white/[0.08] p-5 text-center light:border-slate-300">
          <Unplug class="mx-auto h-5 w-5 text-white/25 light:text-slate-500" />
          <p class="mt-2 text-xs text-white/35 light:text-slate-600">No channel connections yet</p>
        </div>
      </div>
    </details>

    <div v-if="loading && workspaceReadUnavailable" class="flex flex-1 flex-col items-center justify-center gap-3 px-6 text-center">
      <p role="status" class="max-w-md text-sm text-white/80 light:text-slate-700">
        {{ $t('accounts.workspaceReadUnavailable') }}
      </p>
      <Button type="button" variant="outline" data-testid="workspace-read-retry" @click="load()">
        {{ $t('common.retry') }}
      </Button>
    </div>
    <div v-else-if="loading" class="flex flex-1 items-center justify-center">
      <Loader2 class="h-6 w-6 animate-spin text-sky-300" />
    </div>

    <div v-else class="grid min-h-0 flex-1 overflow-hidden" :class="inboxGridClass">
      <aside class="hidden overflow-y-auto border-r border-white/[0.08] bg-[#0b0c0d] p-3 light:border-slate-300 light:bg-slate-50 2xl:block">
        <p class="px-2 pb-3 pt-1 text-[10px] font-semibold uppercase tracking-[0.2em] text-white/35 light:text-slate-600">
          Connections
        </p>
        <div class="space-y-1.5">
          <div
            v-for="account in accounts"
            :key="account.id"
            role="button"
            tabindex="0"
            class="flex min-h-11 w-full cursor-pointer items-center gap-3 rounded-xl border border-transparent px-2.5 py-2.5 text-left transition hover:border-white/[0.06] hover:bg-white/[0.025] light:hover:border-slate-300 light:hover:bg-slate-200/70"
            @click="channelFilter = account.channel"
            @keydown.enter="channelFilter = account.channel"
          >
            <div class="flex h-9 w-9 items-center justify-center rounded-xl bg-white/[0.04] text-white/55 light:bg-slate-200 light:text-slate-700">
              <component :is="channelMeta(account.channel).icon" class="h-4 w-4" />
            </div>
            <div class="min-w-0 flex-1">
              <p class="truncate text-xs font-medium text-white light:text-slate-950">{{ account.name }}</p>
              <p class="mt-0.5 text-[10px] capitalize text-white/35 light:text-slate-600">{{ account.channel }} · {{ account.provider }}</p>
              <p
                class="mt-1 text-[9px]"
                :class="accountReadyForOutbound(account) ? 'text-emerald-300 light:text-emerald-700' : 'text-amber-300 light:text-amber-700'"
              >
                {{ accountConnectionLabel(account) }}
                <span v-if="account.outbox_pending"> · {{ account.outbox_pending }} queued</span>
                <span v-if="account.outbox_failed" class="text-red-300 light:text-red-700"> · {{ account.outbox_failed }} failed</span>
              </p>
              <p v-if="account.last_error" class="mt-1 line-clamp-2 text-[9px] text-red-300/75 light:text-red-700">
                {{ account.last_error }}
              </p>
            </div>
            <button
              v-if="
                canManageAccounts &&
                account.provider === 'relay' &&
                !isManagedMetaAccount(account) &&
                account.status === 'active' &&
                account.config?.outbound_enabled !== true
              "
              type="button"
              class="rounded-lg bg-emerald-300/10 px-2 py-1 text-[9px] font-semibold text-emerald-200 transition hover:bg-emerald-300/15"
              @click.stop="approveOutbound(account)"
            >
              Approve
            </button>
            <button
              v-if="
                canManageAccounts &&
                canManageIntegrations &&
                managedMetaLifecycleReady(account) &&
                isManagedMetaAccount(account) &&
                account.status === 'pending' &&
                Boolean(account.last_health_check_at) &&
                !account.last_error
              "
              type="button"
              :data-testid="
                isManagedMetaInstagram(account)
                  ? 'instagram-approve-activation-rail'
                  : 'messenger-approve-activation-rail'
              "
              class="rounded-lg bg-emerald-300/10 px-2 py-1 text-[9px] font-semibold text-emerald-200 transition hover:bg-emerald-300/15"
              :disabled="managedMetaActivationDisabled(account)"
              @click.stop="approveManagedMeta(account)"
            >
              Activate
            </button>
            <button
              v-if="canManageAccounts && (!isManagedMetaAccount(account) || managedMetaLifecycleReady(account))"
              type="button"
              class="rounded-lg p-1.5 text-white/25 transition hover:bg-white/[0.05] hover:text-sky-300 light:text-slate-500 light:hover:text-sky-700"
              :aria-label="`Test ${account.name}`"
              @click.stop="testAccount(account)"
            >
              <RefreshCw class="h-3.5 w-3.5" />
            </button>
            <RouterLink
              v-if="(canManageAccounts || canDeleteAccounts) && account.provider === 'threads'"
              to="/settings/integrations"
              data-testid="threads-manage-in-integrations"
              class="rounded-lg p-1.5 text-white/25 transition hover:bg-white/[0.05] hover:text-sky-300 light:text-slate-500 light:hover:text-sky-700"
              :aria-label="`Manage ${account.name} in Integrations`"
              @click.stop
            >
              <Settings2 class="h-3.5 w-3.5" />
            </RouterLink>
            <button
              v-else-if="account.provider === 'meta_legacy' ? canManageAIBooking : (canManageAccounts || canDeleteAccounts)"
              type="button"
              class="rounded-lg p-1.5 text-white/25 transition hover:bg-white/[0.05] hover:text-sky-300 light:text-slate-500 light:hover:text-sky-700"
              :aria-label="`Manage ${account.name}`"
              @click.stop="openAccountSettings(account)"
            >
              <Settings2 class="h-3.5 w-3.5" />
            </button>
          </div>
          <div v-if="accounts.length === 0" class="rounded-xl border border-dashed border-white/[0.08] p-5 text-center light:border-slate-300">
            <Unplug class="mx-auto h-5 w-5 text-white/25 light:text-slate-500" />
            <p class="mt-2 text-xs text-white/35 light:text-slate-600">No channel connections yet</p>
          </div>
        </div>

        <p class="mt-7 px-2 text-[10px] font-semibold uppercase tracking-[0.2em] text-white/35 light:text-slate-600">
          Available adapters
        </p>
        <div class="mt-2 grid grid-cols-2 gap-2">
          <div
            v-for="channel in visibleChannels"
            :key="channel.key"
            :data-testid="channel.key === 'threads' ? 'threads-public-engagement-adapter' : undefined"
            class="rounded-xl border border-white/[0.06] bg-white/[0.018] p-2.5 light:border-slate-300 light:bg-white"
          >
            <component :is="channel.icon" class="h-4 w-4 text-white/45 light:text-slate-600" />
            <p class="mt-2 text-[10px] font-medium text-white/65 light:text-slate-800">{{ channel.label }}</p>
            <p
              :data-testid="channel.key === 'messenger' ? 'messenger-adapter-status' : undefined"
              class="mt-0.5 text-[10px] text-white/65 light:text-slate-600"
            >
              {{
                channel.key === 'threads'
                  ? 'OAuth managed in Settings → Integrations'
                  : channel.key === 'instagram' && metaInstagramOnboardingReady
                    ? 'Managed Instagram Login'
                    : channel.key === 'messenger'
                      ? messengerAdapterLabel
                      : channel.connectable
                        ? 'Signed relay'
                        : channel.gated
                          ? 'Approval gated'
                          : 'Use WhatsApp setup'
              }}
            </p>
          </div>
        </div>
      </aside>

      <section
        :class="[
          'min-h-0 flex-col border-r border-white/[0.08] bg-[#0d0f10] light:border-slate-300 light:bg-slate-50',
          selectedConversation ? 'hidden lg:flex' : 'flex',
        ]"
      >
        <div class="border-b border-white/[0.07] p-3 light:border-slate-300">
          <div class="relative">
            <AtSign class="absolute left-3 top-2.5 h-4 w-4 text-white/25 light:text-slate-500" />
            <Input
              v-model="search"
              data-testid="omnichannel-conversation-search"
              class="pl-9"
              :placeholder="conversationSearchLabel"
              :aria-label="conversationSearchLabel"
            />
          </div>
          <div class="mt-2 flex gap-2 overflow-x-auto pb-1">
            <button
              class="min-h-11 shrink-0 rounded-full px-3 py-1 text-xs font-semibold transition lg:min-h-0 lg:px-2.5 lg:text-[10px] lg:font-medium"
              :class="channelFilter === 'all' ? 'bg-sky-300 text-black' : 'bg-white/[0.04] text-white/45 light:bg-slate-200 light:text-slate-700'"
              @click="channelFilter = 'all'"
            >
              All
            </button>
            <button
              v-for="channel in supportedChannels.filter((item) => accounts.some((account) => account.channel === item.key))"
              :key="channel.key"
              class="min-h-11 shrink-0 rounded-full px-3 py-1 text-xs font-semibold transition lg:min-h-0 lg:px-2.5 lg:text-[10px] lg:font-medium"
              :class="
                channelFilter === channel.key
                  ? 'bg-sky-300 text-black'
                  : 'bg-white/[0.04] text-white/45 light:bg-slate-200 light:text-slate-700'
              "
              @click="channelFilter = channel.key"
            >
              {{ channel.label }}
            </button>
            <button
              type="button"
              data-testid="omnichannel-filter-unread"
              class="min-h-11 shrink-0 rounded-full px-3 py-1 text-xs font-semibold transition lg:min-h-0 lg:px-2.5 lg:text-[10px] lg:font-medium"
              :class="unreadOnly ? 'bg-sky-300 text-black' : 'bg-white/[0.04] text-white/45 light:bg-slate-200 light:text-slate-700'"
              :aria-pressed="unreadOnly"
              title="Conversations with messages you have not read yet"
              @click="unreadOnly = !unreadOnly"
            >
              Unread
            </button>
          </div>
        </div>

        <StagedIdentityReviewNotice :can-view="canViewStagedContactIdentity" :invalidation="identityReviewInvalidation" />

        <div class="flex-1 overflow-y-auto">
          <button
            v-for="conversation in filteredConversations"
            :key="conversation.id"
            data-testid="omnichannel-conversation"
            :data-conversation-id="conversation.id"
            :data-contact-id="conversation.contact_id"
            class="flex min-h-[72px] w-full gap-3 border-b border-white/[0.055] px-3 py-3.5 text-left transition light:border-slate-300"
            :class="
              selectedConversation?.id === conversation.id
                ? 'bg-sky-300/[0.08]'
                : 'hover:bg-white/[0.025] light:hover:bg-slate-200/70'
            "
            @click="selectConversation(conversation)"
          >
            <div class="relative flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-white/[0.045] text-white/55 light:bg-slate-200 light:text-slate-700">
              <component :is="channelMeta(conversation.channel).icon" class="h-4 w-4" />
              <span
                v-if="conversation.unread_count"
                class="absolute -right-1 -top-1 flex h-5 min-w-5 items-center justify-center rounded-full bg-sky-300 px-1 text-[9px] font-bold text-black"
              >
                {{ conversation.unread_count }}
              </span>
            </div>
            <div class="min-w-0 flex-1">
              <div class="flex items-center justify-between gap-2">
                <p class="truncate text-sm font-semibold text-white light:text-slate-950 lg:text-xs">
                  {{ conversationName(conversation) }}
                </p>
                <span class="shrink-0 text-[10px] text-white/25 light:text-slate-600">{{ formatTime(conversation.last_message_at) }}</span>
              </div>
              <p v-if="conversation.subject" class="mt-1 truncate text-xs font-medium text-white/50 light:text-slate-700">{{ conversation.subject }}</p>
              <p class="mt-1 truncate text-xs text-white/40 light:text-slate-600">{{ conversation.last_message_preview || 'No preview' }}</p>
              <Badge
                v-if="identityReviewIsOpen(conversation.identity_review_ai_state)"
                class="mt-1 h-5 bg-amber-400/15 text-[10px] text-amber-200 light:bg-amber-100 light:text-amber-800"
              >
                AI blocked · review
              </Badge>
              <Badge
                v-else-if="!effectiveAIIsAllowed(conversation.identity_review_ai_state)"
                class="mt-1 h-5 bg-slate-400/15 text-[10px] text-slate-200 light:bg-slate-100 light:text-slate-700"
              >
                AI status unavailable
              </Badge>
            </div>
          </button>
          <div v-if="filtering" role="status" class="flex items-center justify-center gap-2 p-8 text-xs">
            <Loader2 class="h-4 w-4 animate-spin" aria-hidden="true" />
            Searching conversations…
          </div>
          <div v-else-if="filteredConversations.length === 0" class="p-8 text-center">
            <Inbox class="mx-auto h-6 w-6 text-white/20 light:text-slate-400" />
            <p class="mt-3 text-xs text-white/35 light:text-slate-600">No matching conversations</p>
          </div>
          <div v-if="conversations.length < conversationTotal" class="p-3 text-center">
            <Button
              variant="outline"
              size="sm"
              :disabled="loadingMore || filterDebounceTimer !== null"
              @click="loadMoreConversations"
            >
              <Loader2 v-if="loadingMore" class="mr-2 h-3.5 w-3.5 animate-spin" />
              Load more conversations
            </Button>
          </div>
        </div>
      </section>

      <main
        :class="[
          'min-h-0 min-w-0 flex-col overflow-hidden bg-[#090a0b] light:bg-slate-100',
          selectedConversation ? 'flex' : 'hidden lg:flex',
        ]"
      >
        <template v-if="selectedConversation">
          <header class="flex items-center justify-between gap-2 border-b border-white/[0.08] bg-[#0d0f10] px-3 py-2 light:border-slate-300 light:bg-slate-50 sm:px-5 sm:py-3.5">
            <div class="flex min-w-0 items-center gap-2 sm:gap-3">
              <Button
                type="button"
                variant="ghost"
                size="icon"
                class="h-11 w-11 shrink-0 lg:hidden"
                aria-label="Back to conversations"
                @click="closeMobileConversation"
              >
                <ArrowLeft class="h-5 w-5" />
              </Button>
              <div class="flex h-10 w-10 items-center justify-center rounded-xl bg-sky-300/10 text-sky-200">
                <component :is="channelMeta(selectedConversation.channel).icon" class="h-4 w-4" />
              </div>
              <div class="min-w-0">
                <p class="truncate text-sm font-semibold text-white light:text-slate-950">
                  {{ conversationName(selectedConversation) }}
                </p>
                <p class="mt-0.5 truncate text-[10px] capitalize text-white/35 light:text-slate-600">
                  {{ selectedConversation.channel }} · {{ selectedAccount?.name || 'Channel' }}
                </p>
              </div>
            </div>
            <div class="flex shrink-0 items-center gap-2">
              <Button
                v-if="selectedConversationHasOpenIdentityReview && canReviewContactIdentity"
                data-testid="channel-identity-review"
                type="button"
                variant="outline"
                size="sm"
                class="h-11 border-amber-300/20 bg-amber-300/[0.06] text-amber-100 hover:bg-amber-300/10 light:border-amber-200 light:bg-amber-50 light:text-amber-900 sm:h-8"
                @click="isIdentityReviewOpen = true"
              >
                <AlertCircle class="h-3.5 w-3.5 sm:mr-2" />
                <span class="hidden sm:inline">Identity review</span>
              </Button>
              <Button
                v-if="canControlConversationAI"
                data-testid="conversation-ai-toggle"
                type="button"
                variant="outline"
                size="sm"
                class="h-11 w-11 p-0 sm:h-8 sm:w-auto sm:px-3"
                :disabled="aiStateUpdating"
                :aria-pressed="selectedConversation.ai_paused"
                :aria-label="conversationAIControlLabel"
                @click="toggleConversationAI"
              >
                <Loader2 v-if="aiStateUpdating" class="h-3.5 w-3.5 animate-spin sm:mr-2" />
                <Play v-else-if="selectedConversation.ai_paused" class="h-3.5 w-3.5 sm:mr-2" />
                <PauseCircle v-else class="h-3.5 w-3.5 sm:mr-2" />
                <span class="hidden sm:inline">{{ conversationAIControlLabel }}</span>
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                class="hidden h-10 shrink-0 gap-2 sm:inline-flex"
                :aria-label="isWorkspaceOpen ? 'Close customer revenue workspace' : 'Open customer revenue workspace'"
                :aria-pressed="isWorkspaceOpen"
                @click="isWorkspaceOpen = !isWorkspaceOpen"
              >
                <PanelRightOpen class="h-4 w-4" />
                <span class="hidden sm:inline">Customer workspace</span>
              </Button>
            </div>
          </header>

          <div v-if="loadingMessages" class="flex flex-1 items-center justify-center">
            <Loader2 class="h-5 w-5 animate-spin text-sky-300" />
          </div>
          <div
            v-else
            ref="messagesViewport"
            data-testid="omnichannel-message-viewport"
            :data-conversation-id="selectedConversation.id"
            class="flex-1 overflow-y-auto p-3 [overflow-anchor:none] sm:p-5 md:p-7"
            @scroll.passive="handleMessageViewportScroll"
          >
            <div
              ref="messagesContent"
              data-testid="omnichannel-message-list"
              :data-conversation-id="selectedConversation.id"
              class="space-y-3"
            >
              <div
                v-if="hasOlderMessages"
                class="pb-2 text-center"
              >
                <Button
                  variant="outline"
                  size="sm"
                  :disabled="loadingOlderMessages"
                  @click="loadOlderMessages"
                >
                  <Loader2 v-if="loadingOlderMessages" class="mr-2 h-3.5 w-3.5 animate-spin" />
                  Load older messages
                </Button>
              </div>
              <div
                v-for="message in messages"
                :key="message.id"
                data-testid="omnichannel-message"
                :data-message-id="message.id"
                :data-message-direction="message.direction"
                class="flex"
                :class="message.direction === 'outgoing' ? 'justify-end' : 'justify-start'"
              >
                <div
                  class="max-w-[86%] rounded-2xl px-4 py-3 text-sm leading-6 sm:max-w-[72%]"
                  :class="
                    message.direction === 'outgoing'
                      ? 'rounded-br-md bg-sky-300 text-slate-950'
                      : 'rounded-bl-md border border-white/[0.07] bg-white/[0.04] text-white/80 light:border-slate-300 light:bg-slate-50 light:text-slate-900'
                  "
                >
                  <div
                    v-if="message.replyContext?.isCurrent()"
                    data-testid="reply-context"
                    class="mb-1 rounded-md border-s-2 border-current/30 bg-current/5 px-2 py-1 text-xs"
                  >
                    <p v-if="message.replyContext.type === 'unavailable'">{{ $t('chat.replyContextUnavailable') }}</p>
                    <p v-else-if="message.replyContext.body" class="whitespace-pre-wrap break-words">
                      <WhatsAppText :text="message.replyContext.body" />
                    </p>
                    <p v-else-if="message.replyContext.type === 'image'">{{ $t('chat.photo') }}</p>
                    <ProtectedMessageMedia
                      v-if="message.replyContext.image?.isCurrent()"
                      :key="message.replyContext.image.key"
                      :organization-id="message.replyContext.organizationId"
                      :message="{ id: message.id, message_type: 'image', content: {} }"
                      :scoped-source="message.replyContext.image"
                      thumbnail
                    />
                  </div>
                  <p>{{ message.content }}</p>
                  <p class="mt-1 text-right text-[9px] opacity-50">{{ formatTime(message.created_at) }} · {{ message.status }}</p>
                </div>
              </div>
            </div>
          </div>

          <footer class="border-t border-white/[0.08] bg-[#0d0f10] p-3 light:border-slate-300 light:bg-slate-50 sm:p-4">
            <section
              v-if="replyReviews.length"
              :aria-label="$t('chat.composer.replyReview.label')"
              dir="auto"
              aria-live="polite"
              data-testid="inbox-reply-review"
              class="mb-2 max-h-32 space-y-2 overflow-y-auto rounded-xl border border-amber-400/30 bg-amber-400/5 p-3 text-xs leading-5 text-amber-100 light:text-amber-950"
            >
              <div v-for="(notice, index) in replyReviews" :key="notice.text">
                <div class="flex items-start justify-between gap-3">
                  <p :id="'reply-status-' + index">
                    <template v-if="notice.status === 'not-sent'">{{ $t('chat.composer.replyReview.notSent') }}</template>
                    <template v-else-if="notice.status === 'check-first'">{{ $t('chat.composer.replyReview.checkFirst') }}</template>
                    <template v-else>{{ $t('chat.composer.replyReview.unconfirmed') }}</template>
                  </p>
                  <button
                    type="button"
                    class="shrink-0 font-medium underline underline-offset-2"
                    :disabled="sending"
                    :aria-describedby="'reply-status-' + index + ' reply-original-' + index"
                    @click="currentDraft?.review.delete(notice.text)"
                  >{{ $t('chat.composer.replyReview.reviewed') }}</button>
                </div>
                <p :id="'reply-original-' + index" dir="auto" class="select-text whitespace-pre-wrap break-words">{{ notice.text }}</p>
              </div>
            </section>
            <div
              v-if="selectedConversation.channel === 'whatsapp'"
              data-testid="whatsapp-direct-reply-notice"
              class="flex flex-col items-start gap-3 rounded-xl border px-4 py-3 sm:flex-row sm:items-center sm:justify-between"
              :class="
                canSendWhatsAppText
                  ? 'border-emerald-300/15 bg-emerald-300/[0.04]'
                  : 'border-amber-300/15 bg-amber-300/[0.04]'
              "
            >
              <p
                dir="auto"
                class="text-xs leading-5"
                :class="canSendWhatsAppText ? 'text-emerald-100/65 light:text-emerald-800' : 'text-amber-100/65 light:text-amber-800'"
              >
                {{ whatsappReplyHelp }}
              </p>
              <RouterLink
                :to="`/chat/${selectedConversation.contact_id}`"
                dir="auto"
                :class="cn(buttonVariants({ size: 'sm' }), 'bg-emerald-300 text-black hover:bg-emerald-200')"
              >
                {{ openWhatsAppLabel }}
              </RouterLink>
            </div>
            <div
              v-if="selectedConversation.channel !== 'whatsapp' || canSendWhatsAppText"
              class="mt-2 space-y-2 first:mt-0"
            >
              <div
                v-if="['threads', 'tiktok'].includes(selectedConversation.channel)"
                :data-testid="
                  selectedConversation.channel === 'threads'
                    ? 'threads-public-reply-composer-notice'
                    : 'tiktok-reply-composer-notice'
                "
                :class="[
                  'rounded-xl border px-3 py-2 text-[11px] leading-5',
                  selectedConversation.channel === 'threads' && threadsPublicReplyReady
                    ? 'border-emerald-300/15 bg-emerald-300/[0.04] text-emerald-100/65 light:text-emerald-800'
                    : 'border-amber-300/15 bg-amber-300/[0.04] text-amber-100/65 light:text-amber-800',
                ]"
              >
                <template v-if="selectedConversation.channel === 'threads'">
                  <template v-if="threadsPublicReplyReady">
                    This reply will be published to the selected public Threads
                    {{ selectedThreadsTarget?.engagementType }}. Direct messages and standalone
                    posts are not supported.
                  </template>
                  <template v-else-if="!selectedThreadsTarget">
                    Select an existing public Threads reply or mention before replying. Direct
                    messages and standalone posts are not supported.
                  </template>
                  <template v-else>
                    This Threads connection is not ready for public replies. Direct messages and
                    standalone posts are not supported.
                  </template>
                </template>
                <template v-else>
                  TikTok is read-only because Business Messaging approval and an approved adapter
                  are not available. Existing conversations remain visible, but replies are
                  disabled.
                </template>
              </div>
              <div class="flex items-end gap-3">
              <textarea
                :key="destination"
                v-model="composer"
                data-testid="omnichannel-reply-composer"
                rows="2"
                class="min-h-11 flex-1 resize-none rounded-xl border border-white/10 bg-black/20 px-3 py-2.5 text-sm text-white outline-none placeholder:text-white/20 focus:border-sky-300/35 light:border-slate-400 light:bg-white light:text-slate-950 light:placeholder:text-slate-500"
                :disabled="!canSendText"
                :placeholder="replyEntryLabel"
                :aria-label="replyEntryLabel"
                :aria-describedby="canSendText ? 'omnichannel-reply-shortcut' : undefined"
                @keydown.ctrl.enter.prevent="sendMessage"
              />
              <Button
                data-testid="omnichannel-send-reply"
                size="icon"
                class="h-11 w-11 shrink-0 bg-sky-300 text-black hover:bg-sky-200"
                :disabled="sending || !composer.trim() || !canSendText || checkBeforeResending"
                :aria-label="sendReplyLabel"
                :aria-keyshortcuts="canSendText ? 'Control+Enter' : undefined"
                @click="sendMessage"
              >
                <Loader2 v-if="sending" class="h-4 w-4 animate-spin" />
                <Send v-else class="h-4 w-4" />
              </Button>
              </div>
              <p
                v-if="canSendText"
                id="omnichannel-reply-shortcut"
                data-testid="omnichannel-reply-shortcut"
                dir="auto"
                class="sr-only text-end text-xs text-white/60 light:text-slate-600 lg:not-sr-only"
              >{{ replyShortcut }}</p>
            </div>
          </footer>
        </template>

        <div v-else class="flex flex-1 flex-col items-center justify-center p-8 text-center">
          <div class="flex h-16 w-16 items-center justify-center rounded-2xl border border-white/[0.08] bg-white/[0.025] text-white/25 light:border-slate-300 light:bg-slate-50 light:text-slate-500">
            <Inbox class="h-6 w-6" />
          </div>
          <h2 class="mt-5 text-lg font-semibold text-white light:text-slate-950">Every channel, one operating rhythm</h2>
          <p class="mt-2 max-w-md text-sm leading-6 text-white/40 light:text-slate-600">
            Select a conversation. Provider capabilities decide which composer actions are available, while tenant isolation
            remains the same on every channel.
          </p>
        </div>
      </main>

      <aside
        v-if="selectedConversation && isWorkspaceOpen && isWorkspaceRail"
        class="min-h-0 min-w-0"
        aria-label="Customer revenue workspace rail"
      >
        <CustomerRevenueWorkspace
          :contact-id="selectedConversation.contact_id"
          :contact="selectedConversation.contact"
          :channel="selectedConversation.channel"
          :conversation-id="selectedConversation.id"
          surface="omnichannel"
          @close="isWorkspaceOpen = false"
        />
      </aside>
    </div>

    <Sheet
      v-if="selectedConversation && !isWorkspaceRail"
      :open="isWorkspaceOpen"
      @update:open="isWorkspaceOpen = $event"
    >
      <SheetContent side="right" class="!w-full !max-w-[440px] !p-0 [&>button:last-child]:hidden">
        <SheetTitle class="sr-only">Customer revenue workspace</SheetTitle>
        <SheetDescription class="sr-only">
          Customer leads, follow-ups, bookings, packages, invoices and activity.
        </SheetDescription>
        <CustomerRevenueWorkspace
          v-if="isWorkspaceOpen"
          :contact-id="selectedConversation.contact_id"
          :contact="selectedConversation.contact"
          :channel="selectedConversation.channel"
          :conversation-id="selectedConversation.id"
          surface="omnichannel"
          @close="isWorkspaceOpen = false"
        />
      </SheetContent>
    </Sheet>

    <ContactIdentityReviewDialog
      v-model:open="isIdentityReviewOpen"
      :contact-id="selectedConversation?.contact_id ?? null"
      :contact-label="selectedConversation ? conversationName(selectedConversation) : undefined"
      :effective-state="selectedConversation?.identity_review_ai_state"
      :can-review="canReviewContactIdentity"
      :can-view-staged="canViewStagedContactIdentity"
      @resolved="refreshAfterIdentityReview"
      @queue-invalidated="identityReviewInvalidation = $event"
    />

    <div
      v-if="metaMessengerSelection"
      class="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-labelledby="messenger-page-title"
      @click.self="!metaMessengerBusy && closeMetaMessengerSelection()"
    >
      <div class="max-h-[calc(100dvh-2rem)] w-full max-w-lg overflow-y-auto rounded-2xl border border-[#1877f2]/25 bg-[#111416] p-5 shadow-2xl light:border-blue-200 light:bg-white">
        <div class="flex items-start justify-between gap-4">
          <div>
            <p class="text-[10px] font-semibold uppercase tracking-[0.2em] text-[#65a2ff]">
              Facebook Login for Business
            </p>
            <h2 id="messenger-page-title" class="mt-1 text-lg font-semibold text-white light:text-gray-900">
              {{
                metaMessengerReconnectTarget
                  ? $t('accounts.messengerPagePicker.reconnect', { name: metaMessengerReconnectTarget.name })
                  : $t('accounts.messengerPagePicker.choose')
              }}
            </h2>
            <p class="mt-1 text-xs leading-5 text-white/45 light:text-gray-600">
              {{ $t('accounts.messengerPagePicker.eligibility') }}
            </p>
          </div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            :disabled="metaMessengerBusy"
            @click="closeMetaMessengerSelection"
          >
            {{ $t('common.close') }}
          </Button>
        </div>

        <div
          v-if="!hasEligibleMessengerPage"
          id="messenger-no-page"
          role="status"
          data-testid="messenger-no-page"
          class="mt-4 space-y-1 rounded-xl border border-amber-300/25 bg-amber-300/5 p-3 text-sm leading-5 text-amber-100 light:border-amber-200 light:bg-amber-50 light:text-amber-900"
        >
          <p>{{ metaMessengerSelection.pages.length ? $t('accounts.messengerPagePicker.noneReady') : $t('accounts.messengerPagePicker.empty') }}</p>
          <p v-if="messengerPickerReference" class="select-text break-words text-xs" dir="auto">
            {{ $t('accounts.messengerPagePicker.supportReference', { reference: messengerPickerReference }) }}
          </p>
        </div>

        <label v-if="metaMessengerSelection.pages.length" class="mt-5 block">
          <span class="text-xs font-medium text-white/65 light:text-gray-700">{{ $t('accounts.messengerPagePicker.ownedPage') }}</span>
          <select
            v-model="selectedMetaMessengerPageKey"
            :disabled="metaMessengerBusy || !hasEligibleMessengerPage"
            :aria-describedby="!hasEligibleMessengerPage ? 'messenger-no-page' : undefined"
            data-testid="messenger-page-select"
            class="mt-1.5 h-11 w-full rounded-md border border-white/10 bg-[#0d0f10] px-3 text-sm text-white light:border-gray-200 light:bg-white light:text-gray-900"
          >
            <option value="" disabled>{{ $t('accounts.messengerPagePicker.selectPage') }}</option>
            <option
              v-for="page in metaMessengerSelection.pages"
              :key="metaMessengerPageKey(page)"
              :value="metaMessengerPageKey(page)"
              :disabled="!canSelectMessengerPage(page)"
            >
              {{ [
                page.page_name,
                $t('accounts.messengerPagePicker.pageId', { id: page.page_id }),
                page.business_name,
                page.business_id
                  ? $t('accounts.messengerPagePicker.portfolioId', { id: page.business_id })
                  : $t('accounts.messengerPagePicker.noPortfolio'),
                canSelectMessengerPage(page) ? '' : $t('accounts.messengerPagePicker.notEligible'),
              ].filter(Boolean).join(' · ') }}
            </option>
          </select>
        </label>

        <details
          v-if="unavailableMessengerPages.length"
          :open="!hasEligibleMessengerPage"
          data-testid="messenger-unavailable-pages"
          class="mt-4 rounded-xl border border-white/10 p-3 text-xs leading-5 text-white/80 light:border-gray-200 light:text-gray-800"
        >
          <summary class="cursor-pointer font-medium">{{ $t('accounts.messengerPagePicker.whyUnavailable') }}</summary>
          <ul class="mt-2 max-h-56 space-y-3 overflow-y-auto break-words">
            <li v-for="page in unavailableMessengerPages" :key="metaMessengerPageKey(page)">
              <strong dir="auto">{{ page.page_name }}</strong>
              <div class="select-text text-white/65 light:text-gray-600">
                {{ $t('accounts.messengerPagePicker.pageId', { id: page.page_id }) }} ·
                {{ page.business_id ? $t('accounts.messengerPagePicker.portfolioId', { id: page.business_id }) : $t('accounts.messengerPagePicker.noPortfolio') }}
              </div>
              <p>{{ messengerPageGuidance(page.disabled_reason) }}</p>
            </li>
          </ul>
        </details>

        <div v-if="hasEligibleMessengerPage" class="mt-4 rounded-xl border border-amber-300/15 bg-amber-300/[0.04] p-3 text-[11px] leading-5 text-amber-50/70 light:border-amber-200 light:bg-amber-50 light:text-amber-900">
          {{ $t('accounts.messengerPagePicker.pending') }}
        </div>
        <div v-if="metaMessengerSelection.pages.length" class="mt-5 flex justify-end gap-2">
          <Button
            type="button"
            variant="outline"
            :disabled="metaMessengerBusy"
            @click="closeMetaMessengerSelection"
          >
            {{ $t('common.cancel') }}
          </Button>
          <Button
            type="button"
            data-testid="messenger-page-confirm"
            class="bg-[#1877f2] text-white hover:bg-[#166fe5]"
            :disabled="!selectedMetaMessengerPage || metaMessengerBusy"
            @click="confirmMetaMessengerPage"
          >
            <Loader2 v-if="metaMessengerBusy" class="mr-2 h-4 w-4 animate-spin" />
            {{ $t('accounts.messengerPagePicker.connect') }}
          </Button>
        </div>
      </div>
    </div>

    <div
      v-if="settingsAccount"
      class="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-labelledby="channel-settings-title"
      @click.self="!bookingSettingsSaving && (settingsAccount = null)"
    >
      <form
        class="w-full max-w-lg rounded-2xl border border-white/10 bg-[#111416] p-5 shadow-2xl light:border-gray-200 light:bg-white"
        @submit.prevent="saveAccountSettings"
      >
        <div class="flex items-start justify-between gap-4">
          <div>
            <p class="text-[10px] font-semibold uppercase tracking-[0.2em] text-sky-300">Connection control</p>
            <h2 id="channel-settings-title" class="mt-1 text-lg font-semibold text-white light:text-gray-900">
              {{ settingsAccount.name }}
            </h2>
            <p class="mt-1 text-xs text-white/40 light:text-gray-500">
              {{
                settingsAccount.provider === 'meta_legacy'
                  ? 'Native WhatsApp routing stays managed by WhatsApp setup. Only the separate AI booking setting can be changed here.'
                  : isManagedMetaMessenger(settingsAccount)
                  ? `Facebook-managed Page ${settingsAccount.external_account_id ?? ''}. Reconnect, test, approve, or disconnect it here.`
                  : isManagedMetaInstagram(settingsAccount)
                    ? metaInstagramOnboardingReady
                      ? `Managed Instagram profile ${settingsAccount.external_account_id ?? ''}. Reconnect, test, approve, or disconnect it here.`
                      : `Managed Instagram profile ${settingsAccount.external_account_id ?? ''}. Only safe unsubscribe reconciliation and disconnect remain available.`
                    : 'Repair the relay, rotate its outbound signing credential, or stop delivery.'
              }}
            </p>
          </div>
          <Button type="button" variant="outline" size="sm" :disabled="bookingSettingsSaving" @click="settingsAccount = null">Close</Button>
        </div>

        <section
          v-if="supportsAIBooking(settingsAccount)"
          aria-labelledby="channel-ai-booking-title"
          class="mt-5 rounded-xl border border-sky-300/20 bg-sky-300/[0.035] p-4 light:border-sky-200 light:bg-sky-50"
          :aria-busy="bookingSettingsSaving"
        >
          <label class="flex min-h-11 cursor-pointer items-start gap-3">
            <input
              v-model="accountSettingsDraft.ai_booking_enabled"
              type="checkbox"
              data-testid="channel-ai-booking-enabled"
              aria-describedby="channel-ai-booking-description"
              class="mt-1 h-4 w-4 rounded accent-sky-300 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-sky-300"
              :disabled="!canManageAIBooking || bookingSettingsSaving
                || (!accountSettingsDraft.ai_booking_enabled && !canEnableAIBooking(settingsAccount))"
            />
            <span>
              <span id="channel-ai-booking-title" class="text-sm font-semibold text-white light:text-gray-900">AI booking for this channel</span>
              <span id="channel-ai-booking-description" class="mt-1 block text-xs leading-5 text-white/60 light:text-gray-600">
                Off by default. Connecting AI does not enable booking. When enabled, AI may offer scheduled slots;
                a customer must explicitly confirm before a place is reserved. Other channels are unchanged.
              </span>
            </span>
          </label>
          <p v-if="!canManageAIBooking" class="mt-2 text-xs text-white/60 light:text-gray-600">
            Channel, AI configuration and Booking settings permissions are required.
          </p>
          <p v-else-if="!canEnableAIBooking(settingsAccount)" class="mt-2 text-xs text-white/60 light:text-gray-600">
            Activate this channel first. Instagram and Messenger also need approved outbound delivery and automatic AI replies.
          </p>
          <p v-if="bookingSettingsError" role="alert" class="mt-3 text-xs text-red-300 light:text-red-700">{{ bookingSettingsError }}</p>
          <Button
            v-if="canManageAIBooking"
            type="button"
            data-testid="channel-ai-booking-save"
            class="mt-3 min-h-11 bg-sky-300 text-black hover:bg-sky-200"
            :disabled="bookingSettingsSaving || (accountSettingsDraft.ai_booking_enabled && !canEnableAIBooking(settingsAccount))"
            @click="saveAIBookingSettings"
          >
            <Loader2 v-if="bookingSettingsSaving" aria-hidden="true" class="mr-2 h-4 w-4 animate-spin" />
            {{ bookingSettingsSaving ? 'Saving AI booking…' : 'Save AI booking setting' }}
          </Button>
        </section>

        <div
          v-if="
            !metaInstagramOnboardingReady &&
            canReconcileMetaInstagram &&
            metaInstagramCanReconcile(settingsAccount)
          "
          class="mt-5 rounded-xl border border-amber-300/15 bg-amber-300/[0.035] p-3"
        >
          <p class="text-xs leading-5 text-white/50 light:text-gray-600">
            OAuth intake is quarantined. This action can only finish the already-recorded
            unsubscribe operation.
          </p>
          <Button
            type="button"
            variant="outline"
            class="mt-3"
            data-testid="instagram-reconcile-subscription"
            :disabled="metaInstagramBusy"
            @click="reconcileMetaInstagram(settingsAccount)"
          >
            <RefreshCw class="mr-2 h-4 w-4" />
            Reconcile Instagram unsubscribe
          </Button>
        </div>

        <div
          v-if="
            settingsAccount.provider !== 'meta_legacy' && canManageAccounts &&
            (!isManagedMetaAccount(settingsAccount) ||
              (managedMetaLifecycleReady(settingsAccount) && canManageIntegrations))
          "
          class="mt-5 space-y-4"
        >
          <label class="block">
            <span class="text-xs font-medium text-white/60 light:text-gray-600">Connection name</span>
            <Input v-model="accountSettingsDraft.name" class="mt-1.5" required maxlength="100" />
          </label>
          <label
            v-if="settingsAccount.provider === 'relay' && !isManagedMetaAccount(settingsAccount)"
            class="block"
          >
            <span class="text-xs font-medium text-white/60 light:text-gray-600">HTTPS relay URL</span>
            <Input v-model="accountSettingsDraft.relay_url" class="mt-1.5" required type="url" />
          </label>
          <label
            v-if="['instagram', 'messenger'].includes(settingsAccount.channel)"
            class="flex items-start gap-3 rounded-xl border border-sky-300/15 bg-sky-300/[0.035] p-3"
          >
            <input
              v-model="accountSettingsDraft.ai_reply_enabled"
              data-testid="channel-ai-reply-enabled"
              type="checkbox"
              class="mt-0.5 h-4 w-4 rounded border-white/20 accent-sky-300"
              :disabled="
                !accountSettingsDraft.ai_reply_enabled &&
                (settingsAccount.status !== 'active' ||
                  settingsAccount.config?.outbound_enabled !== true)
              "
            />
            <span>
              <span class="flex items-center gap-1.5 text-xs font-medium text-white/70 light:text-gray-700">
                <Bot class="h-3.5 w-3.5 text-sky-300" />
                Automatic AI replies
              </span>
              <span class="mt-1 block text-[10px] leading-4 text-white/35 light:text-gray-500">
                Explicit opt-in. Requires an active tested connection, outbound approval, and an enabled ReReply AI profile.
                Human replies pause AI for that conversation.
              </span>
            </span>
          </label>
          <label
            v-if="settingsAccount.provider === 'relay' && !isManagedMetaAccount(settingsAccount)"
            class="block"
          >
            <span class="text-xs font-medium text-white/60 light:text-gray-600">Rotate outbound signing secret</span>
            <Input
              v-model="accountSettingsDraft.outbound_secret"
              class="mt-1.5"
              type="password"
              autocomplete="new-password"
              placeholder="Leave blank to keep the current secret"
            />
            <span class="mt-1 block text-[10px] leading-4 text-white/35 light:text-gray-500">
              Coordinate this value with the relay, save, then run Test before re-approving outbound delivery.
            </span>
          </label>
          <p
            v-if="isManagedMetaMessenger(settingsAccount) && settingsAccount.status === 'pending' && !metaMessengerNeedsSubscriptionReconciliation(settingsAccount)"
            class="text-sm text-white/70 light:text-slate-700"
          >
            {{ settingsAccount.last_health_check_at && !settingsAccount.last_error
              ? $t('accounts.messengerPagePicker.testedPending')
              : $t('accounts.messengerPagePicker.pending') }}
          </p>
          <div
            v-if="messengerReconnectError !== null && isManagedMetaMessenger(settingsAccount)"
            id="messenger-reconnect-error"
            data-testid="messenger-reconnect-error"
            role="alert"
            class="select-text break-words rounded-lg border border-amber-400/30 bg-amber-400/10 px-3 py-2 text-sm text-amber-200 light:text-amber-900"
          >
            <p class="font-medium">{{ $t('accounts.messengerPagePicker.reconnectFailed') }}</p>
            <p v-if="messengerReconnectError" class="mt-1">{{ messengerReconnectError }}</p>
          </div>
          <p
            v-if="metaMessengerMissingPage && isManagedMetaMessenger(settingsAccount)"
            role="alert"
            data-testid="messenger-linked-page-missing"
            class="text-sm text-amber-300 light:text-amber-800"
          >
            {{ $t('accounts.messengerPagePicker.missingReconnectPage') }}
          </p>
          <div class="flex flex-wrap gap-2">
            <Button type="submit" :disabled="bookingSettingsSaving" class="bg-sky-300 text-black hover:bg-sky-200">Save changes</Button>
            <Button
              v-if="
                canReconcileMetaMessenger &&
                metaMessengerOnboardingReady &&
                metaMessengerNeedsSubscriptionReconciliation(settingsAccount)
              "
              type="button"
              variant="outline"
              data-testid="messenger-reconcile-subscription"
              :disabled="metaMessengerBusy || needsMessengerSaveCheck(settingsAccount) || !settingsAccount.external_account_id"
              @click="reconcileMetaMessenger(settingsAccount)"
            >
              <RefreshCw class="mr-2 h-4 w-4" />
              Reconcile Meta subscription
            </Button>
            <Button
              v-if="canReconcileMetaInstagram && metaInstagramCanReconcile(settingsAccount)"
              type="button"
              variant="outline"
              data-testid="instagram-reconcile-subscription"
              :disabled="metaInstagramBusy"
              @click="reconcileMetaInstagram(settingsAccount)"
            >
              <RefreshCw class="mr-2 h-4 w-4" />
              Reconcile Instagram subscription
            </Button>
            <Button
              v-if="
                canManageIntegrations &&
                metaMessengerOnboardingReady &&
                isManagedMetaMessenger(settingsAccount)
              "
              type="button"
              variant="outline"
              :disabled="metaMessengerBusy || needsMessengerSaveCheck(settingsAccount)"
              :aria-describedby="messengerReconnectError !== null ? 'messenger-reconnect-error' : undefined"
              @click="reconnectMetaMessenger(settingsAccount)"
            >
              <Loader2 v-if="metaMessengerAuthorizationController" class="mr-2 h-4 w-4 animate-spin" />
              <Facebook v-else class="mr-2 h-4 w-4" />
              {{ metaMessengerAuthorizationController ? 'Waiting for Meta…' : 'Reconnect Facebook' }}
            </Button>
            <Button
              v-if="
                canManageIntegrations &&
                metaInstagramOnboardingReady &&
                isManagedMetaInstagram(settingsAccount)
              "
              type="button"
              variant="outline"
              :disabled="metaInstagramBusy"
              @click="reconnectMetaInstagram(settingsAccount)"
            >
              <Instagram class="mr-2 h-4 w-4" />
              Reconnect Instagram
            </Button>
            <Button
              v-if="metaMessengerAuthorizationController"
              type="button"
              variant="outline"
              data-testid="messenger-cancel-facebook"
              @click="cancelMetaMessengerAuthorization"
            >
              Cancel Facebook authorization
            </Button>
            <Button
              v-if="
                isManagedMetaAccount(settingsAccount) && managedMetaLifecycleReady(settingsAccount)
              "
              type="button"
              variant="outline"
              :disabled="managedMetaActionBusy(settingsAccount)"
              @click="testAccount(settingsAccount)"
            >
              <RefreshCw class="mr-2 h-4 w-4" />
              Test connection
            </Button>
            <Button
              v-if="
                isManagedMetaAccount(settingsAccount) &&
                canManageIntegrations &&
                managedMetaLifecycleReady(settingsAccount) &&
                settingsAccount.status === 'pending' &&
                Boolean(settingsAccount.last_health_check_at) &&
                !settingsAccount.last_error
              "
              type="button"
              class="bg-emerald-300 text-black hover:bg-emerald-200"
              :disabled="managedMetaActivationDisabled(settingsAccount)"
              @click="approveManagedMeta(settingsAccount)"
            >
              Approve activation
            </Button>
            <Button
              v-if="
                isManagedMetaAccount(settingsAccount) &&
                canManageIntegrations &&
                managedMetaLifecycleReady(settingsAccount) &&
                settingsAccount.status === 'active' &&
                settingsAccount.config?.outbound_enabled !== true
              "
              type="button"
              class="bg-emerald-300 text-black hover:bg-emerald-200"
              :disabled="managedMetaActionBusy(settingsAccount)"
              @click="approveOutbound(settingsAccount)"
            >
              Re-enable outbound
            </Button>
            <Button
              v-if="settingsAccount.config?.outbound_enabled === true"
              type="button"
              variant="outline"
              @click="disableOutbound"
            >
              Disable outbound
            </Button>
          </div>
          <p
            v-if="metaMessengerAuthorizationController && isManagedMetaMessenger(settingsAccount)"
            data-testid="messenger-facebook-reconnect-wait-guidance"
            role="status"
            aria-live="polite"
            class="mt-3 rounded-lg border border-[#1877f2]/25 bg-[#1877f2]/10 px-3 py-2 text-xs leading-5 text-blue-100 light:border-blue-200 light:bg-blue-50 light:text-blue-900"
          >
            Waiting for Meta. Complete the steps in the Meta window and click Finish. Do not close either window while it is loading.
          </p>
        </div>

        <div
          v-if="
            settingsAccount.provider !== 'meta_legacy' && canDeleteAccounts &&
            (!isManagedMetaAccount(settingsAccount) ||
              (managedMetaTeardownReady(settingsAccount) && canManageIntegrations))
          "
          class="mt-5 border-t border-red-300/15 pt-5 light:border-red-200"
        >
          <p class="text-xs font-semibold text-red-200 light:text-red-700">
            {{
              isManagedMetaMessenger(settingsAccount)
                ? 'Disconnect Facebook Page'
                : isManagedMetaInstagram(settingsAccount)
                  ? 'Disconnect Instagram profile'
                  : 'Disconnect relay'
            }}
          </p>
          <p class="mt-1 text-[11px] leading-5 text-white/40 light:text-gray-500">
            {{
              isManagedMetaMessenger(settingsAccount)
                ? 'Unsubscribes the exact Page, revokes both ReReply credential versions, and keeps CRM history.'
                : isManagedMetaInstagram(settingsAccount)
                  ? 'Unsubscribes the exact profile, revokes both ReReply credential versions, and keeps CRM history.'
                  : 'Stops new traffic and removes the connection. CRM history is retained.'
            }}
          </p>
          <Button
            type="button"
            variant="destructive"
            class="mt-3"
            :data-testid="
              isManagedMetaInstagram(settingsAccount) ? 'instagram-disconnect-managed' : undefined
            "
            @click="disconnectAccount"
          >
            Disconnect connection
          </Button>
        </div>
      </form>
    </div>
  </div>
</template>
