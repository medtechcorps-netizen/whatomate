<script setup lang="ts">
import { ref, watch, onMounted, onUnmounted, nextTick, computed, defineAsyncComponent } from 'vue'
import { useMediaQuery } from '@vueuse/core'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import {
  normalizeContactSearch,
  useContactsStore,
  type Contact,
  type Message,
} from '@/stores/contacts'
import { useAuthStore } from '@/stores/auth'
import { useOrganizationsStore } from '@/stores/organizations'
import { useOmnichannelUnreadStore } from '@/stores/omnichannelUnread'
import { useTransfersStore } from '@/stores/transfers'
import { wsService } from '@/services/websocket'
import { contactsService, chatbotService, messagesService, customActionsService, accountsService, cannedResponsesService, effectiveAIIsAllowed, type ContactIdentityReviewEffectiveState, type CustomAction, type ActionResult, type CannedResponse } from '@/services/api'
import { useTagsStore } from '@/stores/tags'
import { TagBadge } from '@/components/ui/tag-badge'
import { getTagColorClass } from '@/lib/constants'
import { getErrorMessage } from '@/lib/api-utils'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Avatar, AvatarFallback, AvatarImage } from '@/components/ui/avatar'
import { Badge } from '@/components/ui/badge'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Spinner } from '@/components/ui/spinner'
import { Separator } from '@/components/ui/separator'
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from '@/components/ui/tooltip'
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from '@/components/ui/popover'
// Lazy-load emoji picker to reduce initial bundle size
const EmojiPicker = defineAsyncComponent(() => {
  return import('vue3-emoji-picker').then(module => {
    // Import CSS when component loads
    import('vue3-emoji-picker/css')
    return module.default
  })
})
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetTitle,
} from '@/components/ui/sheet'
import { toast } from 'vue-sonner'
import {
  Search,
  Send,
  Paperclip,
  FileText,
  Smile,
  MoreVertical,
  Phone,
  PhoneCall,
  Check,
  CheckCheck,
  Clock,
  AlertCircle,
  User,
  UserPlus,
  UserMinus,
  Play,
  PauseCircle,
  X,
  MapPin,
  ExternalLink,
  Loader2,
  Zap,
  Ticket,
  BarChart,
  Link,
  Mail,
  Globe,
  Code,
  Filter,
  StickyNote,
  Plus,
  CalendarClock,
  CalendarPlus,
  Copy,
  MailCheck,
  MailOpen
} from 'lucide-vue-next'
import { getInitials, getAvatarGradient } from '@/lib/utils'
import { contactHasUnread } from '@/lib/chatInboxState'
import { contactAddressDisplay, contactDisplayName, isPlaceholderPhone } from '@/lib/contactAddress'
import type { WorkspaceRequestedAction } from '@/lib/crmFlow'
import { useColorMode } from '@/composables/useColorMode'
import { useInfiniteScroll } from '@/composables/useInfiniteScroll'
import { useAssignableUsers } from '@/composables/useAssignableUsers'
import CannedResponsePicker from '@/components/chat/CannedResponsePicker.vue'
import ChatListFilters from '@/components/chat/ChatListFilters.vue'
import ChatExportDialog from '@/components/chat/ChatExportDialog.vue'
import ChatRowActionsMenu from '@/components/chat/ChatRowActionsMenu.vue'
import ContactAssigneeBadge from '@/components/chat/ContactAssigneeBadge.vue'
import ContactIdentityReviewDialog from '@/components/chat/ContactIdentityReviewDialog.vue'
import StagedIdentityReviewNotice from '@/components/chat/StagedIdentityReviewNotice.vue'
import type { IdentityReviewScope } from '@/composables/useIdentityReviewObservation'
import ProtectedMessageMedia, { type ScopedMessageMediaSource } from '@/components/chat/ProtectedMessageMedia.vue'
import MessageActions from '@/components/chat/MessageActions.vue'
import MessageContextMenu from '@/components/chat/MessageContextMenu.vue'
import ForwardMessageDialog from '@/components/chat/ForwardMessageDialog.vue'
import ForwardedChip from '@/components/chat/ForwardedChip.vue'
import { isForwardedMessage } from '@/components/chat/messageForward'
import PreviewButtonGroup from '@/components/chatbot/flow-preview/PreviewButtonGroup.vue'
import TemplatePicker from '@/components/chat/TemplatePicker.vue'
import MediaSendDialog from '@/components/chat/MediaSendDialog.vue'
import ComposerFormatToolbar from '@/components/chat/ComposerFormatToolbar.vue'
import WhatsAppText from '@/components/chat/WhatsAppText.vue'
import ChatDropZoneOverlay from '@/components/chat/ChatDropZoneOverlay.vue'
import { readSelectedOrganizationId, SELECTED_ORGANIZATION_STORAGE_KEY } from '@/lib/browserIdentity'
import { AUTH_SESSION_EVENT } from '@/lib/authSessionEvent'
import { currentTabSession, isTabSessionCurrent } from '@/lib/tabSession'
import { LOGICAL_SESSION_STORAGE_KEY, readLogicalSessionMarker, readWorkspaceIdentity, SESSION_ENDING_EVENT, useChatAttachments } from '@/composables/useChatAttachments'
import { useComposerFormatting } from '@/composables/useComposerFormatting'
import { CHAT_ATTACHMENT_ACCEPT, filesFromClipboard, summarizeFileNames } from '@/lib/chatAttachments'
import CustomerRevenueWorkspace from '@/components/chat/CustomerRevenueWorkspace.vue'
import ConversationNotes from '@/components/chat/ConversationNotes.vue'
import CallButton from '@/components/calling/CallButton.vue'
import { useNotesStore } from '@/stores/notes'
import { useHeaderMedia } from '@/composables/useHeaderMedia'
import { CreateContactDialog } from '@/components/shared'
import HeaderMediaUpload from '@/components/shared/HeaderMediaUpload.vue'
import { Info } from 'lucide-vue-next'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const contactsStore = useContactsStore()
const authStore = useAuthStore()
const organizationsStore = useOrganizationsStore()
const omnichannelUnreadStore = useOmnichannelUnreadStore()
const transfersStore = useTransfersStore()
const tagsStore = useTagsStore()
const notesStore = useNotesStore()
const { isDark } = useColorMode()

const canWriteContacts = computed(() => authStore.hasPermission('contacts', 'write'))

const messageInput = ref('')
const messagesEndRef = ref<HTMLElement | null>(null)
const messagesContentRef = ref<HTMLElement | null>(null)
const messageInputRef = ref<HTMLTextAreaElement | null>(null)
const isSending = ref(false)
// Local request feedback is separate from canonical message delivery status.
const textSendFeedback = ref<'idle' | 'sending' | 'accepted' | 'unconfirmed' | 'scopeChanged'>('idle')
let textDraftRevision = 0
let textReplyRevision = 0
let textSendScopeRevision = 0
let activeTextSend: object | null = null
watch(messageInput, () => { textDraftRevision++ }, { flush: 'sync' })
watch(
  () => [contactsStore.replyingTo, contactsStore.replyingTo?.id, contactsStore.replyingTo?.contact_id],
  () => { textReplyRevision++ },
  { flush: 'sync' },
)

function resetTextSendFeedback() {
  textSendScopeRevision++
  activeTextSend = null
  isSending.value = false
  textSendFeedback.value = 'idle'
}

function readTextComposerIdentity() {
  return JSON.stringify([
    authStore.isAuthenticated, authStore.user?.id, authStore.organizationId,
    organizationsStore.selectedOrgId || authStore.organizationId, readLogicalSessionMarker(),
    readWorkspaceIdentity(authStore.organizationId, authStore.user?.id),
  ])
}
let textComposerIdentity = readTextComposerIdentity()
function retireTextComposerIdentity() {
  resetTextSendFeedback()
  messageInput.value = ''
  contactsStore.clearReplyingTo()
}
function syncTextComposerIdentity() {
  const identity = readTextComposerIdentity()
  if (identity === textComposerIdentity) return
  textComposerIdentity = identity
  retireTextComposerIdentity()
}
watch(
  () => [authStore.isAuthenticated, authStore.user?.id, authStore.organizationId, organizationsStore.selectedOrgId],
  syncTextComposerIdentity,
  { flush: 'sync' },
)
function onTextSendStorage(event: StorageEvent) {
  if (event.key === null || ['whm_session_id', 'user', 'selected_organization_id'].includes(event.key)) {
    syncTextComposerIdentity()
  }
}
const isAssignDialogOpen = ref(false)
const isTransferring = ref(false)
const isResuming = ref(false)
const isIdentityReviewOpen = ref(false)
const conversationAIStateLoadingForContact = ref<string | null>(null)
let conversationAIStateGeneration = 0
// Tracks incoming messages that arrived while the chat is open.
// Surfaced as a "N unread messages" pill at the top of the chat panel
// (WhatsApp-style). Click the pill to jump up to the first message of
// the unread batch; cleared on click or contact switch. See issue #280.
const newMessagesCount = ref(0)
const firstUnreadId = ref<string | null>(null)
const isAtBottom = ref(true)
const SCROLL_BOTTOM_THRESHOLD = 80
const READ_BOUNDARY_TOLERANCE = 2
const CANONICAL_CATCH_UP_INTERVAL_MS = 30_000
let contactSelectionGeneration = 0
let initialConversationScrollTimer: ReturnType<typeof setTimeout> | null = null
let messagesContentResizeObserver: ResizeObserver | null = null
let messagesContentObservedHeight = 0
let canonicalCatchUpTimer: number | null = null
let canonicalCatchUpInFlight = false
let canonicalCatchUpQueued = false
let chatViewMounted = false
let visibleBoundaryFrame: number | null = null
let readCursorInFlightKey: string | null = null
let readCursorCheckQueued = false
const acknowledgedReadCursorByContact = new Map<string, string>()
const isInfoPanelOpen = ref(false)
const isNotesPanelOpen = ref(false)
const contactSessionData = ref<any>(null)
const isRevenueRail = useMediaQuery('(min-width: 1280px)')

function toggleRevenueWorkspace() {
  const willOpen = !isInfoPanelOpen.value
  isInfoPanelOpen.value = willOpen
  if (willOpen) isNotesPanelOpen.value = false
}

// Opens (never closes) the customer workspace, closing notes the same way
// toggleRevenueWorkspace does. The rail vs Sheet split still follows
// isRevenueRail; this only flips isInfoPanelOpen.
function openRevenueWorkspace() {
  if (!isInfoPanelOpen.value) isInfoPanelOpen.value = true
  isNotesPanelOpen.value = false
}

// "Next step" menu -> workspace hand-off. The workspace runs the request once
// it has loaded and reports it back through action-consumed.
const workspaceRequest = ref<WorkspaceRequestedAction | null>(null)
let workspaceRequestNonce = 0

function requestWorkspaceAction(kind: WorkspaceRequestedAction['kind']) {
  if (!contactsStore.currentContact) return
  workspaceRequestNonce += 1
  workspaceRequest.value = { kind, nonce: workspaceRequestNonce }
  openRevenueWorkspace()
}

function handleWorkspaceActionConsumed(nonce?: number) {
  if (nonce === undefined || workspaceRequest.value?.nonce === nonce) {
    workspaceRequest.value = null
  }
}

// Drop an unconsumed request when the customer changes or the workspace is
// closed, so reopening the workspace later never replays an old action.
watch(
  () => contactsStore.currentContact?.id,
  () => {
    workspaceRequest.value = null
  },
)
watch(isInfoPanelOpen, (open) => {
  if (!open) workspaceRequest.value = null
})

function toggleNotesPanel() {
  const willOpen = !isNotesPanelOpen.value
  isNotesPanelOpen.value = willOpen
  if (willOpen) isInfoPanelOpen.value = false
}

// Multi-account state
const selectedAccount = ref<string | null>(null)
const contactAccounts = ref<string[]>([])
const orgAccounts = ref<any[]>([])

// Attachments: the paperclip, drag-and-drop onto the chat panel and paste
// into the composer all stage files in MediaSendDialog, which sends each file
// as its own WhatsApp message, one request at a time.
const fileInputRef = ref<HTMLInputElement | null>(null)
const chatPanelRef = ref<HTMLElement | null>(null)
const chatAttachments = useChatAttachments({
  resolveTarget: () => {
    const contact = contactsStore.currentContact
    if (!contact) return null
    const generation = contactSelectionGeneration
    const id = contact.id
    return {
      contactId: id,
      label: currentContactDisplayName.value,
      isActive: () => isContactSelectionActive(generation, id),
    }
  },
  getWhatsAppAccount: () => selectedAccount.value,
  // Reply with attachment: the first file of the batch quotes the reply-bar
  // message, and only when that message belongs to the batch's patient.
  replyTo: target => {
    const reply = contactsStore.replyingTo
    if (!reply || reply.contact_id !== target.contactId || !target.isActive()) return undefined
    return reply.id
  },
  onReplySent: (replyToMessageId, target) => {
    if (target.isActive() && contactsStore.replyingTo?.id === replyToMessageId) contactsStore.clearReplyingTo()
  },
  // The server cannot quote that message for this patient: drop the stale
  // reply bar (a text reply would fail the same way). The dialog offers to
  // send the file without the quote.
  onReplyRejected: (replyToMessageId, target) => {
    if (target.isActive() && contactsStore.replyingTo?.id === replyToMessageId) contactsStore.clearReplyingTo()
  },
  // Paces uploads on each message leaving 'pending' (status_update /
  // realtime_sync), which keeps a batch from pinning DB pool connections.
  subscribeRealtime: listener => wsService.onInboxActivity(listener),
  // A batch belongs to the agent who confirmed it: sign-out, expiry or another
  // user ends it silently (no prompt, no patient-named report).
  session: {
    userId: () => authStore.user?.id ?? null,
    isAuthenticated: () => authStore.isAuthenticated,
    // The workspace requests go to (override or token organization, in this
    // tab or written by another): any change ends the batch instead of
    // re-scoping it.
    workspace: () => readWorkspaceIdentity(authStore.user?.organization_id ?? null, authStore.user?.id ?? null),
    logicalSession: readLogicalSessionMarker,
  },
  // Coordinated boundary: the workspace switcher refuses while files are sending.
  holdWorkspace: (recipient, holdId) => {
    organizationsStore.blockOrganizationSwitch(holdId, t('chat.composer.workspaceSwitchBlocked', { name: recipient }))
    return () => organizationsStore.unblockOrganizationSwitch(holdId)
  },
  onSent: message => {
    // addMessage dedupes against the WebSocket echo.
    contactsStore.addMessage(message as Message)
    scrollToBottom()
  },
  // Every batch ends with a report, including one that kept sending after the
  // agent left the chat; it names the patient so nothing goes unnoticed.
  onBatchFinished: summary => {
    const { sent, failed, notSent, unconfirmed, recipient } = summary
    if (failed === 0 && notSent === 0 && unconfirmed === 0) {
      const key = summary.detached
        ? (sent === 1 ? 'chat.composer.batchSentToOne' : 'chat.composer.batchSentToMany')
        : (sent === 1 ? 'chat.composer.batchSentOne' : 'chat.composer.batchSentMany')
      toast.success(t(key, { count: sent, name: recipient }))
      return
    }
    const missing = [...summary.failedNames, ...summary.notSentNames]
    // The "may have been sent" part only appears when a file is unconfirmed.
    const report = unconfirmed > 0
      ? t('chat.composer.batchReportWithUnconfirmed', { name: recipient, sent, failed, notSent, unconfirmed })
      : t('chat.composer.batchReport', { name: recipient, sent, failed, notSent })
    const notes: string[] = []
    if (missing.length > 0) {
      notes.push(t(
        summary.detached ? 'chat.composer.batchReportDetached' : 'chat.composer.batchReportFiles',
        { files: summarizeFileNames(missing) },
      ))
    }
    if (unconfirmed > 0) {
      notes.push(t(
        unconfirmed === 1 ? 'chat.composer.batchReportUnconfirmedOne' : 'chat.composer.batchReportUnconfirmedMany',
        { files: summarizeFileNames(summary.unconfirmedNames) },
      ))
    }
    const description = notes.join(' ')
    // Red only when nothing reached the server and something definitely
    // failed; a file that may have been sent is a warning, not an error.
    if (failed > 0 && sent === 0 && unconfirmed === 0 && !summary.stopped) toast.error(report, { description })
    else toast.warning(report, { description })
  },
})
const {
  items: stagedAttachments,
  isOpen: isMediaDialogOpen,
  isSending: isUploadingMedia,
  isStopping: isStoppingMedia,
} = chatAttachments
const mediaDialogIsCurrentContact = computed(() =>
  !chatAttachments.recipientContactId.value || chatAttachments.recipientContactId.value === contactsStore.currentContact?.id,
)
// What the first file of a batch will quote, shown in the staging dialog.
const mediaReplyPreview = computed(() => {
  const reply = contactsStore.replyingTo
  const contact = contactsStore.currentContact
  if (!reply || !contact || reply.contact_id !== contact.id) return ''
  return getMessageContent(reply) || '[Media]'
})

// Canned responses slash command state
const cannedPickerOpen = ref(false)
const cannedSearchQuery = ref('')

// Canned response preview dialog state
const cannedDialogOpen = ref(false)
const selectedCannedResponse = ref<CannedResponse | null>(null)
const cannedParamNames = ref<string[]>([])
const cannedParamValues = ref<Record<string, string>>({})
const isSendingCanned = ref(false)
// Tokens that the chat already knows how to fill from the current contact /
// signed-in agent. Shared by canned responses (resolved client-side into the
// outgoing message) and templates (pre-filled into the param payload so the
// backend forwards the resolved value to Meta).
const AUTO_RESOLVED_CONTEXT_TOKENS = new Set(['contact_name', 'phone_number', 'user_name', 'agent_name'])

// Sticky date header state
const stickyDate = ref('')
const showStickyDate = ref(false)
let stickyDateTimeout: ReturnType<typeof setTimeout> | null = null

// Emoji picker state
const emojiPickerOpen = ref(false)
let refocusComposerAfterEmoji = false

// Composer formatting toolbar/shortcuts and caret-aware inserts
const composerFormatting = useComposerFormatting(messageInput, messageInputRef, autoResizeTextarea)

// Template picker state
const templatePickerRef = ref<HTMLElement | null>(null)
const templateDialogOpen = ref(false)
const selectedTemplate = ref<any>(null)
const templateParamNames = ref<string[]>([])
const templateParamValues = ref<Record<string, string>>({})
// Name of the TEXT-header variable (max 1 per Meta) and its value. Kept in
// its own ref so a positional {{1}} in the header doesn't collide with a
// {{1}} body parameter — both can be filled independently.
const templateHeaderParamName = ref<string | null>(null)
const templateHeaderParamValue = ref('')
const templateButtonUrlParams = ref<{ index: number; text: string; value: string; type: string }[]>([])
const isSendingTemplate = ref(false)
const templateHeaderType = computed(() => selectedTemplate.value?.header_type)
const {
  file: templateHeaderFile,
  previewUrl: templateHeaderPreview,
  needsMedia: templateNeedsHeaderMedia,
  acceptTypes: templateHeaderAccept,
  handleFileChange: handleTemplateHeaderFile,
  clear: clearTemplateHeaderMedia,
} = useHeaderMedia(templateHeaderType)

