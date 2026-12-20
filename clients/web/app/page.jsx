import { developmentKey } from "../server/config.js";
import { signedIn } from "../server/sign-in.js";
import { signInProvider } from "../server/sign-in-provider.mjs";
import Chat from "./chat.jsx";

export default async function Home({ searchParams }) {
  const authenticated = await signedIn();
  const interactiveSignIn = signInProvider() === "google";
  const signInFailed = (await searchParams)["sign-in"] === "failed";

  return (
    <main>
      <header>
        <h1>Agent Harness</h1>
        {authenticated && interactiveSignIn && !developmentKey() && (
          <form action="/api/auth/sign-out" method="post">
            <button type="submit">Sign out</button>
          </form>
        )}
      </header>
      {authenticated ? <Chat agent={process.env.HARNESS_AGENT || "lead"} /> : interactiveSignIn ? (
        <form action="/api/auth/sign-in" method="post">
          {signInFailed && <p role="alert">Sign-in failed. Try signing in again.</p>}
          <button type="submit">Sign in</button>
        </form>
      ) : <p role="alert">This connection is not signed in.</p>}
    </main>
  );
}
