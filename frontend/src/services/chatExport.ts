import axios, { type AxiosRequestConfig } from 'axios'
import { api, getRequestHeaders } from '@/services/api'

export interface ChatExportFilters {
  search?: string
  tags?: string[]
  unread?: boolean
  assigned?: 'me' | 'unassigned' | ''
}

export interface ChatExportRequest extends ChatExportFilters {
  scope: 'selected' | 'filtered' | 'all'
  selected?: string[]
  account?: string
  from?: string
  until?: string
  after?: string
  request_id?: string
}

export interface ChatExportConversation {
  key: string
  contact_id: string
  name: string
  account: string
  channel: string
  messages: number
}

export interface ChatExportPreview {
  as_of: string
  conversations: number
  messages: number
  rows: ChatExportConversation[]
  accounts: { key: string; name: string; channel: string }[]
  next?: string
  can_download: boolean
  limit_reason?: string
  max_messages: number
  max_bytes: number
}

export interface ChatExportCapabilities {
  available: boolean
  native_inbox: boolean
  max_selected: number
}

function unwrap<T>(data: { data?: T } | T): T {
  return ((data as { data?: T }).data ?? data) as T
}

export function legacyExportAccount(name: string | null | undefined): string {
  return name ? `whatsapp:${Array.from(new TextEncoder().encode(name), byte => byte.toString(16).padStart(2, '0')).join('')}` : ''
}

export function exportDateBoundary(value: string, exclusiveEnd = false): string | undefined {
  if (!value) return undefined
  // Date controls are local calendar dates; the manifest records their exact
  // UTC boundaries so a selected local day never becomes a truncated UTC day.
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value)
  if (!match) throw new Error('Choose a valid date')
  const date = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]))
  if (date.getFullYear() !== Number(match[1]) || date.getMonth() !== Number(match[2]) - 1 || date.getDate() !== Number(match[3])) throw new Error('Choose a valid date')
  // A clock change can move this day's midnight to 01:00. The next day
  // needs its own midnight so that hour isn't carried into the export.
  if (exclusiveEnd) return new Date(date.getFullYear(), date.getMonth(), date.getDate() + 1).toISOString()
  return date.toISOString()
}

export async function chatExportError(error: unknown) {
  const failure = error as { code?: string; response?: { status?: number; data?: unknown } } | null
  const response = failure?.response
  const status = response?.status
  let value = response?.data
  if (value instanceof Blob && value.size < 65536) {
    try { value = JSON.parse(await value.text()) } catch { value = undefined }
  }
  const body = value as { message?: string; error?: { message?: string }; error_type?: unknown } | undefined
  return {
    message: body?.message || body?.error?.message || (error instanceof Error ? error.message : 'The export could not be completed. Please try again.'),
    retryable: status === 408 || status === 429 || (typeof status === 'number' && status >= 500 && status < 600)
      || (!response && ['ERR_NETWORK', 'ECONNABORTED', 'ETIMEDOUT'].includes(failure?.code ?? '')),
    accessUnavailable: status === 403
      && (body?.error_type === 'chat_export_denied' || body?.error_type === 'chat_export_unavailable'),
    scopeChanged: status === 409 && body?.error_type === 'chat_export_scope_changed',
  }
}

function ownedExportRequest(organizationID: string, signal: AbortSignal, isCurrent: () => boolean): AxiosRequestConfig {
  const transport = axios.getAdapter(api.defaults.adapter)
  return {
    signal,
    headers: { 'X-Organization-ID': organizationID },
    adapter: async config => {
      // Interceptors can delay the request and carry this adapter through a 401 replay.
      if (signal.aborted || !isCurrent()) throw new axios.CanceledError()
      return transport(config)
    },
  }
}

// Go writes a single disk in local-file order. Check every directory record
// without inflating transcripts or copying a large directory into memory.
async function checkExportEntries(blob: Blob, offset: number, end: number, count: number): Promise<boolean> {
  const headerSize = 46
  if (offset <= 0 || count < 1 || count * headerSize > end - offset) return false

  let cursor = offset
  let earliestLocalHeader = 0
  let pageStart = 0
  let page: DataView | undefined
  for (let n = 0; n < count; n++) {
    if (cursor + headerSize > end) return false
    if (!page || cursor + headerSize > pageStart + page.byteLength) {
      pageStart = cursor
      page = new DataView(await blob.slice(cursor, Math.min(end, cursor + 64 * 1024)).arrayBuffer())
    }
    const pos = cursor - pageStart
    if (page.getUint32(pos, true) !== 0x02014b50 || page.getUint16(pos + 34, true) !== 0) return false
    const nameLength = page.getUint16(pos + 28, true)
    const extraLength = page.getUint16(pos + 30, true)
    const commentLength = page.getUint16(pos + 32, true)
    const localOffset = page.getUint32(pos + 42, true)
    const compressedSize = page.getUint32(pos + 20, true)
    if (!nameLength || localOffset < earliestLocalHeader) return false
    // Each local header needs at least 30 bytes, its filename and the file data.
    earliestLocalHeader = localOffset + 30 + nameLength + compressedSize
    if (earliestLocalHeader > offset) return false
    cursor += headerSize + nameLength + extraLength + commentLength
  }
  return cursor === end
}

