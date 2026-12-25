<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Download, Loader2, X, FileArchive, CheckCircle2, AlertCircle } from 'lucide-vue-next'
import { toast } from 'vue-sonner'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { useAuthStore } from '@/stores/auth'
import { normalizeContactSearch, useContactsStore } from '@/stores/contacts'
import { useOrganizationsStore } from '@/stores/organizations'
import { LOGICAL_SESSION_STORAGE_KEY, readLogicalSessionMarker, readWorkspaceIdentity } from '@/composables/useChatAttachments'
import { AUTH_SESSION_EVENT } from '@/lib/authSessionEvent'
import { SELECTED_ORGANIZATION_STORAGE_KEY } from '@/lib/browserIdentity'
import { SESSION_ENDING_EVENT } from '@/lib/sessionActivity'
import { wsService } from '@/services/websocket'
import { chatExportsService, chatExportError, exportDateBoundary, legacyExportAccount, type ChatExportConversation, type ChatExportFilters, type ChatExportPreview, type ChatExportRequest } from '@/services/chatExport'

const props = defineProps<{ filters: ChatExportFilters; initialAccount?: string | null }>()
const auth = useAuthStore()
const organizations = useOrganizationsStore()
const organizationID = computed(() => organizations.selectedOrgId || auth.organizationId || '')
// The local projection invalidates old work. Availability still comes from
// the capability check for the selected workspace.
const exportAuthorization = computed(() => JSON.stringify([
  auth.user?.role?.id || auth.user?.role_id || '',
  auth.user?.is_super_admin === true,
  auth.hasPermission('chat', 'read'),
  auth.hasPermission('chat', 'export'),
  auth.hasPermission('contacts', 'read'),
  auth.hasPermission('conversations', 'read'),
  auth.hasProductEntitlement('omnichannel.enabled'),
]))
const available = ref(false)
const open = ref(false)
const scope = ref<ChatExportRequest['scope']>('filtered')
const account = ref('')
const from = ref('')
const until = ref('')
const search = ref('')
const rows = ref<ChatExportConversation[]>([])
const accounts = ref<ChatExportPreview['accounts']>([])
type Selection = Pick<ChatExportConversation, 'key' | 'contact_id'> & Partial<Pick<ChatExportConversation, 'name' | 'account'>>
const selected = ref<Record<string, Selection>>({})
const checkingSelectionAccess = ref(false)
const hiddenSearch = ref(false)
const next = ref<string | undefined>()
const summary = ref<ChatExportPreview | null>(null)
const loading = ref(false)
const busy = ref(false)
const received = ref(0)
const error = ref('')
const notice = ref('')
const maxSelected = ref(2000)
type PreviewPart = 'first' | 'more' | 'selection'
const retryPart = ref<PreviewPart>()
type ExportOwner = Readonly<{
  generation: number
  organization: string
  actor: string
  session: string
  workspace: string
}>
let ownerGeneration = 0
let generation = 0
let disposed = false
let endingSession: string | null = null
const workspaceIdentity = () => readWorkspaceIdentity(auth.organizationId, auth.user?.id)
let observedSession = readLogicalSessionMarker()
let observedWorkspace = workspaceIdentity()
let previewController: AbortController | null = null
let pendingChanges: Set<string> | null = null
let capabilityController: AbortController | null = null
let capabilityRecheckAt: number | undefined
let stopChannelSync: (() => void) | undefined
let downloadController: AbortController | null = null
let running: { id: string; owner: ExportOwner; enteredTransport: boolean; contacts: ReadonlySet<string> | null } | null = null
let debounce: ReturnType<typeof setTimeout> | undefined
const archiveURLs = new Map<string, ReturnType<typeof setTimeout>>()
const selectedKeys = computed(() => Object.keys(selected.value))
const canDownload = computed(() => !busy.value && !loading.value && !!summary.value?.can_download && (scope.value !== 'selected' || selectedKeys.value.length > 0))

function captureOwner(): ExportOwner | null {
  const organization = organizationID.value
  const actor = auth.user?.id
  const session = readLogicalSessionMarker()
  if (disposed || !organization || !actor || session === null || session === endingSession) return null
  const workspace = workspaceIdentity()
  if (workspace !== JSON.stringify([organization, auth.organizationId, actor])) return null
  return { generation: ownerGeneration, organization, actor, session, workspace }
}

