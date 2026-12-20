import { requireWebSession } from "../../../../server/session.js";
import RunHistory from "../run-history.jsx";

export default async function HistoryPage({ params }) {
  await requireWebSession();
  const { thread } = await params;
  return <RunHistory key={thread} thread={thread} />;
}
