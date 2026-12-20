// L7 evidence is a genuine pass with expectedStatus=passed. Playwright's
// overall success exit code also covers xfails and cannot establish that.
import { readFile } from "node:fs/promises";

const report = JSON.parse(await readFile("test-results/f1-results.json", "utf8"));

function specs(suite) {
  return [...(suite.specs ?? []), ...(suite.suites ?? []).flatMap(specs)];
}

const journey = report.suites.flatMap(specs).filter(spec => spec.title === "L7 real-model browser journey");
const [test] = journey.flatMap(spec => spec.tests);
const passed = journey.length === 1 && test?.expectedStatus === "passed"
  && test.results.length === 1 && test.results[0].status === "passed";
if (!passed) {
  console.error("L7 did not record a passing real-model browser journey.");
  process.exitCode = 1;
} else {
  console.log("L7 recorded a passing real-model browser journey.");
}