// Custom actions state
const customActions = ref<CustomAction[]>([])
const executingActionId = ref<string | null>(null)

// Tags filter state
const isTagFilterOpen = ref(false)

// Service window state
const isServiceWindowExpired = computed(() => {
  const contact = contactsStore.currentContact
  if (!contact) return false
  return contact.service_window_open === false
})

function openTemplatePicker() {
  const btn = templatePickerRef.value?.querySelector('button')
  btn?.click()
}

// Add contact dialog state
const isAddContactOpen = ref(false)

function openAddContactDialog() {
  isAddContactOpen.value = true
}

async function onContactCreated(contact: any) {
  // Refresh contacts and select the new one
  await contactsStore.fetchContacts()
  if (contact?.id) {
    router.push({ name: 'chat-conversation', params: { contactId: contact.id } })
  }
}

// Infinite scroll for contacts (load more at bottom)
const contactsScroll = useInfiniteScroll({
  direction: 'bottom',
  onLoadMore: () => contactsStore.loadMoreContacts(),
  hasMore: computed(() => contactsStore.hasMoreContacts),
  isLoading: computed(() => contactsStore.isLoadingMoreContacts)
})

// Infinite scroll for messages (load older at top)
const messagesScroll = useInfiniteScroll({
  direction: 'top',
  onLoadMore: async () => {
    if (!contactsStore.currentContact) return
    await messagesScroll.preserveScrollPosition(async () => {
      await contactsStore.fetchOlderMessages(contactsStore.currentContact!.id, selectedAccount.value || undefined)
      await nextTick()
      // Individual message components hydrate newly loaded media.
    })
  },
  hasMore: computed(() => contactsStore.hasMoreMessages),
  isLoading: computed(() => contactsStore.isLoadingOlderMessages),
  onScroll: (event) => {
    const el = event.target as HTMLElement
    updateStickyDate(el)
    updateAtBottom(el)
  }
})

// Growth of the transcript that the ResizeObserver has not handled yet. A
// scroll event (or a rAF boundary check) can run after a reflow, such as a
// window resize, but before the observer callback in the same frame. Measuring
// against the already-grown content would wrongly turn bottom-following off.
function pendingTranscriptGrowth() {
  const content = messagesContentRef.value
  if (!content || !messagesContentResizeObserver || messagesContentObservedHeight <= 0) return 0
  return Math.max(0, content.getBoundingClientRect().height - messagesContentObservedHeight)
}

function updateAtBottom(el: HTMLElement) {
  const distanceFromBottom = Math.max(0, el.scrollHeight - el.clientHeight - el.scrollTop)
  isAtBottom.value = distanceFromBottom - pendingTranscriptGrowth() < SCROLL_BOTTOM_THRESHOLD
  if (distanceFromBottom <= READ_BOUNDARY_TOLERANCE) {
    void acknowledgeVisibleChatBoundary()
  }
}

function isChatUserActive() {
  return document.visibilityState === 'visible' && document.hasFocus()
}

function latestIncomingMessageID() {
  for (let index = contactsStore.messages.length - 1; index >= 0; index--) {
    const message = contactsStore.messages[index]
    if (message.direction === 'incoming') return message.id
  }
  return null
}

function isViewportAtReadBoundary(viewport: HTMLElement) {
  return Math.max(0, viewport.scrollHeight - viewport.clientHeight - viewport.scrollTop)
    <= READ_BOUNDARY_TOLERANCE
}

function scheduleVisibleBoundaryCheck() {
  if (visibleBoundaryFrame !== null) window.cancelAnimationFrame(visibleBoundaryFrame)
  visibleBoundaryFrame = window.requestAnimationFrame(() => {
    visibleBoundaryFrame = null
    const viewport = messagesScroll.getViewport()
    if (viewport) updateAtBottom(viewport)
  })
}

async function acknowledgeVisibleChatBoundary() {
  if (!chatViewMounted || !isChatUserActive()) return
  const viewport = messagesScroll.getViewport()
  const currentContact = contactsStore.currentContact
  const messageID = latestIncomingMessageID()
  if (!viewport || !currentContact || !messageID || !isViewportAtReadBoundary(viewport)) return

  const contactID = currentContact.id
  const cursorKey = `${contactID}:${messageID}`
  releaseManualUnreadCursor(currentContact)
  if (acknowledgedReadCursorByContact.get(contactID) === messageID) return
  if (readCursorInFlightKey === cursorKey) return
  if (readCursorInFlightKey !== null) {
    readCursorCheckQueued = true
    return
  }

  const selectionGeneration = contactSelectionGeneration
  const acknowledgementOrganizationID = organizationsStore.selectedOrgId || authStore.organizationId
  const acknowledgementUserID = authStore.user?.id
  if (!acknowledgementOrganizationID || !acknowledgementUserID) return
  readCursorInFlightKey = cursorKey
  try {
    const response = await contactsService.markRead(
      contactID,
      messageID,
      acknowledgementOrganizationID,
    )
    const payload = response?.data?.data ?? response?.data
    const cursorSynced = payload?.cursor_synced === true
    if (
      acknowledgementOrganizationID
      && (organizationsStore.selectedOrgId || authStore.organizationId) === acknowledgementOrganizationID
      && authStore.user?.id === acknowledgementUserID
    ) {
      // Do not rely solely on a websocket invalidation: another tab may have
      // advanced the same cursor already, in which case the server emits none.
      void omnichannelUnreadStore.refresh(acknowledgementOrganizationID, acknowledgementUserID)
    }
    if (!cursorSynced) {
      // A resolved request can still be intentionally rejected when the
      // legacy message cannot be proven to belong to its normalized shadow.
      // Keep the boundary retryable and restore canonical sidebar state.
      if (isContactSelectionActive(selectionGeneration, contactID)) {
        const search = normalizeContactSearch(contactsStore.searchQuery) || undefined
        void contactsStore.fetchContacts({ search })
      }
      return
    }
    acknowledgedReadCursorByContact.set(contactID, messageID)
    if (isContactSelectionActive(selectionGeneration, contactID)) {
      newMessagesCount.value = 0
      firstUnreadId.value = null
      const search = normalizeContactSearch(contactsStore.searchQuery) || undefined
      void contactsStore.fetchContacts({ search })
    }
  } catch {
    // Keep the unread boundary visible. A later bottom/focus event retries.
  } finally {
    if (readCursorInFlightKey === cursorKey) readCursorInFlightKey = null
    if (readCursorCheckQueued) {
      readCursorCheckQueued = false
      scheduleVisibleBoundaryCheck()
    }
  }
}

const contactId = computed(() => route.params.contactId as string | undefined)
// The route can change before its messages finish loading. Invalidate any
// pending bubble action immediately, including during an auth/org switch.
const messageMenuScope = computed(() => JSON.stringify([
  authStore.isAuthenticated,
  authStore.user?.id,
  organizationsStore.selectedOrgId || authStore.organizationId,
  contactId.value,
  contactsStore.currentContact?.id,
  selectedAccount.value,
]))

// Bulk export stays available on /chat. For a direct chat, wait for this
// selection to settle before trusting an account name or a fallback default.
const exportReady = ref(false)
let exportSelection = 0
const canOpenChatExport = computed(() => {
  const id = contactId.value
  if (!id) return true
  const account = selectedAccount.value
  const workspace = organizationsStore.selectedOrgId || authStore.organizationId
  const filter = contactsStore.transcriptAccountFilter
  if (!exportReady.value || !account?.trim() || !workspace || contactsStore.currentContact?.id !== id ||
      contactsStore.isLoadingMessages || contactsStore.messagesOrganizationScope !== workspace ||
      (filter && filter !== account)) return false
  return contactsStore.messages.length > 0 &&
    contactsStore.messages.every(row => row.contact_id === id && row.whatsapp_account === account)
})

// Scope changes retire only local request feedback, never a provider request.
// A later completion cannot release a newer attempt or clear a replacement draft.
watch(
  () => [messageMenuScope.value, contactsStore.messagesOrganizationScope],
  resetTextSendFeedback,
  { flush: 'sync' },
)

// Get active transfer for current contact from the store (reactive)
const activeTransfer = computed(() => {
  if (!contactsStore.currentContact) return null
  return transfersStore.getActiveTransferForContact(contactsStore.currentContact.id)
})

const activeTransferId = computed(() => activeTransfer.value?.id || null)

// Assigning a contact is authorized by contacts:write on the server
// (AssignContact), so the UI uses the same permission instead of role names.
const canAssignContacts = computed(() => authStore.hasPermission('contacts', 'write'))
// Without contacts:read a user only ever sees their own chats, so the
// Unassigned view would always be empty for them.
const canSeeUnassignedChats = computed(() => authStore.hasPermission('contacts', 'read'))
// Manual read and unread change team-shared state, authorized like the
// shared read path.
const canChangeChatReadState = computed(() => authStore.hasPermission('chat', 'write'))
const currentUserId = computed(() => authStore.user?.id ?? null)

// "Next step" menu gates. These mirror the gates CustomerRevenueWorkspace
// applies to its own buttons, plus the product entitlement for each module.
const isCRMEnabled = computed(() => authStore.hasProductEntitlement('crm.enabled'))
const canAddLeadFromChat = computed(() =>
  isCRMEnabled.value
  && authStore.hasPermission('crm.leads', 'write')
  && authStore.hasPermission('crm.pipelines', 'read'),
)
const canScheduleFollowUpFromChat = computed(() =>
  isCRMEnabled.value && authStore.hasPermission('tasks', 'write'),
)
const canBookFromChat = computed(() =>
  authStore.hasProductEntitlement('bookings.enabled') && authStore.hasPermission('bookings', 'write'),
)
const hasNextStepActions = computed(() =>
  canAddLeadFromChat.value || canScheduleFollowUpFromChat.value || canBookFromChat.value,
)
const canOpenContactRecord = computed(() => authStore.hasPermission('contacts', 'read'))

// Native chat is always WhatsApp. Coexistence contacts can carry a username
// placeholder instead of a real number, which must never be dialled or copied.
const currentContactAddress = computed(() =>
  contactAddressDisplay(contactsStore.currentContact, { channel: 'whatsapp' }),
)
const currentContactDialablePhone = computed(() =>
  currentContactAddress.value.kind === 'phone' ? currentContactAddress.value.text : '',
)
// The contact list and header keep their original `name || phone_number`
// output for every contact that has a name or a usable number (the list rows
// are exercised by the production canary). Only where that output would be
// blank or a raw placeholder such as "bsuid:..." does the staff-facing
// fallback (profile name, then "WhatsApp user") take over.
function contactListName(contact: Contact | null | undefined): string {
  if (!contact) return ''
  const legacy = contact.name || contact.phone_number || ''
  if (legacy.trim() && !isPlaceholderPhone(legacy)) return legacy
  return contactDisplayName(contact, { channel: 'whatsapp' })
}
function contactListAddress(contact: Contact): string {
  const phone = contact.phone_number || ''
  if (phone.trim() && !isPlaceholderPhone(phone)) return phone
  return contactAddressDisplay(contact, { channel: 'whatsapp' }).text
}
const currentContactDisplayName = computed(() => contactListName(contactsStore.currentContact))
const moreOptionsLabel = computed(() =>
  hasNextStepActions.value ? 'Next step and more' : 'More options',
)

function openContactRecord() {
  const id = contactsStore.currentContact?.id
  if (!id) return
  router.push(`/settings/contacts/${id}`)
}

async function copyCurrentContactPhone() {
  const phone = currentContactDialablePhone.value
  if (!phone) return
  try {
    await navigator.clipboard.writeText(phone)
    toast.success('Phone number copied')
  } catch {
    toast.error('Could not copy the phone number')
  }
}

// WhatsApp pauses chatbot processing through active agent transfers. Creation
// needs transfers:write; resuming is deliberately narrower unless the user has
// organization-wide conversation assignment authority.
const canReadTransfers = computed(() =>
  authStore.hasPermission('transfers', 'read')
)
const canCreateManualTransfer = computed(() =>
  canReadTransfers.value && authStore.hasPermission('transfers', 'write')
)
const canManageTransfers = computed(() =>
  canReadTransfers.value && authStore.hasPermission('chat.assign', 'write')
)
const canResumeActiveTransfer = computed(() => {
  const transfer = activeTransfer.value
  if (!transfer) return false
  if (canManageTransfers.value) return true
  if (!canCreateManualTransfer.value) return false

  const userID = authStore.user?.id
  if (!userID) return false
  const ownsAssignedTransfer = transfer.agent_id === userID
  const ownsUnassignedManualTransfer = !transfer.agent_id
    && transfer.source === 'manual'
    && transfer.transferred_by === userID
  return ownsAssignedTransfer || ownsUnassignedManualTransfer
})
const canControlConversationAI = computed(() =>
  activeTransfer.value ? canResumeActiveTransfer.value : canCreateManualTransfer.value
)
const canReviewContactIdentity = computed(() =>
  canWriteContacts.value && authStore.hasPermission('contacts.identity_review', 'write')
)
const canViewStagedContactIdentity = computed(() =>
  canReviewContactIdentity.value
)
const currentContactAIBlocked = computed(() =>
  !effectiveAIIsAllowed(contactsStore.currentContact?.identity_review_ai_state)
)
const isConversationAIStateLoading = computed(() =>
  conversationAIStateLoadingForContact.value === contactsStore.currentContact?.id
)
const isConversationAIUpdating = computed(() =>
  isConversationAIStateLoading.value || isTransferring.value || isResuming.value
)
const conversationAIControlLabel = computed(() => {
  if (isConversationAIStateLoading.value) return 'Checking AI status'
  if (isTransferring.value) return 'Pausing AI'
  if (isResuming.value) {
    return currentContactAIBlocked.value ? 'Ending conversation pause' : 'Resuming AI'
  }
  if (activeTransferId.value) {
    return currentContactAIBlocked.value ? 'End conversation pause' : 'Resume AI'
  }
  return 'Pause AI'
})

function toggleConversationAI() {
  if (isConversationAIUpdating.value) return
  if (activeTransferId.value) return resumeChatbot()
  return transferToAgent()
}

// Get list of users for assignment
// Members offered by the Assign dialog. Without users:read (default
// managers) they come from the organization member list.
const {
  users: assignableUsers,
  search: assignSearchQuery,
  loading: assignableUsersLoading,
  failed: assignableUsersFailed,
  hasMore: hasMoreAssignableUsers,
  load: loadAssignableUsers,
  loadMore: loadMoreAssignableUsers,
  ensureLoaded: ensureAssignableUsersLoaded,
  nameOf: assignableUserName,
} = useAssignableUsers()

// Assignment may be granted after mount. Opening the picker initializes it
// without fetching a directory while the caller lacks assignment authority.
watch(isAssignDialogOpen, open => {
  if (open && canAssignContacts.value) void ensureAssignableUsersLoaded()
})

// Icon mapping for custom actions
const actionIconMap: Record<string, any> = {
  'ticket': Ticket,
  'user': User,
  'bar-chart': BarChart,
  'link': Link,
  'phone': Phone,
  'mail': Mail,
  'file-text': FileText,
  'external-link': ExternalLink,
  'zap': Zap,
  'globe': Globe,
  'code': Code
}

function getActionIcon(iconName: string) {
  return actionIconMap[iconName] || Zap
}

async function fetchCustomActions() {
  try {
    const response = await customActionsService.list()
    const data = (response.data as any).data || response.data
    customActions.value = (data.custom_actions || []).filter((a: CustomAction) => a.is_active)
  } catch (error) {
    // Silently fail - custom actions are optional
    console.error('Failed to fetch custom actions:', error)
  }
}

function toggleTagFilter(tagName: string) {
  const index = contactsStore.selectedTags.indexOf(tagName)
  if (index === -1) {
    contactsStore.selectedTags.push(tagName)
  } else {
    contactsStore.selectedTags.splice(index, 1)
  }
  // Refetch contacts with new filter
  contactsStore.fetchContacts()
}

function clearTagFilter() {
  contactsStore.selectedTags = []
  contactsStore.fetchContacts()
}

async function executeCustomAction(action: CustomAction) {
  if (!contactsStore.currentContact || executingActionId.value) return

  executingActionId.value = action.id
  try {
    const response = await customActionsService.execute(action.id, contactsStore.currentContact.id)
    let result: ActionResult = (response.data as any).data || response.data

    // JavaScript actions are now executed server-side via goja.
    // The response already contains structured result fields (toast, clipboard, redirect_url, message).

    // Handle different result types
    if (result.redirect_url) {
      // Open URL action result - prepend base path for relative URLs
      let redirectUrl = result.redirect_url
      if (redirectUrl.startsWith('/api/')) {
        const basePath = ((window as any).__BASE_PATH__ ?? '').replace(/\/$/, '')
        redirectUrl = basePath + redirectUrl
      }
      try {
        const parsed = new URL(redirectUrl, window.location.origin)
        if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
          window.open(parsed.href, '_blank')
        }
      } catch {
        // Invalid URL, ignore
      }
    }

    if (result.clipboard) {
      // Copy to clipboard
      await navigator.clipboard.writeText(result.clipboard)
      toast.success(t('common.copiedToClipboard'))
    }

    if (result.toast) {
      // Show toast notification
      if (result.toast.type === 'success') {
        toast.success(result.toast.message)
      } else if (result.toast.type === 'error') {
        toast.error(result.toast.message)
      } else {
        toast.info(result.toast.message)
      }
    } else if (result.success && !result.redirect_url && !result.clipboard) {
      // Default success message
      toast.success(result.message || t('chat.actionExecuted'))
    } else if (!result.success) {
      toast.error(result.message || t('chat.actionFailed'))
    }
  } catch (error: any) {
    const message = error.response?.data?.message || 'Failed to execute action'
    toast.error(message)
  } finally {
    executingActionId.value = null
  }
}

