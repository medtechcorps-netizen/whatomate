// @vitest-environment happy-dom

import { beforeEach, describe, expect, it, vi } from "vitest";
import { AxiosError, AxiosHeaders } from "axios";
import { i18n } from "@/i18n";
import { api } from "@/services/api";
import {
  MetaMessengerAuthorizationCancelledError,
  MetaMessengerAuthorizationFailedError,
  MetaMessengerOrganizationChangedError,
  messengerSupportDetail,
  metaMessengerOnboarding,
  type MetaMessengerSelection,
  type MetaMessengerStart,
} from "@/services/metaMessengerOnboarding";

vi.mock("@/services/api", () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
  },
}));

const organizationA = "11111111-1111-4111-8111-111111111111";
const organizationB = "22222222-2222-4222-8222-222222222222";

const start: MetaMessengerStart = {
  provider: "meta",
  channel: "messenger",
  mode: "facebook_login_for_business",
  nonce: "one-time-nonce",
  expires_at: "2026-08-15T08:00:00Z",
  public_config: {
    app_id: "100000000000001",
    config_id: "200000000000001",
    graph_api_version: "v25.0",
    response_type: "code",
    override_default_response_type: true,
  },
};

function selection(organizationId = organizationA): MetaMessengerSelection {
  return {
    session_id: "selection-session",
    expires_at: "2026-08-15T08:00:00Z",
    workspace: {
      organization_id: organizationId,
      organization_name: "Clinic",
    },
    pages: [],
    verified_scopes: [],
  };
}

function response<T>(data: T) {
  return Promise.resolve({ data: { data } });
}

function installFacebookLogin(afterCallback?: () => void) {
  installFacebookLoginResponse(
    { authResponse: { code: "authorization-code" }, status: "connected" },
    afterCallback,
  );
}

function installFacebookLoginResponse(
  loginResponse: unknown,
  afterCallback?: () => void,
) {
  (window as any).FB = {
    init: vi.fn(),
    login: vi.fn((callback: (value: unknown) => void) => {
      callback(loginResponse);
      afterCallback?.();
    }),
  };
}

