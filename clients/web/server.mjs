// W1–W6 interface stub. The process binds and answers HTTP before a test probes a feature.
import { createServer } from "node:http";

const port = Number(process.env.PORT);
if (!Number.isInteger(port) || port <= 0) {
  throw new Error("PORT must name a local port");
}

createServer((request, response) => {
  if (request.url === "/healthz") {
    response.writeHead(200).end("ok");
    return;
  }
  response.writeHead(501, { "Content-Type": "application/json" });
  response.end(JSON.stringify({ error: "F1WebNotImplemented" }));
}).listen(port, "127.0.0.1");