// Fetch contacts on mount (WebSocket is connected in AppLayout)
onMounted(async () => {
  chatViewMounted = true
  window.addEventListener(SESSION_ENDING_EVENT, contactsStore.retireReplyContexts)
  window.addEventListener(AUTH_SESSION_EVENT, onReplyContextSessionChange)
  window.addEventListener('storage', onReplyContextStorage)
  window.addEventListener(SESSION_ENDING_EVENT, retireTextComposerIdentity)
  window.addEventListener('storage', onTextSendStorage)
  // Ensure auth session is restored
  if (!authStore.isAuthenticated) {
    authStore.restoreSession()
  }

  await contactsStore.fetchContacts()

  // Setup infinite scroll for contacts list
  await nextTick()
  contactsScroll.setup()

  // Fetch transfers to track active transfers
  transfersStore.fetchTransfers({ status: 'active' })

  // Fetch the people a contact can be assigned to
  if (canAssignContacts.value) {
    void loadAssignableUsers()
  }

  // Fetch custom actions for admins/managers
  if (canAssignContacts.value) {
    fetchCustomActions()
  }

  // Fetch org-level WhatsApp accounts for account tabs
  try {
    const res = await accountsService.list()
    orgAccounts.value = res.data.data?.accounts || []
  } catch {
    orgAccounts.value = []
  }

  // Fetch available tags for filtering (if not already loaded)
  if (tagsStore.tags.length === 0) {
    tagsStore.fetchTags().catch(() => {})
  }

  if (contactId.value) {
    await selectContact(contactId.value)
  }

  if (!chatViewMounted) return

  // Auto-scroll to the unread divider and mark messages read when the agent
  // returns — covers both tab-switch (visibilitychange) and OS window focus
  // (focus event), since "tab visible but window unfocused" is a real state
  // and we don't want to send blue-tick receipts when no one is looking.
  // See issue #280.
  document.addEventListener('visibilitychange', onUserActive)
  document.addEventListener('visibilitychange', onChatVisibilityChange)
  window.addEventListener('focus', onUserActive)
  window.addEventListener('online', onChatOnline)
  startCanonicalCatchUpTimer()
})

function onUserActive() {
  if (!isChatUserActive()) return
  const unreadMessageID = firstUnreadId.value
  const contactID = contactsStore.currentContact?.id
  const selectionGeneration = contactSelectionGeneration
  if (!unreadMessageID || !contactID) {
    scheduleVisibleBoundaryCheck()
    return
  }

  // Returning to Chat reveals the beginning of the unread batch. Do not move
  // the cursor through later messages until the reader actually reaches the
  // bottom boundary.
  nextTick(() => {
    if (!isContactSelectionActive(selectionGeneration, contactID)) return
    const el = document.getElementById(`message-${unreadMessageID}`)
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' })
      scheduleVisibleBoundaryCheck()
    }
  })
}

function isChatDocumentVisible() {
  return document.visibilityState !== 'hidden'
}

async function runCanonicalCatchUp() {
  if (!chatViewMounted || !isChatDocumentVisible()) return
  if (canonicalCatchUpInFlight) {
    canonicalCatchUpQueued = true
    return
  }

  canonicalCatchUpInFlight = true
  canonicalCatchUpQueued = false
  try {
    const search = normalizeContactSearch(contactsStore.searchQuery) || undefined
    // Both store paths are identity/request-generation guarded. Message refresh
    // merges the latest canonical page into loaded history, preserving a
    // scrolled-up reader's anchor while the existing length watcher follows a
    // newly appended message only when the reader was already near the bottom.
    await Promise.allSettled([
      contactsStore.fetchContacts({ search }),
      contactsStore.refreshCurrentMessages(),
    ])
  } finally {
    canonicalCatchUpInFlight = false
    if (
      canonicalCatchUpQueued &&
      chatViewMounted &&
      isChatDocumentVisible()
    ) {
      canonicalCatchUpQueued = false
      void runCanonicalCatchUp()
    }
  }
}

function stopCanonicalCatchUpTimer() {
  if (canonicalCatchUpTimer !== null) {
    window.clearInterval(canonicalCatchUpTimer)
    canonicalCatchUpTimer = null
  }
}

function startCanonicalCatchUpTimer() {
  stopCanonicalCatchUpTimer()
  if (!chatViewMounted || !isChatDocumentVisible()) return
  canonicalCatchUpTimer = window.setInterval(() => {
    void runCanonicalCatchUp()
  }, CANONICAL_CATCH_UP_INTERVAL_MS)
}

function onChatVisibilityChange() {
  if (!isChatDocumentVisible()) {
    stopCanonicalCatchUpTimer()
    return
  }
  startCanonicalCatchUpTimer()
  void runCanonicalCatchUp()
}

function onChatOnline() {
  if (isChatDocumentVisible()) void runCanonicalCatchUp()
}

onUnmounted(() => {
  chatViewMounted = false
  window.removeEventListener(SESSION_ENDING_EVENT, contactsStore.retireReplyContexts)
  window.removeEventListener(AUTH_SESSION_EVENT, onReplyContextSessionChange)
  window.removeEventListener('storage', onReplyContextStorage)
  contactsStore.retireReplyContexts()
  window.removeEventListener(SESSION_ENDING_EVENT, retireTextComposerIdentity)
  window.removeEventListener('storage', onTextSendStorage)
  resetTextSendFeedback()
  canonicalCatchUpQueued = false
  readCursorCheckQueued = false
  if (visibleBoundaryFrame !== null) {
    window.cancelAnimationFrame(visibleBoundaryFrame)
    visibleBoundaryFrame = null
  }
  stopCanonicalCatchUpTimer()
  invalidateContactSelection()
  messagesScroll.cleanup()
  wsService.setCurrentContact(null)
  // Clear current contact when leaving chat view so notifications work on other pages
  contactsStore.setCurrentContact(null)
  notesStore.clearNotes()
  // Clear sticky date timeout
  if (stickyDateTimeout) clearTimeout(stickyDateTimeout)
  document.removeEventListener('visibilitychange', onUserActive)
  document.removeEventListener('visibilitychange', onChatVisibilityChange)
  window.removeEventListener('focus', onUserActive)
  window.removeEventListener('online', onChatOnline)
})

function updateStickyDate(scrollContainer: HTMLElement) {
  // Find all date separator elements
  const dateSeparators = scrollContainer.querySelectorAll('[data-date-separator]')
  if (dateSeparators.length === 0) return

  const containerRect = scrollContainer.getBoundingClientRect()
  const containerTop = containerRect.top + 60 // Offset for sticky header position

  // Find the last date separator that's above the viewport top
  let currentDate = ''
  for (const separator of dateSeparators) {
    const rect = separator.getBoundingClientRect()
    if (rect.top < containerTop) {
      currentDate = separator.getAttribute('data-date-separator') || ''
    } else {
      break
    }
  }

  // Show sticky date if we have scrolled past at least one date separator
  if (currentDate && scrollContainer.scrollTop > 50) {
    stickyDate.value = currentDate
    showStickyDate.value = true

    // Hide after scrolling stops
    if (stickyDateTimeout) clearTimeout(stickyDateTimeout)
    stickyDateTimeout = setTimeout(() => {
      showStickyDate.value = false
    }, 1500)
  } else {
    showStickyDate.value = false
  }
}

// Watch for route changes
watch(contactId, async (newId) => {
  if (newId) {
    // Invalidate an in-flight notes request for the previous conversation
    // before the next contact starts loading.
    notesStore.clearNotes()
    await selectContact(newId)
  } else {
    invalidateContactSelection()
    wsService.setCurrentContact(null)
    contactsStore.setCurrentContact(null)
    contactsStore.clearMessages()
    notesStore.clearNotes()
  }
})

function cancelInitialConversationScroll() {
  if (initialConversationScrollTimer !== null) {
    clearTimeout(initialConversationScrollTimer)
    initialConversationScrollTimer = null
  }
}

function stopMessagesContentResizeObserver() {
  messagesContentResizeObserver?.disconnect()
  messagesContentResizeObserver = null
  messagesContentObservedHeight = 0
}

function startMessagesContentResizeObserver(generation: number, contactID: string) {
  stopMessagesContentResizeObserver()
  const content = messagesContentRef.value
  if (!content || typeof ResizeObserver === 'undefined') return

  messagesContentObservedHeight = content.getBoundingClientRect().height
  const observer = new ResizeObserver(entries => {
    if (
      messagesContentResizeObserver !== observer
      || messagesContentRef.value !== content
      || !isContactSelectionActive(generation, contactID)
    ) return

    const entry = entries.find(candidate => candidate.target === content)
    const nextHeight = entry?.contentRect.height ?? content.getBoundingClientRect().height
    const contentGrew = nextHeight > messagesContentObservedHeight + 0.5
    messagesContentObservedHeight = nextHeight
    if (!contentGrew || !isAtBottom.value) return

    // Images, video metadata, fonts, and reply previews can change height after
    // the initial conversation render. Follow those late layout shifts only
    // when the reader was already following the latest message.
    scrollToBottom(true, () =>
      messagesContentResizeObserver === observer
      && isContactSelectionActive(generation, contactID)
      && isAtBottom.value,
    )
  })
  messagesContentResizeObserver = observer
  observer.observe(content)
}

function invalidateContactSelection() {
  exportReady.value = false
  exportSelection++
  resetTextSendFeedback()
  contactSelectionGeneration++
  conversationAIStateGeneration++
  conversationAIStateLoadingForContact.value = null
  cancelInitialConversationScroll()
  stopMessagesContentResizeObserver()
  readCursorCheckQueued = false
  contactSessionData.value = null
  // Allow the newly selected conversation to act immediately. Late promises
  // from the previous selection are guarded by their captured generation and
  // must not clear or scroll the replacement conversation.
  isSending.value = false
  retryingMessageId.value = null
  isSendingCanned.value = false
  isSendingTemplate.value = false
  chatAttachments.reset()
}

function isContactSelectionRequested(generation: number, id: string) {
  return generation === contactSelectionGeneration && contactId.value === id
}

function isContactSelectionActive(generation: number, id: string) {
  return isContactSelectionRequested(generation, id) && contactsStore.currentContact?.id === id
}

async function selectContact(id: string) {
  exportReady.value = false
  const request = ++exportSelection
  const selectionGeneration = ++contactSelectionGeneration
  cancelInitialConversationScroll()
  stopMessagesContentResizeObserver()
  contactSessionData.value = null
  newMessagesCount.value = 0
  firstUnreadId.value = null
  isAtBottom.value = true
  // Stop the old viewport listener immediately. It must not load history or
  // update scroll state while the replacement conversation is resolving.
  messagesScroll.cleanup()

  // Direct deep links to /chat/:id may target a contact that isn't in the
  // currently-loaded (paginated) list — fall back to fetching it directly.
  let contact = contactsStore.contacts.find(c => c.id === id)
  if (!contact) {
    contact = await contactsStore.fetchContact(id)
  }
  if (!isContactSelectionRequested(selectionGeneration, id)) return
  if (contact) {
    // Reset account selection when switching contacts
    selectedAccount.value = null
    contactAccounts.value = []
    contactsStore.setAccountFilter(null)

    const aiStateGeneration = ++conversationAIStateGeneration
    conversationAIStateLoadingForContact.value = id
    const transferStateRequest = (canReadTransfers.value
      ? transfersStore.fetchActiveTransferForContact(id)
      : Promise.resolve())
      .finally(() => {
        if (
          aiStateGeneration === conversationAIStateGeneration &&
          isContactSelectionRequested(selectionGeneration, id)
        ) {
          conversationAIStateLoadingForContact.value = null
        }
      })

    contactsStore.setCurrentContact(contact)
    // Transfer state is supplementary header state. Do not let a slow status
    // lookup hold up account resolution, the transcript, or WebSocket focus.
    void transferStateRequest.catch(() => undefined)
    await contactsStore.fetchMessages(id)
    if (!isContactSelectionActive(selectionGeneration, id)) return

    // Discover distinct accounts from the unfiltered message set
    const accounts = new Set<string>()
    for (const msg of contactsStore.messages) {
      if (msg.whatsapp_account) accounts.add(msg.whatsapp_account)
    }
    contactAccounts.value = Array.from(accounts).sort()

    // Auto-select account and filter client-side (avoids a second fetch)
    if (orgAccounts.value.length > 1) {
      // Find account of the most recent incoming message
      for (let i = contactsStore.messages.length - 1; i >= 0; i--) {
        const msg = contactsStore.messages[i]
        if (msg.direction === 'incoming' && msg.whatsapp_account) {
          selectedAccount.value = msg.whatsapp_account
          break
        }
      }
      // Fallback to contact's default account, then first org account
      if (!selectedAccount.value) {
        selectedAccount.value = contact.whatsapp_account || contactAccounts.value[0] || orgAccounts.value[0]?.name
      }
      if (selectedAccount.value) {
        contactsStore.setAccountFilter(selectedAccount.value)
        // Filter messages client-side instead of re-fetching
        contactsStore.messages = contactsStore.messages.filter(
          (m: any) => m.whatsapp_account === selectedAccount.value
        )
      }
    } else if (contactAccounts.value.length === 1) {
      selectedAccount.value = contactAccounts.value[0]
    } else if (contact.whatsapp_account) {
      selectedAccount.value = contact.whatsapp_account
    }

    if (request === exportSelection) exportReady.value = true

    // Tell WebSocket server which contact we're viewing
    wsService.setCurrentContact(id)
    // Wait for DOM to render messages before scrolling
    await nextTick()
    // Individual message components hydrate fetched media.
    // Scroll after a brief delay to ensure content is rendered (instant on initial load)
    initialConversationScrollTimer = setTimeout(() => {
      initialConversationScrollTimer = null
      if (!isContactSelectionActive(selectionGeneration, id)) return
      scrollToBottom(true, () => isContactSelectionActive(selectionGeneration, id))
      // Setup scroll listener for infinite scroll after initial scroll
      messagesScroll.setup()
      startMessagesContentResizeObserver(selectionGeneration, id)
    }, 50)

    // Fetch notes and session data in parallel (independent requests)
    const [, sessionResult] = await Promise.all([
      notesStore.fetchNotes(id),
      contactsService.getSessionData(id).catch(() => null)
    ])
    if (!isContactSelectionActive(selectionGeneration, id)) return
    if (sessionResult) {
      contactSessionData.value = sessionResult.data.data || sessionResult.data
      if (isRevenueRail.value && contactSessionData.value?.panel_config?.sections?.length > 0) {
        isInfoPanelOpen.value = true
        isNotesPanelOpen.value = false
      }
    } else {
      contactSessionData.value = null
    }
  }
}

// Track only messages appended after the previous latest ID. Loading older
// history prepends IDs and must never manufacture an unread divider.
watch(
  () => contactsStore.messages.map(message => message.id),
  (messageIDs, previousMessageIDs) => {
    if (messageIDs.length === 0 || previousMessageIDs.length === 0) return
    const previousLatestID = previousMessageIDs[previousMessageIDs.length - 1]
    const previousLatestIndex = messageIDs.indexOf(previousLatestID)
    if (previousLatestIndex < 0) return

    const appended = contactsStore.messages.slice(previousLatestIndex + 1)
    if (appended.length === 0) return
    const incoming = appended.filter(message => message.direction === 'incoming')
    const readerAway = !isChatUserActive()

    if (incoming.length > 0 && (readerAway || !isAtBottom.value)) {
      if (newMessagesCount.value === 0) firstUnreadId.value = incoming[0].id
      newMessagesCount.value += incoming.length
      return
    }

    // An outgoing reply signals deliberate engagement with the thread.
    if (incoming.length === 0 && newMessagesCount.value > 0) {
      newMessagesCount.value = 0
      firstUnreadId.value = null
    }
    if (incoming.length > 0 || appended.some(message => message.direction === 'outgoing')) {
      scrollToBottom()
    }
  },
)

async function switchAccount(accountName: string) {
  if (!contactsStore.currentContact || accountName === selectedAccount.value) return
  const contactID = contactsStore.currentContact.id
  exportReady.value = false
  const request = ++exportSelection
  const selection = contactSelectionGeneration
  selectedAccount.value = accountName
  contactsStore.setAccountFilter(accountName)
  await contactsStore.fetchMessages(contactID, { account: accountName })
  if (request !== exportSelection || !isContactSelectionActive(selection, contactID) || selectedAccount.value !== accountName) return
  exportReady.value = true
  await nextTick()
  scrollToBottom(true)
}

function handleContactClick(contact: Contact) {
  router.push(`/chat/${contact.id}`)
}

// A chat marked unread by hand must be acknowledged again when its boundary is
// next read, even if this session acknowledged the same latest message before
// the mark. Clearing the local flag first keeps it to one acknowledgement.
function releaseManualUnreadCursor(contact: Contact) {
  if (!contact.manual_unread) return
  contact.manual_unread = false
  acknowledgedReadCursorByContact.delete(contact.id)
}

async function markChatRead(contactID: string) {
  try {
    await contactsStore.markContactReadState(contactID, 'read')
    if (contactsStore.currentContact?.id === contactID) {
      newMessagesCount.value = 0
      firstUnreadId.value = null
    }
    // The navbar badge follows this user's inbox cursor, which a manual read
    // advances on the server.
    const organizationID = organizationsStore.selectedOrgId || authStore.organizationId
    const userID = authStore.user?.id
    if (organizationID && userID) void omnichannelUnreadStore.refresh(organizationID, userID)
  } catch (error) {
    toast.error(getErrorMessage(error, t('chat.readState.markReadFailed')))
  }
}

async function markChatUnread(contactID: string) {
  try {
    await contactsStore.markContactReadState(contactID, 'unread')
    acknowledgedReadCursorByContact.delete(contactID)
    // Leave an open chat, as messaging apps do: reading it in place would
    // acknowledge it straight away and undo the mark.
    if (contactsStore.currentContact?.id === contactID) {
      contactsStore.setCurrentContact(null)
      contactsStore.clearMessages()
      router.push('/chat')
    }
  } catch (error) {
    toast.error(getErrorMessage(error, t('chat.readState.markUnreadFailed')))
  }
}

