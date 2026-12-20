import { NextResponse } from "next/server";
import { signInProvider } from "../../../../server/sign-in-provider.mjs";
import { sameOriginMutation } from "../../../../server/config.js";
import { authorization } from "../../../../server/oidc.js";
import { rememberFlow } from "../../../../server/session.js";

export async function POST(request) {
  if (signInProvider() !== "google") return new Response(null, { status: 404 });
  if (!sameOriginMutation(request)) return new Response("Forbidden", { status: 403 });
  try {
    const { url, flow } = await authorization();
    const response = NextResponse.redirect(url, 303);
    response.headers.set("Cache-Control", "no-store");
    rememberFlow(response, flow);
    return response;
  } catch {
    return new Response("Sign-in provider unavailable", { status: 503 });
  }
}
