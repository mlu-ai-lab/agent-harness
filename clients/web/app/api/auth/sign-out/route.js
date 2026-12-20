import { NextResponse } from "next/server";
import { signInProvider } from "../../../../server/sign-in-provider.mjs";
import { sameOriginMutation, webOrigin } from "../../../../server/config.js";
import { endSession } from "../../../../server/session.js";

export async function POST(request) {
  if (signInProvider() !== "google") return new Response(null, { status: 404 });
  if (!sameOriginMutation(request)) return new Response("Forbidden", { status: 403 });
  const response = NextResponse.redirect(new URL("/", webOrigin()), 303);
  response.headers.set("Cache-Control", "no-store");
  endSession(response, request.cookies);
  return response;
}