function owns(owner: ExportOwner) {
  if (owner.generation !== ownerGeneration || disposed) return false
  const current = captureOwner()
  if (current?.session === owner.session && current.workspace === owner.workspace) return true
  retireOwner()
  return false
}

function canCancel(owner: ExportOwner) {
  // A workspace switch may still clean up this actor's exact original request.
  // A replacement actor or login must never send the cleanup with its cookies.
  const [, , sharedActor] = JSON.parse(workspaceIdentity()) as [string, string, string]
  return auth.user?.id === owner.actor && sharedActor === owner.actor &&
    readLogicalSessionMarker() === owner.session && endingSession !== owner.session
}

function request(forCandidates = false): ChatExportRequest {
  const selectedScope = scope.value === 'selected'
  return {
    ...(scope.value === 'filtered' || selectedScope ? props.filters : {}),
    scope: forCandidates && selectedScope ? 'filtered' : scope.value,
    selected: selectedScope && !forCandidates ? selectedKeys.value : undefined,
    search: forCandidates && selectedScope ? normalizeContactSearch(search.value) || props.filters.search : scope.value === 'filtered' ? props.filters.search : undefined,
    account: account.value || undefined,
    from: exportDateBoundary(from.value), until: exportDateBoundary(until.value, true),
  }
}

function requireFreshPreview() {
  summary.value = null
  rows.value = []
  accounts.value = []
  next.value = undefined
  retryPart.value = 'first'
}

function concealSelection() {
  requireFreshPreview()
  selected.value = Object.fromEntries(Object.values(selected.value).map(({ key, contact_id }) => [key, { key, contact_id }]))
  hiddenSearch.value = !!search.value
}

function invalidatePreview(keepSelectedDownload = false) {
  // Do not interrupt a mandatory eligibility check with an ordinary retry.
  if (checkingSelectionAccess.value) { retireOwner(); return }
  if (debounce) clearTimeout(debounce)
  debounce = undefined
  previewController?.abort()
  previewController = null
  pendingChanges = null
  loading.value = false
  if (!keepSelectedDownload) void cancelDownload(true)
  for (const url of archiveURLs.keys()) revokeArchiveURL(url)
  concealSelection()
  notice.value = ''
  error.value = 'Conversation access may have changed. Check the preview again before your next download.'
}

// The socket schedules the contact list refresh before the next read.
// Retire an affected archive immediately, including picks on other pages.
useContactsStore().$onAction(({ name, args }) => {
  if (name !== 'scheduleContactsRefresh' || !open.value) return
  const [id, kind] = args
  if (!id || (kind !== 'assignment' && kind !== 'transfer')) return
  // Filtered and all-chat ZIPs use a new server snapshot that may include
  // chats outside even a complete preview. Only explicit picks are fixed.
  if (running && (!running.contacts || running.contacts.has(id))) {
    invalidatePreview()
  } else if (rows.value.some(row => row.contact_id === id) || Object.values(selected.value).some(row => row.contact_id === id)) {
    invalidatePreview(!!running)
  } else if (pendingChanges) {
    // The first response may not have named this contact yet.
    pendingChanges.add(id)
    if (pendingChanges.size > 2000) invalidatePreview()
  }
})

