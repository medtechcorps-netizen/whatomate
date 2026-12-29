<script setup lang="ts">
import { ref, computed, onBeforeUnmount, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { useRolesStore } from '@/stores/roles'
import { useAuthStore } from '@/stores/auth'
import type { Role } from '@/services/api'
import { organizationSelectionRevision, readSelectedOrganizationId } from '@/lib/browserIdentity'
import { currentTabSession } from '@/lib/tabSession'
import { toast } from 'vue-sonner'
import { getErrorMessage } from '@/lib/api-utils'
import { useUnsavedChangesGuard } from '@/composables/useUnsavedChangesGuard'
import DetailPageLayout from '@/components/shared/DetailPageLayout.vue'
import MetadataPanel from '@/components/shared/MetadataPanel.vue'
import AuditLogPanel from '@/components/shared/AuditLogPanel.vue'
import UnsavedChangesDialog from '@/components/shared/UnsavedChangesDialog.vue'
import PermissionMatrix from '@/components/roles/PermissionMatrix.vue'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { Switch } from '@/components/ui/switch'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Shield, Lock, Star, Save, Trash2, Loader2 } from 'lucide-vue-next'

const route = useRoute()
const router = useRouter()
const { t } = useI18n()
const rolesStore = useRolesStore()
const authStore = useAuthStore()

const roleId = computed(() => route.params.id as string)
const isNew = computed(() => roleId.value === 'new')
const role = ref<Role | null>(null)
const isLoading = ref(true)
const isNotFound = ref(false)
const isSaving = ref(false)
const hasChanges = ref(false)
const deleteDialogOpen = ref(false)

const { showLeaveDialog, confirmLeave, cancelLeave } = useUnsavedChangesGuard(hasChanges)

const isSuperAdmin = computed(() => authStore.user?.is_super_admin ?? false)
const canWrite = computed(() => authStore.hasPermission('roles', 'write'))
const canDelete = computed(() => authStore.hasPermission('roles', 'delete'))
const isSystem = computed(() => role.value?.is_system ?? false)

const form = ref({
  name: '',
  description: '',
  is_default: false,
  permissions: [] as string[],
})

const breadcrumbs = computed(() => [
  { label: t('nav.settings'), href: '/settings' },
  { label: t('nav.roles'), href: '/settings/roles' },
  { label: isNew.value ? t('roles.createRole') : (role.value?.name || '') },
])

// A missing or partial permission response must never become a request to clear a role.
const loaded = ref(false)
const initialId = roleId.value
const actor = authStore.user?.id
const organization = authStore.organizationId
const selected = readSelectedOrganizationId()
const selectionRevision = organizationSelectionRevision()
const session = currentTabSession()
let active = true
onBeforeUnmount(() => { active = false })

function sameEditor() {
  return active && roleId.value === initialId && actor === authStore.user?.id &&
    organization === authStore.organizationId && selected === readSelectedOrganizationId() &&
    selectionRevision === organizationSelectionRevision() && session !== null && session === currentTabSession()
}

const catalog = computed(() => {
  const rows = rolesStore.permissions
  if (!Array.isArray(rows) || !rows.length) return null
  const keys = new Set<string>()
  const ids = new Set<string>()
  for (const row of rows) {
    if (!row || typeof row.id !== 'string' || !row.id || ids.has(row.id) ||
      typeof row.resource !== 'string' || typeof row.action !== 'string' ||
      !/^[^:\s]+$/.test(row.resource) || !/^[^:\s]+$/.test(row.action) ||
      row.key !== row.resource + ':' + row.action || keys.has(row.key)) return null
    ids.add(row.id)
    keys.add(row.key)
  }
  return keys
})

function knownSelection(keys: unknown): keys is string[] {
  const valid = catalog.value
  return valid !== null && Array.isArray(keys) && new Set(keys).size === keys.length &&
    keys.every(key => typeof key === 'string' && valid.has(key))
}

function validRole(data: Role, id: string) {
  return !!data && !!id && data.id === id && typeof data.name === 'string' &&
    typeof data.description === 'string' && typeof data.is_system === 'boolean' &&
    typeof data.is_default === 'boolean' && knownSelection(data.permissions)
}

const ready = computed(() => loaded.value && knownSelection(form.value.permissions) &&
  (isNew.value || (!!role.value && validRole(role.value, roleId.value))))

const canEditForm = computed(() => ready.value && canWrite.value && (!isSystem.value || isSuperAdmin.value))

const clearingSystemRole = computed(() => isSystem.value && (role.value?.permissions.length ?? 0) > 0 &&
  form.value.permissions.length === 0)

