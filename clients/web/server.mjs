// Loopback launcher for the local app and scripted browser journey.
import { createServer } from "node:http";
import next from "next";

const port = Number(process.env.PORT ?? 3000);
if (!Number.isInteger(port) || port <= 0 || port > 65535) {
  throw new Error("PORT must name a local port");
}

const hostname = "127.0.0.1";
const app = next({ dev: process.env.NODE_ENV === "development", hostname, port });
await app.prepare();
const handle = app.getRequestHandler();
createServer((request, response) => {
  // Explicit provider selection belongs to #437. Keep health checks independent.
  if (process.env.WEB_SIGN_IN && request.url === "/") {
    response.writeHead(501, { "Content-Type": "application/json" });
    response.end(JSON.stringify({ error: "F2SignInNotImplemented" }));
    return;
  }
  return handle(request, response);
}).listen(port, hostname);
