import { api, getReplyContextMediaBlob } from '@/services/api'
import type { ContactIdentityReviewEffectiveState } from '@/services/api'
import { unwrapListResponse } from '@/lib/api-utils'
import axios, { type AxiosRequestConfig, type AxiosResponse } from 'axios'

const PRODUCT_PAGE_LIMIT = 100
const PRODUCT_MAX_PAGES = 200

type APIEnvelope<T> = {
  data: T
}

function listTotal(response: AxiosResponse): number | null {
  const payload = response.data?.data ?? response.data
  return typeof payload?.total === 'number' ? payload.total : null
}

async function fetchAllPages<T>(
  key: string,
  request: (page: number, limit: number) => Promise<AxiosResponse>,
): Promise<T[]> {
  const collected: T[] = []
  for (let page = 1; page <= PRODUCT_MAX_PAGES; page += 1) {
    const response = await request(page, PRODUCT_PAGE_LIMIT)
    const items = unwrapListResponse<T>(response, key)
    collected.push(...items)
    const total = listTotal(response)
    if (items.length < PRODUCT_PAGE_LIMIT || (total !== null && collected.length >= total)) {
      return collected
    }
  }
  throw new Error(`Too many ${key} records to load safely`)
}

export type Money = {
  amount_minor: number
  currency: string
}

export type BillingInterval = 'one_time' | 'month' | 'year'

export interface PlanPriceSummary {
  id: string
  code: string
  currency: string
  unit_amount_minor: number
  setup_amount_minor: number
  interval: BillingInterval
  interval_count: number
  tax_behavior: string
  assignable?: boolean
}

export interface PlanSummary {
  id: string
  code: string
  name: string
  description?: string
  vertical: string
  status: 'draft' | 'active' | 'archived'
  trial_days: number
  is_public: boolean
  entitlements: Record<string, unknown>
  prices: PlanPriceSummary[]
}

export interface SubscriptionSummary {
  id?: string
  plan_id?: string
  plan_price_id?: string
  plan_code: string
  plan_name?: string
  status: string
  provider: string
  trial_ends_at?: string
  current_period_start?: string
  current_period_end?: string
  grace_until?: string
  cancel_at_period_end?: boolean
  cancel_at?: string
}

export interface SetOrganizationSubscriptionRequest {
  plan_id?: string
  plan_code?: string
  plan_price_id?: string
  price_code?: string
  status: 'active' | 'trialing'
  trial_days?: number
  manual_reference: string
}

export interface EnableThreadsPublicEngagementRequest {
  reason: string
}

export interface EnableThreadsPublicEngagementResponse {
  organization_id: string
  entitlement_key: 'threads.public_engagement.enabled'
  override_id: string
  source: 'support'
  starts_at: string
  created: boolean
  effective_enabled: boolean
  plan_code: string
  subscription_status: string
}

export interface RevokeThreadsPublicEngagementSupportRequest {
  override_id: string
  reason: string
}

export interface ThreadsPublicEngagementSupportStatusResponse {
  organization_id: string
  entitlement_key: 'threads.public_engagement.enabled'
  active: boolean
  override_id?: string
  source?: 'support'
  starts_at?: string
}

export interface RevokeThreadsPublicEngagementSupportResponse {
  organization_id: string
  entitlement_key: 'threads.public_engagement.enabled'
  override_id: string
  source: 'support'
  revoked_at: string
  revoked: boolean
  effective_enabled: boolean
}

export interface OnboardingStep {
  key: string
  label: string
  description: string
  completed: boolean
  inferred: boolean
  action_path?: string
}

export interface OnboardingSummary {
  id?: string
  vertical: string
  status: string
  provisioning_state: string
  current_step?: string
  progress_percent: number
  steps: OnboardingStep[]
  profile: Record<string, unknown>
}

export interface WorkspaceTemplateSummary {
  key: string
  name: string
  vertical: 'clinic' | 'pharmacy' | 'wellness' | 'general'
  description: string
  version: number
  highlights: string[]
}

export interface RetentionPolicy {
  id: string
  data_category: string
  retention_days: number
  grace_period_days?: number
  action: 'delete' | 'anonymize' | 'archive' | 'review'
  legal_basis?: string
  is_enabled: boolean
}

export interface PrivacyRequest {
  id: string
  request_number?: string
  contact_id?: string
  request_type: 'access' | 'portability' | 'correction' | 'restriction' | 'erasure'
  status: string
  verification_status?: string
  due_at?: string
  assigned_user_id?: string
  resolution?: string
  created_at: string
}

