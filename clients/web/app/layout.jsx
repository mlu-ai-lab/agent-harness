import "./styles.css";

export const dynamic = "force-dynamic";

export const metadata = { title: "Agent Harness" };

export default function Layout({ children }) {
  return <html lang="en"><body>{children}</body></html>;
}