async function refresh(part: PreviewPart = 'first') {
  if (!open.value || busy.value) return
  if (debounce) clearTimeout(debounce)
  debounce = undefined
  const owner = captureOwner()
  if (!owner) { retireOwner(); return }
  const epoch = ++generation
  previewController?.abort()
  const controller = new AbortController(); previewController = controller
  const changed = new Set<string>()
  pendingChanges = changed
  const affected = (row: ChatExportConversation) => changed.has(row.contact_id)
  const current = () => epoch === generation && !controller.signal.aborted && open.value && owns(owner)
  retryPart.value = undefined
  let pendingPart = part
  loading.value = true; error.value = ''; notice.value = ''
  if (part === 'first') { rows.value = []; next.value = undefined; summary.value = null }
  try {
    if (part !== 'selection') {
      const candidate = request(true)
      if (part === 'more') candidate.after = next.value
      const result = await chatExportsService.preview(candidate, owner.organization, controller.signal, current)
      if (!current()) return
      if (result.rows.some(affected)) { invalidatePreview(); return }
      rows.value = part === 'more' ? [...rows.value, ...result.rows] : result.rows
      next.value = result.next
      accounts.value = result.accounts
      if (scope.value !== 'selected') {
        summary.value = result
        return
      }
    }
    pendingPart = 'selection'
    const selectedPreview = selectedKeys.value.length ? await chatExportsService.preview(request(), owner.organization, controller.signal, current) : null
    if (!current()) return
    if (selectedPreview?.rows.some(affected)) { invalidatePreview(); return }
    // Only a new authorized result can name a pick after a conflict. The
    // selected preview may have more pages, so keep other picks anonymous.
    for (const row of selectedPreview?.rows ?? []) {
      if (selected.value[row.key]) selected.value[row.key] = row
    }
    summary.value = selectedPreview
  } catch (failure) {
    if (!current()) return
    summary.value = null
    const problem = await showExportError(failure, current, owner, controller.signal)
    if (!current()) return
    if (problem?.scopeChanged && pendingPart !== 'selection') requireFreshPreview()
    else if (problem?.retryable) retryPart.value = pendingPart
    else if (part === 'selection') { rows.value = []; next.value = undefined }
  } finally {
    if (previewController === controller) {
      previewController = null
      pendingChanges = null
      loading.value = false
    }
  }
}

function scheduleRefresh(part: 'first' | 'selection' = 'first') {
  if (debounce) clearTimeout(debounce)
  retryPart.value = undefined
  summary.value = null
  if (!open.value || busy.value) return
  checkingSelectionAccess.value = false
  // Invalidate the previous filter/page as soon as its inputs change.
  generation++
  previewController?.abort()
  if (part === 'first') { rows.value = []; next.value = undefined }
  debounce = setTimeout(() => { void refresh(rows.value.length ? part : 'first') }, 200)
}

function toggle(row: Selection) {
  const copy = { ...selected.value }
  if (copy[row.key]) delete copy[row.key]
  else {
    if (selectedKeys.value.length >= maxSelected.value) { error.value = 'This selection is too large. Use all matching conversations or a smaller date range.'; return }
    copy[row.key] = row
  }
  selected.value = copy
  scheduleRefresh('selection')
}

function clearSelection() {
  selected.value = {}
  scheduleRefresh()
}

async function cancelDownload(silent = false) {
  const active = running
  const epoch = ++generation
  running = null
  downloadController?.abort()
  downloadController = null
  busy.value = false
  received.value = 0
  if (!active) return
  const current = () => !silent && epoch === generation && open.value && owns(active.owner)
  if (!active.enteredTransport) {
    if (current()) notice.value = 'Export cancelled before preparation began.'
    return
  }
  if (!canCancel(active.owner)) return
  try {
    const result = await chatExportsService.cancel(active.id, active.owner.organization)
    if (current()) notice.value = result.cancelled ? 'Export cancelled. No archive was downloaded.' : 'Download stopped. Archive preparation had already finished.'
  } catch (failure) {
    if (!current()) return
    const { message } = await chatExportError(failure)
    if (current()) error.value = message
  }
}

async function showExportError(failure: unknown, current: () => boolean, owner: ExportOwner, signal: AbortSignal) {
  if (!current()) return
  const problem = await chatExportError(failure)
  if (!current()) return
  if (problem.accessUnavailable) {
    // A completed refusal has no archive preparation left to cancel.
    running = null
    retireOwner()
    return
  }
  if (problem.scopeChanged && selectedKeys.value.length) {
    // A date mismatch and lost visibility produce the same response. This
    // API cannot confirm the old masking or assignment policy. Keep only
    // ordered keys for an explicit retry, never cached names or accounts.
    concealSelection()
    const keys = selectedKeys.value
    if (running) running.enteredTransport = false // A refused ZIP needs no cancellation.
    checkingSelectionAccess.value = true
    let eligible = false
    try {
      const access = await chatExportsService.capabilities(owner.organization, signal, current)
      eligible = access.available === true && typeof access.native_inbox === 'boolean' &&
        (access.native_inbox || !keys.some(key => key.startsWith('inbox:'))) &&
        access.max_selected >= keys.length
    } catch {
      // Do not keep a selection when the workspace check is unavailable.
    }
    if (!current()) return
    checkingSelectionAccess.value = false
    if (!eligible) {
      running = null
      retireOwner()
      toast.warning('Export access changed or could not be verified. Reopen the export to check a new preview.')
      return
    }
    error.value = scope.value === 'selected'
      ? 'Access or matching messages changed. Recheck your selection or clear it to choose again.'
      : 'Access or matching messages changed. Recheck the preview or choose conversations individually.'
    return problem
  }
  error.value = problem.message
  return problem
}