export interface SupportCase {
  id: string
  case_number?: string
  title: string
  description: string
  severity: 'low' | 'normal' | 'high' | 'critical'
  category?: string
  status:
    | 'open'
    | 'investigating'
    | 'waiting'
    | 'waiting_customer'
    | 'waiting_internal'
    | 'resolved'
    | 'closed'
  assigned_user_id?: string
  resolution?: string
  created_at: string
  updated_at: string
}

export interface TenantHealth {
  status: 'healthy' | 'attention' | 'degraded'
  checks: Array<{
    key: string
    label: string
    status: 'pass' | 'warn' | 'fail' | 'not_configured'
    detail: string
  }>
  checked_at: string
}

export interface PipelineStage {
  id: string
  pipeline_id: string
  name: string
  color: string
  display_order: number
  kind: 'open' | 'won' | 'lost'
  probability: number
  sla_hours: number
  is_active: boolean
  version: number
}

export interface Pipeline {
  id: string
  name: string
  description?: string
  is_default: boolean
  is_active: boolean
  display_order?: number
  version?: number
  stages: PipelineStage[]
}

export interface CRMLead {
  id: string
  contact_id: string
  pipeline_id: string
  stage_id: string
  title: string
  status: 'open' | 'won' | 'lost' | 'archived'
  owner_user_id?: string
  source?: string
  source_reference?: string
  value_minor: number
  currency: string
  next_action_at?: string
  expected_close_date?: string
  last_activity_at?: string
  won_at?: string
  lost_at?: string
  lost_reason?: string
  metadata?: Record<string, unknown>
  idempotency_key?: string
  version: number
  created_at?: string
  updated_at?: string
  contact?: {
    id: string
    profile_name?: string
    phone_number?: string
  }
  pipeline?: {
    id: string
    name: string
  }
  stage?: {
    id: string
    name: string
    color?: string
    kind?: 'open' | 'won' | 'lost'
  }
  owner?: {
    id: string
    name?: string
    full_name?: string
  }
}

export interface FollowUpTask {
  id: string
  contact_id?: string
  lead_id?: string
  booking_id?: string
  title: string
  description?: string
  status: 'open' | 'in_progress' | 'completed' | 'cancelled'
  priority: 'low' | 'normal' | 'high' | 'urgent'
  owner_user_id?: string
  due_at?: string
  remind_at?: string
  completed_at?: string
  source?: string
  metadata?: Record<string, unknown>
  idempotency_key?: string
  version: number
  // GET /api/tasks preloads a contact reference and the full linked lead
  // (FollowUpTaskResponse in internal/handlers/product_crm.go); only the
  // fields the UI reads are typed here.
  contact?: {
    id: string
    profile_name?: string
    phone_number?: string
  }
  lead?: {
    id: string
    title?: string
    pipeline_id?: string
    stage_id?: string
    status?: string
  }
}

export interface BookingService {
  id: string
  name: string
  description?: string
  kind: 'appointment' | 'class'
  duration_minutes: number
  buffer_before_minutes?: number
  buffer_after_minutes?: number
  default_capacity: number
  price_minor: number
  currency: string
  is_active: boolean
  reminder_policy?: Record<string, unknown>
  metadata?: Record<string, unknown>
  resource_ids?: string[]
  version: number
}

export interface BookingResource {
  id: string
  user_id?: string
  name: string
  kind: 'practitioner' | 'room' | 'equipment' | 'instructor' | 'staff'
  timezone: string
  location?: string
  is_active: boolean
  metadata?: Record<string, unknown>
  version: number
}

export interface AvailabilityRule {
  id: string
  resource_id: string
  weekday: number
  start_local_time: string
  end_local_time: string
  effective_from?: string
  effective_until?: string
  effective_from_date?: string
  effective_until_date?: string
  is_active: boolean
  version: number
}

export interface AvailabilityRuleInput {
  weekday: number
  start_local_time: string
  end_local_time: string
  effective_from?: string | null
  effective_until?: string | null
  is_active: boolean
}

export interface ResourceTimeOff {
  id: string
  resource_id: string
  starts_at: string
  ends_at: string
  reason?: string
  version: number
}

export interface ResourceTimeOffInput {
  starts_at: string
  ends_at: string
  reason?: string
}

export interface BookingEvent {
  id: string
  service_id: string
  resource_id: string
  starts_at: string
  ends_at: string
  capacity: number
  booked_quantity?: number
  status: 'scheduled' | 'completed' | 'cancelled'
  location?: string
  service?: BookingService
  resource?: BookingResource
  version: number
}

export interface BookingAvailabilitySlot extends BookingEvent {
  remaining_capacity: number
  timezone: string
  local_starts_at: string
  local_ends_at: string
}

