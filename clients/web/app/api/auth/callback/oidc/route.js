import { NextResponse } from "next/server";
import { signInProvider } from "../../../../../server/sign-in-provider.mjs";
import { webOrigin } from "../../../../../server/config.js";
import { exchange } from "../../../../../server/oidc.js";
import { clearFlow, startSession, takeFlow } from "../../../../../server/session.js";

export async function GET(request) {
  if (signInProvider() !== "google") return new Response(null, { status: 404 });
  const landing = new URL("/", webOrigin());
  const flow = takeFlow(request.cookies);
  if (flow) {
    try {
      const session = await exchange(request.nextUrl.search, flow);
      const response = NextResponse.redirect(landing, 303);
      response.headers.set("Cache-Control", "no-store");
      clearFlow(response);
      startSession(response, request.cookies, session);
      return response;
    } catch {
      // Keep provider and token exchange details on the server.
    }
  }
  landing.searchParams.set("sign-in", "failed");
  const response = NextResponse.redirect(landing, 303);
  response.headers.set("Cache-Control", "no-store");
  clearFlow(response);
  return response;
}
