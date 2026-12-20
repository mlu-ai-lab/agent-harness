import { NextResponse } from "next/server";
import { sameOriginMutation } from "../../../../server/config.js";
import { authorization } from "../../../../server/oidc.js";
import { rememberFlow } from "../../../../server/session.js";

export async function POST(request) {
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
