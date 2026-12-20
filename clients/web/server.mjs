// Loopback launcher for the local app and scripted browser journey.
import { createServer } from "node:http";
import next from "next";
import { signInProvider } from "./server/sign-in-provider.mjs";
import { tailscaleIngress } from "./server/tailscale-ingress.mjs";

const port = Number(process.env.PORT ?? 3000);
if (!Number.isInteger(port) || port <= 0 || port > 65535) {
  throw new Error("PORT must name a local port");
}

const hostname = "127.0.0.1";
const dev = process.env.NODE_ENV === "development";
const app = next({ dev, hostname, port, webpack: dev && process.env.WEB_DEV_BUNDLER === "webpack" });
await app.prepare();
const handle = app.getRequestHandler();
createServer(signInProvider() === "tailscale" ? tailscaleIngress(handle) : handle)
  .listen(port, hostname);
