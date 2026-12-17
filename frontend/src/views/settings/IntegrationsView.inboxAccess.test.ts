/** @vitest-environment happy-dom */
import { flushPromises, shallowMount } from "@vue/test-utils";
import { reactive } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";
import { beforeEach, expect, it, vi } from "vitest";
import IntegrationsView from "./IntegrationsView.vue";

const access = reactive({
  entitlements: new Set<string>(),
  permissions: new Set<string>(),
});
vi.mock("@/services/integrations", () => ({
  integrationsService: {
    list: async () => ({
      data: {
        data: {
          integrations: ["email", "webchat"].map((provider) => ({
            provider,
            read_only: true,
            status: "not_configured",
            connection: { account_count: 0, active_count: 0 },
            message: "Connections for this channel are managed in the Omnichannel Inbox.",
          })),
        },
      },
    }),
  },
}));
vi.mock("@/stores/auth", () => ({
  useAuthStore: () => ({
    organizationId: "workspace",
    hasPermission: (resource: string, action: string) =>
      access.permissions.has(`${resource}.${action}`),
    hasProductEntitlement: (key: string) => access.entitlements.has(key),
    ensureProductEntitlements: async () => {},
    productEntitlementsLoaded: true,
  }),
}));
vi.mock("@/stores/organizations", () => ({
  useOrganizationsStore: () => ({}),
}));

const workspaceMessage =
  "Opening the inbox requires Omnichannel access for this workspace.";
const roleMessage =
  "Opening the inbox requires read access to conversations and channel accounts.";
const providers = ["email", "webchat"];

beforeEach(() => {
  access.entitlements.clear();
  access.entitlements.add("omnichannel.enabled");
  access.permissions.clear();
  for (const permission of [
    "settings.integrations.read",
    "conversations.read",
    "channel_accounts.read",
  ]) {
    access.permissions.add(permission);
  }
});

async function openIntegrations() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/settings/integrations", component: IntegrationsView },
      { path: "/inbox", component: { template: "<main />" } },
    ],
  });
  await router.push("/settings/integrations");
  const view = shallowMount(IntegrationsView, {
    global: {
      plugins: [router],
      stubs: {
        Button: false,
        Primitive: false,
        RouterLink: false,
        IntegrationProviderCard: false,
        ScrollArea: { template: "<div><slot /></div>" },
      },
    },
  });
  await flushPromises();
  return view;
}

it.each([
  ["omnichannel.enabled", workspaceMessage],
  ["conversations.read", roleMessage],
  ["channel_accounts.read", roleMessage],
])("explains both read-only cards when missing %s", async (missing, message) => {
  access.entitlements.delete(missing);
  access.permissions.delete(missing);
  const view = await openIntegrations();
  try {
    for (const provider of providers) {
      const card = view.get(`[data-testid="integration-card-${provider}"]`);
      expect.soft(card.find('a[href="/inbox"]').exists()).toBe(false);
      expect.soft(card.text()).toContain(message);
      expect.soft(card.text()).not.toMatch(/Create an? (Email|Webchat) signed-relay connection/);
      expect.soft(card.find("button").exists()).toBe(false);
    }
    expect(view.get('[data-testid="integration-configure-meta"]').text()).toContain(
      "View details",
    );
  } finally {
    view.unmount();
  }
});

it("shows both inbox links for an authorized reader and updates them when access changes", async () => {
  const view = await openIntegrations();
  try {
    for (const provider of providers) {
      const card = view.get(`[data-testid="integration-card-${provider}"]`);
      expect(card.get('a[href="/inbox"]').text()).toContain("Open inbox");
      expect(card.text()).not.toContain(roleMessage);
      expect(card.text()).not.toContain(workspaceMessage);
    }
    access.permissions.delete("channel_accounts.read");
    await flushPromises();
    expect(view.findAll('a[href="/inbox"]')).toHaveLength(0);
  } finally {
    view.unmount();
  }
});

it("shows the Messenger setup path on the Meta card without suggesting a manual relay", async () => {
  const view = await openIntegrations();
  try {
    const card = view.get('[data-testid="integration-card-meta"]');
    const details = card.get('[data-testid="integration-readiness-meta-active_messenger_connection"]');
    expect(details.text()).toContain("Continue with Facebook");
    expect(details.text()).toContain("desktop");
    expect(details.text()).toContain("Channel connections");
    expect(details.text()).not.toMatch(/Page ID|secrets|relay/i);
    expect(card.text()).not.toContain("Instagram / Messenger relay");
  } finally {
    view.unmount();
  }
});
