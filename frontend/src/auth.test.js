import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

const configureMock = vi.fn();
const signInWithRedirectMock = vi.fn();
const signOutMock = vi.fn();
const getCurrentUserMock = vi.fn();
const fetchAuthSessionMock = vi.fn();
const hubListenMock = vi.fn();

vi.mock("aws-amplify", () => ({
  Amplify: { configure: configureMock },
}));

vi.mock("aws-amplify/auth", () => ({
  signInWithRedirect: signInWithRedirectMock,
  signOut: signOutMock,
  getCurrentUser: getCurrentUserMock,
  fetchAuthSession: fetchAuthSessionMock,
}));

vi.mock("aws-amplify/utils", () => ({
  Hub: { listen: hubListenMock },
}));

const {
  login,
  logout,
  checkCurrentUser,
  isOAuthRedirectCallback,
  onAuthEvent,
  getSessionTokens,
} = await import("./auth.js");

beforeEach(() => {
  vi.clearAllMocks();
});

describe("configureAuth", () => {
  const ENV = {
    VITE_COGNITO_USER_POOL_ID: "test-pool-id",
    VITE_COGNITO_CLIENT_ID: "test-client-id",
    VITE_COGNITO_HOSTED_UI_DOMAIN: "test-domain.example.com",
    VITE_FRONTEND_REDIRECT_URLS:
      "https://a.example, https://b.example ,,https://c.example",
  };

  // The module keeps a "configured" flag, so each test loads a fresh copy.
  async function freshConfigureAuth() {
    vi.resetModules();
    return (await import("./auth.js")).configureAuth;
  }

  function stubAllEnv(overrides = {}) {
    for (const [key, value] of Object.entries({ ...ENV, ...overrides })) {
      vi.stubEnv(key, value);
    }
  }

  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("configures Amplify with the injected Cognito Hosted UI (Authorization Code + PKCE) settings", async () => {
    stubAllEnv();
    const configure = await freshConfigureAuth();

    configure();

    expect(configureMock).toHaveBeenCalledWith(
      expect.objectContaining({
        Auth: expect.objectContaining({
          Cognito: expect.objectContaining({
            userPoolId: "test-pool-id",
            userPoolClientId: "test-client-id",
            loginWith: expect.objectContaining({
              oauth: expect.objectContaining({
                domain: "test-domain.example.com",
                scopes: ["openid", "email"],
                responseType: "code",
              }),
            }),
          }),
        }),
      }),
    );
  });

  it("splits and trims the redirect list for both sign-in and sign-out", async () => {
    stubAllEnv();
    const configure = await freshConfigureAuth();

    configure();

    const oauth = configureMock.mock.calls[0][0].Auth.Cognito.loginWith.oauth;
    const expected = [
      "https://a.example",
      "https://b.example",
      "https://c.example",
    ];
    expect(oauth.redirectSignIn).toEqual(expected);
    expect(oauth.redirectSignOut).toEqual(expected);
  });

  it.each(Object.keys(ENV))(
    "throws an Error naming %s when it is empty and does not configure Amplify",
    async (key) => {
      stubAllEnv({ [key]: "" });
      const configure = await freshConfigureAuth();

      expect(() => configure()).toThrow(Error);
      expect(() => configure()).toThrow(key);
      expect(configureMock).not.toHaveBeenCalled();
    },
  );

  it("treats a redirect list of only separators as empty", async () => {
    stubAllEnv({ VITE_FRONTEND_REDIRECT_URLS: " , ," });
    const configure = await freshConfigureAuth();

    expect(() => configure()).toThrow("VITE_FRONTEND_REDIRECT_URLS");
  });

  it("sees the unstubbed environment after a stubbed test", () => {
    expect(import.meta.env.VITE_COGNITO_USER_POOL_ID).not.toBe("test-pool-id");
  });
});

describe("login/logout", () => {
  it("login() delegates to signInWithRedirect", () => {
    login();
    expect(signInWithRedirectMock).toHaveBeenCalled();
  });

  it("logout() delegates to signOut", () => {
    logout();
    expect(signOutMock).toHaveBeenCalled();
  });
});

describe("checkCurrentUser", () => {
  it("returns null when no user is signed in", async () => {
    getCurrentUserMock.mockRejectedValue(new Error("not signed in"));

    const result = await checkCurrentUser();

    expect(result).toBeNull();
  });

  it("returns token info and email for a signed-in user, reading email from the ID token claims", async () => {
    getCurrentUserMock.mockResolvedValue({ username: "user-123" });
    fetchAuthSessionMock.mockResolvedValue({
      tokens: {
        accessToken: {
          toString: () => "access-token-value",
          payload: { exp: 1234567890 },
        },
        idToken: {
          toString: () => "id-token-value",
          payload: {
            sub: "sub-123",
            email: "user@example.com",
            email_verified: true,
          },
        },
      },
    });

    const result = await checkCurrentUser();

    expect(result).toEqual({
      username: "user-123",
      email: "user@example.com",
      accessToken: "access-token-value",
      idToken: "id-token-value",
      expiresAt: 1234567890,
    });
  });
});

describe("getSessionTokens", () => {
  it("returns both tokens from a single fetchAuthSession call", async () => {
    fetchAuthSessionMock.mockResolvedValue({
      tokens: {
        accessToken: { toString: () => "access-token-value" },
        idToken: { toString: () => "id-token-value" },
      },
    });

    const result = await getSessionTokens();

    expect(result).toEqual({
      idToken: "id-token-value",
      accessToken: "access-token-value",
    });
    expect(fetchAuthSessionMock).toHaveBeenCalledTimes(1);
  });

  it("returns null for both tokens when there is no session", async () => {
    fetchAuthSessionMock.mockResolvedValue({});

    const result = await getSessionTokens();

    expect(result).toEqual({ idToken: null, accessToken: null });
  });

  it("returns null for both tokens when the session has no tokens", async () => {
    fetchAuthSessionMock.mockResolvedValue({ tokens: {} });

    const result = await getSessionTokens();

    expect(result).toEqual({ idToken: null, accessToken: null });
  });
});

describe("isOAuthRedirectCallback", () => {
  it("is true when the URL has both code and state params (Hosted UI callback)", () => {
    expect(isOAuthRedirectCallback("?code=abc123&state=xyz")).toBe(true);
  });

  it("is false for a plain page load with no query params", () => {
    expect(isOAuthRedirectCallback("")).toBe(false);
  });

  it("is false when only one of code/state is present", () => {
    expect(isOAuthRedirectCallback("?code=abc123")).toBe(false);
    expect(isOAuthRedirectCallback("?state=xyz")).toBe(false);
  });
});

describe("onAuthEvent", () => {
  it("subscribes to the Hub 'auth' channel and unwraps the payload", () => {
    let capturedListener;
    hubListenMock.mockImplementation((channel, listener) => {
      capturedListener = listener;
      return () => {};
    });

    const callback = vi.fn();
    onAuthEvent(callback);

    expect(hubListenMock).toHaveBeenCalledWith("auth", expect.any(Function));

    capturedListener({ payload: { event: "signInWithRedirect" } });
    expect(callback).toHaveBeenCalledWith({ event: "signInWithRedirect" });
  });
});
