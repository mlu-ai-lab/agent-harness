// Plain-word labels for /statechart charts of Ledger.tla (pass this file as its view).
const where = {
  idle: "not started",
  get: "reading the row",
  start: "claiming the key",
  send: "calling the tool",
  finish: "recording the result",
  clear: "clearing its claim",
  return: "returned, not saved yet",
  done: "result saved",
  crashed: "crashed",
  fenced: "stopped by StaleFence",
};

const row = (l) => (l.status === "done" ? `done (${l.result.kind})` : l.status === "absent" ? "no row" : "started");

export const title = "One write tool call through the idempotency ledger";

export const state = (v) => {
  const regions = { "Ledger row": row(v.ledger) };
  for (const [e, pc] of Object.entries(v.pc)) regions[`Execution ${e}`] = where[pc];
  regions.Service = `${v.sent} request(s) arrived`;
  regions.Brain = v.saved.kind === "none" ? "waiting" : `told ${v.saved.kind}`;
  return regions;
};

export const step = (action, from, to) => {
  const [, name, e] = action.match(/^(\w+)(?:\((\d+)\))?/) ?? [];
  const who = `execution ${e}`;
  switch (name) {
    case "StepStarts":
      return e === "1" ? "the step starts" : `the step starts again (${who})`;
    case "Get":
      return `${who} reads the row`;
    case "Start":
      return to.ledger.status === from.ledger.status ? `${who} finds the key taken` : `${who} claims the key`;
    case "Send": {
      const reached = to.sent > from.sent ? "reaches the service" : "sends nothing";
      const got = to.pc[e] === "send" ? "retried" : to.pending[e].kind;
      return `${who}'s tool call ${reached}, ${got}`;
    }
    case "Finish":
      return to.ledger.status === from.ledger.status
        ? `${who}'s record changes nothing`
        : `${who} records ${to.pending[e].kind}`;
    case "Clear":
      return `${who} clears the key`;
    case "Save":
      return `the runtime saves ${who}'s result`;
    case "Refuse":
      return `${who}'s token is stale: StaleFence, nothing written`;
    case "Release":
      return ["done", "crashed", "fenced"].includes(from.pc[e])
        ? `${who} releases the thread's lock`
        : `${who} loses the thread's lock while it runs`;
    case "Crash":
      return `${who} crashes`;
    default:
      return null;
  }
};