export interface BookingAvailabilityParams {
  service_id?: string
  resource_id?: string
  from?: string
  to?: string
  page?: number
  limit?: number
}

export interface CreateBookingInput {
  contact_id: string
  quantity: number
  status: 'reserved'
  source: 'agent'
  allow_waitlist: false
  idempotency_key: string
  notes?: string
}

export interface Booking {
  id: string
  event_id: string
  contact_id: string
  status: 'reserved' | 'confirmed' | 'waitlisted' | 'checked_in' | 'completed' | 'no_show' | 'cancelled'
  quantity: number
  source: string
  notes?: string
  contact_package_id?: string
  idempotency_key?: string
  allow_waitlist?: boolean
  created_at: string
  version: number
  contact?: {
    id: string
    profile_name?: string
    phone_number?: string
  }
  event?: BookingEvent
}

export interface PackageDefinition {
  id: string
  name: string
  description?: string
  price_minor: number
  currency: string
  validity_days: number
  is_active: boolean
  version: number
  metadata?: Record<string, unknown>
  entitlements?: Array<{
    id?: string
    booking_service_id: string
    credits: number
    is_unlimited: boolean
  }>
}

export interface ContactPackage {
  id: string
  contact_id: string
  package_definition_id: string
  invoice_id?: string
  status: 'pending' | 'active' | 'exhausted' | 'expired' | 'cancelled' | 'refunded'
  starts_at?: string
  expires_at?: string
  purchase_amount_minor: number
  currency: string
  source?: string
  version: number
  contact?: {
    id: string
    profile_name?: string
    phone_number?: string
  }
  package_definition?: PackageDefinition
  balances?: Array<{
    id: string
    granted: number
    reserved: number
    consumed: number
    available: number
    version: number
  }>
}

export interface CommerceInvoice {
  id: string
  contact_id: string
  invoice_number: string
  idempotency_key?: string
  status: string
  currency: string
  total_minor: number
  paid_minor: number
  due_minor: number
  issued_at?: string
  due_at?: string
  paid_at?: string
  version: number
  metadata?: Record<string, unknown>
  lines?: Array<{
    description?: string
    quantity?: number
    unit_amount_minor?: number
  }>
}

export interface CustomerWorkspaceContact {
  id: string
  phone_number: string
  name?: string
  profile_name?: string
  avatar_url?: string
  status?: string
  tags?: string[]
  metadata?: Record<string, unknown>
  assigned_user_id?: string
  marketing_opt_out?: boolean
  // Display-name provenance, as on Contact.
  name_source?: 'manual' | 'wa_business' | 'wa_profile'
  wa_profile_name?: string
  wa_business_saved_name?: string
  wa_business_saved_name_removed?: boolean
  identity_review_ai_state: ContactIdentityReviewEffectiveState
  created_at?: string
  updated_at?: string
}

export interface CustomerIdentity {
  id: string
  channel: ChannelType | string
  display_name?: string
  address?: string
  normalized_address?: string
  verified?: boolean
  is_verified?: boolean
  first_seen_at?: string
  last_seen_at?: string
}

export interface CustomerWorkspacePayment {
  id: string
  invoice_id?: string
  type: string
  status: string
  amount_minor: number
  currency: string
  occurred_at: string
}

export interface CustomerTimelineEvent {
  id: string
  type?: string
  event_type?: string
  category: string
  title: string
  summary?: string
  occurred_at: string
  source_type?: string
  source_id?: string
  source_object_type?: string
  source_object_id?: string
  actor?: {
    id: string
    name: string
  }
  actor_type?: string
  actor_user_id?: string
  metadata?: Record<string, unknown>
}

export interface CustomerWorkspaceCapabilities {
  crm: boolean
  tasks: boolean
  bookings: boolean
  packages: boolean
  payments: boolean
  copilot: boolean
  merge: boolean
}

export interface CustomerWorkspace {
  contact: CustomerWorkspaceContact
  contact_ids?: string[]
  capabilities?: Partial<CustomerWorkspaceCapabilities>
  permissions?: {
    crm?: boolean
    tasks?: boolean
    bookings?: boolean
    commerce?: boolean
    packages?: boolean
    payments?: boolean
    copilot?: boolean
  }
  identities?: CustomerIdentity[]
  journeys?: CRMLead[]
  tasks?: FollowUpTask[]
  bookings?: Booking[]
  packages?: ContactPackage[]
  invoices?: CommerceInvoice[]
  payments?: CustomerWorkspacePayment[]
  summary?: {
    open_journeys?: number
    journey_count?: number
    pipeline_value?: Money[]
    overdue_tasks?: number
    open_task_count?: number
    next_booking?: Booking
    booking_count?: number
    active_packages?: number
    active_package_count?: number
    available_credits?: number
    package_expiring_soon?: number
    outstanding?: Money[]
    collected?: Money[]
    outstanding_minor?: number
    lifetime_value_minor?: number
    currency?: string
    last_activity_at?: string
  }
  timeline?: CustomerTimelineEvent[]
}

