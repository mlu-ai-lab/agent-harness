"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { listRuns } from "../../../lib/runs.js";
import Chat from "../../chat.jsx";

export default function RunHistory({ thread, run }) {
  const [runs, setRuns] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    listRuns(thread, controller.signal).then(list => {
      if (!controller.signal.aborted) setRuns(list);
    }).catch(error => {
      if (!controller.signal.aborted) setError(error.message);
    });
    return () => controller.abort();
  }, [thread]);

  const selected = runs?.find(row => row.run_id === run);
  const threadPath = `/threads/${encodeURIComponent(thread)}`;

  return (
    <>
      <h1>Run history</h1>
      {error ? <p role="alert">{error}</p> : runs === null ? (
        <p role="status">Loading runs…</p>
      ) : runs.length === 0 ? <p>No runs yet.</p> : (
        <table className="run-history" aria-label="Thread runs">
          <thead>
            <tr><th scope="col">Run</th><th scope="col">Status</th><th scope="col">Chat</th></tr>
          </thead>
          <tbody>
            {runs.toReversed().map(({ run_id: id, status }) => (
              <tr key={id}>
                <th scope="row">{id}</th>
                <td>{status}</td>
                <td>
                  <Link href={`${threadPath}?run=${encodeURIComponent(id)}`}
                    aria-current={run === id ? "page" : undefined}>
                    Open run
                  </Link>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {selected && (
        <Chat key={run} initialRun={{ thread, run, status: selected.status }} />
      )}
      {run && runs && !selected && <p role="alert">Run not found.</p>}
    </>
  );
}
