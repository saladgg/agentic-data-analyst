import "server-only";
import * as client from "openid-client";
import { getConfig } from "@/server/config";
import type { SignInAttempt } from "@/server/session";

/** Sign-in with any OpenID Connect provider (authorization code + PKCE). */

let discovered: Promise<client.Configuration> | undefined;

function provider(): Promise<client.Configuration> {
  const { oidc } = getConfig();
  if (oidc === null) throw new Error("Sign-in is not configured.");
  discovered ??= client
    .discovery(oidc.issuer, oidc.clientId, oidc.clientSecret, undefined, {
      // Plain http passes readConfig in development only.
      execute: oidc.issuer.protocol === "http:" ? [client.allowInsecureRequests] : [],
    })
    .catch((error: unknown) => {
      discovered = undefined; // Ask again next time.
      throw error;
    });
  return discovered;
}

const callbackUrl = () => new URL("/auth/callback", getConfig().baseUrl!);

export async function startSignIn(
  next: string,
): Promise<{ url: URL; attempt: SignInAttempt }> {
  const attempt = {
    state: client.randomState(),
    nonce: client.randomNonce(),
    verifier: client.randomPKCECodeVerifier(),
    next,
  };
  const url = client.buildAuthorizationUrl(await provider(), {
    redirect_uri: callbackUrl().href,
    scope: "openid profile",
    state: attempt.state,
    nonce: attempt.nonce,
    code_challenge: await client.calculatePKCECodeChallenge(attempt.verifier),
    code_challenge_method: "S256",
  });
  return { url, attempt };
}

/** The signed-in person's name. Throws when the answer isn't valid. */
export async function finishSignIn(
  search: string,
  attempt: SignInAttempt,
): Promise<string> {
  const url = callbackUrl();
  url.search = search;
  const tokens = await client.authorizationCodeGrant(await provider(), url, {
    expectedState: attempt.state,
    expectedNonce: attempt.nonce,
    pkceCodeVerifier: attempt.verifier,
    idTokenExpected: true,
  });
  const claims = tokens.claims()!;
  const name = claims.name ?? claims.preferred_username ?? claims.sub;
  return String(name).slice(0, 100);
}

/** Where to go to end the provider's session too, if it supports that. */
export async function signOutUrl(): Promise<URL> {
  const { oidc, baseUrl } = getConfig();
  const home = new URL("/sign-in", baseUrl!);
  const configuration = await provider();
  if (!configuration.serverMetadata().end_session_endpoint) return home;
  return client.buildEndSessionUrl(configuration, {
    client_id: oidc!.clientId,
    post_logout_redirect_uri: home.href,
  });
}