export interface CommerceSummary {
  active_packages: number
  packages_visible: boolean
  outstanding: Array<{ currency: string; amount_minor: number }>
  collected_charges: Array<{ currency: string; amount_minor: number }>
}

export interface CopilotRun {
  id: string
  contact_id?: string
  task_type: 'reply' | 'summary' | 'qualify' | 'extract_actions'
  status: string
  result_text?: string
  structured_result?: Record<string, unknown>
  source_names?: string[]
  safety_warnings?: string[]
  created_at: string
}

export type ChannelType = 'whatsapp' | 'instagram' | 'messenger' | 'threads' | 'email' | 'webchat' | 'tiktok'

export interface ChannelAccount {
  id: string
  organization_id: string
  channel: ChannelType
  provider: string
  name: string
  external_account_id?: string
  status: 'pending' | 'active' | 'degraded' | 'suspended' | 'disconnected'
  capabilities: Record<string, boolean>
  config: Record<string, unknown>
  has_credentials: boolean
  meta_subscription_reconciliation_required: boolean
  meta_subscription_reconciliation_desired_state?: 'subscribed' | 'unsubscribed'
  token_expires_at?: string
  last_health_check_at?: string
  last_inbound_at?: string
  last_outbound_at?: string
  last_error_at?: string
  last_error?: string
  outbox_pending: number
  outbox_failed: number
}

export interface InboxConversation {
  id: string
  organization_id: string
  channel_account_id: string
  contact_id: string
  channel: ChannelType
  external_conversation_id: string
  subject?: string
  status: string
  last_message_preview?: string
  last_message_at?: string
  service_window_ends_at?: string
  unread_count: number
  ai_paused: boolean
  ai_pause_reason?: string
  identity_review_ai_state: ContactIdentityReviewEffectiveState
  assigned_user_id?: string
  metadata?: Record<string, unknown>
  contact?: {
    id: string
    profile_name?: string
    phone_number?: string
  }
  contact_identity?: {
    display_name?: string
    external_id?: string
    address?: string
    normalized_address?: string
  }
}

export interface InboxAttentionSummary {
  unread_conversations: number
  as_of: string
}

export const productService = {
  plans: () => api.get<APIEnvelope<{ plans: PlanSummary[] }>>('/product/plans'),
  subscription: () => api.get<APIEnvelope<SubscriptionSummary>>('/product/subscription'),
  entitlements: () => api.get('/product/entitlements'),
}

export const organizationSubscriptionService = {
  plans: (organizationId: string) =>
    api.get<APIEnvelope<{ plans: PlanSummary[] }>>(
      `/admin/organizations/${encodeURIComponent(organizationId)}/product/plans`,
    ),
  get: (organizationId: string) =>
    api.get<APIEnvelope<SubscriptionSummary>>(
      `/admin/organizations/${encodeURIComponent(organizationId)}/subscription`,
    ),
  set: (organizationId: string, data: SetOrganizationSubscriptionRequest) =>
    api.put<APIEnvelope<SubscriptionSummary>>(
      `/admin/organizations/${encodeURIComponent(organizationId)}/subscription`,
      data,
    ),
}

export const organizationEntitlementSupportService = {
  getThreadsPublicEngagementSupportStatus: (organizationId: string) =>
    api.get<APIEnvelope<ThreadsPublicEngagementSupportStatusResponse>>(
      `/admin/organizations/${encodeURIComponent(organizationId)}/entitlements/threads-public-engagement/support-status`,
    ),
  enableThreadsPublicEngagement: (organizationId: string, data: EnableThreadsPublicEngagementRequest) =>
    api.post<APIEnvelope<EnableThreadsPublicEngagementResponse>>(
      `/admin/organizations/${encodeURIComponent(organizationId)}/entitlements/threads-public-engagement/enable`,
      data,
    ),
  revokeThreadsPublicEngagementSupport: (
    organizationId: string,
    data: RevokeThreadsPublicEngagementSupportRequest,
  ) =>
    api.post<APIEnvelope<RevokeThreadsPublicEngagementSupportResponse>>(
      `/admin/organizations/${encodeURIComponent(organizationId)}/entitlements/threads-public-engagement/revoke-support`,
      data,
    ),
}