// Go's ZIP writer finishes every export with the central-directory end record.
// Check its byte range without loading or decompressing the transcripts.
async function hasCompleteExportDirectory(blob: Blob): Promise<boolean> {
  const endSize = 22
  const zip64EndSize = 56
  const locatorSize = 20
  const start = Math.max(0, blob.size - (0xffff + endSize + locatorSize + zip64EndSize))
  const tail = new DataView(await blob.slice(start).arrayBuffer())
  for (let end = tail.byteLength - endSize; end >= 0; end--) {
    if (tail.getUint32(end, true) !== 0x06054b50 ||
        tail.getUint16(end + 20, true) !== tail.byteLength - end - endSize) continue
    const entries = tail.getUint16(end + 10, true)
    if (entries === 0 || tail.getUint32(end + 4, true) !== 0 || entries !== tail.getUint16(end + 8, true)) continue
    const size = tail.getUint32(end + 12, true)
    const offset = tail.getUint32(end + 16, true)
    if (offset + size === start + end) return checkExportEntries(blob, offset, start + end, entries)

    // Go also uses ZIP64 when the number of files exceeds the 16-bit limit.
    const locator = end - locatorSize
    const wide = locator - zip64EndSize
    if (wide < 0 || tail.getUint32(locator, true) !== 0x07064b50 || tail.getUint32(wide, true) !== 0x06064b50) continue
    const wideOffset = BigInt(start + wide)
    const count64 = tail.getBigUint64(wide + 32, true)
    const size64 = tail.getBigUint64(wide + 40, true)
    const offset64 = tail.getBigUint64(wide + 48, true)
    if (tail.getUint32(locator + 4, true) !== 0 || tail.getUint32(locator + 16, true) !== 1 ||
        tail.getBigUint64(locator + 8, true) !== wideOffset || tail.getBigUint64(wide + 4, true) !== 44n ||
        tail.getBigUint64(wide + 16, true) !== 0n || tail.getBigUint64(wide + 24, true) !== count64 ||
        offset64 + size64 !== wideOffset) continue
    // The classic footer can contain either the actual values or ZIP64 sentinels.
    if ((entries !== 0xffff && BigInt(entries) !== count64) ||
        (size !== 0xffffffff && BigInt(size) !== size64) ||
        (offset !== 0xffffffff && BigInt(offset) !== offset64)) continue
    return checkExportEntries(blob, Number(offset64), start + wide, Number(count64))
  }
  return false
}

export const chatExportsService = {
  async capabilities(organizationID: string, signal: AbortSignal, isCurrent: () => boolean): Promise<ChatExportCapabilities> {
    return unwrap((await api.get('/chat-exports/capabilities', ownedExportRequest(organizationID, signal, isCurrent))).data)
  },
  async preview(request: ChatExportRequest, organizationID: string, signal: AbortSignal, isCurrent: () => boolean): Promise<ChatExportPreview> {
    return unwrap((await api.post('/chat-exports/preview', request, { ...ownedExportRequest(organizationID, signal, isCurrent), timeout: 35000 })).data)
  },
  async download(request: ChatExportRequest, organizationID: string, signal: AbortSignal, onProgress: (loaded: number) => void, isCurrent: () => boolean): Promise<Blob> {
    const response = await api.post('/chat-exports/download', request, {
      ...ownedExportRequest(organizationID, signal, isCurrent), timeout: 330000, responseType: 'blob',
      onDownloadProgress: event => onProgress(event.loaded),
    })
    const blob = response.data as Blob
    const partialRange = Object.keys(response.headers ?? {}).some(name => name.toLowerCase() === 'content-range')
    if (response.status !== 200 || partialRange ||
        !(blob instanceof Blob) || blob.type.split(';', 1)[0]?.trim() !== 'application/zip' ||
        !(await hasCompleteExportDirectory(blob))) {
      throw new Error('The server did not return a complete chat archive.')
    }
    return blob
  },
  async cancel(requestID: string, organizationID: string): Promise<{ cancelled: boolean; preparation_finished: boolean }> {
    // A workspace switch must cancel the captured owner's request, not a key
    // in the newly selected workspace. No refresh/replay is needed for cancel.
    const response = await fetch(`${api.defaults.baseURL}/chat-exports/${encodeURIComponent(requestID)}/cancel`, {
      method: 'POST', credentials: 'include', keepalive: true,
      headers: { ...getRequestHeaders({ csrf: true }), 'X-Organization-ID': organizationID, 'Content-Type': 'application/json' },
      body: '{}',
    })
    if (!response.ok) throw new Error('Download stopped, but cancellation of preparation could not be confirmed.')
    return unwrap(await response.json())
  },
}
