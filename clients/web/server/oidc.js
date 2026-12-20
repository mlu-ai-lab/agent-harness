import "server-only";
import * as oidc from "openid-client";
import { loopback, webOrigin } from "./config.js";

const callbackPath = "/api/auth/callback/oidc";
let configuration;

async function discover() {
  const issuer = new URL(process.env.OIDC_ISSUER || "https://accounts.google.com");
  const { OIDC_CLIENT_ID: id, OIDC_CLIENT_SECRET: secret } = process.env;
  if (!id || !secret) throw new Error("OIDC client is unconfigured");
  const execute = [oidc.enableNonRepudiationChecks];
  if (issuer.protocol === "http:" && loopback(issuer) && loopback(webOrigin())) {
    execute.push(oidc.allowInsecureRequests);
  }
  return oidc.discovery(issuer, id, secret, oidc.ClientSecretPost(secret), { execute });
}

function provider() {
  configuration ??= discover().catch(error => {
    configuration = undefined;
    throw error;
  });
  return configuration;
}

export async function authorization() {
  const config = await provider();
  const flow = {
    pkceCodeVerifier: oidc.randomPKCECodeVerifier(),
    expectedState: oidc.randomState(),
    expectedNonce: oidc.randomNonce(),
  };
  const url = oidc.buildAuthorizationUrl(config, {
    redirect_uri: new URL(callbackPath, webOrigin()).href,
    scope: "openid",
    code_challenge: await oidc.calculatePKCECodeChallenge(flow.pkceCodeVerifier),
    code_challenge_method: "S256",
    state: flow.expectedState,
    nonce: flow.expectedNonce,
  });
  return { url, flow };
}

export async function exchange(search, flow) {
  const callback = new URL(callbackPath, webOrigin());
  callback.search = search;
  const tokens = await oidc.authorizationCodeGrant(await provider(), callback, flow);
  return { token: tokens.id_token, expiresAt: tokens.claims().exp * 1000 };
}
