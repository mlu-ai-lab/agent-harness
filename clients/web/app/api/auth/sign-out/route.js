import { NextResponse } from "next/server";
import { sameOriginMutation, webOrigin } from "../../../../server/config.js";
import { endSession } from "../../../../server/session.js";

export async function POST(request) {
  if (!sameOriginMutation(request)) return new Response("Forbidden", { status: 403 });
  const response = NextResponse.redirect(new URL("/", webOrigin()), 303);
  response.headers.set("Cache-Control", "no-store");
  endSession(response, request.cookies);
  return response;
}