function syncForm(data: Role) {
  role.value = data
  form.value = {
    name: data.name,
    description: data.description,
    is_default: data.is_default,
    permissions: [...data.permissions],
  }
  hasChanges.value = false
}

watch(form, () => {
  if (!role.value && !isNew.value) return
  hasChanges.value = true
}, { deep: true, flush: 'sync' })

function matchesSelection(data: Role, id: string, requested: string[]) {
  return validRole(data, id) && requested.length === data.permissions.length &&
    requested.every(key => data.permissions.includes(key))
}

function unconfirmed() {
  loaded.value = false
  toast.error(t('common.failedSave', { resource: t('roles.permissions') }))
}

async function save() {
  if (!sameEditor() || !ready.value || !canEditForm.value || isSaving.value || clearingSystemRole.value ||
    (!isNew.value && !hasChanges.value)) return
  if (!form.value.name.trim()) {
    toast.error(t('roles.roleNameRequired'))
    return
  }
  const payload = { ...form.value, permissions: [...form.value.permissions] }
  let checkingSave = false
  isSaving.value = true
  try {
    if (isNew.value) {
      const created = await rolesStore.createRole(payload)
      if (!sameEditor()) return
      if (!created || !matchesSelection(created, created.id, payload.permissions)) return unconfirmed()
      hasChanges.value = false
      toast.success(t('common.createdSuccess', { resource: t('resources.Role') }))
      router.replace(`/settings/roles/${created.id}`)
    } else {
      // Omit unchanged system grants, even when a legacy system role was loaded empty.
      // An intentional clear on a custom role still sends the complete empty array.
      const descriptionOnly = role.value?.is_system && matchesSelection(role.value, initialId, payload.permissions)
      const updated = await rolesStore.updateRole(initialId, descriptionOnly
        ? { description: payload.description }
        : payload)
      if (!sameEditor()) return
      checkingSave = true
      if (!matchesSelection(updated, initialId, payload.permissions)) return unconfirmed()
      const persisted = await rolesStore.fetchRole(initialId)
      if (!sameEditor()) return
      if (!matchesSelection(persisted, initialId, payload.permissions)) return unconfirmed()
      syncForm(persisted)
      toast.success(t('common.updatedSuccess', { resource: t('resources.Role') }))
    }
  } catch (e) {
    if (!sameEditor()) return
    if (checkingSave) return unconfirmed()
    toast.error(getErrorMessage(e, t('common.failedSave', { resource: t('resources.role') })))
  } finally {
    isSaving.value = false
  }
}

async function deleteRole() {
  if (!role.value) return
  try {
    await rolesStore.deleteRole(role.value.id)
    toast.success(t('common.deletedSuccess', { resource: t('resources.Role') }))
    router.push('/settings/roles')
  } catch (e) {
    toast.error(getErrorMessage(e, t('common.failedDelete', { resource: t('resources.role') })))
  }
  deleteDialogOpen.value = false
}

onMounted(async () => {
  let fetchingRole = false
  try {
    await rolesStore.fetchPermissions()
    if (!sameEditor() || !catalog.value) return
    if (!isNew.value) {
      fetchingRole = true
      const data = await rolesStore.fetchRole(initialId)
      if (!sameEditor() || !validRole(data, initialId)) return
      syncForm(data)
    }
    loaded.value = true
  } catch {
    // Never fall back to another editor's cached permission list after a failed load.
    if (sameEditor() && fetchingRole) isNotFound.value = true
  } finally {
    isLoading.value = false
  }
})
</script>