export const onboardingService = {
  get: () => api.get('/onboarding'),
  updateProfile: (profile: Record<string, unknown>) => api.put('/onboarding/profile', { profile }),
  completeStep: (key: string) => api.post(`/onboarding/steps/${encodeURIComponent(key)}/complete`),
  templates: () => api.get('/workspace-templates'),
  applyTemplate: (key: string) => api.post(`/workspace-templates/${encodeURIComponent(key)}/apply`),
}

export const privacyService = {
  settings: () => api.get('/privacy/settings'),
  updateSettings: (data: Record<string, unknown>) => api.put('/privacy/settings', data),
  consents: (params?: Record<string, string | number | boolean>) => api.get('/privacy/consents', { params }),
  recordConsent: (data: Record<string, unknown>) => api.post('/privacy/consents', data),
  requests: (params?: Record<string, string | number>) => api.get('/privacy/requests', { params }),
  allRequests: (params?: Record<string, string | number>) =>
    fetchAllPages<PrivacyRequest>('requests', (page, limit) =>
      api.get('/privacy/requests', { params: { ...params, page, limit } }),
    ),
  createRequest: (data: Record<string, unknown>) => api.post('/privacy/requests', data),
  updateRequest: (id: string, data: Record<string, unknown>) => api.put(`/privacy/requests/${id}`, data),
}

export const supportService = {
  summary: () => api.get('/trust/summary'),
  health: () => api.get('/support/health'),
  cases: (params?: Record<string, string | number>) => api.get('/support/cases', { params }),
  allCases: (params?: Record<string, string | number>) =>
    fetchAllPages<SupportCase>('cases', (page, limit) =>
      api.get('/support/cases', { params: { ...params, page, limit } }),
    ),
  createCase: (data: Pick<SupportCase, 'title' | 'description' | 'severity'>) =>
    api.post('/support/cases', data),
  updateCase: (id: string, data: Partial<SupportCase>) => api.put(`/support/cases/${id}`, data),
  recovery: () => api.get('/support/recovery'),
}

export const crmService = {
  pipelines: () => api.get('/crm/pipelines'),
  createPipeline: (data: Partial<Pipeline>) => api.post('/crm/pipelines', data),
  createPipelineStage: (pipelineId: string, data: Partial<PipelineStage>) =>
    api.post(`/crm/pipelines/${pipelineId}/stages`, data),
  updatePipelineStage: (pipelineId: string, stageId: string, data: Partial<PipelineStage>) =>
    api.put(`/crm/pipelines/${pipelineId}/stages/${stageId}`, data),
  deletePipelineStage: (pipelineId: string, stageId: string) =>
    api.delete(`/crm/pipelines/${pipelineId}/stages/${stageId}`),
  leads: (params?: Record<string, string | number | boolean>) => api.get('/crm/leads', { params }),
  allLeads: (params?: Record<string, string | number | boolean>) =>
    fetchAllPages<CRMLead>('leads', (page, limit) =>
      api.get('/crm/leads', { params: { ...params, page, limit } }),
    ),
  createLead: (data: Partial<CRMLead>) => api.post('/crm/leads', data),
  updateLead: (
    id: string,
    data: Partial<CRMLead> & {
      version: number
      clear_next_action_at?: boolean
      clear_expected_close_date?: boolean
    },
  ) => api.put(`/crm/leads/${id}`, data),
  moveLead: (id: string, stageId: string, version: number, reason?: string) =>
    api.put(
      `/crm/leads/${id}/move`,
      typeof reason === 'string' && reason.trim()
        ? { stage_id: stageId, version, reason }
        : { stage_id: stageId, version },
    ),
  archiveLead: (
    id: string,
    data: {
      version: number
      reason?: string
      idempotency_key?: string
      metadata?: Record<string, unknown>
    },
  ) => api.put(`/crm/leads/${id}/archive`, data),
  reopenLead: (
    id: string,
    data: {
      version: number
      reason?: string
      idempotency_key?: string
      metadata?: Record<string, unknown>
    },
  ) => api.put(`/crm/leads/${id}/reopen`, data),
  tasks: (params?: Record<string, string | number | boolean>) => api.get('/tasks', { params }),
  allTasks: (params?: Record<string, string | number | boolean>) =>
    fetchAllPages<FollowUpTask>('tasks', (page, limit) =>
      api.get('/tasks', { params: { ...params, page, limit } }),
    ),
  createTask: (data: Partial<FollowUpTask>) => api.post('/tasks', data),
  updateTask: (
    id: string,
    data: Partial<FollowUpTask> & {
      version: number
      clear_due_at?: boolean
    },
  ) => api.put(`/tasks/${id}`, data),
  completeTask: (id: string, version: number) => api.put(`/tasks/${id}/complete`, { version }),
  reopenTask: (id: string, version: number) => api.put(`/tasks/${id}/reopen`, { version }),
}

