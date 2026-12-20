import { cookies } from "next/headers";
import Link from "next/link";
import { redirect } from "next/navigation";
import { harnessIdentity } from "../../../server/session.js";

export default async function ThreadLayout({ children }) {
  if (!harnessIdentity(await cookies())) redirect("/");
  return (
    <main>
      <header>
        <Link href="/">New chat</Link>
      </header>
      {children}
    </main>
  );
}
