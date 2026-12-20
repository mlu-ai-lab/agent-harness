"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Card, readCard } from "../lib/a2ui.jsx";
import { followRun, resumeRun, startRun } from "../lib/runs.js";

const currentRunKey = "agent-harness.current-run";

function savedRun() {
  try {
    const value = JSON.parse(sessionStorage.getItem(currentRunKey));
    if (typeof value?.thread === "string" && typeof value.run === "string") return value;
  } catch {
    // The chat still works when browser storage is unavailable.
  }
}

function rememberRun(run) {
  try {
    sessionStorage.setItem(currentRunKey, JSON.stringify(run));
  } catch {
    // Reload recovery is optional when browser storage is unavailable.
  }
}

export default function Chat({ agent }) {
  const [task, setTask] = useState("");
  const [sent, setSent] = useState("");
  const [messages, setMessages] = useState(new Map());
  const [cards, setCards] = useState([]);
  const [submitting, setSubmitting] = useState(false);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const active = useRef(null);

  useEffect(() => {
    const run = savedRun();
    if (run) void watch(() => run);
    return () => {
      active.current?.controller.abort();
      active.current = null;
    };
  }, []);

  async function watch(load) {
    const controller = new AbortController();
    const execution = { controller, run: null, pause: null, submitted: false };
    active.current = execution;
    const receivedCards = new Map();

    setMessages(new Map());
    setCards([]);
    setError("");
    setStatus("starting");
    try {
      execution.run = await load(controller.signal);
      if (controller.signal.aborted) return;
      rememberRun(execution.run);
      await followRun(execution.run, receive, controller.signal);
    } catch (error) {
      if (!controller.signal.aborted) {
        setError(error.message);
        setStatus("disconnected");
      }
    } finally {
      if (active.current === execution) active.current = null;
    }

    function receive(event) {
      switch (event.type) {
        case "CUSTOM": {
          const card = readCard(event, execution.run.run);
          if (card) receivedCards.set(card.id, card);
          break;
        }
        case "TEXT_MESSAGE_CONTENT":
          setMessages(previous => {
            const next = new Map(previous);
            next.set(event.messageId, (next.get(event.messageId) ?? "") + event.delta);
            return next;
          });
          break;
        case "RUN_STARTED":
          execution.pause = null;
          setCards([]);
          setSubmitting(false);
          setError("");
          setStatus("running");
          break;
        case "RUN_FINISHED":
          if (event.outcome?.type === "interrupt") {
            const open = event.outcome.interrupts.flatMap(({ id }) =>
              receivedCards.has(id) ? [receivedCards.get(id)] : []);
            execution.pause = new Set(open.map(card => card.surface));
            execution.submitted = false;
            setCards(open);
            setSubmitting(false);
            setStatus("paused");
            break;
          }
          setCards([]);
          setStatus(event.result?.status ?? "done");
          return true;
        case "RUN_ERROR":
          setCards([]);
          setStatus("failed");
          setError(event.message);
          return true;
      }
      return false;
    }
  }

  const submitAction = useCallback(async message => {
    const execution = active.current;
    const pause = execution?.pause;
    if (!pause?.has(message.action.surfaceId) || execution.submitted) return;
    execution.submitted = true;
    setSubmitting(true);
    setError("");
    try {
      await resumeRun(execution.run, message, execution.controller.signal);
    } catch (error) {
      if (active.current === execution && execution.pause === pause) {
        execution.submitted = false;
        setSubmitting(false);
        setError(error.message);
      }
    }
  }, []);

  function send(event) {
    event.preventDefault();
    const message = task.trim();
    if (!message || active.current) return;
    setSent(message);
    setTask("");
    void watch(signal => startRun(agent, message, signal));
  }

  const busy = ["starting", "running", "paused"].includes(status);

  return (
    <>
      <div role="log" aria-label="Chat">
        {sent && <p className="user-message">{sent}</p>}
        {[...messages].map(([id, text]) => <p key={id}>{text}</p>)}
        {cards.map(card => (
          <Card key={card.surface} card={card} disabled={submitting || status !== "paused"} onAction={submitAction} />
        ))}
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
