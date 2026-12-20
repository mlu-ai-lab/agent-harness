import { cookies } from "next/headers";
import { developmentKey } from "../server/config.js";
import { harnessIdentity } from "../server/session.js";
import Chat from "./chat.jsx";

export default async function Home({ searchParams }) {
  const signedIn = Boolean(harnessIdentity(await cookies()));
  const signInFailed = (await searchParams)["sign-in"] === "failed";

  return (
    <main>
      <header>
        <h1>Agent Harness</h1>
        {signedIn && !developmentKey() && (
          <form action="/api/auth/sign-out" method="post">
            <button type="submit">Sign out</button>
          </form>
        )}
      </header>
      {signedIn ? <Chat agent={process.env.HARNESS_AGENT || "lead"} /> : (
        <form action="/api/auth/sign-in" method="post">
          {signInFailed && <p role="alert">Sign-in failed. Try signing in again.</p>}
          <button type="submit">Sign in</button>
        </form>
      )}
    </main>
  );
}
