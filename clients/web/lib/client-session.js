import { componentToolOffers } from "./component-tools.js";

const toolNames = new Set(componentToolOffers.map(tool => tool.name));
const offers = encodeURIComponent(JSON.stringify(componentToolOffers));

export async function clientSession(controls) {
  // Identity lasts for this page instance. Reloading cannot reuse a grant.
  const secret = crypto.randomUUID();
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(secret));
  const id = "sha256:" + [...new Uint8Array(digest)].map(byte => byte.toString(16).padStart(2, "0")).join("");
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
  const results = new Map();
  const accepted = new Set();
  let pending = [];
  let mixed = [];
  let busy = false;
  let segment = 0;

  async function answer() {
    if (busy) return;
    const messages = [];
    for (const id of pending) {
      const call = calls.get(id);
      if (!call || accepted.has(id) || (call.name === "act" && !grants.has(id))) continue;
      if (results.has(id)) {
        messages.push(results.get(id));
        continue;
      }
      let result;
      try {
        result = session.controls.current?.execute(call.name, JSON.parse(call.args || "{}"))
          ?? { error: "component_unavailable" };
      } catch {
        result = { error: "invalid_arguments" };
      }
      const message = {
        id: crypto.randomUUID(), role: "tool", toolCallId: id,
        content: JSON.stringify(result),
        ...(result.error ? { error: result.error } : {}),
      };
      results.set(id, message);
      messages.push(message);
    }
    if (!messages.length) return;
    busy = true;
    const attempted = segment;
    try {
      await send(messages);
      for (const message of messages) accepted.add(message.toolCallId);
    } catch {
      // Retry a reply only if the next segment still names its call as pending.
      // Its outcome is held locally so a mutating action is never repeated.
    } finally {
      busy = false;
      if (attempted !== segment || pending.some(id => grants.has(id) && !results.has(id))) {
        void answer();
      }
    }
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
        if (event.name === "client_tools_pending") mixed = event.value;
        if (event.name === "client_tool_execution" && event.value.sessionId === session.id) {
          grants.add(event.value.toolCallId);
          void answer();
        }
        break;
      case "RUN_FINISHED":
        pending = event.outcome?.pendingToolCallIds ?? mixed;
        segment += 1;
        void answer();
        break;
      case "RUN_STARTED":
        pending = [];
        mixed = [];
        break;
    }
  };
}
