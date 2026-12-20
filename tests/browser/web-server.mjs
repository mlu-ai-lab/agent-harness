// The browser fixture owns the listener so the OS can allocate its port at bind.
import { once } from "node:events";
import { writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { signInProvider } from "../../clients/web/server/sign-in-provider.mjs";
import { tailscaleIngress } from "../../clients/web/server/tailscale-ingress.mjs";

const next = createRequire(new URL("../../clients/web/package.json", import.meta.url))("next");
const hostname = "127.0.0.1";
const app = next({ dev: process.env.NODE_ENV === "development", hostname });
await app.prepare();
const handle = app.getRequestHandler();
const server = createServer(signInProvider() === "tailscale" ? tailscaleIngress(handle) : handle);
server.listen(0, hostname);
await once(server, "listening");
await writeFile(process.argv[2], String(server.address().port));
