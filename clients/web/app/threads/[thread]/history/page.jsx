import RunHistory from "../run-history.jsx";

export default async function HistoryPage({ params }) {
  const { thread } = await params;
  return <RunHistory key={thread} thread={thread} />;
}
