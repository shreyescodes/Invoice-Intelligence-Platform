# Policy language

The rules that decide what happens to an invoice after validation live in a policy file, not in code.
These rules decide which invoices need a human, which extra checks run, and who may approve what.
The platform ships with [`default_policy.rules`](../backend/app/services/default_policy.rules). To
change the policy, copy that file, edit the copy and set `POLICY_FILE` to its path.

```
policy routing

rule above_auto_approval_limit
  when invoice.total > config.auto_approve_limit
  review "Amount exceeds the auto-approval limit of {config.auto_approve_limit:,.0f}"
```

Every rule is compiled and type-checked before anything runs. A misspelt field, a comparison that can
never be true or a message in the wrong format is reported with its line and column. The API and the
worker refuse to start with a policy that doesn't compile. Check a file before deploying it:

```bash
iip check-policy path/to/policy.rules
```

```
2 errors in policy.rules

policy.rules:5:24: error: "failed" is never a value of check.status; did you mean 'fail'? (it is one of "pass", "warn", "fail")
    5 |   when check.status == "failed"
      |                        ^^^^^^^^

policy.rules:9:16: error: invoice has no field 'totl'; did you mean 'total'? (fields: number, po_number, vendor_name, ...)
    9 |   when invoice.totl > 50000
      |                ^^^^
```

## Policies and rules

A file contains up to three policies. Each is a list of rules, evaluated in file order.

| Policy | Runs | Actions | Effect |
|---|---|---|---|
| `checks` | after validation and risk scoring | `warn`, `fail` | Adds a check to the invoice, shown to reviewers next to the built-in ones. The rule name, upper-cased, is the check code. Optional. |
| `routing` | after `checks` | `review` | Each rule that fires is a reason the invoice goes to review. An invoice is approved automatically only if no rule fires. Required. |
| `approval` | when someone clicks Approve | `deny` | The first rule that fires blocks the approval, and its message is shown to the user. Required. |

```
rule <name>
  [for <item> in <list>]
  when <condition>
  <action> <message>
```

