/** @vitest-environment happy-dom */

import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { defineComponent } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useRolesStore } from '@/stores/roles'
import RoleDetailView from './RoleDetailView.vue'

const api = vi.hoisted(() => ({
  list: vi.fn(), get: vi.fn(), put: vi.fn(), create: vi.fn(),
  success: vi.fn(), error: vi.fn(), session: 'session', id: 'staff', superAdmin: false,
}))

vi.mock('@/services/api', () => ({
  permissionsService: { list: api.list },
  rolesService: { get: api.get, update: api.put, create: api.create },
}))
vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({
    user: { id: 'operator', is_super_admin: api.superAdmin }, organizationId: 'org',
    hasPermission: (_resource: string, action: string) => action === 'write',
  }),
}))
vi.mock('@/lib/tabSession', () => ({ currentTabSession: () => api.session }))
vi.mock('@/lib/browserIdentity', () => ({
  readSelectedOrganizationId: () => 'org', organizationSelectionRevision: () => 1,
}))
vi.mock('vue-router', () => ({
  useRouter: () => ({ beforeEach: () => () => {} }),
  useRoute: () => ({ params: { id: api.id } }),
}))
vi.mock('vue-i18n', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-i18n')>()),
  useI18n: () => ({ t: (key: string) => key }),
}))
vi.mock('vue-sonner', () => ({ toast: { success: api.success, error: api.error } }))

const passthrough = defineComponent({ template: '<div><slot /></div>' })
const checkbox = defineComponent({
  inheritAttrs: false,
  props: { id: String, checked: Boolean, disabled: Boolean },
  emits: ['update:checked'],
  template: '<button :data-grant="id || \'group\'" :disabled="disabled" @click="$emit(\'update:checked\', !checked)" />',
})
const rows = ['read', 'export'].map(action => ({
  id: action, resource: 'chat', action, description: action, key: 'chat:' + action,
}))
const keys = rows.map(row => row.key)
const role = (permissions: string[] = keys) => ({
  id: 'staff', name: 'Staff', description: 'Team', is_default: true, is_system: false,
  permissions: [...permissions], user_count: 1, created_at: '', updated_at: '',
})
const response = (data: unknown) => ({ data: { data } })

let wrapper: ReturnType<typeof mount> | undefined

async function openEditor() {
  const pinia = createPinia()
  // A failed request must not activate the previous successful catalog.
  useRolesStore(pinia).permissions = [...rows]
  const view = mount(RoleDetailView, {
    global: {
      plugins: [pinia],
      mocks: { $t: (key: string, fallback?: unknown) => typeof fallback === 'string' ? fallback : key },
      stubs: {
        DetailPageLayout: defineComponent({
          props: { isLoading: Boolean, isNotFound: Boolean },
          template: '<main><slot name="actions" /><slot v-if="!isLoading && !isNotFound" /></main>',
        }),
        MetadataPanel: true, AuditLogPanel: true, AlertDialog: true, UnsavedChangesDialog: true,
        Accordion: passthrough, AccordionTrigger: passthrough, AccordionItem: passthrough,
        AccordionContent: passthrough, Checkbox: checkbox, Switch: true,
        Button: defineComponent({ template: '<button><slot /></button>' }),
      },
    },
  })
  wrapper = view
  await flushPromises()
  return view
}

type Editor = Awaited<ReturnType<typeof openEditor>>

function saveButton(view: Editor) {
  return view.findAll('button').find(button => button.text() === 'common.save')
}

async function clearAndSave(view: Editor) {
  await view.get('[data-grant="group"]').trigger('click')
  await saveButton(view)!.trigger('click')
  await flushPromises()
}

beforeEach(() => {
  vi.resetAllMocks()
  api.session = 'session'
  api.id = 'staff'
  api.superAdmin = false
  api.list.mockResolvedValue(response({ permissions: rows }))
  api.get.mockResolvedValue(response(role()))
  api.put.mockResolvedValue(response(role([])))
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
})

