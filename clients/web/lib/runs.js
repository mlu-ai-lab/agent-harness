import { clientReplies } from "./client-session.js";
import { componentToolOffers } from "./component-tools.js";
import { InvalidEvent, readEvents } from "./agui.js";

const proxy = "/api/harness";
const runList = thread => `${proxy}/threads/${encodeURIComponent(thread)}/runs`;

export async function listRuns(thread, signal) {
  const response = await fetch(runList(thread), { cache: "no-store", signal });
  if (response.status === 404) throw new Error("Thread not found.");
  if (response.status === 401) throw new Error("Sign in to view run history.");
  if (!response.ok) throw new Error("Could not load run history.");
  return response.json();
}

async function post(path, body, signal, headers) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
  });
  if (!response.ok) throw new Error(`Harness request failed (${response.status}).`);
  return response.json();
}

export async function startRun(agent, task, signal, session) {
  const { thread_id: thread } = await post(`${proxy}/threads`, undefined, signal);
  const body = { agent, task, ...(session && { tools: componentToolOffers }) };
  const { run_id: run } = await post(runList(thread), body, signal, session?.headers);
  return { thread, run };
}

export async function resumeRun({ thread, run }, action, signal) {
  return post(`${runList(thread)}/${encodeURIComponent(run)}/resume`, action, signal);
}

export async function followRun({ thread, run }, onEvent, signal, { replayOnly = false, session } = {}) {
  const endpoint = `${runList(thread)}/${encodeURIComponent(run)}`;
  const url = endpoint + "/stream";
  const clientEvent = clientReplies(session, messages =>
    post(endpoint + "/resume", { messages }, signal, session.headers));
  let cursor;
  while (!signal.aborted) {
    const connection = new AbortController();
    const offline = () => connection.abort();
    window.addEventListener("offline", offline, { once: true });
    try {
      const response = await fetch(url, {
        headers: { ...session?.headers, ...(cursor && { "Last-Event-ID": cursor }) },
        signal: AbortSignal.any([signal, connection.signal]),
        cache: "no-store",
      });
      if (!response.ok) {
        if ([502, 503, 504].includes(response.status)) throw new TypeError("Harness offline");
        throw new Error(`Run stream failed (${response.status}).`);
      }
      for await (const { id, event } of readEvents(response.body)) {
        if (cursor && BigInt(id) <= BigInt(cursor)) continue;
        const done = onEvent(event);
        clientEvent(event);
        cursor = id;
        if (done) return;
      }
      if (replayOnly) return;
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof InvalidEvent || !(error instanceof TypeError) && !connection.signal.aborted) {
        throw error;
      }
    } finally {
      window.removeEventListener("offline", offline);
    }
    // A pause closes the stream. Poll for the next segment using the same cursor.
    await new Promise(resolve => setTimeout(resolve, 750));
  }
}