function revokeArchiveURL(url: string) {
  const timer = archiveURLs.get(url)
  if (timer !== undefined) clearTimeout(timer)
  archiveURLs.delete(url)
  URL.revokeObjectURL(url)
}

async function download() {
  if (!open.value || !canDownload.value) return
  const owner = captureOwner()
  if (!owner) { retireOwner(); return }
  previewController?.abort()
  const epoch = ++generation
  const controller = new AbortController()
  downloadController = controller
  // Parent filters can clear the picker while this request is outstanding.
  const contacts = scope.value === 'selected' ? new Set(Object.values(selected.value).map(row => row.contact_id)) : null
  const transfer = { id: crypto.randomUUID(), owner, enteredTransport: false, contacts }
  running = transfer
  const current = () => running === transfer && epoch === generation && !controller.signal.aborted && open.value && owns(owner)
  const enterTransport = () => {
    if (!current()) return false
    transfer.enteredTransport = true
    return true
  }
  busy.value = true; error.value = ''; notice.value = ''; received.value = 0
  try {
    const blob = await chatExportsService.download(
      { ...request(), request_id: transfer.id }, owner.organization, controller.signal,
      loaded => { if (current()) received.value = loaded }, enterTransport,
    )
    if (!current()) return
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a'); anchor.href = url; anchor.download = `rereply-chats-${new Date().toISOString().slice(0, 10)}.zip`
    archiveURLs.set(url, setTimeout(() => revokeArchiveURL(url), 1000))
    anchor.click()
    notice.value = 'Your complete archive is ready. Review the transcripts before adding them to AI Context.'
  } catch (failure) {
    const problem = await showExportError(failure, current, owner, controller.signal)
    if (problem?.scopeChanged && current()) requireFreshPreview()
  } finally {
    if (running === transfer) {
      running = null
      downloadController = null
      busy.value = false
    }
  }
}

function discardDialog() {
  checkingSelectionAccess.value = false
  hiddenSearch.value = false
  previewController?.abort()
  previewController = null
  pendingChanges = null
  if (debounce) clearTimeout(debounce)
  debounce = undefined
  void cancelDownload(true)
  loading.value = false
  retryPart.value = undefined
  rows.value = []; accounts.value = []; selected.value = {}
  next.value = undefined; summary.value = null
  error.value = ''; notice.value = ''
}

async function refreshCapabilities(expectedGeneration: number, recheck = false) {
  if (expectedGeneration !== ownerGeneration) return
  const owner = captureOwner()
  if (!owner) return
  const controller = new AbortController()
  capabilityRecheckAt = undefined
  capabilityController = controller
  // One check per reconnect/focus burst. No polling or automatic preview.
  const nextCheck = recheck ? Date.now() + 30_000 : 0
  const current = () => !controller.signal.aborted && owns(owner)
  try {
    const result = await chatExportsService.capabilities(owner.organization, controller.signal, current)
    if (!current()) return
    const enabled = result.available === true
    if (!enabled && available.value) retireOwner(false)
    available.value = enabled
    maxSelected.value = result.max_selected
    // A successful negative result can change while disconnected, even
    // when the role in the local session has not changed.
    capabilityRecheckAt = nextCheck
  } catch (failure) {
    const problem = await chatExportError(failure)
    if (!current()) return
    if (problem.retryable) capabilityRecheckAt = nextCheck
    else if (available.value) retireOwner(false)
  } finally {
    if (capabilityController === controller) capabilityController = null
  }
}

