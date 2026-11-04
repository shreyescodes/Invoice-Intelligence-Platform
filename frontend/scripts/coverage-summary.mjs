// Prints the Vitest coverage totals as a Markdown table (for the GitHub Actions job summary).
import { readFileSync } from "node:fs";

const { total } = JSON.parse(readFileSync(new URL("../coverage/coverage-summary.json", import.meta.url), "utf8"));
const rows = ["lines", "statements", "functions", "branches"].map((metric) => `| ${metric} | ${total[metric].pct}% |`);
console.log(["### Frontend coverage", "", "| Metric | Covered |", "|---|---|", ...rows].join("\n"));