<template>
  <div class="h-full">
    <DetailPageLayout
      :title="isNew ? t('roles.createRole') : (role?.name || '')"
      :icon="Shield"
      icon-gradient="bg-gradient-to-br from-purple-500 to-indigo-600 shadow-purple-500/20"
      back-link="/settings/roles"
      :breadcrumbs="breadcrumbs"
      :is-loading="isLoading"
      :is-not-found="isNotFound"
      :not-found-title="$t('roles.notFound', 'Role not found')"
    >
      <template #actions>
        <div class="flex items-center gap-2">
          <Button v-if="canEditForm && (hasChanges || isNew)" size="sm" @click="save" :disabled="isSaving || clearingSystemRole">
            <Save class="h-4 w-4 mr-1" />
            {{ isSaving ? $t('common.saving', 'Saving...') : isNew ? $t('common.create') : $t('common.save') }}
          </Button>
          <Button
            v-if="canDelete && !isNew && !isSystem"
            variant="destructive"
            size="sm"
            @click="deleteDialogOpen = true"
          >
            <Trash2 class="h-4 w-4 mr-1" /> {{ $t('common.delete') }}
          </Button>
        </div>
      </template>

      <!-- Role Details Card -->
      <Card>
        <CardHeader class="pb-3">
          <div class="flex items-center justify-between">
            <CardTitle class="text-sm font-medium">{{ $t('teams.details', 'Details') }}</CardTitle>
            <div class="flex items-center gap-2">
              <Badge v-if="isSystem" variant="secondary">
                <Lock class="h-3 w-3 mr-1" />{{ $t('roles.system') }}
              </Badge>
              <Badge v-if="role?.is_default" variant="outline">
                <Star class="h-3 w-3 mr-1" />{{ $t('roles.default') }}
              </Badge>
            </div>
          </div>
        </CardHeader>
        <CardContent class="space-y-4">
          <p v-if="isSystem" class="text-xs text-muted-foreground">
            {{ isSuperAdmin ? $t('roles.superAdminCanEdit') : $t('roles.systemRoleViewOnly') }}
          </p>
          <div class="space-y-1.5">
            <Label class="text-xs">{{ $t('roles.name') }} <span class="text-destructive">*</span></Label>
            <Input v-model="form.name" :placeholder="$t('roles.namePlaceholder')" :disabled="!canEditForm || isSaving || isSystem" />
          </div>
          <div class="space-y-1.5">
            <Label class="text-xs">{{ $t('roles.description') }}</Label>
            <Textarea v-model="form.description" :placeholder="$t('roles.descriptionPlaceholder')" :rows="2" :disabled="!canEditForm || isSaving" />
          </div>
          <div v-if="!isSystem" class="flex items-center justify-between">
            <div class="space-y-0.5">
              <Label class="text-xs font-normal cursor-pointer">{{ $t('roles.defaultRole') }}</Label>
              <p class="text-[11px] text-muted-foreground">{{ $t('roles.defaultRoleDesc') }}</p>
            </div>
            <Switch :checked="form.is_default" @update:checked="form.is_default = $event" :disabled="!canEditForm || isSaving" />
          </div>
        </CardContent>
      </Card>

      <!-- Permissions Card -->
      <Card>
        <CardHeader class="pb-3">
          <div class="flex items-center justify-between">
            <CardTitle class="text-sm font-medium">{{ $t('roles.permissions') }}</CardTitle>
            <span class="text-xs text-muted-foreground">
              {{ form.permissions.length }} {{ $t('common.selected') || 'selected' }}
            </span>
          </div>
        </CardHeader>
        <CardContent>
          <p class="text-sm text-muted-foreground mb-3">{{ $t('roles.selectPermissions') }}</p>
          <p v-if="clearingSystemRole" role="alert" class="mb-3 text-sm text-destructive">
            {{ $t('roles.keepSystemPermission', 'Keep at least one permission for this system role. If you clear them all, database setup restores its default permissions.') }}
          </p>
          <div v-if="isLoading" class="text-center py-8 text-muted-foreground border rounded-lg">
            <Loader2 class="h-6 w-6 animate-spin mx-auto mb-2" />
            <p>{{ $t('roles.loadingPermissions') }}...</p>
          </div>
          <p v-else-if="!ready" role="alert" class="text-sm text-destructive">
            {{ $t('common.failedLoad', { resource: $t('roles.permissions') }) }}. {{ $t('common.loadErrorDescription') }}
          </p>
          <PermissionMatrix
            v-else
            :key="role?.id || 'new'"
            :permission-groups="rolesStore.permissionGroups"
            v-model:selected-permissions="form.permissions"
            :disabled="!canEditForm || isSaving"
          />
        </CardContent>
      </Card>

      <!-- Activity Log -->
      <AuditLogPanel
        v-if="role && !isNew"
        resource-type="role"
        :resource-id="role.id"
      />

      <!-- Sidebar -->
      <template v-if="!isNew" #sidebar>
        <MetadataPanel
          :created-at="role?.created_at"
          :updated-at="role?.updated_at"
        />
      </template>
    </DetailPageLayout>

    <!-- Delete Confirmation -->
    <AlertDialog v-model:open="deleteDialogOpen">
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{{ $t('roles.deleteRole') }}</AlertDialogTitle>
          <AlertDialogDescription>
            {{ $t('teams.deleteConfirm', 'Are you sure? This action cannot be undone.') }}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>{{ $t('common.cancel') }}</AlertDialogCancel>
          <AlertDialogAction @click="deleteRole">{{ $t('common.delete') }}</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>

    <UnsavedChangesDialog :open="showLeaveDialog" @stay="cancelLeave" @leave="confirmLeave" />
  </div>
</template>