function onTextSendEnter(event: KeyboardEvent) {
  // Let IME confirmation finish; Shift+Enter does not enter this exact-key handler.
  if (event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  if (event.repeat) return
  void sendMessage()
}

async function sendMessage() {
  if (isSending.value || !messageInput.value.trim() || !contactsStore.currentContact) return

  const contactIdAtSend = contactsStore.currentContact.id
  const organizationId = organizationsStore.selectedOrgId || authStore.organizationId || ''
  const sessionMarker = readLogicalSessionMarker()
  if (!authStore.isAuthenticated || !authStore.user?.id || !sessionMarker ||
      !organizationId.trim() || contactsStore.messagesOrganizationScope !== organizationId ||
      contactId.value !== contactIdAtSend) {
    textSendFeedback.value = 'scopeChanged'
    return
  }
  const selectionGeneration = contactSelectionGeneration
  const scopeRevision = textSendScopeRevision
  const menuScope = messageMenuScope.value
  const workspaceIdentity = readWorkspaceIdentity(authStore.organizationId, authStore.user.id)
  const bodyAtSend = messageInput.value
  const draftRevision = textDraftRevision
  const replyRevision = textReplyRevision
  const reply = contactsStore.replyingTo
  // Keep a stale/foreign quote out of this request without discarding the reply bar.
  const replyId = reply?.contact_id === contactIdAtSend ? reply.id : undefined
  const accountAtSend = selectedAccount.value || undefined
  const attempt = {}
  activeTextSend = attempt
  isSending.value = true
  textSendFeedback.value = 'sending'
  const isCurrent = () => activeTextSend === attempt && chatViewMounted &&
    scopeRevision === textSendScopeRevision && menuScope === messageMenuScope.value &&
    sessionMarker === readLogicalSessionMarker() &&
    workspaceIdentity === readWorkspaceIdentity(authStore.organizationId, authStore.user?.id) &&
    contactsStore.messagesOrganizationScope === organizationId &&
    isContactSelectionActive(selectionGeneration, contactIdAtSend)
  try {
    const message = await contactsStore.sendMessage(
      contactIdAtSend,
      'text',
      { body: bodyAtSend },
      replyId,
      accountAtSend,
      { organizationId },
    )
    if (!isCurrent()) return
    // A resolved promise alone is not server acceptance, nor is acceptance delivery.
    if (!message || typeof message.id !== 'string' || !message.id.trim() ||
        message.contact_id !== contactIdAtSend || message.direction !== 'outgoing' ||
        message.message_type !== 'text' || typeof message.whatsapp_account !== 'string' ||
        !message.whatsapp_account.trim() || (accountAtSend && message.whatsapp_account !== accountAtSend) ||
        !['pending', 'sent', 'delivered', 'read', 'failed'].includes(message.status)) {
      textSendFeedback.value = 'unconfirmed'
      return
    }
    textSendFeedback.value = 'accepted'
    if (textDraftRevision === draftRevision) {
      messageInput.value = ''
      resetTextareaHeight()
    }
    if (replyId && textReplyRevision === replyRevision && contactsStore.replyingTo?.id === replyId) {
      contactsStore.clearReplyingTo()
    }
    // Editing the next draft must not move its caret or a scrolled-up reader.
    if (isAtBottom.value) {
      await nextTick()
      if (isCurrent()) scrollToBottom(false, isCurrent)
    }
  } catch {
    if (isCurrent()) {
      // A lost answer or a server error can follow commit. Keep the draft; do not resend.
      textSendFeedback.value = 'unconfirmed'
    }
  } finally {
    if (activeTextSend === attempt) {
      isSending.value = false
      if (!isCurrent()) resetTextSendFeedback()
    }
  }
}

const retryingMessageId = ref<string | null>(null)

async function retryMessage(message: Message) {
  if (!contactsStore.currentContact || retryingMessageId.value) return

  const contactIdAtSend = contactsStore.currentContact.id
  const selectionGeneration = contactSelectionGeneration
  retryingMessageId.value = message.id
  try {
    // Get the message content based on type
    const content = message.content || {}

    await contactsStore.sendMessage(
      contactIdAtSend,
      message.message_type,
      content,
      undefined,
      message.whatsapp_account || selectedAccount.value || undefined
    )
    if (!isContactSelectionActive(selectionGeneration, contactIdAtSend)) return

    // Remove the failed message from the list after successful retry
    const messages = (contactsStore.messages as any).get?.(contactsStore.currentContact.id) as Message[] | undefined
    if (messages) {
      const index = messages.findIndex((m: Message) => m.id === message.id)
      if (index !== -1) {
        messages.splice(index, 1)
      }
    }

    toast.success(t('chat.messageSent'))
  } catch (error) {
    if (isContactSelectionActive(selectionGeneration, contactIdAtSend)) {
      toast.error(getErrorMessage(error, t('chat.sendMessageFailed')))
    }
  } finally {
    if (isContactSelectionActive(selectionGeneration, contactIdAtSend)) {
      retryingMessageId.value = null
    }
  }
}

function autoResizeTextarea() {
  const textarea = messageInputRef.value
  if (!textarea) return
  textarea.style.height = 'auto'
  textarea.style.height = Math.min(textarea.scrollHeight, 120) + 'px'
}

function resetTextareaHeight() {
  const textarea = messageInputRef.value
  if (!textarea) return
  textarea.style.height = 'auto'
}

let replyContextSession = currentTabSession()

function onReplyContextSessionChange() {
  const session = currentTabSession()
  if (replyContextSession === session) return
  replyContextSession = session
  contactsStore.retireReplyContexts()
}

function onReplyContextStorage(event: StorageEvent) {
  if (event.storageArea && event.storageArea !== window.localStorage) return
  if (event.key === null || (event.oldValue !== event.newValue && (
    event.key === SELECTED_ORGANIZATION_STORAGE_KEY || event.key === LOGICAL_SESSION_STORAGE_KEY || event.key === 'user'
  ))) contactsStore.retireReplyContexts()
}

function getStoredReplyBody(message: Message): string {
  const quote = message.reply_to_message
  return !message.reply_context_unavailable && quote?.scoped_context === true &&
    contactsStore.ownsReplyContext(message) && (quote.message_type === 'image' || quote.message_type === 'text') &&
    typeof quote.content?.body === 'string' ? quote.content.body.trim() : ''
}

const replyContextViewGeneration = ref(0)
watch(
  [messageMenuScope, () => contactsStore.transcriptAccountFilter],
  () => { replyContextViewGeneration.value++ },
  { flush: 'sync' },
)

const replyContextImages = computed<Map<string, ScopedMessageMediaSource>>(() => {
  const result = new Map<string, ScopedMessageMediaSource>()
  const organizationId = contactsStore.messagesOrganizationScope
  const storedOrganization = readSelectedOrganizationId()
  const contact = contactId.value
  const accountFilter = contactsStore.transcriptAccountFilter
  const actor = authStore.user?.id
  const session = currentTabSession()
  const selection = contactSelectionGeneration
  const scope = messageMenuScope.value
  const viewGeneration = replyContextViewGeneration.value
  const ownsConversation = () => chatViewMounted && authStore.isAuthenticated &&
    replyContextViewGeneration.value === viewGeneration &&
    authStore.hasPermission('chat', 'read') && authStore.user?.id === actor &&
    messageMenuScope.value === scope && currentTabSession() === session && isTabSessionCurrent() &&
    readSelectedOrganizationId() === storedOrganization &&
    (storedOrganization || authStore.organizationId) === organizationId &&
    contactsStore.messagesOrganizationScope === organizationId &&
    !!contact && isContactSelectionActive(selection, contact)
  if (!organizationId || !actor || !contact || session === null || !ownsConversation()) return result

  for (const message of contactsStore.messages) {
    const quote = message.reply_to_message
    const revision = quote?.image_revision
    const account = message.whatsapp_account
    if (!message.is_reply || message.reply_context_unavailable || message.contact_id !== contact ||
      !account || (accountFilter && account !== accountFilter) || !contactsStore.ownsReplyContext(message) ||
      quote?.scoped_context !== true || quote.message_type !== 'image' || quote.id !== message.reply_to_message_id ||
      typeof revision !== 'string' || !/^[a-f0-9]{64}$/.test(revision)) continue

    const key = JSON.stringify([scope, selection, session, viewGeneration, account, message.id, quote.id, revision])
    const isCurrent = () => ownsConversation() && contactsStore.ownsReplyContext(message) &&
      replyContextImages.value.get(message.id)?.key === key
    result.set(message.id, {
      key,
      isCurrent,
      load: ({ signal, onProgress }) => messagesService.getReplyContextMedia(
        contact, message.id, account, revision, { organizationId, signal, isCurrent }, onProgress,
      ),
    })
  }
  return result
})

function getReplyPreviewContent(message: Message): string {
  if (!message.reply_to_message) return ''
  const reply = message.reply_to_message
  if (reply.message_type === 'text') {
    const body = reply.content?.body || ''
    return body.length > 50 ? body.substring(0, 50) + '...' : body
  }
  if (reply.message_type === 'button_reply') {
    const body = typeof reply.content === 'string' ? reply.content : (reply.content?.body || '')
    return body.length > 50 ? body.substring(0, 50) + '...' : body
  }
  if (reply.message_type === 'interactive') {
    const body = typeof reply.content === 'string' ? reply.content : ((reply as any).interactive_data?.body || reply.content?.body || '')
    return body.length > 50 ? body.substring(0, 50) + '...' : body
  }
  if (reply.message_type === 'template') {
    const body = reply.content?.body || ''
    return body.length > 50 ? body.substring(0, 50) + '...' : body
  }
  if (reply.message_type === 'image') return '[Photo]'
  if (reply.message_type === 'video') return '[Video]'
  if (reply.message_type === 'audio') return '[Audio]'
  if (reply.message_type === 'document') return '[Document]'
  if (reply.message_type === 'location') return '[Location]'
  if (reply.message_type === 'contacts') return '[Contact]'
  if (reply.message_type === 'sticker') return '[Sticker]'
  return '[Message]'
}

function scrollToMessage(messageId: string | undefined) {
  if (!messageId) return
  const messageEl = document.getElementById(`message-${messageId}`)
  if (!messageEl) {
    // The quoted message is older than the loaded page (or no longer exists).
    toast.info(t('chat.messageActions.originalNotLoaded'))
    return
  }
  messageEl.scrollIntoView({ behavior: 'smooth', block: 'center' })
  messageEl.classList.add('highlight-message')
  setTimeout(() => messageEl.classList.remove('highlight-message'), 2000)
}

function extractCannedTokens(content: string): string[] {
  const seen = new Set<string>()
  const matches = content.matchAll(/\{\{\s*([\w.-]+)\s*\}\}/g)
  for (const m of matches) seen.add(m[1])
  return Array.from(seen)
}

// Collect tokens from the message body AND every button field, so the param
// dialog prompts for custom tokens used anywhere on the response.
function extractCannedTokensFromResponse(r: CannedResponse): string[] {
  const seen = new Set<string>(extractCannedTokens(r.content))
  for (const btn of r.buttons || []) {
    for (const t of extractCannedTokens(btn.title || '')) seen.add(t)
    for (const t of extractCannedTokens(btn.url || '')) seen.add(t)
    for (const t of extractCannedTokens(btn.phone_number || '')) seen.add(t)
  }
  return Array.from(seen)
}

// Resolve a single context token (contact_name / phone_number / user_name /
// agent_name) against the current chat. Returns null for any key that isn't
// in AUTO_RESOLVED_CONTEXT_TOKENS so callers can fall back to their own param
// dict.
function resolveContextToken(key: string): string | null {
  const contact = contactsStore.currentContact
  if (key === 'contact_name') return contact?.profile_name || contact?.name || 'there'
  if (key === 'phone_number') return contact?.phone_number || ''
  if (key === 'user_name' || key === 'agent_name') return authStore.user?.full_name || ''
  return null
}

// Shared {{...}} resolver used by the body preview and the button fields, so
// `{{phone_number}}` works inside a button URL the same way it does in content.
function resolveCannedTokens(text: string): string {
  if (!text) return text
  return text.replace(/\{\{\s*([\w.-]+)\s*\}\}/g, (_match, key: string) => {
    const ctx = resolveContextToken(key)
    if (ctx !== null) return ctx
    const value = cannedParamValues.value[key]
    return value ? value : `{{${key}}}`
  })
}

const cannedPreview = computed(() =>
  selectedCannedResponse.value ? resolveCannedTokens(selectedCannedResponse.value.content) : '',
)

// Resolved buttons (with {{...}} substitution applied) for the dialog preview.
// Empty array when no response is selected or it has no buttons.
const cannedPreviewButtons = computed(() => {
  const raw = selectedCannedResponse.value?.buttons || []
  return raw.map(b => ({
    ...b,
    title: resolveCannedTokens(b.title),
    ...(b.url !== undefined ? { url: resolveCannedTokens(b.url) } : {}),
    ...(b.phone_number !== undefined ? { phone_number: resolveCannedTokens(b.phone_number) } : {}),
  }))
})

function handleCannedSelect(response: CannedResponse) {
  selectedCannedResponse.value = response
  const tokens = extractCannedTokensFromResponse(response).filter(
    t => !AUTO_RESOLVED_CONTEXT_TOKENS.has(t)
  )
  cannedParamNames.value = tokens
  cannedParamValues.value = Object.fromEntries(tokens.map(t => [t, '']))
  // Drop the slash command (or any stray text) so the textarea starts clean.
  messageInput.value = ''
  resetTextareaHeight()
  cannedPickerOpen.value = false
  cannedSearchQuery.value = ''
  cannedDialogOpen.value = true
}

async function sendCannedResponse() {
  if (!contactsStore.currentContact || !selectedCannedResponse.value) return

  const contactIdAtSend = contactsStore.currentContact.id
  const selectionGeneration = contactSelectionGeneration

  const missing = cannedParamNames.value.some(n => !cannedParamValues.value[n]?.trim())
  if (missing) {
    toast.error(t('chat.parameterRequired'))
    return
  }

  const body = cannedPreview.value
  const responseId = selectedCannedResponse.value.id
  // Substitute {{...}} tokens in every button field — same rules as the body —
  // so URLs like https://x.com/u/{{phone_number}} resolve at send time.
  const buttons = (selectedCannedResponse.value.buttons || []).map(b => ({
    ...b,
    title: resolveCannedTokens(b.title),
    ...(b.url !== undefined ? { url: resolveCannedTokens(b.url) } : {}),
    ...(b.phone_number !== undefined ? { phone_number: resolveCannedTokens(b.phone_number) } : {}),
  }))
  const replyButtons = buttons.filter(b => !b.type || b.type === 'reply')
  const urlButtons = buttons.filter(b => b.type === 'url')

  // WhatsApp Cloud API supports: 1-3 reply buttons (interactive.button),
  // 4-10 reply rows (interactive.list — backend's SendInteractiveButtons
  // auto-picks the right shape), a single cta_url, or a single voice_call
  // (Business Calling click-to-call). Phone buttons and multi-URL / mixed
  // combos aren't representable; the detail-page validator blocks save for
  // those, so the text fallback here is just a safety net.
  const voiceCallButtons = buttons.filter(b => b.type === 'voice_call')
  const flowButtons = buttons.filter(b => b.type === 'flow')
  let sendType: 'text' | 'interactive' = 'text'
  let interactive: {
    type: 'button' | 'list' | 'cta_url' | 'voice_call' | 'flow'
    body: string
    buttons?: Array<{ id: string; title: string }>
    button_text?: string
    url?: string
    display_text?: string
    ttl_minutes?: number
    flow_id?: string
    first_screen?: string
  } | undefined

  if (buttons.length === 1 && flowButtons.length === 1) {
    const f = flowButtons[0]
    sendType = 'interactive'
    interactive = {
      type: 'flow',
      body,
      // The button title is the CTA label shown to the customer.
      button_text: resolveCannedTokens(f.title),
      flow_id: f.flow_id,
      first_screen: f.screen,
    }
  } else if (buttons.length === 1 && voiceCallButtons.length === 1) {
    const vc = voiceCallButtons[0]
    sendType = 'interactive'
    interactive = {
      type: 'voice_call',
      body,
      // {{...}} tokens already resolved in the canned-preview path; the
      // button title is what becomes Meta's display_text. Backend
      // truncates to 20 chars and stamps the agent-id payload.
      display_text: resolveCannedTokens(vc.title),
      ttl_minutes: vc.ttl_minutes ?? 15,
    }
  } else if (buttons.length > 0 && replyButtons.length === buttons.length && replyButtons.length <= 10) {
    sendType = 'interactive'
    interactive = {
      type: replyButtons.length <= 3 ? 'button' : 'list',
      body,
      buttons: replyButtons.map(b => ({ id: b.id, title: b.title })),
    }
  } else if (buttons.length === 1 && urlButtons.length === 1) {
    sendType = 'interactive'
    interactive = {
      type: 'cta_url',
      body,
      button_text: urlButtons[0].title,
      url: urlButtons[0].url || '',
    }
  }

  isSendingCanned.value = true
  try {
    await contactsStore.sendMessage(
      contactIdAtSend,
      sendType,
      sendType === 'interactive' ? { body } : { body },
      contactsStore.replyingTo?.id,
      selectedAccount.value || undefined,
      interactive ? { interactive } : undefined,
    )
    if (!isContactSelectionActive(selectionGeneration, contactIdAtSend)) return
    cannedResponsesService.use(responseId).catch(() => {})
    contactsStore.clearReplyingTo()
    cannedDialogOpen.value = false
    selectedCannedResponse.value = null
    cannedParamNames.value = []
    cannedParamValues.value = {}
    await nextTick()
    scrollToBottom(false, () =>
      isContactSelectionActive(selectionGeneration, contactIdAtSend),
    )
  } catch (error) {
    if (isContactSelectionActive(selectionGeneration, contactIdAtSend)) {
      toast.error(getErrorMessage(error, t('chat.sendMessageFailed')))
    }
  } finally {
    if (isContactSelectionActive(selectionGeneration, contactIdAtSend)) {
      isSendingCanned.value = false
    }
  }
}

function closeCannedPicker() {
  cannedPickerOpen.value = false
  cannedSearchQuery.value = ''
}

function insertEmoji(emoji: string) {
  refocusComposerAfterEmoji = true
  emojiPickerOpen.value = false
  composerFormatting.insertText(emoji)
}

// Return focus to the composer (with the caret after the emoji) instead of
// the picker trigger.
function onEmojiPickerCloseAutoFocus(event: Event) {
  if (!refocusComposerAfterEmoji) return
  refocusComposerAfterEmoji = false
  event.preventDefault()
  messageInputRef.value?.focus()
}

// Template message handling
function getTemplateBodyContent(tpl: any): string {
  return tpl.body_content || ''
}

const templatePreview = computed(() => {
  if (!selectedTemplate.value) return ''
  const body = getTemplateBodyContent(selectedTemplate.value)
  return body.replace(/\{\{\s*([\w.-]+)\s*\}\}/g, (_match, key: string) => {
    const supplied = templateParamValues.value[key]
    if (supplied) return supplied
    const ctx = resolveContextToken(key)
    if (ctx !== null) return ctx
    return `{{${key}}}`
  })
})

// Show the header input only when the user has to fill it. Context-token
// names (contact_name, phone_number, …) auto-resolve and stay hidden — same
// rule body params follow via templateParamNames filtering.
const showHeaderParamInput = computed(() =>
  !!templateHeaderParamName.value &&
  !AUTO_RESOLVED_CONTEXT_TOKENS.has(templateHeaderParamName.value)
)

function extractButtonUrlParams(buttons: any[]): { index: number; text: string; value: string; type: string }[] {
  if (!buttons?.length) return []
  return buttons
    .map((btn: any, index: number) => {
      if (btn.type === 'COPY_CODE') {
        return { index, text: btn.text || 'Copy Code', value: btn.example?.[0] || '', type: 'COPY_CODE' }
      }
      if (btn.type !== 'URL' || !btn.url) return null
      const hasParams = /\{\{[^}]+\}\}/.test(btn.url)
      if (!hasParams) return null
      return { index, text: btn.text || 'URL Button', value: '', type: 'URL' }
    })
    .filter((b): b is { index: number; text: string; value: string; type: string } => b !== null)
}