function retryCapabilityAfterReconnect(event?: Event) {
  if (checkingSelectionAccess.value || capabilityController || capabilityRecheckAt === undefined || Date.now() < capabilityRecheckAt) return
  if (navigator.onLine === false || (event?.type === 'focus' && available.value)) return
  void refreshCapabilities(ownerGeneration, true)
}

function retireOwner(refresh = true) {
  const epoch = ++ownerGeneration
  observedSession = readLogicalSessionMarker()
  observedWorkspace = workspaceIdentity()
  capabilityController?.abort()
  capabilityController = null
  capabilityRecheckAt = undefined
  for (const url of archiveURLs.keys()) revokeArchiveURL(url)
  available.value = false
  if (open.value) open.value = false
  else discardDialog()
  // The organization store updates browser storage after its reactive selection.
  if (refresh && !disposed) queueMicrotask(() => { void refreshCapabilities(epoch) })
}

function onStorage(event: StorageEvent) {
  const fallback = auth.organizationId
  if (event.key === null ||
      (event.key === SELECTED_ORGANIZATION_STORAGE_KEY && (event.oldValue || fallback) !== (event.newValue || fallback)) ||
      (event.key === LOGICAL_SESSION_STORAGE_KEY && event.oldValue !== event.newValue) ||
      (event.key === 'user' && workspaceIdentity() !== observedWorkspace)) retireOwner()
}

function onSessionState() {
  if (readLogicalSessionMarker() !== observedSession) retireOwner()
}

function onSessionEnding() {
  endingSession = readLogicalSessionMarker() ?? observedSession
  retireOwner(false)
}

watch(open, value => {
  if (value) {
    if (!captureOwner()) { retireOwner(); return }
    scope.value = 'filtered'; account.value = legacyExportAccount(props.initialAccount); from.value = ''; until.value = ''; search.value = ''; selected.value = {}; notice.value = ''; error.value = ''
    void refresh()
  } else discardDialog()
}, { flush: 'sync' })
// Account changes start a fresh selection, including a return to All accounts.
// Searching, paging and adjusting dates still preserve staff's prior choices.
watch(account, clearSelection, { flush: 'sync' })
watch([scope, from, until, search], () => scheduleRefresh(), { flush: 'sync' })
watch(() => JSON.stringify(props.filters), () => {
  if (!open.value) return
  selected.value = {}
  if (scope.value === 'all') return
  // Leave the current download alone. Its preview cannot describe the new filters.
  if (busy.value) requireFreshPreview()
  else scheduleRefresh()
})
watch([organizationID, () => auth.organizationId, () => auth.user?.id, exportAuthorization], () => retireOwner(), { immediate: true, flush: 'sync' })
onMounted(() => {
  stopChannelSync = wsService.onChannelSync?.(payload => {
    if (payload?.reason !== 'reconnected') return
    // A workspace capability cannot identify missed assignment events.
    if (open.value) invalidatePreview()
    retryCapabilityAfterReconnect()
  })
  window.addEventListener('online', retryCapabilityAfterReconnect)
  window.addEventListener('focus', retryCapabilityAfterReconnect)
  window.addEventListener('storage', onStorage)
  window.addEventListener(AUTH_SESSION_EVENT, onSessionState)
  window.addEventListener(SESSION_ENDING_EVENT, onSessionEnding)
})
onBeforeUnmount(() => {
  disposed = true
  stopChannelSync?.()
  window.removeEventListener('online', retryCapabilityAfterReconnect)
  window.removeEventListener('focus', retryCapabilityAfterReconnect)
  window.removeEventListener('storage', onStorage)
  window.removeEventListener(AUTH_SESSION_EVENT, onSessionState)
  window.removeEventListener(SESSION_ENDING_EVENT, onSessionEnding)
  retireOwner(false)
})
</script>

