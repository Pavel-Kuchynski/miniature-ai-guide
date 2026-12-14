// Cognito authentication via AWS Amplify (Hosted UI, Authorization Code +
// PKCE flow). Isolated here so the rest of the app never touches the
// `aws-amplify` package directly, mirroring how api.js isolates `fetch`.
//
// Scope of this module (see "Authentication" in frontend/README.md):
//   - Configure Amplify Auth against the existing Cognito User Pool/App
//     Client/Hosted UI domain (no Cognito-side settings are created or
//     changed here).
//   - login()/logout() drive the Hosted UI redirect flow.
//   - checkCurrentUser() reports the signed-in user's non-sensitive identity
//     facts (username, sub, token expiry) to the console in dev builds.
//   - getIdToken() supplies the Cognito ID token that api.js attaches as
//     `Authorization: Bearer <idToken>`.
//   - getSessionTokens() supplies the ID token and access token from one session
//     for websocketClient.js (`token` / `accessToken` query parameters).
//
// Logging rule: tokens, token payloads and emails are never logged. Token
// refresh beyond what Amplify does automatically is out of scope.

import { Amplify } from "aws-amplify";
import {
  fetchAuthSession,
  getCurrentUser,
  signInWithRedirect,
  signOut,
} from "aws-amplify/auth";
import { Hub } from "aws-amplify/utils";

// Cognito User Pool / Hosted UI configuration comes from build-time `VITE_*`
// values (see "Authentication" in frontend/README.md); nothing here creates or
// modifies AWS resources. Values are read at call time, not at module load.

/**
 * Read one required `VITE_*` value.
 *
 * @param {string} key
 * @returns {string}
 */
function requireEnv(key) {
  const value = import.meta.env[key]?.trim();
  if (!value) {
    throw new Error(`Missing required frontend configuration: ${key}`);
  }
  return value;
}

/**
 * Read `VITE_FRONTEND_REDIRECT_URLS`: a comma-separated list that must exactly
 * match the app client's configured callback/sign-out URLs. Entries are
 * trimmed and empty entries dropped.
 *
 * @returns {string[]}
 */
function readRedirectUrls() {
  const key = "VITE_FRONTEND_REDIRECT_URLS";
  const urls = (import.meta.env[key] ?? "")
    .split(",")
    .map((url) => url.trim())
    .filter((url) => url !== "");
  if (urls.length === 0) {
    throw new Error(`Missing required frontend configuration: ${key}`);
  }
  return urls;
}

let configured = false;

/**
 * Configure Amplify Auth for Cognito Hosted UI login (Authorization Code +
 * PKCE, scopes `openid`/`email`). Safe to call multiple times; only
 * configures once.
 *
 * @throws {Error} If a required `VITE_*` value is missing or empty.
 */
export function configureAuth() {
  if (configured) {
    return;
  }

  const userPoolId = requireEnv("VITE_COGNITO_USER_POOL_ID");
  const userPoolClientId = requireEnv("VITE_COGNITO_CLIENT_ID");
  const domain = requireEnv("VITE_COGNITO_HOSTED_UI_DOMAIN");
  const redirectUrls = readRedirectUrls();

  Amplify.configure({
    Auth: {
      Cognito: {
        userPoolId,
        userPoolClientId,
        loginWith: {
          oauth: {
            domain,
            scopes: ["openid", "email"],
            redirectSignIn: redirectUrls,
            redirectSignOut: redirectUrls,
            responseType: "code",
          },
        },
      },
    },
  });

  configured = true;
}

/**
 * Redirect the browser to the Cognito Hosted UI to sign in. On success,
 * Cognito redirects back to one of the configured redirect URLs and Amplify
 * exchanges the authorization code for tokens automatically.
 */
export function login() {
  return signInWithRedirect();
}

/**
 * True if the current URL looks like a Cognito Hosted UI OAuth redirect
 * callback (i.e. it carries the `code`/`state` query params from the
 * Authorization Code + PKCE flow) rather than a plain page load.
 *
 * Callers should use this to avoid deciding "not signed in" (and
 * auto-redirecting back to the Hosted UI) before Amplify has had a chance to
 * process the callback and exchange the code for tokens — otherwise a
 * failed/slow exchange could otherwise look identical to "never logged in"
 * and cause a redirect loop.
 *
 * @param {string} [search] Defaults to `window.location.search`.
 */