export const customerWorkspaceService = {
  get: (contactId: string) => api.get(`/contacts/${encodeURIComponent(contactId)}/workspace`),
}

// Pin catalogue mutations to the organization whose version the user reviewed.
function bookingOrganization(organizationId?: string) {
  return organizationId ? { headers: { 'X-Organization-ID': organizationId } } : undefined
}

function bookingCreateRequest(
  organizationId?: string,
  isCurrent?: () => boolean,
): AxiosRequestConfig | undefined {
  const organization = bookingOrganization(organizationId)
  if (!isCurrent) return organization
  const send = axios.getAdapter(api.defaults.adapter)
  return {
    ...organization,
    // Check at transport entry, including a replay of this request after auth refresh.
    adapter: async (config) => {
      if (!isCurrent()) throw new axios.CanceledError()
      return send(config)
    },
  }
}

export const bookingService = {
  services: () => api.get('/booking/services'),
  allServices: () =>
    fetchAllPages<BookingService>('services', (page, limit) =>
      api.get('/booking/services', { params: { page, limit } }),
    ),
  createService: (data: Partial<BookingService>, organizationId?: string, isCurrent?: () => boolean) =>
    api.post('/booking/services', data, bookingCreateRequest(organizationId, isCurrent)),
  updateService: (id: string, data: Partial<BookingService>, organizationId?: string) =>
    api.put(`/booking/services/${encodeURIComponent(id)}`, data, bookingOrganization(organizationId)),
  deleteService: (id: string, version: number, organizationId?: string) =>
    api.delete(`/booking/services/${encodeURIComponent(id)}`, {
      ...bookingOrganization(organizationId),
      data: { version, confirm_delete: true },
    }),
  resources: () => api.get('/booking/resources'),
  allResources: () =>
    fetchAllPages<BookingResource>('resources', (page, limit) =>
      api.get('/booking/resources', { params: { page, limit } }),
    ),
  createResource: (data: Partial<BookingResource>, organizationId?: string, isCurrent?: () => boolean) =>
    api.post('/booking/resources', data, bookingCreateRequest(organizationId, isCurrent)),
  updateResource: (id: string, data: Partial<BookingResource>, organizationId?: string) =>
    api.put(`/booking/resources/${encodeURIComponent(id)}`, data, bookingOrganization(organizationId)),
  deleteResource: (id: string, version: number, organizationId?: string) =>
    api.delete(`/booking/resources/${encodeURIComponent(id)}`, {
      ...bookingOrganization(organizationId),
      data: { version, confirm_delete: true },
    }),
  availabilityRules: (resourceId: string, params?: { page?: number; limit?: number }) =>
    api.get(`/booking/resources/${encodeURIComponent(resourceId)}/availability-rules`, { params }),
  allAvailabilityRules: (resourceId: string) =>
    fetchAllPages<AvailabilityRule>('availability_rules', (page, limit) =>
      api.get(`/booking/resources/${encodeURIComponent(resourceId)}/availability-rules`, {
        params: { page, limit },
      }),
    ),
  createAvailabilityRule: (resourceId: string, data: AvailabilityRuleInput) =>
    api.post(`/booking/resources/${encodeURIComponent(resourceId)}/availability-rules`, data),
  updateAvailabilityRule: (
    resourceId: string,
    ruleId: string,
    data: AvailabilityRuleInput & { version: number },
  ) =>
    api.put(
      `/booking/resources/${encodeURIComponent(resourceId)}/availability-rules/${encodeURIComponent(ruleId)}`,
      data,
    ),
  deleteAvailabilityRule: (resourceId: string, ruleId: string, version: number) =>
    api.delete(
      `/booking/resources/${encodeURIComponent(resourceId)}/availability-rules/${encodeURIComponent(ruleId)}`,
      { data: { version } },
    ),
  timeOff: (resourceId: string, params?: { page?: number; limit?: number }) =>
    api.get(`/booking/resources/${encodeURIComponent(resourceId)}/time-off`, {
      params,
    }),
  allTimeOff: (resourceId: string) =>
    fetchAllPages<ResourceTimeOff>('time_off', (page, limit) =>
      api.get(`/booking/resources/${encodeURIComponent(resourceId)}/time-off`, {
        params: { page, limit },
      }),
    ),
  createTimeOff: (resourceId: string, data: ResourceTimeOffInput) =>
    api.post(`/booking/resources/${encodeURIComponent(resourceId)}/time-off`, data),
  updateTimeOff: (resourceId: string, timeOffId: string, data: ResourceTimeOffInput & { version: number }) =>
    api.put(
      `/booking/resources/${encodeURIComponent(resourceId)}/time-off/${encodeURIComponent(timeOffId)}`,
      data,
    ),
  deleteTimeOff: (resourceId: string, timeOffId: string, version: number) =>
    api.delete(
      `/booking/resources/${encodeURIComponent(resourceId)}/time-off/${encodeURIComponent(timeOffId)}`,
      {
        data: { version },
      },
    ),
  events: (params?: Record<string, string | number>) => api.get('/booking/events', { params }),
  allEvents: (params?: Record<string, string | number>) =>
    fetchAllPages<BookingEvent>('events', (page, limit) =>
      api.get('/booking/events', { params: { ...params, page, limit } }),
    ),
  // Half-open overlap bounds are separate from the inclusive starts-at API.
  calendarEvents: (from: string, to: string) =>
    fetchAllPages<BookingEvent>('events', (page, limit) =>
      api.get('/booking/events', { params: { overlap_from: from, overlap_to: to, page, limit } }),
    ),
  availability: (params?: BookingAvailabilityParams) => api.get('/booking/availability', { params }),
  allAvailability: (params?: Omit<BookingAvailabilityParams, 'page' | 'limit'>) =>
    fetchAllPages<BookingAvailabilitySlot>('slots', (page, limit) =>
      api.get('/booking/availability', { params: { ...params, page, limit } }),
    ),
  createEvent: (
    data: Partial<BookingEvent> & {
      local_starts_at?: string
      local_ends_at?: string
      timezone?: string
    },
    organizationId?: string,
    isCurrent?: () => boolean,
  ) => api.post('/booking/events', data, bookingCreateRequest(organizationId, isCurrent)),
  bookings: (params?: Record<string, string | number>) => api.get('/bookings', { params }),
  allBookings: (params?: Record<string, string | number>) =>
    fetchAllPages<Booking>('bookings', (page, limit) =>
      api.get('/bookings', { params: { ...params, page, limit } }),
    ),
  createBooking: (eventId: string, data: CreateBookingInput | Record<string, unknown>) =>
    api.post(`/booking/events/${eventId}/bookings`, data),
  transitionBooking: (id: string, transition: string, data?: Record<string, unknown>) =>
    api.post(`/bookings/${id}/${encodeURIComponent(transition)}`, data ?? {}),
}