function handleTemplateWithParams(template: any, paramNames: string[]) {
  selectedTemplate.value = template
  // Pre-fill body context tokens from the conversation; keep them in the
  // payload dict so the backend forwards them to Meta, but hide them from
  // the dialog so the agent doesn't have to type values we already know —
  // same pattern as canned responses (see handleCannedSelect).
  const initial: Record<string, string> = {}
  for (const name of paramNames) {
    const resolved = resolveContextToken(name)
    initial[name] = resolved ?? ''
  }
  templateParamValues.value = initial
  templateParamNames.value = paramNames.filter(n => !AUTO_RESOLVED_CONTEXT_TOKENS.has(n))

  // Identify the TEXT-header variable (max 1) and pre-fill from context.
  // Context-token names (contact_name / phone_number / agent_name / user_name)
  // resolve automatically and stay hidden from the dialog — same convention
  // as body params.
  templateHeaderParamName.value = null
  templateHeaderParamValue.value = ''
  if (template.header_type === 'TEXT' && template.header_content) {
    const m = template.header_content.match(/\{\{([^}]+)\}\}/)
    if (m) {
      const name = m[1].trim()
      templateHeaderParamName.value = name
      templateHeaderParamValue.value = resolveContextToken(name) ?? ''
    }
  }

  clearTemplateHeaderMedia()
  templateButtonUrlParams.value = extractButtonUrlParams(template.buttons)
  templateDialogOpen.value = true
}

async function sendTemplateMessage() {
  if (!contactsStore.currentContact || !selectedTemplate.value) return

  const contactIdAtSend = contactsStore.currentContact.id
  const selectionGeneration = contactSelectionGeneration

  // Validate header param (separate ref so it can hold its own value even
  // when the body has a {{1}} that would otherwise collide). Auto-resolved
  // context tokens are exempt — their value comes from the conversation.
  if (showHeaderParamInput.value && !templateHeaderParamValue.value.trim()) {
    toast.error(t('chat.parameterRequired'))
    return
  }

  // Validate all body params are filled
  const missingBody = templateParamNames.value.some(n => !templateParamValues.value[n]?.trim())
  if (missingBody) {
    toast.error(t('chat.parameterRequired'))
    return
  }

  // Validate header media if required
  if (templateNeedsHeaderMedia.value && !templateHeaderFile.value) {
    toast.error(t('chat.headerMediaRequired'))
    return
  }

  // Validate all button URL params are filled
  const missingButton = templateButtonUrlParams.value.some(b => !b.value?.trim())
  if (missingButton) {
    toast.error(t('chat.parameterRequired'))
    return
  }

  // Build button params map: button index -> value
  const buttonParams: Record<string, string> | undefined =
    templateButtonUrlParams.value.length > 0
      ? Object.fromEntries(templateButtonUrlParams.value.map(b => [String(b.index), b.value]))
      : undefined

  // Header value goes in its own payload field so a positional {{1}} header
  // doesn't overwrite a positional {{1}} body parameter in the flat map.
  const headerParams: Record<string, string> | undefined =
    templateHeaderParamName.value && templateHeaderParamValue.value
      ? { [templateHeaderParamName.value]: templateHeaderParamValue.value }
      : undefined

  isSendingTemplate.value = true
  try {
    await contactsStore.sendTemplate(
      contactIdAtSend,
      selectedTemplate.value.name,
      templateParamValues.value,
      selectedAccount.value || undefined,
      templateHeaderFile.value || undefined,
      buttonParams,
      headerParams
    )
    if (!isContactSelectionActive(selectionGeneration, contactIdAtSend)) return
    toast.success(t('chat.templateSent'))
    templateDialogOpen.value = false
    selectedTemplate.value = null
    templateParamNames.value = []
    templateParamValues.value = {}
    templateHeaderParamName.value = null
    templateHeaderParamValue.value = ''
    clearTemplateHeaderMedia()
    templateButtonUrlParams.value = []
  } catch (error: any) {
    if (isContactSelectionActive(selectionGeneration, contactIdAtSend)) {
      const message = error.response?.data?.message || t('chat.templateSendFailed')
      toast.error(message)
    }
  } finally {
    if (isContactSelectionActive(selectionGeneration, contactIdAtSend)) {
      isSendingTemplate.value = false
    }
  }
}

// Reaction handling
const reactionPickerMessageId = ref<string | null>(null)
const quickReactionEmojis = ['👍', '❤️', '😂', '😮', '😢', '🙏']

async function sendReaction(messageId: string, emoji: string) {
  if (!contactsStore.currentContact) return

  try {
    const response = await messagesService.sendReaction(
      contactsStore.currentContact.id,
      messageId,
      emoji
    )
    // Update will come via WebSocket, but we can update locally for immediate feedback
    const data = response.data.data || response.data
    contactsStore.updateMessageReactions(messageId, data.reactions)
  } catch (error) {
    toast.error(t('chat.reactionFailed'))
  }
  reactionPickerMessageId.value = null
}

function _toggleReactionPicker(messageId: string) {
  if (reactionPickerMessageId.value === messageId) {
    reactionPickerMessageId.value = null
  } else {
    reactionPickerMessageId.value = messageId
  }
}
void _toggleReactionPicker // Suppress unused warning

function replyToMessage(message: Message) {
  contactsStore.setReplyingTo(message)
  nextTick(() => {
    messageInputRef.value?.focus()
  })
}

// Forward: a new outbound message per target, built server-side.
const canForwardMessages = computed(() => authStore.hasPermission('chat', 'write'))
const forwardingMessage = ref<Message | null>(null)
const isForwardDialogOpen = ref(false)
const forwardPreview = computed(() => {
  const message = forwardingMessage.value
  if (!message) return ''
  return getMessageContent(message) || `[${message.message_type}]`
})

function openForwardDialog(message: Message) {
  forwardingMessage.value = message
  isForwardDialogOpen.value = true
}

// Watch for slash commands in message input
watch(messageInput, (val) => {
  if (val.startsWith('/')) {
    const query = val.slice(1) // Remove the leading /
    cannedSearchQuery.value = query
    cannedPickerOpen.value = true
  } else if (cannedPickerOpen.value) {
    // Close picker if user removes the /
    cannedPickerOpen.value = false
    cannedSearchQuery.value = ''
  }
})

async function assignContactToUser(userId: string | null) {
  if (!contactsStore.currentContact) return

  try {
    await contactsService.assign(contactsStore.currentContact.id, userId)
    toast.success(userId ? t('chat.contactAssigned') : t('chat.contactUnassigned'))
    // Update current contact with new assignment
    contactsStore.currentContact = {
      ...contactsStore.currentContact,
      assigned_user_id: userId || undefined,
      assigned_user_name: assignableUserName(userId),
    }
    // Refresh contacts list
    await contactsStore.fetchContacts()
  } catch (error: any) {
    const message = error.response?.data?.message || t('chat.assignFailed')
    toast.error(message)
  }
}

// The backend checks a self-assigned pause against the user's home organization
// and availability. Members working in another clinic organization, or marked
// away, get one of these rejections before anything is written, so the pause is
// retried once without agent_id; the user still owns it through transferred_by.
function isSelfAssignmentRejected(error: any): boolean {
  const status = error?.response?.status
  const message = error?.response?.data?.message
  return (status === 404 && message === 'Agent not found')
    || (status === 400 && message === 'Agent is currently away')
}

async function transferToAgent() {
  const contact = contactsStore.currentContact
  if (!contact || !canCreateManualTransfer.value) return

  isTransferring.value = true
  try {
    const request = {
      contact_id: contact.id,
      whatsapp_account: selectedAccount.value || (contact as any).whatsapp_account || '',
      source: 'manual',
    }
    const selfID = authStore.user?.id
    let response
    try {
      response = await chatbotService.createTransfer({
        ...request,
        ...(selfID ? { agent_id: selfID } : {}),
      })
    } catch (error) {
      if (!selfID || !isSelfAssignmentRejected(error)) throw error
      response = await chatbotService.createTransfer(request)
    }
    const createdTransfer = response.data.data?.transfer || response.data.transfer
    if (createdTransfer) transfersStore.upsertTransfer(createdTransfer)
    let description = 'This conversation is now handed over to a human.'
    if (createdTransfer && !createdTransfer.agent_id) {
      description = 'This conversation is now in the team handover queue.'
    } else if (createdTransfer?.agent_id && selfID && createdTransfer.agent_id !== selfID) {
      description = "This conversation was handed to the customer's assigned team member."
    }
    toast.success('AI replies paused', { description })
    await transfersStore.fetchActiveTransferForContact(contact.id)
  } catch (error: any) {
    toast.error('AI replies were not paused', {
      description: getErrorMessage(error, t('chat.transferFailed')),
    })
  } finally {
    isTransferring.value = false
  }
}

async function resumeChatbot() {
  const transferID = activeTransferId.value
  if (!transferID || !canResumeActiveTransfer.value) return

  const currentContactId = contactsStore.currentContact?.id
  isResuming.value = true
  try {
    await chatbotService.resumeTransfer(transferID)
    transfersStore.updateTransfer(transferID, { status: 'resumed' })
    if (currentContactId) {
      await transfersStore.fetchActiveTransferForContact(currentContactId)
    }
    // Refresh contacts list (assignment may have changed)
    await contactsStore.fetchContacts()

    if (
      currentContactId
      && contactsStore.currentContact?.id === currentContactId
      && effectiveAIIsAllowed(contactsStore.currentContact.identity_review_ai_state)
    ) {
      toast.success('AI replies resumed', {
        description: 'The next eligible customer message can receive an automated reply.'
      })
    } else {
      toast.warning('Human handover ended', {
        description: 'Automated replies remain blocked until the identity review is resolved.'
      })
    }

    // Check if current contact is still in the list (may have been unassigned).
    // Under a chip filter the list is narrower than what the user may see,
    // so absence there does not mean the contact became invisible.
    if (currentContactId && contactsStore.currentContact?.id === currentContactId) {
      const stillExists = (contactsStore.listFilter ?? 'all') !== 'all'
        || contactsStore.contacts.some(c => c.id === currentContactId)
      if (!stillExists) {
        // Contact no longer visible to this user, navigate away
        contactsStore.setCurrentContact(null)
        contactsStore.clearMessages()
        router.push('/chat')
      }
    }
  } catch (error: any) {
    toast.error('AI replies were not resumed', {
      description: getErrorMessage(error, t('chat.resumeFailed')),
    })
  } finally {
    isResuming.value = false
  }
}

const identityReviewInvalidation = ref<IdentityReviewScope | null>(null)

async function refreshAfterIdentityReview(state: ContactIdentityReviewEffectiveState) {
  // Apply the exact durable response immediately, then re-read the canonical
  // list so the selected record and list projection converge on server state.
  const selectedID = contactsStore.currentContact?.id
  if (selectedID) {
    if (contactsStore.currentContact?.id === selectedID) {
      contactsStore.currentContact.identity_review_ai_state = state
    }
    for (const contact of contactsStore.contacts) {
      if (contact.id === selectedID) contact.identity_review_ai_state = state
    }
  }
  await contactsStore.fetchContacts()
}

function scrollToBottom(instant = false, shouldScroll: () => boolean = () => true) {
  nextTick(() => {
    if (shouldScroll() && messagesEndRef.value) {
      messagesEndRef.value.scrollIntoView({
        behavior: instant ? 'instant' : 'smooth',
        block: 'end'
      })
      scheduleVisibleBoundaryCheck()
    }
  })
}


function getMessageStatusIcon(status: string) {
  switch (status) {
    case 'sent':
      return Check
    case 'delivered':
      return CheckCheck
    case 'read':
      return CheckCheck
    case 'failed':
      return AlertCircle
    default:
      return Clock
  }
}

function getMessageStatusClass(status: string) {
  switch (status) {
    case 'read':
      return 'text-blue-400' // Bright blue for read
    case 'failed':
      return 'text-destructive'
    default:
      return 'text-muted-foreground' // Gray for sent/delivered
  }
}

function formatMessageTime(dateStr: string) {
  const date = new Date(dateStr)
  return date.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit' })
}

function formatContactTime(dateStr?: string) {
  if (!dateStr) return ''
  const date = new Date(dateStr)
  const now = new Date()
  const diffDays = Math.floor((now.getTime() - date.getTime()) / 86400000)

  if (diffDays === 0) {
    return date.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit' })
  } else if (diffDays === 1) {
    return 'Yesterday'
  } else if (diffDays < 7) {
    return date.toLocaleDateString('en-US', { weekday: 'short' })
  }
  return date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
}

function getDateLabel(dateStr: string): string {
  const date = new Date(dateStr)
  const now = new Date()
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  const messageDate = new Date(date.getFullYear(), date.getMonth(), date.getDate())
  const diffDays = Math.floor((today.getTime() - messageDate.getTime()) / 86400000)

  if (diffDays === 0) {
    return 'Today'
  } else if (diffDays === 1) {
    return 'Yesterday'
  }
  return date.toLocaleDateString('en-US', { weekday: 'long', month: 'long', day: 'numeric', year: 'numeric' })
}

function shouldShowDateSeparator(index: number): boolean {
  const messages = contactsStore.messages
  if (index === 0) return true

  const currentDate = new Date(messages[index].created_at)
  const prevDate = new Date(messages[index - 1].created_at)

  return currentDate.toDateString() !== prevDate.toDateString()
}

function getMessageContent(message: Message): string {
  if (message.message_type === 'text') {
    return message.content?.body || ''
  }
  if (message.message_type === 'button_reply' || message.message_type === 'nfm_reply') {
    // Button/flow reply stores the response text in content
    if (typeof message.content === 'string') {
      return message.content
    }
    return message.content?.body || ''
  }
  if (message.message_type === 'interactive' || message.message_type === 'flow') {
    // Interactive/flow messages store body text in content (string) or content.body or interactive_data.body
    if (typeof message.content === 'string') {
      return message.content
    }
    if (message.interactive_data?.body) {
      return message.interactive_data.body
    }
    return message.content?.body || '[Interactive Message]'
  }
  // For media messages, return caption if available (media is displayed inline)
  if (message.message_type === 'image' || message.message_type === 'video' || message.message_type === 'sticker') {
    return message.content?.body || ''
  }
  if (message.message_type === 'audio') {
    return '' // Audio doesn't have captions
  }
  if (message.message_type === 'document') {
    return message.content?.body || ''
  }
  if (message.message_type === 'template') {
    // Show actual content if available (campaign messages), otherwise fallback
    return message.content?.body || '[Template Message]'
  }
  if (message.message_type === 'location') {
    return '' // Location is displayed as a map/card, not text
  }
  if (message.message_type === 'contacts') {
    return '' // Contacts are displayed as a card, not text
  }
  if (message.message_type === 'unsupported') {
    return '' // Displayed as a visual card, not text
  }
  return '[Message]'
}

interface LocationData {
  latitude: number
  longitude: number
  name?: string
  address?: string
}

interface ContactData {
  name: string
  phones?: string[]
}

function getLocationData(message: Message): LocationData | null {
  if (message.message_type !== 'location') return null
  try {
    // Content is stored as JSON string in body
    const body = message.content?.body || message.content
    if (typeof body === 'string') {
      return JSON.parse(body)
    }
    return body as LocationData
  } catch {
    return null
  }
}

function getContactsData(message: Message): ContactData[] {
  if (message.message_type !== 'contacts') return []
  try {
    // Content is stored as JSON string in body
    const body = message.content?.body || message.content
    if (typeof body === 'string') {
      return JSON.parse(body)
    }
    return body as ContactData[]
  } catch {
    return []
  }
}

function getGoogleMapsUrl(location: LocationData): string {
  return `https://www.google.com/maps?q=${location.latitude},${location.longitude}`
}

function getInteractiveButtons(message: Message): Array<{ id: string; title: string; type: string; url: string }> {
  if (!message.interactive_data) {
    return []
  }
  // Support both interactive and template messages with buttons
  if (message.message_type !== 'interactive' && message.message_type !== 'template') {
    return []
  }
  // Handle both "buttons" (<=3) and "rows" (>3 list format)
  const items = message.interactive_data.buttons || message.interactive_data.rows
  if (!items || !Array.isArray(items)) {
    return []
  }
  return items.map((btn: any) => ({
    id: btn.reply?.id || btn.id || '',
    title: btn.reply?.title || btn.title || btn.text || '',
    type: btn.type || 'QUICK_REPLY',
    url: btn.url || ''
  }))
}

interface CTAUrlData {
  type: 'cta_url'
  body: string
  button_text: string
  url: string
}

function getCTAUrlData(message: Message): CTAUrlData | null {
  if (message.message_type !== 'interactive' || !message.interactive_data) {
    return null
  }
  if (message.interactive_data.type !== 'cta_url') {
    return null
  }
  return {
    type: 'cta_url',
    body: message.interactive_data.body || '',
    button_text: (message.interactive_data as any).button_text || 'Open',
    url: (message.interactive_data as any).url || ''
  }
}

interface VoiceCallData {
  display_text: string
  ttl_minutes?: number
}

function getVoiceCallData(message: Message): VoiceCallData | null {
  if (message.message_type !== 'interactive' || !message.interactive_data) {
    return null
  }
  if (message.interactive_data.type !== 'voice_call') {
    return null
  }
  return {
    display_text: (message.interactive_data as any).display_text || 'Call',
    ttl_minutes: (message.interactive_data as any).ttl_minutes,
  }
}

function getFlowButtonText(message: Message): string | null {
  if (message.message_type !== 'flow') {
    return null
  }
  if (!message.interactive_data) {
    return null
  }
  return (message.interactive_data as any).button_text || 'Open'
}

function isMediaMessage(message: Message): boolean {
  return ['image', 'video', 'audio', 'document'].includes(message.message_type)
}

const PROTECTED_MEDIA_MESSAGE_TYPES = new Set(['template', 'image', 'sticker', 'video', 'audio', 'document'])

function hasProtectedMedia(message: Message): boolean {
  return !!message.media_url && PROTECTED_MEDIA_MESSAGE_TYPES.has(message.message_type)
}

// Attachment entry points (paperclip, drop, paste) share one staging dialog.
function openFilePicker() {
  fileInputRef.value?.click()
}

function stageAttachments(files: File[]) {
  const result = chatAttachments.stage(files)
  if (result.refused === 'busy') {
    toast.warning(t('chat.composer.busySending', { name: chatAttachments.sendingTo.value }))
    return
  }
  if (result.overflow > 0 && !result.refused) {
    toast.warning(t('chat.composer.tooManyFiles', { max: chatAttachments.maxFiles, count: result.overflow }))
  }
}

function handleFileSelect(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  // Reset input so the same file can be selected again
  input.value = ''
  if (files.length > 0) stageAttachments(files)
}

function handleComposerPaste(event: ClipboardEvent) {
  const files = filesFromClipboard(event.clipboardData)
  if (files.length === 0) return
  event.preventDefault()
  stageAttachments(files)
}

function onMediaDialogOpenChange(open: boolean) {
  if (!open) chatAttachments.close()
}

// Files staged for one conversation are never sent to another.
watch(contactId, () => chatAttachments.reset())
</script>