export function isOAuthRedirectCallback(search = window.location.search) {
  const params = new URLSearchParams(search);
  return params.has("code") && params.has("state");
}

/**
 * Subscribe to Amplify's `auth` Hub channel (e.g. `signInWithRedirect`,
 * `signInWithRedirect_failure`, `signedOut`), used to know when the Hosted UI
 * redirect callback has finished processing.
 *
 * @param {(payload: { event: string, data?: unknown }) => void} callback
 * @returns {() => void} Unsubscribe function.
 */
export function onAuthEvent(callback) {
  return Hub.listen("auth", ({ payload }) => callback(payload));
}

/**
 * End the Cognito session and redirect the browser to the configured
 * sign-out URL.
 */
export function logout() {
  return signOut();
}

/**
 * Look up the currently authenticated user (if any). In dev builds, logs
 * the username, `sub`, email-verified flag and token expiry to the console.
 * Tokens and the email address are never logged, and tokens are never sent
 * anywhere by this function.
 *
 * Reads the email (and other identity claims) directly from the ID token's
 * payload rather than calling `fetchUserAttributes()` — that call hits
 * Cognito's `GetUser` API, which requires scopes our access token does not
 * carry and fails with `NotAuthorizedException`. The ID token already
 * contains `email`/`email_verified`/`sub` as claims, so no extra API call is
 * needed.
 *
 * @returns {Promise<{ username: string, email: string | undefined, accessToken: string, idToken: string, expiresAt: number | undefined } | null>}
 *   Resolves to `null` if no user is currently signed in.
 */
export async function checkCurrentUser() {
  let user;
  try {
    user = await getCurrentUser();
  } catch {
    console.info("[auth] No authenticated user.");
    return null;
  }

  const session = await fetchAuthSession();
  const accessToken = session.tokens?.accessToken?.toString();
  const idTokenObj = session.tokens?.idToken;
  const idToken = idTokenObj?.toString();
  const claims = idTokenObj?.payload;
  const email = claims?.email;
  const expiresAt = session.tokens?.accessToken?.payload?.exp;

  if (!accessToken) {
    console.warn("[auth] Signed in but no access token was found.");
  }
  if (!idToken) {
    console.warn("[auth] Signed in but no ID token was found.");
  }
  if (!expiresAt) {
    console.warn("[auth] Signed in but no token expiration was found.");
  }

  // Never log the tokens themselves or the email address; the sub/username
  // are identifiers, not credentials.
  if (import.meta.env.DEV) {
    console.info("[auth] Current user:", user.username);
    console.info("[auth] Sub:", claims?.sub ?? "(missing)");
    console.info(
      "[auth] Email verified:",
      claims?.email_verified ?? "(missing)",
    );
    console.info(
      "[auth] Token expires at:",
      expiresAt ? new Date(expiresAt * 1000).toISOString() : "(missing)",
    );
  }

  return { username: user.username, email, accessToken, idToken, expiresAt };
}

/**
 * Get the current Cognito ID token as a string, for attaching to API Gateway
 * requests as `Authorization: Bearer <idToken>`.
 *
 * The ID token is used rather than the access token because the deployed API
 * Gateway Cognito User Pool Authorizer accepts the ID token and rejects the
 * access token (`401 Unauthorized`) — see "Auth" in frontend/README.md.
 *
 * @returns {Promise<string | null>} `null` if no user is currently signed in.
 */
export async function getIdToken() {
  const session = await fetchAuthSession();
  return session.tokens?.idToken?.toString() ?? null;
}

/**
 * Get the current Cognito ID token and access token as strings, for the `token` and
 * `accessToken` query parameters of the status WebSocket. The `$connect` Lambda checks the
 * ID token's `at_hash` claim against the access token (see backend/open_connection/README.md).
 * Both come from a single `fetchAuthSession()` call, so a token refresh cannot pair an ID token
 * with an access token from a different set. The access token is never sent to the REST API,
 * whose authorizer accepts only the ID token.
 *
 * @returns {Promise<{ idToken: string | null, accessToken: string | null }>} Each value is
 *   `null` if no user is currently signed in or the session lacks that token.
 */
export async function getSessionTokens() {
  const session = await fetchAuthSession();
  return {
    idToken: session.tokens?.idToken?.toString() ?? null,
    accessToken: session.tokens?.accessToken?.toString() ?? null,
  };
}
