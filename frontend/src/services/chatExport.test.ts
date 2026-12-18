/** @vitest-environment happy-dom */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { chatExportsService, chatExportError, exportDateBoundary, legacyExportAccount } from './chatExport'

const mocks = vi.hoisted(() => ({ post: vi.fn(), get: vi.fn(), headers: vi.fn() }))
vi.mock('@/services/api', () => ({ api: { post: mocks.post, get: mocks.get, defaults: { baseURL: '/api', adapter: vi.fn() } }, getRequestHeaders: mocks.headers }))

beforeEach(() => { vi.clearAllMocks(); vi.unstubAllGlobals(); mocks.headers.mockReturnValue({ 'X-CSRF-Token': 'synthetic' }) })

describe('chat export transport', () => {
  it('preserves Unicode account names and complete local date boundaries', () => {
    expect(legacyExportAccount('医院')).toBe('whatsapp:e58cbbe999a2')
    expect(legacyExportAccount('医'.repeat(40))).toBe('whatsapp:' + 'e58cbb'.repeat(40))
    expect(legacyExportAccount(null)).toBe('')
    expect(exportDateBoundary('2024-02-29')).toBe(new Date(2024, 1, 29).toISOString())
    expect(exportDateBoundary('2024-02-29', true)).toBe(new Date(2024, 2, 1).toISOString())
    expect(() => exportDateBoundary('2025-02-29')).toThrow('valid date')
  })

  it('ends a day that skips midnight at the start of the following local day', () => {
    vi.stubEnv('TZ', 'America/Santiago')
    try {
      expect(exportDateBoundary('2024-09-07', true)).toBe('2024-09-08T04:00:00.000Z')
      expect(exportDateBoundary('2024-09-08')).toBe('2024-09-08T04:00:00.000Z')
      expect(exportDateBoundary('2024-09-08', true)).toBe('2024-09-09T03:00:00.000Z')
    } finally {
      vi.unstubAllEnvs()
    }
  })

  // A stored ZIP with manifest.json and messages.jsonl, generated with Python's zipfile.
  const completeBytes = Uint8Array.from(atob('UEsDBBQAAAAAAAAAIVwotzZgEQAAABEAAAANAAAAbWFuaWZlc3QuanNvbnsiY29tcGxldGUiOnRydWV9UEsDBBQAAAAAAAAAIVwAAAAAAAAAAAAAAAAOAAAAbWVzc2FnZXMuanNvbmxQSwECFAAUAAAAAAAAACFcKLc2YBEAAAARAAAADQAAAAAAAAAAAAAAgAEAAAAAbWFuaWZlc3QuanNvblBLAQIUABQAAAAAAAAAIVwAAAAAAAAAAAAAAAAOAAAAAAAAAAAAAACAATwAAABtZXNzYWdlcy5qc29ubFBLBQYAAAAAAgACAHcAAABoAAAAAAA='), c => c.charCodeAt(0))
  const complete = new Blob([completeBytes], { type: 'application/zip' })
  const requestArchive = () => chatExportsService.download({ scope: 'all' }, 'org', new AbortController().signal, vi.fn(), () => true)

  it.each([
    { label: 'partial HTTP response', status: 206, archive: complete, headers: {} },
    { label: 'Content-Range on a successful response', status: 200, archive: complete, headers: { 'Content-Range': 'bytes 0-14/40' } },
    { label: 'empty ZIP body', status: 200, archive: complete.slice(0, 0, complete.type), headers: {} },
    { label: 'truncated final byte', status: 200, archive: complete.slice(0, -1, complete.type), headers: {} },
    { label: 'missing file bytes', status: 200, archive: new Blob([complete.slice(1)], { type: complete.type }), headers: {} },
  ])('reports a $label without returning a downloadable archive', async ({ status, archive, headers }) => {
    mocks.post.mockResolvedValue({ status, headers, data: archive })
    await expect(requestArchive()).rejects.toThrow('complete chat archive')
  })

  it('rejects an unreadable ZIP directory even with a complete end record', async () => {
    const bytes = completeBytes.slice()
    const offset = new DataView(bytes.buffer).getUint32(bytes.length - 6, true)
    expect(bytes[offset]).toBe(0x50)
    bytes[offset] = 0 // Damage the first directory entry without changing the size or footer.
    const data = new Blob([bytes], { type: 'application/zip' })
    mocks.post.mockResolvedValue({ status: 200, headers: {}, data })
    await expect(requestArchive()).rejects.toThrow('complete chat archive')
  })

  it('returns an intact ZIP unchanged for download', async () => {
    mocks.post.mockResolvedValue({ status: 200, headers: {}, data: complete })
    expect(await requestArchive()).toBe(complete)
  })

  it('accepts the complete ZIP64 directory used for large file counts', async () => {
    // The same entries, re-created with zipfile's ZIP64 count threshold set to zero.
    const trailer = Uint8Array.from(atob('UEsGBiwAAAAAAAAALQAtAAAAAAAAAAAAAgAAAAAAAAACAAAAAAAAAHcAAAAAAAAAaAAAAAAAAABQSwYHAAAAAN8AAAAAAAAAAQAAAFBLBQYAAAAAAgACAHcAAABoAAAADABzdGFmZiBleHBvcnQ='), c => c.charCodeAt(0))
    const archive = new Blob([completeBytes.slice(0, -22), trailer], { type: 'application/zip' })
    mocks.post.mockResolvedValue({ status: 200, headers: {}, data: archive })
    expect(await requestArchive()).toBe(archive)
  })

  it('never treats a JSON error body as a completed archive', async () => {
    mocks.post.mockResolvedValue({ data: new Blob(['{"message":"denied"}'], { type: 'application/json' }) })
    await expect(chatExportsService.download({ scope: 'all' }, 'original-org', new AbortController().signal, vi.fn(), () => true)).rejects.toThrow('complete chat archive')
    expect(mocks.post).toHaveBeenCalledWith('/chat-exports/download', { scope: 'all' }, expect.objectContaining({ headers: { 'X-Organization-ID': 'original-org' } }))
    expect(await chatExportError({ response: { data: new Blob(['{"error":{"message":"Permission changed"}}'], { type: 'application/json' }) } })).toEqual({
      message: 'Permission changed', retryable: false, accessUnavailable: false, scopeChanged: false,
    })
  })

  it.each([
    [{ response: { status: 408 } }, true],
    [{ response: { status: 429 } }, true],
    [{ response: { status: 503 } }, true],
    [{ code: 'ERR_NETWORK' }, true],
    [{ code: 'ECONNABORTED' }, true],
    [{ code: 'ETIMEDOUT' }, true],
    [{ code: 'ERR_CANCELED' }, false],
    [{ response: { status: 403, data: { error_type: 'chat_export_denied' } } }, false],
    [{ response: { status: 409 } }, false],
    [new Error('Choose a valid date'), false],
  ] as const)('classifies a preview failure %j', async (error, expected) => {
    expect((await chatExportError(error)).retryable).toBe(expected)
  })

  it('cancels the captured organization and distinguishes delivery already started', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ data: { cancelled: false, preparation_finished: true } }) })
    vi.stubGlobal('fetch', fetchMock)
    expect(await chatExportsService.cancel('request-id', 'original-org')).toEqual({ cancelled: false, preparation_finished: true })
    expect(fetchMock).toHaveBeenCalledWith('/api/chat-exports/request-id/cancel', expect.objectContaining({ method: 'POST', keepalive: true, headers: expect.objectContaining({ 'X-Organization-ID': 'original-org', 'X-CSRF-Token': 'synthetic' }) }))
  })
})