<template>
  <div class="flex h-full bg-[#0a0a0b] light:bg-gray-50">
    <!-- Contacts List -->
    <div class="w-80 border-r border-white/[0.08] light:border-gray-200 flex flex-col bg-[#0a0a0b] light:bg-white">
      <!-- Search Header -->
      <div class="p-2 border-b border-white/[0.08] light:border-gray-200">
        <div class="flex items-center gap-2">
          <div class="relative flex-1">
            <Search class="absolute left-2.5 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-white/40 light:text-gray-400" />
            <Input
              v-model="contactsStore.searchQuery"
              :placeholder="$t('chat.searchContacts') + '...'"
              class="pl-8 h-8 text-sm bg-white/[0.04] border-white/[0.1] text-white placeholder:text-white/40 light:bg-gray-50 light:border-gray-200 light:text-gray-900 light:placeholder:text-gray-400"
            />
          </div>
          <ChatExportDialog
            v-if="canOpenChatExport"
            :key="messageMenuScope"
            :initial-account="contactId ? selectedAccount : null"
            :filters="{
              search: normalizeContactSearch(contactsStore.searchQuery),
              tags: contactsStore.selectedTags,
              unread: contactsStore.listFilter === 'unread',
              assigned: contactsStore.listFilter === 'mine' ? 'me' : contactsStore.listFilter === 'unassigned' ? 'unassigned' : '',
            }"
          />
          <!-- Add Contact -->
          <Tooltip v-if="canWriteContacts">
            <TooltipTrigger as-child>
              <Button
                variant="ghost"
                size="icon"
                :aria-label="$t('chat.addContact')"
                class="h-8 w-8 shrink-0 text-white/40 hover:text-white hover:bg-white/[0.08] light:text-gray-500 light:hover:text-gray-900 light:hover:bg-gray-100"
                @click="openAddContactDialog"
              >
                <UserPlus class="h-4 w-4" />
              </Button>
            </TooltipTrigger>
            <TooltipContent>{{ $t('chat.addContact') }}</TooltipContent>
          </Tooltip>
          <!-- Tag Filter -->
          <Popover v-model:open="isTagFilterOpen">
            <PopoverTrigger as-child>
              <Button
                variant="ghost"
                size="icon"
                class="h-8 w-8 shrink-0 relative"
                :class="contactsStore.selectedTags.length > 0 ? 'text-emerald-400 bg-emerald-500/10' : 'text-white/40 hover:text-white hover:bg-white/[0.08] light:text-gray-500 light:hover:text-gray-900 light:hover:bg-gray-100'"
              >
                <Filter class="h-4 w-4" />
                <span v-if="contactsStore.selectedTags.length > 0" class="absolute -top-1 -right-1 h-4 w-4 rounded-full bg-emerald-500 text-[10px] text-white flex items-center justify-center">
                  {{ contactsStore.selectedTags.length }}
                </span>
              </Button>
            </PopoverTrigger>
            <PopoverContent align="end" class="w-56 p-2">
              <div class="space-y-2">
                <div class="flex items-center justify-between px-1">
                  <span class="text-sm font-medium">{{ $t('chat.filterByTags') }}</span>
                  <Button
                    v-if="contactsStore.selectedTags.length > 0"
                    variant="ghost"
                    size="sm"
                    class="h-6 px-2 text-xs"
                    @click="clearTagFilter"
                  >
                    Clear
                  </Button>
                </div>
                <Separator />
                <div v-if="tagsStore.tags.length === 0" class="py-2 text-center text-sm text-muted-foreground">
                  {{ $t('chat.noTagsAvailable') }}
                </div>
                <div v-else class="space-y-1 max-h-48 overflow-y-auto">
                  <button
                    v-for="tag in tagsStore.tags"
                    :key="tag.name"
                    class="w-full flex items-center gap-2 px-2 py-1.5 rounded-md text-sm hover:bg-white/[0.08] light:hover:bg-gray-100 transition-colors"
                    :class="contactsStore.selectedTags.includes(tag.name) && 'bg-white/[0.08] light:bg-gray-100'"
                    @click="toggleTagFilter(tag.name)"
                  >
                    <span :class="['w-2 h-2 rounded-full shrink-0', getTagColorClass(tag.color).split(' ')[0]]" />
                    <span class="flex-1 text-left truncate">{{ tag.name }}</span>
                    <Check
                      v-if="contactsStore.selectedTags.includes(tag.name)"
                      class="h-4 w-4 text-emerald-400 shrink-0"
                    />
                  </button>
                </div>
              </div>
            </PopoverContent>
          </Popover>
        </div>
        <!-- Active tag filters -->
        <div v-if="contactsStore.selectedTags.length > 0" class="flex flex-wrap gap-1 mt-2">
          <TagBadge
            v-for="tagName in contactsStore.selectedTags"
            :key="tagName"
            :color="tagsStore.getTagByName(tagName)?.color"
            class="cursor-pointer hover:opacity-80"
            @click="toggleTagFilter(tagName)"
          >
            {{ tagName }}
            <X class="h-3 w-3 ml-1" />
          </TagBadge>
        </div>
        <ChatListFilters
          :model-value="contactsStore.listFilter"
          :show-unassigned="canSeeUnassignedChats"
          @update:model-value="contactsStore.setListFilter"
        />
      </div>

      <!-- Held messages that have no contact yet (protected staged queue) -->
      <StagedIdentityReviewNotice :can-view="canViewStagedContactIdentity" :invalidation="identityReviewInvalidation" />

      <!-- Contacts -->
      <ScrollArea :ref="(el: any) => contactsScroll.scrollAreaRef.value = el" orientation="vertical" class="flex-1">
        <div data-testid="chat-contact-list" class="py-1 w-full">
          <div
            v-for="contact in contactsStore.sortedContacts"
            :key="contact.id"
            data-testid="chat-contact"
            :data-contact-id="contact.id"
            :class="[
              'flex items-center gap-2 px-3 py-2 cursor-pointer hover:bg-white/[0.04] light:hover:bg-gray-50 transition-colors',
              contactsStore.currentContact?.id === contact.id && 'bg-white/[0.08] light:bg-gray-100'
            ]"
            @click="handleContactClick(contact)"
          >
            <Avatar class="h-9 w-9 ring-2 ring-white/[0.1] light:ring-gray-200">
              <AvatarImage :src="contact.avatar_url" />
              <AvatarFallback :class="'text-xs bg-gradient-to-br text-white ' + getAvatarGradient(contactListName(contact))">
                {{ getInitials(contactListName(contact)) }}
              </AvatarFallback>
            </Avatar>
            <div class="flex-1 min-w-0">
              <div class="flex items-center justify-between gap-2">
                <p
                  class="flex-1 min-w-0 text-sm font-medium truncate text-white light:text-gray-900"
                  :title="contactListName(contact)"
                >
                  {{ contactListName(contact) }}
                </p>
                <span class="flex-shrink-0 text-[11px] text-white/40 light:text-gray-500">
                  {{ formatContactTime(contact.last_message_at) }}
                </span>
              </div>
              <div class="flex items-center justify-between gap-2">
                <p class="flex-1 min-w-0 text-xs text-white/50 light:text-gray-500 truncate">
                  {{ contactListAddress(contact) }}
                </p>
                <ContactAssigneeBadge :contact="contact" :current-user-id="currentUserId" />
                <Badge v-if="contact.unread_count > 0" class="flex-shrink-0 h-5 text-[10px] bg-emerald-500/20 text-emerald-400 light:bg-emerald-100 light:text-emerald-700">
                  {{ contact.unread_count }}
                </Badge>
                <span
                  v-else-if="contact.manual_unread"
                  data-testid="chat-contact-manual-unread"
                  class="flex-shrink-0 h-2.5 w-2.5 rounded-full bg-emerald-400 light:bg-emerald-600"
                  role="img"
                  :aria-label="$t('chat.readState.markedUnread')"
                  :title="$t('chat.readState.markedUnread')"
                />
                <Badge
                  v-if="!effectiveAIIsAllowed(contact.identity_review_ai_state)"
                  class="flex-shrink-0 h-5 text-[10px] bg-amber-500/20 text-amber-300 light:bg-amber-100 light:text-amber-800"
                  title="Automated replies are blocked pending identity review"
                >
                  Review
                </Badge>
              </div>
            </div>
            <ChatRowActionsMenu
              :contact="contact"
              :can-change-read-state="canChangeChatReadState"
              @mark-read="markChatRead"
              @mark-unread="markChatUnread"
            />
          </div>

          <!-- Loading indicator for infinite scroll -->
          <div
            v-if="contactsStore.contactListError"
            role="alert"
            data-testid="chat-contact-list-error"
            class="mx-3 my-2 rounded-lg border border-amber-400/20 bg-amber-400/5 p-3 text-sm text-amber-200 light:border-amber-200 light:bg-amber-50 light:text-amber-900"
          >
            <p>{{ $t('chat.contactListUnavailable', 'Unable to load chats. Please try again.') }}</p>
            <Button
              size="sm"
              variant="outline"
              class="mt-2"
              data-testid="chat-contact-list-retry"
              :disabled="contactsStore.isLoading || contactsStore.isLoadingMoreContacts"
              @click="contactsStore.retryContactList()"
            >
              {{ $t('common.retry') }}
            </Button>
          </div>
          <div v-if="contactsStore.isLoadingMoreContacts" class="p-3 text-center">
            <Loader2 class="h-5 w-5 mx-auto animate-spin text-white/40 light:text-gray-400" />
          </div>

          <div v-if="contactsStore.sortedContacts.length === 0 && !contactsStore.contactListError && !contactsStore.isLoading" class="p-3 text-center text-white/40 light:text-gray-500">
            <User class="h-6 w-6 mx-auto mb-1.5 opacity-50" />
            <p class="text-sm">
              {{ (contactsStore.listFilter ?? 'all') === 'all' ? $t('chat.noContacts') : $t('chat.filters.noMatches') }}
            </p>
          </div>
        </div>
      </ScrollArea>
    </div>

    <!-- Chat Area -->
    <div ref="chatPanelRef" class="relative flex-1 flex flex-col bg-[#0f0f10] light:bg-gray-50">
      <!-- Files dropped anywhere on the chat panel go to the staging dialog -->
      <ChatDropZoneOverlay
        v-if="contactsStore.currentContact"
        :target="chatPanelRef"
        :recipient-name="currentContactDisplayName"
        @files="stageAttachments"
      />
      <!-- No Contact Selected -->
      <div
        v-if="!contactsStore.currentContact"
        class="flex-1 flex items-center justify-center text-white/40 light:text-gray-500"
      >
        <div class="text-center">
          <div class="h-16 w-16 rounded-2xl bg-gradient-to-br from-emerald-500 to-green-600 flex items-center justify-center mx-auto mb-4 shadow-lg shadow-emerald-500/20">
            <Send class="h-8 w-8 text-white" />
          </div>
          <h3 class="font-medium text-lg mb-1 text-white light:text-gray-900">{{ $t('chat.selectConversation') }}</h3>
          <p class="text-sm text-white/50 light:text-gray-500">{{ $t('chat.chooseContact') }}</p>
        </div>
      </div>

      <!-- Chat Interface -->
      <template v-else>
        <!-- Chat Header -->
        <div class="h-14 flex-shrink-0 px-4 border-b border-white/[0.08] light:border-gray-200 flex items-center justify-between bg-[#0f0f10] light:bg-white">
          <div class="flex items-center gap-2">
            <Avatar class="h-8 w-8 ring-2 ring-white/[0.1] light:ring-gray-200">
              <AvatarImage :src="contactsStore.currentContact.avatar_url" />
              <AvatarFallback :class="'text-xs bg-gradient-to-br text-white ' + getAvatarGradient(currentContactDisplayName)">
                {{ getInitials(currentContactDisplayName) }}
              </AvatarFallback>
            </Avatar>
            <div>
              <div class="flex items-center gap-1.5">
                <p class="text-sm font-medium text-white light:text-gray-900" data-testid="chat-header-name">
                  {{ currentContactDisplayName }}
                </p>
                <Badge v-if="activeTransferId" class="text-[10px] h-5 bg-orange-500/20 text-orange-400 light:bg-orange-100 light:text-orange-700">
                  AI paused
                </Badge>
                <ContactAssigneeBadge
                  :contact="contactsStore.currentContact"
                  :current-user-id="currentUserId"
                  variant="header"
                />
                <button
                  v-if="currentContactAIBlocked"
                  type="button"
                  data-testid="contact-identity-review"
                  class="rounded-full"
                  aria-label="Open identity review"
                  @click="isIdentityReviewOpen = true"
                >
                  <Badge class="text-[10px] h-5 bg-amber-500/20 text-amber-300 light:bg-amber-100 light:text-amber-800">
                    AI blocked · identity review
                  </Badge>
                </button>
                <Badge v-if="contactsStore.currentContact?.marketing_opt_out" class="text-[10px] h-5 bg-red-500/20 text-red-400 light:bg-red-100 light:text-red-700" :title="$t('chat.marketingOptOut')">
                  {{ $t('chat.marketingOptOut', 'Marketing Opt-out') }}
                </Badge>
              </div>
              <p
                class="text-[11px] text-white/50 light:text-gray-500"
                data-testid="chat-header-address"
                :title="currentContactAddress.hint || undefined"
              >
                {{ currentContactDialablePhone ? contactsStore.currentContact.phone_number : currentContactAddress.text }}
                <span
                  v-if="!currentContactDialablePhone && currentContactAddress.hint"
                  class="sr-only"
                  data-testid="chat-header-address-hint"
                >{{ currentContactAddress.hint }}</span>
              </p>
            </div>
          </div>
          <div class="flex items-center gap-1">
            <Tooltip v-if="canControlConversationAI || isConversationAIStateLoading">
              <TooltipTrigger as-child>
                <Button
                  variant="outline"
                  size="sm"
                  class="min-h-11 min-w-11 gap-2 border-white/10 bg-white/[0.04] px-3 text-white/70 hover:bg-white/[0.08] hover:text-white light:border-gray-200 light:bg-white light:text-gray-700 light:hover:bg-gray-100 light:hover:text-gray-900"
                  :class="activeTransferId && 'border-orange-500/30 bg-orange-500/10 text-orange-300 light:border-orange-200 light:bg-orange-50 light:text-orange-700'"
                  :aria-label="conversationAIControlLabel"
                  :aria-pressed="Boolean(activeTransferId)"
                  :aria-busy="isConversationAIUpdating"
                  :disabled="isConversationAIUpdating"
                  data-testid="conversation-ai-toggle"
                  @click="toggleConversationAI"
                >
                  <Loader2 v-if="isConversationAIUpdating" class="h-4 w-4 animate-spin" aria-hidden="true" />
                  <Play v-else-if="activeTransferId" class="h-4 w-4" aria-hidden="true" />
                  <PauseCircle v-else class="h-4 w-4" aria-hidden="true" />
                  <span class="hidden xl:inline">{{ conversationAIControlLabel }}</span>
                </Button>
              </TooltipTrigger>
              <TooltipContent>{{ conversationAIControlLabel }}</TooltipContent>
            </Tooltip>
            <CallButton
              v-if="currentContactDialablePhone && selectedAccount"
              :contact-id="contactsStore.currentContact.id"
              :contact-phone="contactsStore.currentContact.phone_number"
              :contact-name="currentContactDisplayName"
              :whatsapp-account="selectedAccount"
            />
            <Tooltip v-if="canAssignContacts">
              <TooltipTrigger as-child>
                <Button variant="ghost" size="icon" class="h-9 w-9 text-white/50 hover:text-white hover:bg-white/[0.08] light:text-gray-500 light:hover:text-gray-900 light:hover:bg-gray-100" :aria-label="$t('chat.assignToAgent')" @click="isAssignDialogOpen = true">
                  <UserPlus class="h-4 w-4" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>{{ $t('chat.assignToAgent') }}</TooltipContent>
            </Tooltip>
            <!-- Custom Action Buttons -->
            <Tooltip v-for="action in customActions" :key="action.id">
              <TooltipTrigger as-child>
                <Button
                  variant="ghost"
                  size="icon"
                  class="h-9 w-9 text-white/50 hover:text-white hover:bg-white/[0.08] light:text-gray-500 light:hover:text-gray-900 light:hover:bg-gray-100"
                  :aria-label="action.name"
                  :disabled="executingActionId === action.id"
                  @click="executeCustomAction(action)"
                >
                  <Loader2 v-if="executingActionId === action.id" class="h-4 w-4 animate-spin" />
                  <component v-else :is="getActionIcon(action.icon)" class="h-4 w-4" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>{{ action.name }}</TooltipContent>
            </Tooltip>
            <Tooltip>
              <TooltipTrigger as-child>
                <Button
                  variant="ghost"
                  size="icon"
                  id="notes-button"
                  class="h-9 w-9 relative text-white/50 hover:text-white hover:bg-white/[0.08] light:text-gray-500 light:hover:text-gray-900 light:hover:bg-gray-100"
                  :class="isNotesPanelOpen && 'bg-amber-500/10 text-amber-400 light:bg-amber-50 light:text-amber-600'"
                  :aria-label="$t('chat.internalNotes')"
                  @click="toggleNotesPanel"
                >
                  <StickyNote class="h-4 w-4" />
                  <span
                    v-if="notesStore.notes.length > 0 && !isNotesPanelOpen"
                    id="notes-badge"
                    class="absolute -top-0.5 -right-0.5 h-4 min-w-[16px] rounded-full bg-amber-500 text-[10px] text-white flex items-center justify-center px-1"
                  >
                    {{ notesStore.notes.length }}
                  </span>
                </Button>
              </TooltipTrigger>
              <TooltipContent>{{ $t('chat.internalNotes') }}</TooltipContent>
            </Tooltip>
            <Tooltip>
              <TooltipTrigger as-child>
                <Button
                  variant="ghost"
                  size="icon"
                  id="info-button"
                  class="h-9 w-9 text-white/50 hover:text-white hover:bg-white/[0.08] light:text-gray-500 light:hover:text-gray-900 light:hover:bg-gray-100"
                  :class="isInfoPanelOpen && 'bg-white/[0.08] text-white light:bg-gray-100 light:text-gray-900'"
                  aria-label="Open customer revenue workspace"
                  @click="toggleRevenueWorkspace"
                >
                  <Info class="h-4 w-4" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>Customer revenue workspace</TooltipContent>
            </Tooltip>
            <DropdownMenu>
              <!-- A native title instead of a Tooltip: nesting TooltipTrigger
                   around DropdownMenuTrigger breaks the menu's popper anchor and
                   leaves the open menu positioned off-screen. -->
              <DropdownMenuTrigger as-child>
                <Button
                  variant="ghost"
                  size="icon"
                  class="h-9 w-9 text-white/50 hover:text-white hover:bg-white/[0.08] light:text-gray-500 light:hover:text-gray-900 light:hover:bg-gray-100"
                  data-testid="chat-more-options"
                  :aria-label="moreOptionsLabel"
                  :title="moreOptionsLabel"
                >
                  <MoreVertical class="h-4 w-4" aria-hidden="true" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" class="w-56" data-testid="chat-next-step-menu">
                <template v-if="hasNextStepActions">
                  <DropdownMenuLabel>Next step</DropdownMenuLabel>
                  <DropdownMenuItem
                    v-if="canAddLeadFromChat"
                    data-testid="chat-next-step-lead"
                    @select="requestWorkspaceAction('lead')"
                  >
                    <Plus class="mr-2 h-4 w-4" aria-hidden="true" />
                    <span>Add to pipeline</span>
                  </DropdownMenuItem>
                  <DropdownMenuItem
                    v-if="canScheduleFollowUpFromChat"
                    data-testid="chat-next-step-follow-up"
                    @select="requestWorkspaceAction('follow-up')"
                  >
                    <CalendarClock class="mr-2 h-4 w-4" aria-hidden="true" />
                    <span>Schedule follow-up</span>
                  </DropdownMenuItem>
                  <DropdownMenuItem
                    v-if="canBookFromChat"
                    data-testid="chat-next-step-booking"
                    @select="requestWorkspaceAction('booking')"
                  >
                    <CalendarPlus class="mr-2 h-4 w-4" aria-hidden="true" />
                    <span>Book appointment</span>
                  </DropdownMenuItem>
                  <DropdownMenuSeparator />
                </template>
                <DropdownMenuItem data-testid="chat-menu-workspace" @select="toggleRevenueWorkspace">
                  <Info class="mr-2 h-4 w-4" aria-hidden="true" />
                  <span>{{ isInfoPanelOpen ? 'Hide customer workspace' : 'Show customer workspace' }}</span>
                </DropdownMenuItem>
                <DropdownMenuItem
                  v-if="canOpenContactRecord"
                  data-testid="chat-menu-contact-record"
                  @select="openContactRecord"
                >
                  <User class="mr-2 h-4 w-4" aria-hidden="true" />
                  <span>Open contact record</span>
                </DropdownMenuItem>
                <DropdownMenuItem
                  v-if="currentContactDialablePhone"
                  data-testid="chat-menu-copy-phone"
                  @select="copyCurrentContactPhone"
                >
                  <Copy class="mr-2 h-4 w-4" aria-hidden="true" />
                  <span>Copy phone number</span>
                </DropdownMenuItem>
                <DropdownMenuItem
                  v-if="canAssignContacts"
                  data-testid="chat-menu-assign"
                  @select="isAssignDialogOpen = true"
                >
                  <UserPlus class="mr-2 h-4 w-4" aria-hidden="true" />
                  <span>{{ $t('chat.assignToAgent') }}</span>
                </DropdownMenuItem>
                <DropdownMenuItem
                  v-if="canChangeChatReadState && contactHasUnread(contactsStore.currentContact)"
                  data-testid="chat-menu-mark-read"
                  @select="markChatRead(contactsStore.currentContact.id)"
                >
                  <MailCheck class="mr-2 h-4 w-4" aria-hidden="true" />
                  <span>{{ $t('chat.readState.markRead') }}</span>
                </DropdownMenuItem>
                <DropdownMenuItem
                  v-else-if="canChangeChatReadState"
                  data-testid="chat-menu-mark-unread"
                  @select="markChatUnread(contactsStore.currentContact.id)"
                >
                  <MailOpen class="mr-2 h-4 w-4" aria-hidden="true" />
                  <span>{{ $t('chat.readState.markUnread') }}</span>
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </div>

        <!-- Account Tabs (shown when contact has messages from multiple WhatsApp accounts) -->
        <div
          v-if="orgAccounts.length > 1 && selectedAccount"
          class="flex-shrink-0 px-4 py-2 border-b border-white/[0.08] light:border-gray-200 bg-[#0a0a0b] light:bg-gray-50"
        >
          <div class="inline-flex items-center gap-1 rounded-lg bg-white/[0.06] light:bg-gray-100 p-1">
            <button
              v-for="acct in orgAccounts"
              :key="acct.name"
              :class="[
                'rounded-md px-3 py-1 text-xs font-medium whitespace-nowrap transition-all',
                acct.name === selectedAccount
                  ? 'bg-emerald-600 text-white shadow-sm'
                  : 'bg-white/[0.08] text-white/70 hover:text-white/90 hover:bg-white/[0.12] light:bg-gray-200 light:text-gray-600 light:hover:text-gray-800 light:hover:bg-gray-300'
              ]"
              @click="switchAccount(acct.name)"
            >
              {{ acct.name }}
            </button>
          </div>
        </div>

        <!-- Messages -->
        <div class="relative flex-1 min-h-0 overflow-hidden">
          <!-- Loading overlay while switching contacts / loading the first page -->
          <Spinner v-if="contactsStore.isLoadingMessages" overlay />

          <!-- Sticky date header -->
          <Transition name="sticky-date">
            <div
              v-if="showStickyDate"
              class="absolute top-2 left-1/2 -translate-x-1/2 z-10 px-3 py-1 bg-white/[0.08] light:bg-gray-200 backdrop-blur-sm rounded-full text-[11px] text-white/50 light:text-gray-600 font-medium shadow-sm"
            >
              {{ stickyDate }}
            </div>
          </Transition>

          <ScrollArea :ref="(el: any) => messagesScroll.scrollAreaRef.value = el" class="h-full p-3 chat-background">
            <div
              ref="messagesContentRef"
              data-testid="chat-message-list"
              :data-contact-id="contactsStore.currentContact.id"
              class="space-y-2"
            >
              <!-- Loading indicator for older messages -->
              <div v-if="contactsStore.isLoadingOlderMessages" class="flex justify-center py-2">
                <div class="flex items-center gap-2 text-white/40 light:text-gray-500 text-sm">
                  <div class="h-4 w-4 animate-spin rounded-full border-2 border-current border-t-transparent" />
                  <span>{{ $t('chat.loadingOlderMessages') }}...</span>
                </div>
              </div>
              <template
                v-for="(message, index) in contactsStore.messages"
                :key="message.id"
              >
                <!-- Date separator -->
                <div
                  v-if="shouldShowDateSeparator(index)"
                  class="flex items-center justify-center my-4"
                  :data-date-separator="getDateLabel(message.created_at)"
                >
                  <div class="px-3 py-1 bg-white/[0.06] light:bg-gray-200 rounded-full text-[11px] text-white/40 light:text-gray-600 font-medium">
                    {{ getDateLabel(message.created_at) }}
                  </div>
                </div>

                <!-- Unread divider (WhatsApp-style; appears above the first
                     message that arrived while the tab was hidden) -->
                <div
                  v-if="newMessagesCount > 0 && message.id === firstUnreadId"
                  class="flex items-center justify-center my-4"
                >
                  <div class="px-3 py-1 bg-white/[0.06] light:bg-gray-200 rounded-full text-[11px] text-white/40 light:text-gray-600 font-medium">
                    {{ newMessagesCount }} {{ newMessagesCount === 1 ? $t('chat.unreadMessage', 'unread message') : $t('chat.unreadMessages', 'unread messages') }}
                  </div>
                </div>

              <!-- Message bubble -->
              <div
                :id="`message-${message.id}`"
                data-testid="chat-message"
                :data-message-id="message.id"
                :data-message-direction="message.direction"
                :class="[
                  'flex group',
                  message.direction === 'outgoing' ? 'justify-end' : 'justify-start'
                ]"
              >
              <div
                :class="[
                  'chat-bubble',
                  message.direction === 'outgoing' ? 'chat-bubble-outgoing' : 'chat-bubble-incoming'
                ]"
              >
                <ForwardedChip v-if="isForwardedMessage(message)" :message="message" />
                <div
                  v-if="message.is_reply && message.reply_to_message &&
                    (message.reply_to_message.scoped_context !== true || contactsStore.ownsReplyContext(message))"
                  class="reply-preview text-xs"
                >
                  <button
                    type="button"
                    class="block w-full min-w-0 cursor-pointer text-start"
                    :aria-label="$t('chat.jumpToReply')"
                    @click="scrollToMessage(message.reply_to_message_id)"
                  >
                    <span class="block font-medium">
                      {{ message.reply_to_message.direction === 'incoming' ? (contactsStore.currentContact?.profile_name || contactsStore.currentContact?.name || 'Customer') : 'You' }}
                    </span>
                    <span v-if="!getStoredReplyBody(message)" class="block truncate">
                      {{ getReplyPreviewContent(message) }}
                    </span>
                  </button>
                  <p v-if="getStoredReplyBody(message)" class="whitespace-pre-wrap break-words">
                    <WhatsAppText :text="getStoredReplyBody(message)" />
                  </p>
                  <ProtectedMessageMedia
                    v-if="replyContextImages.get(message.id)?.isCurrent()"
                    :key="replyContextImages.get(message.id)?.key"
                    :organization-id="contactsStore.messagesOrganizationScope"
                    :message="{ id: message.id, message_type: 'image', content: {} }"
                    :scoped-source="replyContextImages.get(message.id)"
                    thumbnail
                  />
                </div>
                <p
                  v-else-if="message.reply_context_unavailable && contactsStore.ownsReplyContext(message)"
                  class="reply-preview text-xs"
                >
                  {{ $t('chat.replyContextUnavailable') }}
                </p>
                <!-- Template header, image, sticker, video, audio and document media,
                     fetched from the workspace the transcript was requested from. -->
                <ProtectedMessageMedia
                  v-if="hasProtectedMedia(message)"
                  :organization-id="contactsStore.messagesOrganizationScope"
                  :message="message"
                />
                <!-- Location message -->
                <div v-else-if="message.message_type === 'location' && getLocationData(message)" class="mb-2">
                  <a
                    :href="getGoogleMapsUrl(getLocationData(message)!)"
                    target="_blank"
                    rel="noopener noreferrer"
                    class="flex items-center gap-3 px-3 py-3 bg-background/50 rounded-lg hover:bg-background/80 transition-colors"
                  >
                    <div class="h-10 w-10 rounded-full bg-red-900/30 light:bg-red-100 flex items-center justify-center shrink-0">
                      <MapPin class="h-5 w-5 text-red-500" />
                    </div>
                    <div class="flex-1 min-w-0">
                      <p v-if="getLocationData(message)?.name" class="text-sm font-medium truncate">
                        {{ getLocationData(message)?.name }}
                      </p>
                      <p v-else class="text-sm font-medium">Location</p>
                      <p v-if="getLocationData(message)?.address" class="text-xs text-muted-foreground truncate">
                        {{ getLocationData(message)?.address }}
                      </p>
                      <p class="text-xs text-muted-foreground">
                        {{ getLocationData(message)?.latitude.toFixed(6) }}, {{ getLocationData(message)?.longitude.toFixed(6) }}
                      </p>
                    </div>
                    <ExternalLink class="h-4 w-4 text-muted-foreground shrink-0" />
                  </a>
                </div>
                <!-- Contacts message -->
                <div v-else-if="message.message_type === 'contacts' && getContactsData(message).length > 0" class="mb-2 space-y-2">
                  <div
                    v-for="(contact, idx) in getContactsData(message)"
                    :key="idx"
                    class="flex items-center gap-3 px-3 py-2 bg-background/50 rounded-lg"
                  >
                    <div class="h-10 w-10 rounded-full bg-primary/10 flex items-center justify-center shrink-0">
                      <User class="h-5 w-5 text-primary" />
                    </div>
                    <div class="flex-1 min-w-0">
                      <p class="text-sm font-medium truncate">{{ contact.name }}</p>
                      <div v-if="contact.phones?.length" class="flex items-center gap-1 text-xs text-muted-foreground">
                        <Phone class="h-3 w-3" />
                        <span class="truncate">{{ contact.phones.join(', ') }}</span>
                      </div>
                    </div>
                  </div>
                </div>
                <!-- Unsupported message -->
                <div v-else-if="message.message_type === 'unsupported'" class="mb-2">
                  <div class="flex items-center gap-2 px-3 py-2 bg-muted/50 rounded-lg text-muted-foreground">
                    <AlertCircle class="h-4 w-4 shrink-0" />
                    <span class="text-sm italic">{{ $t('chat.unsupportedMessage') }}</span>
                  </div>
                </div>
                <!-- Button reply - WhatsApp style -->
                <div v-if="message.message_type === 'button_reply'" class="button-reply-bubble">
                  <span class="whitespace-pre-wrap break-words">{{ getMessageContent(message) }}</span>
                  <span class="chat-bubble-time"><span>{{ formatMessageTime(message.created_at) }}</span></span>
                </div>
                <!-- Text content (for text messages or captions) -->
                <span v-else-if="getMessageContent(message)" class="whitespace-pre-wrap break-words"><WhatsAppText :text="getMessageContent(message)" /><span class="chat-bubble-time"><span>{{ formatMessageTime(message.created_at) }}</span><component v-if="message.direction === 'outgoing'" :is="getMessageStatusIcon(message.status)" :class="['h-4 w-4 status-icon', getMessageStatusClass(message.status)]" /></span></span>
                <!-- Fallback for media without URL -->
                <span v-else-if="isMediaMessage(message) && !message.media_url" class="text-muted-foreground italic">[{{ message.message_type.charAt(0).toUpperCase() + message.message_type.slice(1) }}]<span class="chat-bubble-time"><span>{{ formatMessageTime(message.created_at) }}</span><component v-if="message.direction === 'outgoing'" :is="getMessageStatusIcon(message.status)" :class="['h-4 w-4 status-icon', getMessageStatusClass(message.status)]" /></span></span>
                <!-- Interactive buttons - WhatsApp style -->
                <div
                  v-if="getInteractiveButtons(message).length > 0"
                  class="interactive-buttons mt-2 -mx-2 -mb-1.5 border-t"
                >
                  <template v-for="(btn, index) in getInteractiveButtons(message)" :key="btn.id">
                    <a
                      v-if="btn.type === 'URL' && btn.url"
                      :href="btn.url"
                      target="_blank"
                      rel="noopener noreferrer"
                      :class="['py-2 text-sm text-center font-medium cursor-pointer flex items-center justify-center gap-1.5', index > 0 && 'border-t']"
                    >
                      <ExternalLink class="h-3.5 w-3.5" />
                      {{ btn.title }}
                    </a>
                    <div
                      v-else
                      :class="['py-2 text-sm text-center font-medium cursor-pointer', index > 0 && 'border-t']"
                    >
                      {{ btn.title }}
                    </div>
                  </template>
                </div>
                <!-- CTA URL button - WhatsApp style -->
                <a
                  v-if="getCTAUrlData(message)"
                  :href="getCTAUrlData(message)?.url"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="interactive-buttons mt-2 -mx-2 -mb-1.5 border-t block"
                >
                  <div class="py-2 text-sm text-center font-medium cursor-pointer flex items-center justify-center gap-1.5">
                    <ExternalLink class="h-3.5 w-3.5" />
                    {{ getCTAUrlData(message)?.button_text }}
                  </div>
                </a>
                <!-- Voice call button - WhatsApp style, non-clickable in our chat -->
                <div
                  v-if="getVoiceCallData(message)"
                  class="interactive-buttons mt-2 -mx-2 -mb-1.5 border-t"
                >
                  <div class="py-2 text-sm text-center font-medium flex items-center justify-center gap-1.5">
                    <PhoneCall class="h-3.5 w-3.5" />
                    {{ getVoiceCallData(message)?.display_text }}
                  </div>
                </div>
                <!-- Flow button - WhatsApp style -->
                <div
                  v-if="getFlowButtonText(message)"
                  class="interactive-buttons mt-2 -mx-2 -mb-1.5 border-t"
                >
                  <div class="py-2 text-sm text-center font-medium">
                    {{ getFlowButtonText(message) }}
                  </div>
                </div>
                <!-- Time for messages without text content -->
                <span v-if="!getMessageContent(message) && !(isMediaMessage(message) && !message.media_url)" class="chat-bubble-time block clear-both">
                  <span>{{ formatMessageTime(message.created_at) }}</span>
                  <component
                    v-if="message.direction === 'outgoing'"
                    :is="getMessageStatusIcon(message.status)"
                    :class="['h-4 w-4 status-icon', getMessageStatusClass(message.status)]"
                  />
                </span>
                <!-- Reactions display -->
                <div
                  v-if="message.reactions && message.reactions.length > 0"
                  class="reactions-display flex flex-wrap gap-1 mt-1"
                >
                  <span
                    v-for="(reaction, idx) in message.reactions"
                    :key="idx"
                    class="reaction-badge"
                    :title="reaction.from_phone || reaction.from_user || ''"
                  >
                    {{ reaction.emoji }}
                  </span>
                </div>
                <!-- Failed message error (not for template messages) -->
                <span
                  v-if="message.status === 'failed' && message.direction === 'outgoing' && message.message_type !== 'template'"
                  class="flex items-center gap-1 mt-1 text-xs text-destructive"
                >
                  <AlertCircle class="h-3 w-3" />
                  <span>{{ message.error_message || 'Failed to send' }}</span>
                </span>
                <!-- Failed template message indicator (no retry) -->
                <span
                  v-if="message.status === 'failed' && message.direction === 'outgoing' && message.message_type === 'template'"
                  class="flex items-center gap-1 mt-1 text-xs text-destructive"
                >
                  <AlertCircle class="h-3 w-3" />
                  <span>{{ message.error_message || 'Failed to send' }}</span>
                </span>
              </div>
              <!-- Hover/touch action strip: react, reply, retry -->
              <MessageActions
                :message="message"
                :quick-reactions="quickReactionEmojis"
                :reaction-open="reactionPickerMessageId === message.id"
                :retrying="retryingMessageId === message.id"
                :can-forward="canForwardMessages"
                @forward="openForwardDialog"
                @update:reaction-open="(open: boolean) => reactionPickerMessageId = open ? message.id : null"
                @react="sendReaction"
                @reply="replyToMessage"
                @retry="retryMessage"
              />
            </div>
            </template>
            <div ref="messagesEndRef" />
          </div>
        </ScrollArea>
        </div>

        <!-- Service window expired banner -->
        <div
          v-if="isServiceWindowExpired"
          class="px-4 py-2.5 border-t border-red-500/20 bg-red-500/10 flex items-center gap-2"
        >
          <Clock class="h-4 w-4 text-red-500 shrink-0" />
          <span class="text-sm text-red-500 flex-1">{{ $t('chat.serviceWindowExpired') }}</span>
          <Button variant="outline" size="sm" class="border-red-500/30 text-red-500 hover:bg-red-500/10 shrink-0" @click="openTemplatePicker">
            {{ $t('chat.sendTemplateAction') }}
          </Button>
        </div>

        <!-- Reply indicator -->
        <div
          v-if="contactsStore.replyingTo"
          class="px-4 py-2 border-t border-white/[0.08] light:border-gray-200 bg-white/[0.04] light:bg-gray-50 flex items-center justify-between"
        >
          <div class="flex-1 min-w-0">
            <p class="text-xs font-medium text-white/50 light:text-gray-500">
              {{ $t('chat.replyingTo') }} {{ contactsStore.replyingTo.direction === 'incoming' ? (contactsStore.currentContact?.profile_name || contactsStore.currentContact?.name || 'Customer') : 'Yourself' }}
            </p>
            <p class="text-sm truncate text-white/70 light:text-gray-700">
              {{ getMessageContent(contactsStore.replyingTo) || '[Media]' }}
            </p>
          </div>
          <button type="button" class="w-6 h-6 rounded hover:bg-white/[0.08] light:hover:bg-gray-200 flex items-center justify-center shrink-0 transition-colors" :aria-label="$t('chat.cancelReply')" :title="$t('chat.cancelReply')" @click="contactsStore.clearReplyingTo">
            <X class="h-4 w-4 text-white/50 light:text-gray-500" aria-hidden="true" />
          </button>
        </div>

        <!-- Message Input -->
        <div class="p-4 border-t border-white/[0.08] light:border-gray-200 bg-[#0f0f10] light:bg-white">
          <ComposerFormatToolbar class="-mt-2 mb-1.5" @format="composerFormatting.applyFormat" />
          <p id="text-send-feedback" role="status" aria-live="polite" aria-atomic="true" class="text-xs text-muted-foreground mb-1.5" data-testid="text-send-feedback">
            <span v-if="textSendFeedback !== 'idle'">{{ $t('chat.composer.textSend.' + textSendFeedback) }}</span>
          </p>
          <form @submit.prevent="sendMessage" class="flex items-center gap-2 p-2 rounded-xl bg-white/[0.06] light:bg-gray-100 border border-white/[0.08] light:border-gray-200">
            <Tooltip>
              <TooltipTrigger as-child>
                <span>
                  <Popover v-model:open="emojiPickerOpen">
                    <PopoverTrigger as-child>
                      <button type="button" class="w-9 h-9 rounded-lg hover:bg-white/[0.08] light:hover:bg-gray-200 flex items-center justify-center transition-colors">
                        <Smile class="w-[18px] h-[18px] text-white/40 light:text-gray-500" />
                      </button>
                    </PopoverTrigger>
                    <PopoverContent side="top" align="start" class="w-auto p-0" @close-auto-focus="onEmojiPickerCloseAutoFocus">
                      <EmojiPicker
                        :native="true"
                        :disable-skin-tones="true"
                        :theme="isDark ? 'dark' : 'light'"
                        @select="insertEmoji($event.i)"
                      />
                    </PopoverContent>
                  </Popover>
                </span>
              </TooltipTrigger>
              <TooltipContent>{{ $t('chat.emoji') }}</TooltipContent>
            </Tooltip>
            <Tooltip>
              <TooltipTrigger as-child>
                <span>
                  <CannedResponsePicker
                    :external-open="cannedPickerOpen"
                    :external-search="cannedSearchQuery"
                    @select="handleCannedSelect"
                    @close="closeCannedPicker"
                  />
                </span>
              </TooltipTrigger>
              <TooltipContent>{{ $t('chat.cannedResponses') }}</TooltipContent>
            </Tooltip>
            <Tooltip>
              <TooltipTrigger as-child>
                <span ref="templatePickerRef">
                  <TemplatePicker
                    :selected-account="selectedAccount"
                    @select-with-params="handleTemplateWithParams"
                  />
                </span>
              </TooltipTrigger>
              <TooltipContent>{{ $t('chat.sendTemplate') }}</TooltipContent>
            </Tooltip>
            <Tooltip>
              <TooltipTrigger as-child>
                <button type="button" class="w-9 h-9 rounded-lg hover:bg-white/[0.08] light:hover:bg-gray-200 flex items-center justify-center transition-colors" @click="openFilePicker">
                  <Paperclip class="w-[18px] h-[18px] text-white/40 light:text-gray-500" />
                </button>
              </TooltipTrigger>
              <TooltipContent>{{ $t('chat.attachFile') }}</TooltipContent>
            </Tooltip>
            <input
              ref="fileInputRef"
              type="file"
              multiple
              :accept="CHAT_ATTACHMENT_ACCEPT"
              class="hidden"
              @change="handleFileSelect"
            />
            <textarea
              ref="messageInputRef"
              v-model="messageInput"
              :placeholder="$t('chat.typeMessage') + '...'"
              rows="1"
              class="flex-1 bg-transparent text-[14px] text-white light:text-gray-900 placeholder:text-white/30 light:placeholder:text-gray-400 focus:outline-none resize-none min-h-[36px] max-h-[120px] py-2 overflow-y-auto"
              aria-describedby="text-send-feedback"
              @keydown.enter.exact="onTextSendEnter"
              @keydown="composerFormatting.onKeydown"
              @paste="handleComposerPaste"
              @input="autoResizeTextarea"
            />
            <button type="submit" class="w-9 h-9 rounded-lg bg-emerald-600 hover:bg-emerald-500 light:bg-emerald-500 light:hover:bg-emerald-600 flex items-center justify-center transition-colors disabled:opacity-50" :disabled="!messageInput.trim() || isSending" :aria-label="$t('chat.send')" :aria-busy="isSending">
              <Loader2 v-if="isSending" class="w-4 h-4 text-white animate-spin motion-reduce:animate-none" aria-hidden="true" data-testid="text-send-spinner" />
              <Send v-else class="w-4 h-4 text-white" aria-hidden="true" />
            </button>
          </form>
        </div>
      </template>
    </div>

    <!-- Notes Side Panel -->
    <ConversationNotes
      v-if="contactsStore.currentContact && isNotesPanelOpen"
      :contact-id="contactsStore.currentContact.id"
      @close="isNotesPanelOpen = false"
    />

    <!-- Customer revenue workspace: persistent rail on wide screens -->
    <div
      v-if="contactsStore.currentContact && isInfoPanelOpen && isRevenueRail"
      class="h-full w-[420px] min-w-[360px] max-w-[420px]"
    >
      <CustomerRevenueWorkspace
        :contact-id="contactsStore.currentContact.id"
        :contact="contactsStore.currentContact"
        :session-data="contactSessionData"
        surface="chat"
        :channel="'whatsapp'"
        :requested-action="workspaceRequest"
        @action-consumed="handleWorkspaceActionConsumed"
        @close="isInfoPanelOpen = false"
        @tags-updated="(tags) => contactsStore.updateContactTags(contactsStore.currentContact!.id, tags)"
      />
    </div>

    <!-- Customer revenue workspace: non-destructive drawer on smaller screens -->
    <Sheet
      v-if="contactsStore.currentContact && !isRevenueRail"
      :open="isInfoPanelOpen"
      @update:open="isInfoPanelOpen = $event"
    >
      <SheetContent side="right" class="!w-full !max-w-[440px] !p-0 [&>button:last-child]:hidden">
        <SheetTitle class="sr-only">Customer revenue workspace</SheetTitle>
        <SheetDescription class="sr-only">
          Customer leads, follow-ups, bookings, packages, invoices and activity.
        </SheetDescription>
        <CustomerRevenueWorkspace
          v-if="isInfoPanelOpen"
          :contact-id="contactsStore.currentContact.id"
          :contact="contactsStore.currentContact"
          :session-data="contactSessionData"
          surface="chat"
          :channel="'whatsapp'"
          :requested-action="workspaceRequest"
          @action-consumed="handleWorkspaceActionConsumed"
          @close="isInfoPanelOpen = false"
          @tags-updated="(tags) => contactsStore.updateContactTags(contactsStore.currentContact!.id, tags)"
        />
      </SheetContent>
    </Sheet>

    <!-- Template Params Dialog -->
    <Dialog v-model:open="templateDialogOpen">
      <DialogContent class="max-w-sm">
        <DialogHeader>
          <DialogTitle>{{ templateParamNames.length > 0 ? $t('chat.fillParameters') : $t('chat.preview') }}</DialogTitle>
          <DialogDescription>
            {{ selectedTemplate?.display_name || selectedTemplate?.name }}
          </DialogDescription>
        </DialogHeader>
        <div class="py-4 space-y-3">
          <!-- Header media upload -->
          <HeaderMediaUpload
            v-if="templateNeedsHeaderMedia"
            :file="templateHeaderFile"
            :preview-url="templateHeaderPreview"
            :accept-types="templateHeaderAccept"
            :label="selectedTemplate?.header_type === 'IMAGE' ? $t('chat.headerImage') : selectedTemplate?.header_type === 'VIDEO' ? $t('chat.headerVideo') : $t('chat.headerDocument')"
            @change="handleTemplateHeaderFile"
            @clear="clearTemplateHeaderMedia"
          />

          <div v-if="showHeaderParamInput" class="space-y-1">
            <label class="text-sm font-medium flex items-center gap-1.5">
              <span>{{ templateHeaderParamName }}</span>
              <span class="text-[10px] uppercase tracking-wider text-muted-foreground bg-muted px-1.5 py-0.5 rounded">
                {{ $t('chat.headerParamBadge', 'Header') }}
              </span>
            </label>
            <Input
              v-model="templateHeaderParamValue"
              :placeholder="templateHeaderParamName ?? ''"
              class="h-9"
            />
          </div>
          <div v-for="param in templateParamNames" :key="param" class="space-y-1">
            <label class="text-sm font-medium">{{ param }}</label>
            <Input
              v-model="templateParamValues[param]"
              :placeholder="param"
              class="h-9"
            />
          </div>
          <div v-for="(btnParam, idx) in templateButtonUrlParams" :key="`btn-${btnParam.index}`" class="space-y-1">
            <label class="text-sm font-medium">
              {{ btnParam.type === 'COPY_CODE' ? `Coupon Code (${btnParam.text})` : $t('chat.urlButtonParam', { button: btnParam.text }) }}
            </label>
            <Input
              v-model="templateButtonUrlParams[idx].value"
              :placeholder="btnParam.type === 'COPY_CODE' ? 'WELCOME10' : $t('chat.urlButtonParamPlaceholder')"
              class="h-9"
            />
          </div>
          <div v-if="templatePreview" class="space-y-1">
            <label class="text-xs font-medium text-muted-foreground">{{ $t('chat.preview') }}</label>
            <div class="chat-bubble chat-bubble-outgoing ml-auto" style="max-width: 100%;">
              <img v-if="templateHeaderPreview" :src="templateHeaderPreview" class="rounded-lg mb-2 max-h-40 w-full object-cover" />
              <span class="whitespace-pre-wrap break-words text-sm">{{ templatePreview }}</span>
              <div
                v-if="selectedTemplate?.buttons?.length"
                class="interactive-buttons mt-2 -mx-2 -mb-1.5 border-t"
              >
                <div
                  v-for="(btn, index) in selectedTemplate.buttons"
                  :key="index"
                  :class="['py-2 text-sm text-center font-medium', Number(index) > 0 && 'border-t']"
                >
                  {{ btn.text }}
                </div>
              </div>
            </div>
          </div>
        </div>
        <div class="flex justify-end gap-2">
          <Button variant="outline" @click="templateDialogOpen = false">{{ $t('common.cancel') }}</Button>
          <Button @click="sendTemplateMessage" :disabled="isSendingTemplate">
            <Loader2 v-if="isSendingTemplate" class="h-4 w-4 mr-2 animate-spin" />
            {{ $t('chat.send') }}
          </Button>
        </div>
      </DialogContent>
    </Dialog>

    <!-- Canned Response Preview Dialog -->
    <Dialog v-model:open="cannedDialogOpen">
      <DialogContent class="max-w-sm">
        <!-- DialogContent doesn't forward $attrs (multi-root via DialogPortal),
             so wrap the body in a div carrying the stable id used by e2e. -->
        <div id="canned-response-dialog">
        <DialogHeader>
          <DialogTitle>{{ cannedParamNames.length > 0 ? $t('chat.fillParameters') : $t('chat.preview') }}</DialogTitle>
          <DialogDescription>
            {{ selectedCannedResponse?.name }}
          </DialogDescription>
        </DialogHeader>
        <div class="py-4 space-y-3">
          <div v-for="param in cannedParamNames" :key="param" class="space-y-1">
            <label class="text-sm font-medium" :for="`canned-response-param-${param}`">{{ param }}</label>
            <Input
              :id="`canned-response-param-${param}`"
              v-model="cannedParamValues[param]"
              :placeholder="param"
              class="h-9 canned-response-param"
            />
          </div>
          <div v-if="cannedPreview || cannedPreviewButtons.length" class="space-y-1">
            <label class="text-xs font-medium text-muted-foreground">{{ $t('chat.preview') }}</label>
            <div id="canned-response-preview" class="chat-bubble chat-bubble-outgoing ml-auto" style="max-width: 100%;">
              <span v-if="cannedPreview" class="whitespace-pre-wrap break-words text-sm">{{ cannedPreview }}</span>
              <PreviewButtonGroup
                v-if="cannedPreviewButtons.length"
                :buttons="cannedPreviewButtons"
                disabled
              />
            </div>
          </div>
        </div>
        <div class="flex justify-end gap-2">
          <Button id="canned-response-cancel" variant="outline" @click="cannedDialogOpen = false">{{ $t('common.cancel') }}</Button>
          <Button id="canned-response-send" :disabled="isSendingCanned" @click="sendCannedResponse">
            <Loader2 v-if="isSendingCanned" class="h-4 w-4 mr-2 animate-spin" />
            {{ $t('chat.send') }}
          </Button>
        </div>
        </div>
      </DialogContent>
    </Dialog>

    <!-- Assign Contact Dialog -->
    <Dialog v-model:open="isAssignDialogOpen" @update:open="(open) => !open && (assignSearchQuery = '')">
      <DialogContent class="max-w-sm">
        <DialogHeader>
          <DialogTitle>{{ $t('chat.assignContact') }}</DialogTitle>
          <DialogDescription>
            {{ $t('chat.assignContactDesc') }}
          </DialogDescription>
        </DialogHeader>
        <div class="py-4 space-y-3">
          <!-- Search input -->
          <div class="relative">
            <Search class="absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
            <Input
              v-model="assignSearchQuery"
              :aria-label="$t('chat.searchUsers')"
              :placeholder="$t('chat.searchUsers') + '...'"
              class="pl-9 h-9"
            />
          </div>
          <Button
            v-if="contactsStore.currentContact?.assigned_user_id"
            variant="outline"
            class="w-full justify-start"
            @click="assignContactToUser(null); isAssignDialogOpen = false"
          >
            <UserMinus class="mr-2 h-4 w-4" />
            {{ $t('chat.unassignContact') }}
          </Button>
          <Separator />
          <ScrollArea class="max-h-[280px]">
            <div class="space-y-1">
              <Button
                v-for="user in assignableUsers"
                :key="user.id"
                :variant="contactsStore.currentContact?.assigned_user_id === user.id ? 'secondary' : 'ghost'"
                class="w-full justify-start"
                @click="assignContactToUser(user.id); isAssignDialogOpen = false"
              >
                <User class="mr-2 h-4 w-4" />
                <span>{{ user.full_name }}</span>
                <Check
                  v-if="contactsStore.currentContact?.assigned_user_id === user.id"
                  class="ml-auto h-4 w-4 text-primary"
                />
                <Badge v-else variant="outline" class="ml-auto text-xs">
                  {{ user.role_name }}
                </Badge>
              </Button>
              <p v-if="!assignableUsersLoading && !assignableUsersFailed && !hasMoreAssignableUsers && assignableUsers.length === 0" class="text-sm text-muted-foreground text-center py-4" role="status">
                {{ $t('chat.noUsersFound') }}
              </p>
            </div>
          </ScrollArea>
          <p v-if="assignableUsersLoading" class="text-sm text-muted-foreground text-center" role="status">
            {{ $t('common.loading') }}
          </p>
          <div v-else-if="assignableUsersFailed" class="space-y-2">
            <p class="text-sm text-destructive" role="alert">{{ $t('chat.assignUsersLoadFailed') }}</p>
            <Button variant="outline" class="w-full" @click="loadAssignableUsers()">{{ $t('common.retry') }}</Button>
          </div>
          <div v-else-if="hasMoreAssignableUsers" class="space-y-2">
            <p class="text-sm text-muted-foreground" role="status">{{ $t('chat.assignUsersMore') }}</p>
            <Button variant="outline" class="w-full" @click="loadMoreAssignableUsers()">{{ $t('chat.loadMore') }}</Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>

    <!-- Media staging dialog: up to 10 files, one WhatsApp message each -->
    <MediaSendDialog
      :open="isMediaDialogOpen"
      :items="stagedAttachments"
      :recipient-name="chatAttachments.recipientName.value || currentContactDisplayName"
      :recipient-detail="chatAttachments.recipientContactId.value === contactsStore.currentContact?.id ? (currentContactDialablePhone ? contactsStore.currentContact?.phone_number : currentContactAddress.text) : ''"
      :sending="isUploadingMedia"
      :stopping="isStoppingMedia"
      :reply-preview="mediaDialogIsCurrentContact ? mediaReplyPreview : ''"
      :max-files="chatAttachments.maxFiles"
      :service-window-expired="mediaDialogIsCurrentContact && isServiceWindowExpired"
      @update:open="onMediaDialogOpenChange"
      @remove="chatAttachments.remove"
      @update:caption="chatAttachments.setCaption"
      @send-as-document="chatAttachments.sendAsDocument"
      @convert="chatAttachments.convertToJpeg"
      @convert-all="chatAttachments.convertAllToJpeg"
      @send="chatAttachments.sendAll"
      @retry-failed="chatAttachments.retryFailed"
      @send-without-quote="chatAttachments.sendWithoutQuote"
      @stop="chatAttachments.stop"
      @add-more="openFilePicker"
    />

    <!-- Add Contact Dialog -->
    <CreateContactDialog v-model:open="isAddContactOpen" @created="onContactCreated" />

    <ContactIdentityReviewDialog
      v-model:open="isIdentityReviewOpen"
      :contact-id="contactsStore.currentContact?.id ?? null"
      :contact-label="contactsStore.currentContact?.name || contactsStore.currentContact?.phone_number"
      :effective-state="contactsStore.currentContact?.identity_review_ai_state"
      :can-review="canReviewContactIdentity"
      :can-view-staged="canViewStagedContactIdentity"
      @resolved="refreshAfterIdentityReview"
      @queue-invalidated="identityReviewInvalidation = $event"
    />
    <MessageContextMenu :scope-key="messageMenuScope" :container="messagesContentRef" :messages="contactsStore.messages" :quick-reactions="quickReactionEmojis" :composer="messageInputRef" :can-forward="canForwardMessages" @react="sendReaction" @reply="replyToMessage" @forward="openForwardDialog" />
    <ForwardMessageDialog v-model:open="isForwardDialogOpen" :message="forwardingMessage" :preview="forwardPreview" />
  </div>
</template>

<style scoped>
.sticky-date-enter-active,
.sticky-date-leave-active {
  transition: opacity 0.3s ease;
}

.sticky-date-enter-from,
.sticky-date-leave-to {
  opacity: 0;
}
</style>
