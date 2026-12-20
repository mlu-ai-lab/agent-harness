"use client";

import { useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { componentTools } from "../lib/component-tools.js";

const views = ["Overview", "Summary", "Details"];

export default function ReportControls({ register }) {
  const [report, setReport] = useState({ view: "Overview", title: "", totals: false });
  const values = useRef(report);

  function update(key, value) {
    values.current = { ...values.current, [key]: value };
    setReport(values.current);
  }

  useEffect(() => {
    function control(id, label, operation, key, choices) {
      return {
        id, label, operation, choices,
        read: () => values.current[key],
        write: value => flushSync(() => update(key, operation === "click" ? !values.current[key] : value)),
      };
    }
    const tools = componentTools([
      control("report-view", "Report view", "choose", "view", views),
      control("report-title", "Report title", "type", "title"),
      control("show-totals", "Show totals", "click", "totals"),
      control("expired-component", "Temporary report view", "choose", "view", views),
    ]);
    tools.unregister("expired-component");
    register.current = tools;
    return () => { register.current = null; };
  }, [register]);

  return (
    <fieldset>
      <legend>Report</legend>
      <label>
        Report view
        <select value={report.view} onChange={event => update("view", event.target.value)}>
          {views.map(view => <option key={view}>{view}</option>)}
        </select>
      </label>
      <label>
        Report title
        <input value={report.title} onChange={event => update("title", event.target.value)} />
      </label>
      <label>
        <input type="checkbox" checked={report.totals} onChange={event => update("totals", event.target.checked)} />
        Show totals
      </label>
    </fieldset>
  );
}
