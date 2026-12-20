import RunHistory from "./run-history.jsx";

export default async function ThreadPage({ params, searchParams }) {
  const { thread } = await params;
  const { run } = await searchParams;
  return <RunHistory key={thread} thread={thread} run={typeof run === "string" ? run : undefined} />;
}