describe('Role editor permission replacement', () => {
  it('clears the final group with an explicit empty list and verifies persisted grants', async () => {
    const view = await openEditor()
    expect(api.put).not.toHaveBeenCalled()
    api.get.mockResolvedValueOnce(response(role([])))
    await clearAndSave(view)
    expect(api.put).toHaveBeenCalledTimes(1)
    expect(api.put).toHaveBeenCalledWith('staff', {
      name: 'Staff', description: 'Team', is_default: true, permissions: [],
    })
    expect(api.get).toHaveBeenCalledTimes(2)
    expect(api.success).toHaveBeenCalledTimes(1)
    expect(saveButton(view)).toBeUndefined()
  })

  it('blocks clearing a system role and allows saving once one grant is restored', async () => {
    api.superAdmin = true
    api.get.mockResolvedValueOnce(response({ ...role(), is_system: true }))
    const view = await openEditor()
    await view.get('[data-grant="group"]').trigger('click')
    expect(view.get('[role="alert"]').text()).toContain('restores its default permissions')
    expect(saveButton(view)!.attributes('disabled')).toBeDefined()
    await saveButton(view)!.trigger('click')
    expect(api.put).not.toHaveBeenCalled()
    expect(api.success).not.toHaveBeenCalled()

    const saved = response({ ...role(['chat:read']), is_system: true })
    api.put.mockResolvedValueOnce(saved)
    api.get.mockResolvedValueOnce(saved)
    await view.get('[data-grant="chat:read"]').trigger('click')
    expect(view.find('[role="alert"]').exists()).toBe(false)
    await saveButton(view)!.trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledTimes(1)
    expect(api.put).toHaveBeenCalledWith('staff', expect.objectContaining({ permissions: ['chat:read'] }))
    expect(api.success).toHaveBeenCalledTimes(1)
  })

  it('omits grants for a description edit on an already empty system role', async () => {
    api.superAdmin = true
    const original = { ...role([]), is_system: true }
    api.get.mockResolvedValueOnce(response(original))
    const view = await openEditor()
    const saved = response({ ...original, description: 'Updated' })
    api.put.mockResolvedValueOnce(saved)
    api.get.mockResolvedValueOnce(saved)
    await view.get('textarea').setValue('Updated')
    await saveButton(view)!.trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith('staff', { description: 'Updated' })
    expect(api.get).toHaveBeenCalledTimes(2)
    expect(api.success).toHaveBeenCalledTimes(1)
  })

  it('does not replace existing system permissions on a description edit', async () => {
    api.superAdmin = true
    const original = { ...role(), is_system: true }
    api.get.mockResolvedValueOnce(response(original))
    const view = await openEditor()
    const saved = response({ ...original, description: 'Updated' })
    api.put.mockResolvedValueOnce(saved)
    api.get.mockResolvedValueOnce(saved)
    await view.get('textarea').setValue('Updated')
    await saveButton(view)!.trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith('staff', { description: 'Updated' })
    expect(api.success).toHaveBeenCalledTimes(1)
  })

  it('keeps a system role read-only for workspace editors', async () => {
    api.get.mockResolvedValueOnce(response({ ...role(), is_system: true }))
    const view = await openEditor()
    expect(view.get('textarea').attributes('disabled')).toBeDefined()
    expect(view.get('[data-grant="group"]').attributes('disabled')).toBeDefined()
    expect(saveButton(view)).toBeUndefined()
    expect(api.put).not.toHaveBeenCalled()
  })

  it('retains read access when only Export is unchecked', async () => {
    const view = await openEditor()
    const read = response(role(['chat:read']))
    api.get.mockResolvedValueOnce(read)
    api.put.mockResolvedValueOnce(read)
    await view.get('[data-grant="chat:export"]').trigger('click')
    await saveButton(view)!.trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith('staff', expect.objectContaining({ permissions: ['chat:read'] }))
    expect(api.success).toHaveBeenCalledTimes(1)
  })

  it('accepts an explicit grant with a different response order', async () => {
    api.get.mockResolvedValueOnce(response(role(['chat:read'])))
    api.put.mockResolvedValueOnce(response(role([...keys].reverse())))
    const view = await openEditor()
    await view.get('[data-grant="chat:export"]').trigger('click')
    await saveButton(view)!.trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith('staff', expect.objectContaining({ permissions: keys }))
    expect(api.success).toHaveBeenCalledTimes(1)
  })

  it('refuses a successful response that retained the old grants', async () => {
    api.put.mockResolvedValueOnce(response(role()))
    const view = await openEditor()
    await clearAndSave(view)
    expect(api.error).toHaveBeenCalledTimes(1)
    expect(api.success).not.toHaveBeenCalled()
    expect(saveButton(view)).toBeUndefined()
  })

  it('refuses a mismatched independent role read after the empty response', async () => {
    const view = await openEditor()
    await clearAndSave(view)
    expect(api.get).toHaveBeenCalledTimes(2)
    expect(api.error).toHaveBeenCalledTimes(1)
    expect(api.success).not.toHaveBeenCalled()
  })

  it('refuses a failed independent read and requires a fresh load', async () => {
    const view = await openEditor()
    api.get.mockRejectedValueOnce(new Error('unavailable'))
    await clearAndSave(view)
    expect(api.error).toHaveBeenCalledTimes(1)
    expect(api.success).not.toHaveBeenCalled()
    expect(view.find('[data-grant]').exists()).toBe(false)
  })

  it('does not let a partial catalog turn hidden grants into a replacement', async () => {
    api.list.mockResolvedValueOnce(response({ permissions: rows.slice(0, 1) }))
    const view = await openEditor()
    expect(view.find('[role="alert"]').exists()).toBe(true)
    expect(view.find('[data-grant]').exists()).toBe(false)
    expect(saveButton(view)).toBeUndefined()
    expect(api.put).not.toHaveBeenCalled()
  })

  it('rejects duplicate catalog keys before opening the editor', async () => {
    api.list.mockResolvedValueOnce(response({ permissions: [...rows, { ...rows[0], id: 'second' }] }))
    const view = await openEditor()
    expect(view.find('[data-grant]').exists()).toBe(false)
    expect(api.get).not.toHaveBeenCalled()
    expect(api.put).not.toHaveBeenCalled()
  })

  it('does not reuse a previous catalog after a failed request', async () => {
    api.list.mockRejectedValueOnce(new Error('unavailable'))
    const view = await openEditor()
    expect(view.find('[role="alert"]').exists()).toBe(true)
    expect(api.get).not.toHaveBeenCalled()
    expect(api.put).not.toHaveBeenCalled()
  })

  it('treats a missing grant list differently from an empty array', async () => {
    api.get.mockResolvedValueOnce(response({ ...role(), permissions: null }))
    const view = await openEditor()
    expect(view.find('[role="alert"]').exists()).toBe(true)
    expect(view.find('[data-grant]').exists()).toBe(false)
    expect(api.put).not.toHaveBeenCalled()
  })

  it('will not clear a role after the acting session changes', async () => {
    const view = await openEditor()
    api.session = 'replacement'
    await clearAndSave(view)
    expect(api.put).not.toHaveBeenCalled()
    expect(api.success).not.toHaveBeenCalled()
  })

  it('never enables creation with a broken catalog', async () => {
    api.id = 'new'
    api.list.mockResolvedValueOnce(response({ permissions: [] }))
    const view = await openEditor()
    expect(view.find('[role="alert"]').exists()).toBe(true)
    expect(view.findAll('button').some(button => button.text() === 'common.create')).toBe(false)
    expect(api.create).not.toHaveBeenCalled()
  })
})