export const commerceService = {
  summary: () => api.get('/commerce/summary'),
  packages: () => api.get('/packages'),
  allPackages: (params?: { active?: boolean }) =>
    fetchAllPages<PackageDefinition>('packages', (page, limit) =>
      api.get('/packages', { params: { ...params, page, limit } }),
    ),
  createPackage: (data: Partial<PackageDefinition>) => api.post('/packages', data),
  updatePackage: (id: string, data: Partial<PackageDefinition>) =>
    api.put(`/packages/${encodeURIComponent(id)}`, data),
  contactPackages: (params?: Record<string, string | number>) => api.get('/contact-packages', { params }),
  allContactPackages: (params?: Record<string, string | number>) =>
    fetchAllPages<ContactPackage>('contact_packages', (page, limit) =>
      api.get('/contact-packages', { params: { ...params, page, limit } }),
    ),
  createContactPackage: (data: Record<string, unknown>) => api.post('/contact-packages', data),
  sellPackage: (data: Record<string, unknown>) => api.post('/package-sales', data),
  invoices: (params?: Record<string, string | number>) => api.get('/invoices', { params }),
  allInvoices: (params?: Record<string, string | number>) =>
    fetchAllPages<CommerceInvoice>('invoices', (page, limit) =>
      api.get('/invoices', { params: { ...params, page, limit } }),
    ),
  createInvoice: (data: Record<string, unknown>) => api.post('/invoices', data),
  createPaymentIntent: (invoiceId: string, data?: Record<string, unknown>) =>
    api.post(`/invoices/${invoiceId}/payment-intents`, data ?? {}),
  recordManualPayment: (invoiceId: string, data: Record<string, unknown>) =>
    api.post(`/invoices/${invoiceId}/manual-payments`, data),
  payments: (params?: Record<string, string | number>) => api.get('/payments', { params }),
  allPayments: <T = Record<string, unknown>>(params?: Record<string, string | number>) =>
    fetchAllPages<T>('payments', (page, limit) =>
      api.get('/payments', { params: { ...params, page, limit } }),
    ),
}

