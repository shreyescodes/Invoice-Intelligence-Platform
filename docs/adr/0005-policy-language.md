# 0005. Approval policy is written in a small typed rule language

- Status: accepted
- Date: 2026-11-03

## Context

The straight-through rules (when an invoice may skip review) and the delegation-of-authority rules
(who may approve what) were Python in `services/policy.py`. Only the thresholds were configurable.
The rules AP teams ask for are mostly shaped like "review if X" or "only admins may approve if Y":

- sampling a vendor's invoices for a quarter
- requiring an administrator for price variances
- flagging due dates that undercut agreed payment terms

Each of these needed a code change and a release.

We considered these options:

- **Configuration flags.** One flag per rule grows without limit and can't combine conditions.
- **A general-purpose rule engine or embedded scripting (Python `eval`, Lua, JSON-logic).** Scripting
  can do anything, including fail at runtime or reach outside its inputs. JSON-logic is safe but
  unpleasant to write, and it reports mistakes only when an invoice happens to hit them.
- **A small, purpose-built language,** limited to expressions over a declared schema, with three
  actions.

## Decision

Write the policy in a small language ([reference](../policy-language.md)), compiled by `app/policylang`:

- **Statically typed against a schema** declared by the application. Unknown fields, impossible enum
  comparisons (`status == "failed"`), wrong-typed operations, invalid format specs and actions in the
  wrong policy are compile errors with line, column and a suggestion. The API and the worker don't
  start with a policy that doesn't compile, and `iip check-policy` runs the same checks in CI or
  before a deploy.
- **Total at runtime.** There are no loops except over input lists and no user-defined functions.
  Inputs are validated against the schema on entry, and missing values and impossible operations
  (division by zero) produce a missing value rather than an exception. A compiled policy can't crash
  the pipeline or an approval.
- **SQL-style missing values** (three-valued logic). A rule fires only when its condition is true, so a
  rule never fires because data is missing.
- **Decimal arithmetic**, matching how money is handled everywhere else.
- **Hard controls stay in code.** Segregation of duties and the approver-role requirement are not
  expressible as rules, so a policy file can't weaken them.
- The default policy file reproduces the previous hard-coded behaviour exactly. A randomized test
  compares it with the old implementation.

## Consequences

- AP policy changes become a reviewed edit to one file, with compile-time feedback instead of a code
  change.
- Every automated decision records the policy version (a hash of the file), so audits can tie a
  decision to the exact rules in force.
- The language is another thing to maintain: about 2,000 lines, plus 650 lines of tests. It is deliberately
  small; new features (more inputs, functions) are added only when a real rule needs them.
- Rules see a snapshot of the invoice. Rules that need history (for example "first invoice from this
  vendor") need a new input to be declared and populated in `services/policy.py`.
