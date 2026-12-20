import { componentToolOffers } from "./component-tools.js";

const toolNames = new Set(componentToolOffers.map(tool => tool.name));
const offers = encodeURIComponent(JSON.stringify(componentToolOffers));

export async function clientSession(controls) {
  // Identity lasts for this page instance. Reloading cannot reuse a grant.
  const secret = crypto.randomUUID();
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(secret));
  const id = [...new Uint8Array(digest)].map(byte => byte.toString(16).padStart(2, "0")).join("");
  const headers = {
    "X-Client-Session": secret,
    "X-Client-Session-Id": id,
    "X-Client-Tools": offers,
  };
  return { id, headers, controls };
}

export function clientReplies(session, send) {
  if (!session) return () => {};
  const calls = new Map();
  const grants = new Set();
  const sent = new Set();
  let pending = [];

  function answer() {
    const messages = [];
    for (const id of pending) {
      const call = calls.get(id);
      if (!call || sent.has(id) || (call.name === "act" && !grants.has(id))) continue;
      sent.add(id);
      let result;
      try {
        result = session.controls.current?.execute(call.name, JSON.parse(call.args || "{}"))
          ?? { error: "component_unavailable" };
      } catch {
        result = { error: "invalid_arguments" };
      }
      messages.push({
        id: crypto.randomUUID(), role: "tool", toolCallId: id,
        content: JSON.stringify(result),
        ...(result.error ? { error: result.error } : {}),
      });
    }
    if (messages.length) void send(messages).catch(() => {
      // The run can expire without this app. Keep listening for its next segment.
    });
  }

  return event => {
    const id = event.toolCallId;
    switch (event.type) {
      case "TOOL_CALL_START":
        if (toolNames.has(event.toolCallName)) calls.set(id, { name: event.toolCallName, args: "" });
        break;
      case "TOOL_CALL_ARGS":
        if (calls.has(id)) calls.get(id).args += event.delta;
        break;
      case "CUSTOM":
        if (event.name === "client_tool_execution" && event.value.sessionId === session.id) {
          grants.add(event.value.toolCallId);
          answer();
        }
        break;
      case "RUN_FINISHED":
        pending = event.outcome?.pendingToolCallIds ?? [];
        answer();
        break;
      case "RUN_STARTED":
        pending = [];
        break;
    }
  };
}
