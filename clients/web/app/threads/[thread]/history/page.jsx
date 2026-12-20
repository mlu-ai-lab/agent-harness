import { requireWebSession } from "../../../../server/sign-in.js";
import RunHistory from "../run-history.jsx";

export default async function HistoryPage({ params }) {
  await requireWebSession();
  const { thread } = await params;
  return <RunHistory key={thread} thread={thread} />;
}
