#!/usr/bin/env node
// Fails when docs/product is behind the code:
//   - every forward migration needs its file name, in backticks, in 05-backend-schema.md (ledger)
//   - every workflow file needs its name, in backticks, in 03-app-flow.md
// No dependencies. Run from the repo root: node scripts/check-product-docs.mjs
import { readFileSync, readdirSync } from "node:fs";

const MIGRATIONS = "swift_api_pipeline/migrations";
const WORKFLOWS = ".github/workflows";
const SCHEMA_DOC = "docs/product/05-backend-schema.md";
const FLOW_DOC = "docs/product/03-app-flow.md";

const schemaDoc = readFileSync(SCHEMA_DOC, "utf8");
const flowDoc = readFileSync(FLOW_DOC, "utf8");

const migrations = readdirSync(MIGRATIONS).filter(
  (f) => /^\d{3}_.*\.sql$/.test(f) && !f.endsWith("_ROLLBACK.sql"),
);
const workflows = readdirSync(WORKFLOWS).filter((f) => /\.ya?ml$/.test(f));

const problems = [
  ...migrations
    .filter((f) => !schemaDoc.includes(`| ${f.slice(0, 3)} | \`${f}\` |`))
    .map((f) => `${MIGRATIONS}/${f} has no ledger row in ${SCHEMA_DOC} §6`),
  ...workflows
    .filter((f) => !flowDoc.includes("`" + f + "`"))
    .map((f) => `${WORKFLOWS}/${f} is missing from ${FLOW_DOC} §3`),
];

if (problems.length) {
  console.error("docs/product is out of date:\n" + problems.map((p) => "  - " + p).join("\n"));
  console.error("\nUpdate the docs in the same PR (see docs/product/README.md).");
  process.exit(1);
}
console.log(`docs/product is current: ${migrations.length} migrations, ${workflows.length} workflows.`);
