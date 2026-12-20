"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { Card, readCard } from "../lib/a2ui.jsx";
import { clientSession } from "../lib/client-session.js";
import ReportControls from "./report-controls.jsx";
import { followRun, resumeRun, startRun } from "../lib/runs.js";

export default function Chat({ agent, initialRun }) {
  const [task, setTask] = useState("");
  const [sent, setSent] = useState("");
  const [messages, setMessages] = useState(new Map());
  const [cards, setCards] = useState([]);
  const [submitting, setSubmitting] = useState(false);
  const [status, setStatus] = useState(initialRun?.status ?? "");
  const [thread, setThread] = useState();
  const [error, setError] = useState("");
  const active = useRef(null);
  const controls = useRef(null);
  const session = useRef(null);

  useEffect(() => {
    if (initialRun) void watch(() => initialRun);
    return () => {
      active.current?.controller.abort();
      active.current = null;
    };
  }, [initialRun]);

  async function watch(load) {
    const controller = new AbortController();
    const execution = { controller, run: null, pause: null, submitted: false };
    active.current = execution;
    const receivedCards = new Map();
    const replayOnly = ["done", "stopped", "failed"].includes(initialRun?.status);

    setMessages(new Map());
    setCards([]);
    setSubmitting(false);
    setError("");
    setStatus(initialRun?.status ?? "starting");
    try {
      const client = replayOnly ? undefined : await (session.current ??= clientSession(controls));
      if (controller.signal.aborted) return;
      execution.run = await load(controller.signal, client);
      if (controller.signal.aborted) return;
      if (!initialRun) {
        const { thread, run } = execution.run;
        setThread(thread);
        window.history.replaceState(null, "", `/threads/${encodeURIComponent(thread)}?run=${encodeURIComponent(run)}`);
      }
      await followRun(execution.run, receive, controller.signal, { replayOnly, session: client });
    } catch (error) {
      if (!controller.signal.aborted) {
        setError(error.message);
        setStatus("disconnected");
      }
    } finally {
      if (active.current === execution) active.current = null;
    }

    function receive(event) {
      // A finished run's earlier segments can supply text, but its cards are settled.
      if (replayOnly && event.type !== "TEXT_MESSAGE_CONTENT") return false;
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
          if (event.outcome?.pendingToolCallIds?.length) {
            setStatus("paused");
            break;
          }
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
    void watch((signal, client) => startRun(agent, message, signal, client));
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
      {!initialRun && (
        <form onSubmit={send} className="composer">
          <label htmlFor="message">Message</label>
          <textarea id="message" rows={3} value={task} onChange={e => setTask(e.target.value)} />
          <button type="submit" disabled={busy || !task.trim()}>Send</button>
        </form>
      )}
      <ReportControls register={controls} />
      <p role="status" aria-label="Run status">{status}</p>
      {error && <p role="alert">{error}</p>}
      {thread && !initialRun && <Link href={`/threads/${encodeURIComponent(thread)}/history`}>Run history</Link>}
    </>
  );
}
