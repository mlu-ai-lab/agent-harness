import { forward } from "../../../../server/harness.js";

export async function GET(request, { params }) {
  return forward(request, (await params).path);
}

export const POST = GET;
