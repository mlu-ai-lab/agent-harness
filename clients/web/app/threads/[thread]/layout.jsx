import Link from "next/link";

export default function ThreadLayout({ children }) {
  return (
    <main>
      <header>
        <Link href="/">New chat</Link>
      </header>
      {children}
    </main>
  );
}
