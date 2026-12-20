export function GET() {
  return new Response("agent-harness:web", { headers: { "Cache-Control": "no-store" } });
}