- A rule fires when its condition is **true**. If the condition is false or can't be decided
  (see [missing values](#missing-values)), the rule doesn't fire.
- With `for`, the rule is evaluated once per list item and can fire once per item.
- The message is text, usually a template: `"Total {invoice.total:,.2f}"`.
- Rule names are unique across the file. A `checks` rule can't reuse a built-in check code such as
  `DATES` or `PRICE_MATCH`.
- `#` starts a comment.

Two controls are enforced in code: only approvers and administrators can approve, and nobody can
approve an invoice they uploaded. Approval rules can add restrictions but can't remove these.

## What rules can read

| Name | Type | |
|---|---|---|
| `invoice.number`, `invoice.po_number` | text? | as extracted |
| `invoice.vendor_name`, `invoice.vendor_tax_id` | text? | as printed on the invoice |
| `invoice.currency` | text | ISO code, e.g. `"INR"` |
| `invoice.date`, `invoice.due_date` | date? | |
| `invoice.subtotal`, `invoice.tax`, `invoice.total` | number? | |
| `invoice.lines` | list of line | `line.number`, `.description`, `.quantity`, `.unit_price`, `.amount`, `.po_item` (text?) |
| `vendor` | vendor? | missing when the vendor isn't in the vendor master |
| `vendor.erp_id`, `vendor.name`, `vendor.currency` | text | |
| `vendor.tax_id`, `vendor.city` | text? | |
| `vendor.payment_terms_days` | number | |
| `checks` | list of check | `check.code` (text), `check.status` (`"pass"`, `"warn"` or `"fail"`), `check.message` (text). In the `checks` policy, the built-in checks only. |
| `anomaly.score` | number? | 0 to 1; missing when there was too little data to score |
| `anomaly.reasons` | list of text | |
| `extraction.confidence` | number? | 0 to 1 |
| `extraction.method` | text? | |
| `config.auto_approve_limit`, `config.approver_limit`, `config.anomaly_review_threshold`, `config.min_extraction_confidence`, `config.price_tolerance_pct`, `config.amount_tolerance` | number | from the environment variables of the same name, so limits can be tuned without editing the file |
| `today` | date | |
| `approver.role` | `"admin"`, `"approver"`, `"clerk"` or `"viewer"` | `approval` policy only |
| `approver.email`, `approver.name` | text | `approval` policy only |

A type ending in `?` may be missing.

## Expressions

| | |
|---|---|
| Numbers | `250000`, `1_000_000`, `0.5`. Decimal, never floating point, so `0.1 + 0.2 == 0.3` is true. |
| Text | `"..."` or `'...'`. Escapes: `\"`, `\'`, `\\`, `\n`, `\t`. |
| Durations | `30 days`, `1 day`. Whole days only. |
| True/false | `true`, `false` |
| Lists | `["pass", "warn"]`, `[5, 12, 18, 28]` |
| Arithmetic | `+ - * /` on numbers. `+` joins text. `date ± duration` gives a date, `date - date` gives a duration, and `number * duration` gives a duration. |
| Comparison | `== != < <= > >=`, `x in [...]`, `x not in [...]`. Comparisons can't be chained: write `a < b and b < c`. |
| Logic | `and`, `or`, `not` |
| Missing values | `x is null`, `x is not null`, `x ?? default` |

Precedence, from loosest to tightest: `or`, `and`, `not`, comparisons, `??`, `+ -`, `* /`, unary `-`, then
field access `.`.

### Functions

| | |
|---|---|
| `abs(n)`, `round(n)`, `round(n, places)`, `min(a, b, ...)`, `max(a, b, ...)` | numbers (`round` rounds half up) |
| `len(list or text)` | number |
| `lower(t)`, `upper(t)` | text |
| `contains(t, part)`, `starts_with(t, prefix)` | true/false, ignoring case |
| `days(duration)` | number of days |
| `any(x in list: condition)`, `all(x in list: condition)` | true/false |
| `count(x in list: condition)` | how many items match |
| `sum(x in list: number)` | total |

### Message templates

`{expression}` inserts a value; `{expression:format}` formats it with a
[Python format spec](https://docs.python.org/3/library/string.html#formatspec):

| Template | Shows |
|---|---|
| `{invoice.total:,.2f}` | `96,170.00` |
| `{extraction.confidence:.0%}` | `74%` |
| `{invoice.date:%d %b %Y}` | `01 Mar 2026` |
| `{days(today - invoice.date)}` | `35` |

A missing value shows as `n/a`. Write `{{` and `}}` for literal braces. Inside a template, use the
other kind of quote for text: `"... {vendor.name ?? 'unknown vendor'} ..."`.

### Constants

```
const SMALL_INVOICE = 10_000
const GST_SLABS = [0, 5, 12, 18, 28]
```

Constants are declared at the top level and computed once, when the file is compiled. They can use
other constants but no invoice data.

## Missing values

Some data can be missing: an invoice without a printed total, a vendor that isn't in the vendor master.
Missing values behave like SQL `NULL`:

- Arithmetic and comparisons with a missing value give a missing result: if `invoice.total` is
  missing, `invoice.total > 1000` is missing, so a rule with that condition doesn't fire.
- `and` / `or` decide when they can: `false and <missing>` is false, `true or <missing>` is true.
- `any(...)` / `all(...)` follow the same logic. `count(...)` counts items whose condition is true, and
  `sum(...)` skips missing values.
- Division by zero, and other operations with no answer, give a missing value rather than an error.

The checker knows which values can be missing. It rejects `x is null` when `x` can never be missing,
and it rejects messages that could be missing. Use `??` to supply a default:
`(invoice.total ?? 0) > config.approver_limit`.

## Examples

```
policy checks

# Due date earlier than the vendor's agreed payment terms.
rule short_payment_terms
  when invoice.due_date - invoice.date < vendor.payment_terms_days * 1 day
  warn "Due in {days(invoice.due_date - invoice.date)} days, but the agreed terms are {vendor.payment_terms_days} days"

# Every line should be on the purchase order.
rule line_not_on_po
  for line in invoice.lines
  when invoice.po_number is not null and line.po_item is null
  fail "Line {line.number} ('{line.description}') is not on purchase order {invoice.po_number}"

# Invoices in a currency other than the vendor's.
rule unexpected_currency
  when invoice.currency != vendor.currency
  warn "Invoice is in {invoice.currency}; {vendor.name} normally bills in {vendor.currency}"

policy routing

# Small, clean invoices go straight through even if the risk model is unsure.
rule unusual_for_vendor
  when anomaly.score >= config.anomaly_review_threshold and invoice.total >= 10_000
  review "Anomaly score {anomaly.score:.2f} is above the review threshold"

policy approval

# Price variances need an administrator.
rule price_variance_needs_admin
  when approver.role != "admin" and any(c in checks: c.code == "PRICE_MATCH" and c.status == "fail")
  deny "Price variances can only be approved by an administrator"
```

## Auditing

Each policy file has a version: the first 12 hex characters of its SHA-256. The version is recorded
in the `auto_approved` / `routed_to_review` audit event of every invoice, and in the details of each
custom check. You can always tell which rules made a decision.

## Implementation

[`app/policylang`](../backend/app/policylang) compiles a file in four stages:

1. **Lexer** (`lexer.py`): produces tokens on demand, so a template's `{...}` can be lexed without
   knowing in advance where the expression ends.
2. **Parser** (`parser.py`): recursive descent for declarations and precedence climbing for
   expressions. After a syntax error it skips to the next `rule`, `policy` or `const`, so it reports
   every error in one pass.
3. **Checker** (`checker.py`): resolves names and types every expression against the schema the
   application declares. It also lays out the runtime frame, putting inputs in fixed slots and loop
   variables in stack-allocated slots above them.
4. **Compiler** (`compiler.py`): turns each expression into a Python closure over the frame. An
   expression that reads no slot is evaluated once at compile time (constant folding).

Inputs are checked against the declared schema when a policy runs, and every runtime operation either
returns a value or a missing value. A compiled policy therefore can't raise while it evaluates an
invoice. The language knows nothing about invoices: [`services/policy.py`](../backend/app/services/policy.py)
declares the policies, inputs and actions.