describe("metaMessengerOnboarding organization pinning", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.post).mockReset();
    localStorage.setItem("selected_organization_id", organizationB);
    document.getElementById("facebook-jssdk")?.remove();
    installFacebookLogin();
  });

  it("never falls back to the default organization when the explicit pin is missing", async () => {
    await expect(metaMessengerOnboarding.status("")).rejects.toBeInstanceOf(
      MetaMessengerOrganizationChangedError,
    );
    expect(api.get).not.toHaveBeenCalled();
  });

  it("pins status, start, and callback to the launch organization", async () => {
    vi.mocked(api.get).mockReturnValue(
      response({
        organization_id: organizationA,
        enabled: true,
      }) as any,
    );
    vi.mocked(api.post).mockImplementation((url: string) => {
      if (url.endsWith("/start")) return response(start) as any;
      if (url.endsWith("/callback")) return response(selection()) as any;
      throw new Error(`unexpected request ${url}`);
    });

    await expect(metaMessengerOnboarding.status(organizationA)).resolves.toBe(
      true,
    );
    await expect(
      metaMessengerOnboarding.begin(organizationA, () => true),
    ).resolves.toEqual(selection());

    expect(api.get).toHaveBeenCalledWith(
      "/integrations/meta/messenger/onboarding/status",
      { headers: { "X-Organization-ID": organizationA } },
    );
    for (const call of vi.mocked(api.post).mock.calls) {
      expect(call[2]).toEqual({
        headers: { "X-Organization-ID": organizationA },
        timeout: 120_000,
      });
    }
    expect(vi.mocked(api.post).mock.calls[1]?.[1]).toEqual({
      code: "authorization-code",
      nonce: start.nonce,
    });
  });

  it.each([
    {
      source: "gateway",
      failure: {
        response: { status: 504, data: { message: "private detail" } },
      },
    },
    {
      source: "lookup",
      failure: {
        response: {
          status: 502,
          data: {
            message: "Meta Page ownership could not be verified",
            error_type: "messenger_page_lookup_timeout",
          },
        },
      },
    },
    {
      source: "code exchange",
      failure: {
        response: {
          status: 502,
          data: {
            message: "Meta could not complete Messenger authorization",
            error_type: "messenger_authorization_timeout",
          },
        },
      },
    },
    {
      source: "permission inspection",
      failure: {
        response: {
          status: 400,
          data: {
            message: "Meta authorization could not be verified; start again",
            error_type: "messenger_authorization_timeout",
          },
        },
      },
    },
    { source: "client", failure: { code: "ECONNABORTED" } },
    { source: "connection", failure: { code: "ETIMEDOUT" } },
  ])(
    "explains a $source timeout and uses a fresh Facebook login only on request",
    async ({ failure }) => {
      vi.mocked(api.post)
        .mockReturnValueOnce(response(start) as any)
        .mockRejectedValueOnce({ isAxiosError: true, ...failure })
        .mockReturnValueOnce(response({ ...start, nonce: "fresh" }) as any)
        .mockReturnValueOnce(response(selection()) as any);

      await expect(
        metaMessengerOnboarding.begin(organizationA, () => true),
      ).rejects.toMatchObject({
        name: "MetaMessengerAuthorizationFailedError",
        message:
          "Messenger setup timed out. Start again with Facebook to choose your Page.",
      });
      expect(api.post).toHaveBeenCalledTimes(2);
      expect((window as any).FB.login).toHaveBeenCalledTimes(1);

      await expect(
        metaMessengerOnboarding.begin(organizationA, () => true),
      ).resolves.toEqual(selection());
      expect((window as any).FB.login).toHaveBeenCalledTimes(2);
      expect(vi.mocked(api.post).mock.calls[3]?.[1]).toMatchObject({
        nonce: "fresh",
      });
    },
  );

  const reference = "MR-012345abcdef";
  const otherReference = "MR-abcdef012345";
  const timeoutDetail =
    "Messenger setup timed out. Start again with Facebook to choose your Page.";

  function successfulReply(data: unknown) {
    return {
      status: 200,
      statusText: "OK",
      data: { data },
      headers: {},
      config: { headers: new AxiosHeaders() },
    };
  }

  it.each(["start", "reconnect"])(
    "offers a new login after a confirmed %s timeout without opening Facebook",
    async (phase) => {
      const request = () =>
        phase === "start"
          ? metaMessengerOnboarding.begin(organizationA, () => true)
          : metaMessengerOnboarding.reconnect("account", organizationA, () => true);
      const expired = {
        isAxiosError: true,
        response: {
          status: 503,
          data: {
            status: "error",
            error_type: "messenger_start_timeout",
            message: "private detail",
          },
        },
      };
      const outage = { isAxiosError: true, response: { status: 503, data: {} } };
      vi.mocked(api.post)
        .mockRejectedValueOnce(expired)
        .mockRejectedValueOnce(outage);
      await expect(request()).rejects.toMatchObject({
        name: "MetaMessengerAuthorizationFailedError",
        message: timeoutDetail,
      });
      expect(api.post).toHaveBeenCalledTimes(1);
      await expect(request()).rejects.toBe(outage);
      expect(api.post).toHaveBeenCalledTimes(2);
    },
  );

  it("recognizes only a confirmed callback deadline on a 503", async () => {
    const login = () => metaMessengerOnboarding.begin(organizationA, () => true);
    const started = successfulReply({ ...start, support_reference: reference });
    const deadline = {
      isAxiosError: true,
      response: {
        status: 503,
        data: { error_type: "messenger_authorization_timeout" },
      },
    };
    const outage = { isAxiosError: true, response: { status: 503, data: {} } };
    vi.mocked(api.post)
      .mockResolvedValueOnce(started)
      .mockRejectedValueOnce(deadline)
      .mockResolvedValueOnce(started)
      .mockRejectedValueOnce(outage)
      .mockRejectedValueOnce(deadline);
    await expect(login()).rejects.toMatchObject({
      message: timeoutDetail + " Support reference " + reference,
    });
    await expect(login()).rejects.toBe(outage);
    await expect(login()).rejects.toBe(deadline);
    expect(api.post).toHaveBeenCalledTimes(5);
  });

  it("shows only the start reference after an opaque callback 504", async () => {
    vi.mocked(api.post)
      .mockResolvedValueOnce(
        successfulReply({ ...start, support_reference: reference }),
      )
      .mockRejectedValueOnce(
        new AxiosError(
          "Request failed with status code 504",
          "ERR_BAD_RESPONSE",
          undefined,
          undefined,
          {
            status: 504,
            statusText: "Gateway Timeout",
            data: "<html>Gateway timeout</html>",
            headers: {},
            config: { headers: new AxiosHeaders() },
          },
        ),
      );
    await expect(
      metaMessengerOnboarding.begin(organizationA, () => true),
    ).rejects.toMatchObject({
      name: "MetaMessengerAuthorizationFailedError",
      message: timeoutDetail + " Support reference " + reference,
    });
    expect(api.post).toHaveBeenCalledTimes(2);
    expect(vi.mocked(api.post).mock.calls[1]?.[1]).toEqual({
      code: "authorization-code",
      nonce: start.nonce,
    });
  });

  it("uses a fresh reconnect reference for localized portfolio guidance", async () => {
    const previous = i18n.global.locale.value;
    try {
      i18n.global.locale.value = "es";
      vi.mocked(api.post)
        .mockResolvedValueOnce(
          successfulReply({ ...start, support_reference: reference }),
        )
        .mockRejectedValueOnce({
          isAxiosError: true,
          response: {
            status: 502,
            data: {
              error_type: "messenger_portfolio_access_denied",
              support_reference: otherReference,
              message: "private provider detail",
            },
          },
        });
      await expect(
        metaMessengerOnboarding.reconnect("account", organizationA, () => true),
      ).rejects.toMatchObject({
        message:
          "Meta denegó el acceso a la lista de páginas de la cartera empresarial. Pide a un administrador de la cartera que revise los permisos de la integración y vuelve a iniciar el proceso con Facebook. Referencia de soporte MR-012345abcdef",
      });
    } finally {
      i18n.global.locale.value = previous;
    }
    expect(api.post).toHaveBeenCalledTimes(2);
  });

  it("keeps callback timeout and ownership references local to each login", async () => {
    const post = vi.mocked(api.post);
    const login = () => metaMessengerOnboarding.begin(organizationA, () => true);
    post
      .mockResolvedValueOnce(
        successfulReply({ ...start, support_reference: reference }),
      )
      .mockRejectedValueOnce({
        isAxiosError: true,
        response: {
          status: 400,
          data: { error_type: "messenger_authorization_timeout" },
        },
      })
      .mockResolvedValueOnce(
        successfulReply({
          ...start,
          nonce: "fresh",
          support_reference: otherReference,
        }),
      )
      .mockRejectedValueOnce({
        isAxiosError: true,
        response: {
          status: 502,
          data: {
            message: "Meta Page ownership could not be verified",
            support_reference: reference,
          },
        },
      });
    await expect(login()).rejects.toMatchObject({
      message: timeoutDetail + " Support reference " + reference,
    });
    await expect(login()).rejects.toMatchObject({
      message:
        "We couldn’t verify the Page. Try again with Facebook. If this keeps happening, ask an administrator to check the Page and its Business Portfolio access. Support reference MR-abcdef012345",
    });
    expect(post).toHaveBeenCalledTimes(4);
  });

  it("omits a response reference when the start server supplied none", async () => {
    vi.mocked(api.post)
      .mockResolvedValueOnce(successfulReply(start))
      .mockRejectedValueOnce({
        isAxiosError: true,
        response: {
          status: 502,
          data: {
            error_type: "messenger_page_lookup_timeout",
            support_reference: otherReference,
          },
        },
      });
    await expect(
      metaMessengerOnboarding.begin(organizationA, () => true),
    ).rejects.toMatchObject({ message: timeoutDetail });
    expect(messengerSupportDetail(timeoutDetail)).toBe(timeoutDetail);
  });

  it("rejects malformed or non-string references without trimming or coercion", async () => {
    for (const invalid of [
      reference + "\n",
      reference + " ",
      " " + reference,
      reference.slice(0, -1),
      reference.toUpperCase(),
      "MR-012345abcdeg",
      start.nonce,
      null,
      123,
      [reference],
      { support_reference: reference },
    ]) {
      vi.mocked(api.post)
        .mockResolvedValueOnce(
          successfulReply({ ...start, support_reference: invalid }),
        )
        .mockRejectedValueOnce({
          isAxiosError: true,
          response: { status: 504, data: { support_reference: reference } },
        });
      await expect(
        metaMessengerOnboarding.begin(organizationA, () => true),
      ).rejects.toMatchObject({ message: timeoutDetail });
    }
    expect(messengerSupportDetail(timeoutDetail, reference + "\n")).toBe(
      timeoutDetail,
    );
  });

  it("hands only the validated login reference to the Page picker", async () => {
    const callback = { ...selection(), support_reference: otherReference };
    vi.mocked(api.post)
      .mockResolvedValueOnce(
        successfulReply({ ...start, support_reference: reference }),
      )
      .mockResolvedValueOnce(successfulReply(callback))
      .mockResolvedValueOnce(successfulReply(start))
      .mockResolvedValueOnce(successfulReply(callback));
    await expect(
      metaMessengerOnboarding.reconnect("account", organizationA, () => true),
    ).resolves.toStrictEqual({ ...selection(), support_reference: reference });
    await expect(
      metaMessengerOnboarding.begin(organizationA, () => true),
    ).resolves.toStrictEqual(selection());
  });

  it("never shows a reference on a failed start or cancelled login", async () => {
    vi.mocked(api.post)
      .mockRejectedValueOnce({
        isAxiosError: true,
        response: { status: 504, data: { support_reference: reference } },
      })
      .mockResolvedValueOnce(
        successfulReply({ ...start, support_reference: reference }),
      );
    await expect(
      metaMessengerOnboarding.begin(organizationA, () => true),
    ).rejects.toMatchObject({ message: timeoutDetail });
    installFacebookLoginResponse({ authResponse: null, status: "unknown" });
    await expect(
      metaMessengerOnboarding.begin(organizationA, () => true),
    ).rejects.toMatchObject({
      name: "MetaMessengerAuthorizationCancelledError",
      message: "Facebook authorization was cancelled",
    });
    expect(api.post).toHaveBeenCalledTimes(2);
  });

  it("explains a portfolio access refusal before a deliberate reconnect retry", async () => {
    const ok = (data: MetaMessengerStart | MetaMessengerSelection) => ({
      status: 200,
      statusText: "OK",
      data: { data },
      headers: {},
      config: { headers: new AxiosHeaders() },
    });
    const post = vi.mocked(api.post);
    post
      .mockResolvedValueOnce(ok(start))
      .mockRejectedValueOnce({
        isAxiosError: true,
        response: {
          status: 502,
          data: {
            message: "Meta Page ownership could not be verified",
            error_type: "messenger_portfolio_access_denied",
            details: "private provider detail",
          },
        },
      })
      .mockResolvedValueOnce(ok({ ...start, nonce: "fresh" }))
      .mockResolvedValueOnce(ok(selection()));
    const reconnect = () =>
      metaMessengerOnboarding.reconnect("account", organizationA, () => true);

    await expect(reconnect()).rejects.toMatchObject({
      name: "MetaMessengerAuthorizationFailedError",
      message:
        "Meta denied access to the Business Portfolio’s Page list. Ask a portfolio administrator to check the integration’s access, then start again with Facebook.",
    });
    expect(post).toHaveBeenCalledTimes(2);
    await expect(reconnect()).resolves.toEqual(selection());
    expect(post).toHaveBeenCalledTimes(4);
    expect(post.mock.calls[3]?.[1]).toMatchObject({ nonce: "fresh" });
  });

  it("ignores Page lookup hints during start and Page selection", async () => {
    const failure = {
      isAxiosError: true,
      response: {
        status: 502,
        data: { error_type: "messenger_portfolio_access_denied" },
      },
    };
    vi.mocked(api.post).mockRejectedValue(failure);
    await expect(
      metaMessengerOnboarding.begin(organizationA, () => true),
    ).rejects.toBe(failure);
    await expect(
      metaMessengerOnboarding.select(
        organizationA,
        "session",
        "business",
        "page",
      ),
    ).rejects.toBe(failure);
    expect(api.post).toHaveBeenCalledTimes(2);
  });

  async function lookupFailure(
    locale: string,
    errorType: string,
    authorize: () => Promise<MetaMessengerSelection>,
  ) {
    vi.mocked(api.post)
      .mockResolvedValueOnce({
        status: 200,
        statusText: "OK",
        data: { data: start },
        headers: {},
        config: { headers: new AxiosHeaders() },
      })
      .mockRejectedValueOnce({
        isAxiosError: true,
        response: {
          status: 502,
          data: {
            message: "Meta Page ownership could not be verified",
            error_type: errorType,
          },
        },
      });
    const previous = i18n.global.locale.value;
    try {
      i18n.global.locale.value = locale;
      return await authorize();
    } finally {
      i18n.global.locale.value = previous;
    }
  }

  it("localizes a confirmed authorization timeout on reconnect", async () => {
    await expect(
      lookupFailure("es", "messenger_authorization_timeout", () =>
        metaMessengerOnboarding.reconnect("account", organizationA, () => true),
      ),
    ).rejects.toMatchObject({
      name: "MetaMessengerAuthorizationFailedError",
      message:
        "Se agotó el tiempo para configurar Messenger. Vuelve a iniciar el proceso con Facebook para elegir tu página.",
    });
    expect(api.post).toHaveBeenCalledTimes(2);
  });

  it.each([
    { status: 400, type: "missing_permission" },
    { status: 502, type: "" },
    { status: 403, type: "messenger_authorization_timeout" },
  ])("keeps unrelated callback errors unchanged ($status)", async ({ status, type }) => {
    const failure = {
      isAxiosError: true,
      response: { status, data: { error_type: type, message: "timeout" } },
    };
    vi.mocked(api.post)
      .mockReturnValueOnce(response(start) as any)
      .mockRejectedValueOnce(failure);
    await expect(
      metaMessengerOnboarding.begin(organizationA, () => true),
    ).rejects.toBe(failure);
    expect(api.post).toHaveBeenCalledTimes(2);
  });

  it("ignores an authorization timeout hint outside the login callback", async () => {
    const failure = {
      isAxiosError: true,
      response: {
        status: 502,
        data: { error_type: "messenger_authorization_timeout" },
      },
    };
    vi.mocked(api.post).mockRejectedValue(failure);
    await expect(
      metaMessengerOnboarding.begin(organizationA, () => true),
    ).rejects.toBe(failure);
    await expect(
      metaMessengerOnboarding.select(organizationA, "session", "business", "page"),
    ).rejects.toBe(failure);
    expect(api.post).toHaveBeenCalledTimes(2);
  });

  it("localizes a Page lookup timeout on first login", async () => {
    await expect(
      lookupFailure("es", "messenger_page_lookup_timeout", () =>
        metaMessengerOnboarding.begin(organizationA, () => true),
      ),
    ).rejects.toMatchObject({
      name: "MetaMessengerAuthorizationFailedError",
      message:
        "Se agotó el tiempo para configurar Messenger. Vuelve a iniciar el proceso con Facebook para elegir tu página.",
    });
    expect(api.post).toHaveBeenCalledTimes(2);
  });

  it("localizes a portfolio access refusal on reconnect", async () => {
    await expect(
      lookupFailure("ar", "messenger_portfolio_access_denied", () =>
        metaMessengerOnboarding.reconnect("account", organizationA, () => true),
      ),
    ).rejects.toMatchObject({
      name: "MetaMessengerAuthorizationFailedError",
      message:
        "رفضت Meta الوصول إلى قائمة صفحات حافظة الأعمال. اطلب من أحد مسؤولي الحافظة مراجعة أذونات التكامل، ثم ابدأ من جديد عبر Facebook.",
    });
    expect(api.post).toHaveBeenCalledTimes(2);
  });

  it("keeps an unknown lookup type on the translated generic guidance", async () => {
    await expect(
      lookupFailure("ta", "common.save", () =>
        metaMessengerOnboarding.begin(organizationA, () => true),
      ),
    ).rejects.toMatchObject({
      name: "MetaMessengerAuthorizationFailedError",
      message:
        "பக்கத்தைச் சரிபார்க்க முடியவில்லை. Facebook மூலம் மீண்டும் முயலவும். சிக்கல் தொடர்ந்தால், பக்கத்தையும் அதன் வணிகத் தொகுப்பையும் அணுகுவதற்கான அனுமதிகளைச் சரிபார்க்கும்படி நிர்வாகியிடம் கேட்கவும்.",
    });
    expect(api.post).toHaveBeenCalledTimes(2);
  });

  it("explains an ownership check failure without claiming permission was denied", async () => {
    vi.mocked(api.post)
      .mockReturnValueOnce(response(start) as any)
      .mockRejectedValueOnce({
        isAxiosError: true,
        response: {
          status: 502,
          data: { message: "Meta Page ownership could not be verified" },
        },
      });
    await expect(
      metaMessengerOnboarding.reconnect("account", organizationA, () => true),
    ).rejects.toMatchObject({
      name: "MetaMessengerAuthorizationFailedError",
      message:
        "We couldn’t verify the Page. Try again with Facebook. If this keeps happening, ask an administrator to check the Page and its Business Portfolio access.",
    });
    expect(api.post).toHaveBeenCalledTimes(2);
  });

  it("keeps unrelated authorization and Page subscription errors distinct", async () => {
    const other = {
      isAxiosError: true,
      response: { status: 502, data: { message: "Other error" } },
    };
    const uncertain = { isAxiosError: true, response: { status: 504 } };
    vi.mocked(api.post)
      .mockReturnValueOnce(response(start) as any)
      .mockRejectedValueOnce(other)
      .mockRejectedValueOnce(uncertain);
    await expect(
      metaMessengerOnboarding.begin(organizationA, () => true),
    ).rejects.toBe(other);
    await expect(
      metaMessengerOnboarding.select(
        organizationA,
        "session",
        "business",
        "page",
      ),
    ).rejects.toBe(uncertain);
    expect(api.post).toHaveBeenCalledTimes(3);
  });

  it("explains a timeout before login without opening Facebook", async () => {
    vi.mocked(api.post).mockRejectedValueOnce({
      isAxiosError: true,
      response: { status: 504 },
    });
    await expect(
      metaMessengerOnboarding.begin(organizationA, () => true),
    ).rejects.toMatchObject({
      name: "MetaMessengerAuthorizationFailedError",
      message: expect.stringContaining("Messenger setup timed out"),
    });
    expect((window as any).FB.login).not.toHaveBeenCalled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  it("treats Meta's explicit unknown/null response as authorization cancellation", async () => {
    installFacebookLoginResponse({ authResponse: null, status: "unknown" });
    vi.mocked(api.post).mockImplementation((url: string) => {
      if (url.endsWith("/start")) return response(start) as any;
      throw new Error("the callback must not be sent after cancellation");
    });

    await expect(
      metaMessengerOnboarding.begin(organizationA, () => true),
    ).rejects.toBeInstanceOf(MetaMessengerAuthorizationCancelledError);
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  it("surfaces a sanitized provider failure when Meta completes without a code", async () => {
    installFacebookLoginResponse({
      authResponse: {},
      status: "connected",
      error_type: "OAuthException",
      error_code: 200,
      error_message: "private provider detail <token-like-value>",
    });
    vi.mocked(api.post).mockImplementation((url: string) => {
      if (url.endsWith("/start")) return response(start) as any;
      throw new Error("the callback must not be sent without a code");
    });

    const failure = await metaMessengerOnboarding
      .begin(organizationA, () => true)
      .catch((error: unknown) => error);
    expect(failure).toBeInstanceOf(MetaMessengerAuthorizationFailedError);
    expect((failure as Error).message).toContain(
      "Facebook completed without returning the required authorization code",
    );
    expect((failure as Error).message).toContain("status: connected");
    expect((failure as Error).message).toContain("error type: OAuthException");
    expect((failure as Error).message).toContain("error code: 200");
    expect((failure as Error).message).not.toContain("private provider detail");
    expect((failure as Error).message).not.toContain("token-like-value");
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  it("detaches after a workspace switch before sending the authorization code", async () => {
    let current = true;
    installFacebookLogin(() => {
      current = false;
    });
    vi.mocked(api.post).mockImplementation((url: string) => {
      if (url.endsWith("/start")) return response(start) as any;
      throw new Error("the callback must not be sent after a workspace switch");
    });

    await expect(
      metaMessengerOnboarding.begin(organizationA, () => current),
    ).rejects.toBeInstanceOf(MetaMessengerOrganizationChangedError);
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  it("rejects a stale callback response from another organization", async () => {
    vi.mocked(api.post).mockImplementation((url: string) => {
      if (url.endsWith("/start")) return response(start) as any;
      if (url.endsWith("/callback"))
        return response(selection(organizationB)) as any;
      throw new Error(`unexpected request ${url}`);
    });

    await expect(
      metaMessengerOnboarding.begin(organizationA, () => true),
    ).rejects.toBeInstanceOf(MetaMessengerOrganizationChangedError);
    expect(vi.mocked(api.post).mock.calls[1]?.[2]).toEqual({
      headers: { "X-Organization-ID": organizationA },
      timeout: 120_000,
    });
  });

  it("pins selection, approval, reconnect, and disconnect mutations", async () => {
    vi.mocked(api.post).mockImplementation((url: string) => {
      if (url.includes("/reconnect")) return response(start) as any;
      if (url.endsWith("/callback")) return response(selection()) as any;
      return response({}) as any;
    });

    await metaMessengerOnboarding.select(
      organizationA,
      "session",
      "300000000000001",
      "400000000000001",
    );
    await metaMessengerOnboarding.approve("account-id", organizationA);
    await metaMessengerOnboarding.reconcile("account-id", organizationA);
    await metaMessengerOnboarding.disconnect(
      "account-id",
      "400000000000001",
      organizationA,
    );
    await metaMessengerOnboarding.reconnect(
      "account-id",
      organizationA,
      () => true,
    );

    for (const call of vi.mocked(api.post).mock.calls) {
      expect(call[2]).toEqual({
        headers: { "X-Organization-ID": organizationA },
        timeout: 120_000,
      });
    }
  });

  it("keeps provider-bearing requests alive beyond the global 30 second timeout", async () => {
    vi.useFakeTimers();
    try {
      vi.mocked(api.post).mockImplementation((url: string) => {
        if (url.endsWith("/start")) return response(start) as any;
        if (url.endsWith("/callback")) {
          return new Promise((resolve) => {
            window.setTimeout(
              () => resolve({ data: { data: selection() } }),
              31_000,
            );
          }) as any;
        }
        throw new Error(`unexpected request ${url}`);
      });

      const result = metaMessengerOnboarding.begin(organizationA, () => true);
      await vi.advanceTimersByTimeAsync(31_000);
      await expect(result).resolves.toEqual(selection());
      expect(vi.mocked(api.post).mock.calls[1]?.[2]).toEqual({
        headers: { "X-Organization-ID": organizationA },
        timeout: 120_000,
      });
    } finally {
      vi.useRealTimers();
    }
  });

  it("accepts a Facebook callback after 90 seconds without a stale timeout rejection", async () => {
    vi.useFakeTimers();
    try {
      let facebookCallback: ((value: unknown) => void) | undefined;
      (window as any).FB = {
        init: vi.fn(),
        login: vi.fn((callback: (value: unknown) => void) => {
          facebookCallback = callback;
        }),
      };
      vi.mocked(api.post).mockImplementation((url: string) => {
        if (url.endsWith("/start")) return response(start) as any;
        if (url.endsWith("/callback")) return response(selection()) as any;
        throw new Error(`unexpected request ${url}`);
      });

      const result = metaMessengerOnboarding.begin(
        organizationA,
        () => true,
      );
      await vi.advanceTimersByTimeAsync(0);
      expect(facebookCallback).toBeTypeOf("function");

      await vi.advanceTimersByTimeAsync(120_000);
      facebookCallback?.({
        authResponse: { code: "authorization-code-after-finish" },
        status: "connected",
      });
      await expect(result).resolves.toEqual(selection());

      // Cross the original eight-minute deadline. A successful callback must
      // have cleared that timer instead of producing a stale rejection.
      await vi.advanceTimersByTimeAsync(360_001);
      expect(api.post).toHaveBeenCalledTimes(2);
      expect(vi.mocked(api.post).mock.calls[1]?.[1]).toEqual({
        code: "authorization-code-after-finish",
        nonce: start.nonce,
      });
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([8 * 60_000, 10 * 60_000 + 1])(
    "rejects Facebook after %i ms when the browser has deferred the timeout",
    async (elapsed) => {
      vi.useFakeTimers();
      try {
        let facebookCallback: ((value: unknown) => void) | undefined;
        (window as any).FB = {
          init: vi.fn(),
          login: vi.fn((callback: (value: unknown) => void) => {
            facebookCallback = callback;
          }),
        };
        vi.mocked(api.post).mockImplementation((url: string) => {
          if (url.endsWith("/start")) return response(start) as any;
          throw new Error("a late code must not be sent");
        });
        const result = metaMessengerOnboarding.begin(organizationA, () => true);
        await vi.advanceTimersByTimeAsync(0);
        expect(facebookCallback).toBeTypeOf("function");

        // Advance wall time without running the timeout task.
        vi.setSystemTime(Date.now() + elapsed);
        facebookCallback?.({ authResponse: { code: "late-code" } });
        await expect(result).rejects.toThrow("Facebook authorization timed out");
        expect(api.post).toHaveBeenCalledTimes(1);
        expect(vi.getTimerCount()).toBe(0);
      } finally {
        vi.useRealTimers();
      }
    },
  );

  it("times out a lost Facebook popup callback before the server nonce expires", async () => {
    vi.useFakeTimers();
    try {
      let facebookCallback: ((value: unknown) => void) | undefined;
      (window as any).FB = {
        init: vi.fn(),
        login: vi.fn((callback: (value: unknown) => void) => {
          facebookCallback = callback;
        }),
      };
      vi.mocked(api.post).mockImplementation((url: string) => {
        if (url.endsWith("/start")) return response(start) as any;
        throw new Error("the callback must not be sent after popup timeout");
      });

      const result = metaMessengerOnboarding.begin(organizationA, () => true);
      const rejection = expect(result).rejects.toBeInstanceOf(
        MetaMessengerAuthorizationFailedError,
      );
      await Promise.resolve();
      await vi.advanceTimersByTimeAsync(8 * 60_000);
      await rejection;
      facebookCallback?.({ authResponse: { code: "stale-code" } });
      await Promise.resolve();
      expect(api.post).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("cancels authorization and ignores a late Facebook callback", async () => {
    let facebookCallback: ((value: unknown) => void) | undefined;
    (window as any).FB = {
      init: vi.fn(),
      login: vi.fn((callback: (value: unknown) => void) => {
        facebookCallback = callback;
      }),
    };
    vi.mocked(api.post).mockImplementation((url: string) => {
      if (url.endsWith("/start")) return response(start) as any;
      throw new Error("the callback must not be sent after cancellation");
    });
    const controller = new AbortController();

    const result = metaMessengerOnboarding.begin(
      organizationA,
      () => true,
      controller.signal,
    );
    await vi.waitFor(() => expect(facebookCallback).toBeTypeOf("function"));
    controller.abort();
    await expect(result).rejects.toBeInstanceOf(
      MetaMessengerAuthorizationCancelledError,
    );
    facebookCallback?.({ authResponse: { code: "late-code" } });
    await Promise.resolve();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  it("removes a stale SDK element after timeout so a retry can load cleanly", async () => {
    vi.useFakeTimers();
    let appendSpy: ReturnType<typeof vi.spyOn> | undefined;
    try {
      delete (window as any).FB;
      const staleScript = document.createElement("script");
      staleScript.id = "facebook-jssdk";
      document.head.appendChild(staleScript);
      vi.mocked(api.post).mockImplementation((url: string) => {
        if (url.endsWith("/start")) return response(start) as any;
        if (url.endsWith("/callback")) return response(selection()) as any;
        throw new Error(`unexpected request ${url}`);
      });

      const firstAttempt = metaMessengerOnboarding.begin(
        organizationA,
        () => true,
      );
      const firstRejection = expect(firstAttempt).rejects.toThrow(
        "Facebook login took too long to load",
      );
      await Promise.resolve();
      await vi.advanceTimersByTimeAsync(15_000);
      await firstRejection;
      expect(document.getElementById("facebook-jssdk")).toBeNull();

      const appendedSDK: { current: HTMLScriptElement | null } = {
        current: null,
      };
      appendSpy = vi
        .spyOn(document.head, "appendChild")
        .mockImplementation((node: Node) => {
          appendedSDK.current = node as HTMLScriptElement;
          return node;
        });
      const retry = metaMessengerOnboarding.begin(organizationA, () => true);
      await Promise.resolve();
      await Promise.resolve();
      expect(appendedSDK.current?.id).toBe("facebook-jssdk");
      installFacebookLogin();
      (window as any).fbAsyncInit?.();
      await expect(retry).resolves.toEqual(selection());
    } finally {
      appendSpy?.mockRestore();
      document.getElementById("facebook-jssdk")?.remove();
      vi.useRealTimers();
    }
  });
});
