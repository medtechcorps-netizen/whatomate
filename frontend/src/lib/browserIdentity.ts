import { clearLegacyWhatsAppReplyAttemptNamespace } from './legacyWhatsAppReplyAttempts'

export const SELECTED_ORGANIZATION_STORAGE_KEY = 'selected_organization_id'

let selectedOrganizationIdentityCleared = false
let selectionRevision = 0

export function organizationSelectionRevision() {
  return selectionRevision
}

export function readSelectedOrganizationId() {
  if (selectedOrganizationIdentityCleared) return null
  try {
    return localStorage.getItem(SELECTED_ORGANIZATION_STORAGE_KEY)
  } catch {
    return null
  }
}

export function setSelectedOrganizationId(organizationId: string) {
  if (organizationId !== readSelectedOrganizationId()) selectionRevision++
  try {
    localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, organizationId)
    if (localStorage.getItem(SELECTED_ORGANIZATION_STORAGE_KEY) === organizationId) {
      selectedOrganizationIdentityCleared = false
    }
  } catch {
    // Keep the in-memory suppression active; omitting an override is safer
    // than sending a request with an unverified tenant identifier.
  }
}

// This tab stops using the selected organization without touching the stored
// one (it belongs to a newer session in another tab).
export function suppressBrowserOrganizationIdentity() {
  selectionRevision++
  selectedOrganizationIdentityCleared = true
}

// This tab follows the browser's session again (it adopted it): it uses the
// stored selection again.
export function resumeBrowserOrganizationIdentity() {
  selectedOrganizationIdentityCleared = false
}

export function clearBrowserOrganizationIdentity() {
  selectionRevision++
  selectedOrganizationIdentityCleared = true
  try {
    localStorage.removeItem(SELECTED_ORGANIZATION_STORAGE_KEY)
  } catch {
    // A revoked storage backend must not block auth teardown.
  }
  try {
    if (localStorage.getItem(SELECTED_ORGANIZATION_STORAGE_KEY) !== null) {
      localStorage.setItem(SELECTED_ORGANIZATION_STORAGE_KEY, '')
    }
  } catch {
    // The in-memory suppression still prevents stale request headers.
  }
  clearLegacyWhatsAppReplyAttemptNamespace()
}