<template>
  <Button v-if="available" variant="ghost" size="icon" aria-label="Export chats" title="Export chats" class="h-8 w-8 shrink-0" @click="open = true">
    <Download class="h-4 w-4" />
  </Button>
  <Dialog v-model:open="open">
    <DialogContent class="sm:max-w-3xl max-h-[90vh] overflow-y-auto">
      <DialogHeader>
        <div class="mb-2 flex items-center gap-2 text-emerald-500"><FileArchive class="h-5 w-5" /><span class="text-xs font-semibold uppercase tracking-widest">Conversation archive</span></div>
        <DialogTitle class="text-xl">Export chats</DialogTitle>
        <DialogDescription>Readable transcripts and structured messages, ready to review for AI Context. Exporting does not mark chats as read or change your AI settings.</DialogDescription>
      </DialogHeader>
      <p v-if="checkingSelectionAccess" role="status" class="flex items-center gap-2 py-4 text-sm">
        <Loader2 aria-hidden="true" class="h-4 w-4 animate-spin" />Checking export access…
      </p>
      <div v-else class="grid gap-5 sm:grid-cols-[220px_1fr]">
        <div class="space-y-4">
          <fieldset :disabled="busy" class="space-y-2">
            <legend class="mb-2 text-sm font-medium">Conversations</legend>
            <label v-for="option in [{ value: 'filtered', title: 'All matching chats', note: 'Uses your current chat filters' }, { value: 'selected', title: 'Choose conversations', note: 'Select across every result page' }, { value: 'all', title: 'All accessible chats', note: 'Every conversation you can access' }]" :key="option.value" class="flex cursor-pointer gap-2 rounded-lg border p-3" :class="scope === option.value ? 'border-emerald-500 bg-emerald-500/5' : 'border-border'">
              <input v-model="scope" type="radio" name="export-scope" :value="option.value" class="mt-0.5 accent-emerald-600" />
              <span><span class="block text-sm font-medium">{{ option.title }}</span><span class="mt-1 block text-xs text-muted-foreground">{{ option.note }}</span></span>
            </label>
          </fieldset>
          <div v-if="account && !accounts.some(item => item.key === account)" class="space-y-1 text-sm">
            <p>Account filter retained. Recheck to confirm the account.</p>
            <Button type="button" variant="outline" size="sm" :disabled="busy" @click="account = ''">Clear account filter and selection</Button>
          </div>
          <label v-else class="block space-y-1 text-sm"><span>Account</span><select v-model="account" :disabled="busy" class="h-9 w-full rounded-md border border-input bg-background px-2"><option value="">All accounts</option><option v-for="item in accounts" :key="item.key" :value="item.key">{{ item.name }} · {{ item.channel }}</option></select></label>
          <label class="block space-y-1 text-sm"><span>From</span><Input v-model="from" type="date" :disabled="busy" aria-label="Export start date" /></label>
          <label class="block space-y-1 text-sm"><span>Through</span><Input v-model="until" type="date" :disabled="busy" aria-label="Export end date" /></label>
          <p class="text-xs leading-relaxed text-muted-foreground">Dates use your local time zone. Leave dates empty for all available history. Very large exports may need a smaller date range.</p>
        </div>
        <div class="flex min-h-72 flex-col rounded-xl border border-border bg-muted/20">
          <div class="border-b border-border p-4">
            <p class="text-xs font-medium uppercase tracking-wider text-muted-foreground">Export preview</p>
            <div class="mt-2 flex items-baseline gap-2"><span class="text-3xl font-semibold tabular-nums">{{ summary?.messages?.toLocaleString() ?? '—' }}</span><span class="text-sm text-muted-foreground">messages in {{ summary?.conversations?.toLocaleString() ?? (scope === 'selected' ? selectedKeys.length : '—') }} conversations</span></div>
            <p v-if="summary" class="mt-2 text-xs text-muted-foreground">Count checked {{ new Date(summary.as_of).toLocaleTimeString() }}. Download uses a fresh snapshot; new arrivals after it starts are excluded.</p>
          </div>
          <div v-if="scope === 'selected'" class="space-y-2 border-b border-border p-3">
            <div v-if="hiddenSearch && search" class="space-y-1 text-sm">
              <p>Your previous search still applies to the picker.</p>
              <Button type="button" variant="outline" size="sm" :disabled="busy" @click="hiddenSearch = false; search = ''">Clear search</Button>
            </div>
            <Input v-else v-model="search" :disabled="busy" placeholder="Find a conversation" aria-label="Find conversations to export" />
            <div v-if="selectedKeys.length" class="space-y-2">
              <Button type="button" variant="ghost" size="sm" class="h-7 px-2" :disabled="busy" @click="clearSelection">Clear selection</Button>
              <div class="flex max-h-20 flex-wrap gap-1 overflow-y-auto">
                <button
                  v-for="(item, index) in Object.values(selected)" :key="item.key" type="button" :disabled="busy"
                  class="flex max-w-full items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-1 text-xs"
                  :aria-label="item.name === undefined ? `Remove selected chat ${index + 1} from export` : `Remove ${item.name}, ${item.account} from export`"
                  @click="toggle(item)"
                >
                  <span v-if="item.name === undefined">Selected chat {{ index + 1 }}</span>
                  <span v-else class="min-w-0 break-words">{{ item.name }} · {{ item.account }}</span>
                  <X class="h-3 w-3 shrink-0" />
                </button>
              </div>
            </div>
          </div>
          <div class="max-h-60 flex-1 overflow-y-auto p-2" :aria-busy="loading">
            <label v-for="row in rows" :key="row.key" class="flex items-start gap-3 rounded-lg px-2 py-3" :class="scope === 'selected' ? 'cursor-pointer hover:bg-muted' : ''">
              <input v-if="scope === 'selected'" type="checkbox" :checked="!!selected[row.key]" :disabled="busy" :aria-label="`Export ${row.name}, ${row.account}`" class="mt-1 accent-emerald-600" @change="toggle(row)" />
              <span class="min-w-0 flex-1"><span class="block truncate text-sm font-medium">{{ row.name }}</span><span class="block truncate text-xs text-muted-foreground">{{ row.account }} · {{ row.channel }}</span></span><span class="text-xs tabular-nums text-muted-foreground">{{ row.messages.toLocaleString() }}</span>
            </label>
            <p v-if="!loading && rows.length === 0 && !error && !retryPart" class="p-5 text-center text-sm text-muted-foreground">No conversations match this scope.</p>
            <div v-if="loading" role="status" class="flex justify-center gap-2 p-4 text-sm text-muted-foreground"><Loader2 class="h-4 w-4 animate-spin" />Checking conversations…</div>
            <Button v-if="next && !loading && !retryPart" variant="ghost" class="w-full" :disabled="busy" @click="refresh('more')">Load more conversations</Button>
          </div>
          <p class="border-t border-border px-4 py-3 text-xs text-muted-foreground">The archive includes every matching page. Attachments are described; media files and private storage links are not included.</p>
        </div>
      </div>
      <div v-if="error || summary?.limit_reason" role="alert" class="flex gap-2 rounded-lg bg-destructive/10 p-3 text-sm text-destructive"><AlertCircle class="mt-0.5 h-4 w-4 shrink-0" />{{ error || summary?.limit_reason }}</div>
      <Button v-if="retryPart && !busy && !checkingSelectionAccess" variant="outline" @click="refresh(retryPart)">{{ error ? 'Retry preview' : 'Recheck conversations' }}</Button>
      <div v-if="notice" role="status" class="flex gap-2 rounded-lg bg-emerald-500/10 p-3 text-sm"><CheckCircle2 class="mt-0.5 h-4 w-4 shrink-0 text-emerald-500" />{{ notice }}</div>
      <DialogFooter v-if="checkingSelectionAccess">
        <Button variant="outline" @click="open = false">Close</Button>
      </DialogFooter>
      <DialogFooter v-else class="items-center gap-2">
        <p v-if="busy" role="status" class="mr-auto flex items-center gap-2 text-sm text-muted-foreground"><Loader2 class="h-4 w-4 animate-spin" />{{ received ? 'Downloading complete archive…' : 'Preparing your complete archive…' }}</p>
        <Button v-if="busy" variant="outline" @click="cancelDownload()">Cancel export</Button>
        <template v-else><Button variant="outline" @click="open = false">Close</Button><Button :disabled="!canDownload" @click="download"><Download class="mr-2 h-4 w-4" />Download ZIP</Button></template>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