export const copilotService = {
  run: (contactId: string, taskType: CopilotRun['task_type'], data?: Record<string, unknown>) =>
    api.post(`/contacts/${contactId}/copilot/${taskType}`, data ?? {}),
  runs: (params?: { contact_id?: string; page?: number; limit?: number }) =>
    api.get('/copilot/runs', { params }),
  feedback: (runId: string, data: Record<string, unknown>) =>
    api.post(`/copilot/runs/${runId}/feedback`, data),
}

interface ChannelListScope {
  organizationId: string
  isCurrent: () => boolean
}

export interface InboxReadScope extends ChannelListScope {
  signal: AbortSignal
}

function inboxReadOptions(scope?: ChannelListScope & { signal?: AbortSignal }) {
  if (!scope) return
  const check = () => {
    if (!scope.organizationId || scope.signal?.aborted || !scope.isCurrent()) {
      throw new axios.CanceledError('Inbox filter scope changed')
    }
  }
  check()
  const adapter = axios.getAdapter(api.defaults.adapter)
  return {
    headers: { 'X-Organization-ID': scope.organizationId },
    signal: scope.signal,
    adapter: (request: Parameters<typeof adapter>[0]) => {
      check()
      return adapter(request)
    },
  }
}

export const channelsService = {
  accounts: (scope?: ChannelListScope) => api.get('/channel-accounts', inboxReadOptions(scope)),
  createAccount: (data: Record<string, unknown>) => api.post('/channel-accounts', data),
  updateAccount: (id: string, data: Record<string, unknown>) => api.put(`/channel-accounts/${id}`, data),
  testAccount: (id: string) => api.post(`/channel-accounts/${id}/test`),
  disconnectAccount: (id: string) => api.delete(`/channel-accounts/${id}`),
  conversations: (params?: Record<string, string | number | boolean>, scope?: ChannelListScope) =>
    api.get('/conversations', { params, ...inboxReadOptions(scope) }),
  allConversations: (params?: Record<string, string | number | boolean>) =>
    fetchAllPages<InboxConversation>('conversations', (page, limit) =>
      api.get('/conversations', { params: { ...params, page, limit } }),
    ),
  attentionSummary: (organizationId: string, signal?: AbortSignal) => {
    const explicitOrganizationId = organizationId.trim()
    if (!explicitOrganizationId) {
      throw new Error('Organization is required for an inbox attention summary')
    }
    return api.get<APIEnvelope<InboxAttentionSummary>>('/conversations/attention-summary', {
      signal,
      headers: { 'X-Organization-ID': explicitOrganizationId },
    })
  },
  messages: (id: string, params?: { before?: string; limit?: number }, organization?: string | InboxReadScope) =>
    api.get(`/conversations/${id}/messages`, {
      params,
      ...(typeof organization === 'object'
        ? inboxReadOptions(organization)
        : { headers: organization ? { 'X-Organization-ID': organization } : undefined }),
    }),
  replyContextMedia: (
    conversationId: string,
    messageId: string,
    revision: string,
    scope: Parameters<typeof getReplyContextMediaBlob>[2],
    onProgress?: (loaded: number, total?: number) => void,
  ) => getReplyContextMediaBlob(
    `/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}/reply-context-media`,
    { revision }, scope, onProgress,
  ),
  send: (id: string, data: Record<string, unknown>) => api.post(`/conversations/${id}/messages`, data),
  replyLegacyWhatsApp: (
    id: string,
    data: {
      type: 'text'
      content: { body: string }
      reply_to_message_id?: string
      idempotency_key: string
    },
    organizationId: string,
  ) => {
    const explicitOrganizationId = organizationId.trim()
    if (!explicitOrganizationId) {
      throw new Error('Organization is required for a WhatsApp reply')
    }
    return api.post(`/conversations/${id}/legacy-whatsapp-replies`, data, {
      headers: { 'X-Organization-ID': explicitOrganizationId },
    })
  },
  markRead: (
    id: string,
    data: { last_visible_message_id?: string; external_message_ids?: string[] } | undefined,
    organizationId: string,
  ) => {
    const explicitOrganizationId = organizationId.trim()
    if (!explicitOrganizationId) {
      throw new Error('Organization is required to mark an inbox conversation read')
    }
    return api.post(`/conversations/${id}/read`, data ?? {}, {
      headers: { 'X-Organization-ID': explicitOrganizationId },
    })
  },
  setAIState: (id: string, paused: boolean) => api.put(`/conversations/${id}/ai`, { paused }),
}
