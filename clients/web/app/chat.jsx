"use client";

import { useEffect, useRef, useState } from "react";
import { followRun, startRun } from "../lib/runs.js";

export default function Chat({ agent }) {
  const [task, setTask] = useState("");
  const [sent, setSent] = useState("");
  const [messages, setMessages] = useState(new Map());
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const active = useRef(null);

  useEffect(() => () => active.current?.abort(), []);

  function receive(event) {
    switch (event.type) {
      case "TEXT_MESSAGE_CONTENT":
        setMessages(previous => {
          const next = new Map(previous);
          next.set(event.messageId, (next.get(event.messageId) ?? "") + event.delta);
          return next;
        });
        break;
      case "RUN_STARTED":
        setStatus("running");
        break;
      case "RUN_FINISHED":
        if (event.outcome?.type === "interrupt") {
          setStatus("paused");
          break;
        }
        setStatus(event.result?.status ?? "done");
        return true;
      case "RUN_ERROR":
        setStatus("failed");
        setError(event.message);
        return true;
    }
    return false;
  }

  async function send(event) {
    event.preventDefault();
    const message = task.trim();
    if (!message || active.current) return;
    const controller = new AbortController();
    active.current = controller;
    setSent(message);
    setTask("");
    setMessages(new Map());
    setError("");
    setStatus("starting");
    try {
      const run = await startRun(agent, message, controller.signal);
      await followRun(run, receive, controller.signal);
    } catch (error) {
      if (!controller.signal.aborted) {
        setError(error.message);
        setStatus("disconnected");
      }
    } finally {
      active.current = null;
    }
  }

  const busy = ["starting", "running", "paused"].includes(status);

  return (
    <>
      <div role="log" aria-label="Chat">
        {sent && <p className="user-message">{sent}</p>}
        {[...messages].map(([id, text]) => <p key={id}>{text}</p>)}
      </div>
      <form onSubmit={send} className="composer">
        <label htmlFor="message">Message</label>
        <textarea id="message" rows={3} value={task} onChange={e => setTask(e.target.value)} />
        <button type="submit" disabled={busy || !task.trim()}>Send</button>
      </form>
      <p role="status" aria-label="Run status">{status}</p>
      {error && <p role="alert">{error}</p>}
    </>
  );
}
