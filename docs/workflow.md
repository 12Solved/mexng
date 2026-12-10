## Workflow configuration

* Workflow is defined in the database.
* Workflow contains an ordered list step names like for an example:
```py
["parse", "decrypt", "map"]
```
* Users can add or edit the list.
* Every workflow step implements a common interface:
```py
execute(data, context)
```
* Each step is modular and independent.

## Step registration

* All available steps are registered in a central registry.
* The registry maps step names like ("parse") to their implementation class.

## Workflow execution

* The system fetches emails that are not yet processed.
* The workflow loads the configured step list.
* For each step the workflow retrieves the step from the registry, executes the step and passes the output to the next step.

## Example

* The workflow is defined in the DB like this:
```json
[
  {
    "name": "check_sender",
    "params": { "domain": "gmx.de" }
  },
  {
    "name": "check_attachment",
    "params": { "pattern": "hello*.pdf" }
  },
  {
    "name": "save_attachment",
    "params": { "directory": "/gmx_emails/" }
  }
]
```
* The workflow has configurable steps like these:
```py
class CheckSenderStep:
  def execute(self, email, context):
    required_domain = context["domain"]

    sender = extract_email_address(email.sender)
    domain = sender.split("@")[-1]

    if domain != required_domain:
        return None

    return email
```
```py
class CheckAttachmentStep:
  def execute(self, email, context):
    pattern = context["pattern"]

    for attachment in email.attachments:
      if matches_pattern(attachment.filename, pattern):
        context["matched_attachment"] = attachment
        return email

    return None
```
```py
class SaveAttachmentStep:
  def execute(self, email, context):
    attachment = context["matched_attachment"]
    directory = context["directory"]

    date_str = format_date(email.date)
    new_name = f"hello-{date_str}.pdf"

    save_file(directory + new_name, attachment.content)

    return email
```
* How the workflow engine calls the steps:
```py
for step_config in workflow_steps:
  step = registry.get(step_config["name"])
  email = step.execute(email, step_config["params"])

  if email is None:
    break
```

## How context flows currently

Current implementation places different choices of context to use in configurations of workflows.

```py
"global": {
    "email": "Email",
    "email_id": "int",
    "email_subject": "string",
    "email_sender": "string",
    "email_recipient": "string",
    "date": "string",
    "timestamp": "string",
},
"foreach": {
    "current": "Attachment",
    "attachment_name": "string",
    "ext": "string",
    "content_type": "string",
    "attachment_size": "int",
}
```

While configuring workflow steps, the user will have a choice to use different context variables in their filename templates, destinations etc.
The list of available variables will be at the bottom of the configuration side panel. There are two types of context in the list. One is guaranteed that it will be available and the other one is from previously inserted workflow steps.
Currently the implemenetation forces the user to you use this pattern ```${VARIABLE_NAME}``` for inserting dynamic naming. This is because the resolver needs this pattern to insert the needed variables from the context.

Examples:
* ```${attachment_name}-data```
* ```${attachment_name}-${date}-${email_sender}```

## Iteration (`foreach_step`)

`ForEachStep` reads a list-typed variable from context (picked via the
`collection` config field) and runs a nested sub-workflow once per item.

On every iteration it sets these reserved context keys:

| Variable          | Type        | Meaning |
|-------------------|-------------|---------|
| `current`         | `Attachment`| The item for this iteration |
| `attachment_name` | `string`    | `current`'s filename without extension |
| `ext`             | `string`    | `current`'s file extension, including the leading `.` |
| `content_type`    | `string`    | `current`'s MIME type |
| `attachment_size` | `int`       | `current`'s size in bytes |

These key names are fixed — unlike `collection`, they are not something the
user picks or renames. They are only meaningful for steps nested *inside*
the ForEach container: they don't exist yet before the loop, and are not
carried forward to steps after it closes.

`@stop` is reset to `False` before each iteration (and again after the loop
finishes), so one rejected item doesn't block the rest of the collection —
see [Magic Variables](magic_variables.md).

## Date computation (`date_step`)

`DateStep` computes a date/time and stores it in context as a string, so it
can be reused later via `${output_var}` (e.g. in a `save_attachment_step`
destination or filename template).

Config:

| Field           | Default          | Meaning |
|-----------------|------------------|---------|
| `source`        | `now`            | `now`, `email_date` (the email's `Date` header), an explicit ISO 8601 string, or a `${variable}` reference to one already in context |
| `offset_days`   | `0`              | integer, may be negative |
| `offset_hours`  | `0`              | integer, may be negative |
| `format`        | `%Y-%m-%d`       | Python `strftime` pattern |
| `output_var`    | `computed_date`  | context key the result is stored under — editable so multiple `date_step` instances can coexist in one workflow |

If `source=email_date` and the email has no date, the step logs a warning
and sets `@stop`, skipping the rest of that (sub-)workflow branch rather
than failing the run. A malformed `source`/offset/format is treated as a
config error and raises.

Examples (`config`):

```json
{ "source": "now", "format": "%Y%m%d" }
```
→ `computed_date = "20260714"`

```json
{ "source": "email_date", "offset_days": -1, "format": "%Y-%m-%d", "output_var": "prev_day" }
```
→ `prev_day` = the day before the email's date, e.g. `"2026-07-13"`

```json
{ "source": "email_date", "format": "%B %d, %Y" }
```
→ `computed_date = "July 14, 2026"`

Chaining two instances to get both an invoice date and a due date 7 days later:

```json
[
  { "type": "date_step", "config": { "source": "email_date", "output_var": "invoice_date" } },
  { "type": "date_step", "config": { "source": "email_date", "offset_days": 7, "output_var": "due_date" } },
  { "type": "save_attachment_step", "config": {
      "destination": "/invoices/${invoice_date}",
      "filename_template": "invoice-due-${due_date}"
  } }
]
```

## Regex expansion (`regex_expansion_step`)

Stores each named group (`(?P<name>...)`) matched in `source` as `${name}`.
Group variables don't appear in the editor's variable list.

| Field         | Default  | Meaning |
|---------------|----------|---------|
| `source`      | —        | required. Text to match, usually a `${variable}` |
| `pattern`     | —        | required. Python regex with named groups; matches anywhere, use `^`/`$` to anchor |
| `ignore_case` | `false`  | same boolean words as `set_variable_step`; anything else raises |

Missing `source`, invalid pattern or no named groups raises.

On no match (and for unmatched optional groups) values are `""` and the
branch continues; it is not a filter. Later steps get the empty values:
`save_attachment_step` saves as `/invoices/.pdf` (overwriting each time),
`date_step` fails the run. A preceding glob only helps if it is as strict as
the regex.

Notes:
- Group names overwrite existing variables (e.g. `date`).
- `${var}` inside `pattern` is substituted unescaped.
- Only the first match is used.
- Email text is sender-controlled: restrict groups used in paths (e.g. `\d+`)
  so they can't contain `/` or `..`.

Example (in `foreach`, `${ext}` re-adds the extension). `INV-123.pdf` passes
the glob but not the regex, so it is saved as `/invoices/.pdf`:

```json
[
  { "type": "extract_attachment_step" },
  { "type": "foreach", "over": "attachments", "steps": [
      { "type": "attachment_pattern_step", "config": { "pattern": "INV-*.pdf" } },
      { "type": "regex_expansion_step", "config": {
          "source": "${attachment_name}",
          "pattern": "^INV-(?P<inv>\\d+)_(?P<client>[A-Za-z]+)$"
      } },
      { "type": "save_attachment_step", "config": {
          "destination": "/invoices/${client}",
          "filename_template": "${inv}${ext}"
      } }
  ]}
]
```
→ `INV-88213_ACME.pdf` is saved as `/invoices/ACME/88213.pdf`.

More examples: `example-data/workflows/regex_expansion_*.json` with
`example-data/emails/regex_expansion_*.eml`.

## Setting variables (`set_variable_step`)

`SetVariableStep` writes a literal or resolved value into a context key. This step lets the
user pick both the key and the value, so it can set ordinary variables
(`invoice_id`, `region`, ...) or reserved control keys (`@stop`, `@dry_run`).

Config:

| Field           | Default   | Meaning |
|-----------------|-----------|---------|
| `name`          | —         | required. Context key to set, e.g. `invoice_id` or `@dry_run` |
| `value`         | —         | required. Literal value or a `${variable}` reference to one already in context |
| `value_type`    | `string`  | `string`, `boolean`, `integer`, or `float`. Coerces the resolved value before storing it |
| `only_if_unset` | `false`   | if `true`, skip the assignment when `name` is already present in context |

**Security note — control keys are not restricted.** `name` accepts any
string, including `@stop` and `@dry_run`, with no allowlist. This mirrors how
`run_options` supplied through the run API is already merged into context
unfiltered (`workflow.py`), so this step does not introduce a new privilege —
but it does make it easy for a workflow author to change control flow (skip
the rest of a branch, or silently disable disk writes) from deep inside a
step list. Review workflows that use `set_variable_step` on `@`-prefixed keys
with the same care as the run-time `@dry_run` toggle.

Use `value_type: "boolean"` for control flags: string values are always
truthy in Python, so writing the literal string `"false"` to `@dry_run`
without coercion would leave dry-run **on**. Accepted boolean literals
(case-insensitive): `true`/`1`/`yes`/`on`/`enable`/`enabled` and
`false`/`0`/`no`/`off`/`disable`/`disabled`.

Examples (`config`):

```json
{ "name": "invoice_id", "value": "${email_subject}" }
```

```json
{ "name": "@dry_run", "value": "disable", "value_type": "boolean" }
```
`context["@dry_run"] = False`, so later steps that check
`context.get("@dry_run")` treat this run as live rather than dry-run.

```json
{ "name": "region", "value": "eu", "only_if_unset": "true" }
```
only sets `region` if no earlier step already set it.

## Address filtering (`match_sender_address_step`, `match_recipient_address_step`)

Replaces the old `provider_filter_step` (domain-suffix-only, `From` header
only). Both steps match with a case-insensitive regex (`re.search`) rather
than a fixed substring/suffix check, and both `@stop` the branch on no match.
See `docs/mailglob.txt` / `docs/notes.md` for the legacy Perl `mail_glob`
behavior these steps are modeled after.

`MatchSenderAddressStep` checks the email's `From` address:

| Field     | Default | Meaning |
|-----------|---------|---------|
| `pattern` | —       | required. Regex matched against the sender's address (`user@domain`, display name stripped) |

Sets `sender_address` in context on match.

```json
{ "type": "match_sender_address_step", "config": { "pattern": "@.*example\\.com$" } }
```

`MatchRecipientAddressStep` checks a recipient header — `To`, `Cc`, `Bcc`,
`X-Original-To`, or all four at once:

| Field     | Default | Meaning |
|-----------|---------|---------|
| `header`  | `To`    | `To`, `Cc`, `Bcc`, `X-Original-To`, or `Any (To, Cc, Bcc, X-Original-To)` |
| `pattern` | —       | required. Regex matched against each candidate address found in the selected header(s) |

Each header may contain multiple comma-separated addresses; the step checks
all of them and matches on the first one satisfying `pattern`. With
`header: "Any (...)"`, this mirrors `mail_glob`'s `to_regex || cc_regex ||
x_original_to_regex` OR logic. `To` is read from the email's stored
`recipient` column; `Cc`/`Bcc`/`X-Original-To` are read from `raw_headers`
(only present if the mail server actually sent that header — there is no
`Received`-header-derived fallback like the legacy Seppmail-specific trick in
`mail_glob`).

Sets `recipient_address` in context on match.

```json
{ "type": "match_recipient_address_step", "config": { "header": "Any (To, Cc, Bcc, X-Original-To)", "pattern": "bank.*@" } }
```

## Subject / Message-ID filtering (`match_subject_step`, `match_message_id_step`)

Same shape as `match_sender_address_step`/`match_recipient_address_step`: a
single case-insensitive regex, `@stop`s the branch on no match. Fill in the
remaining `mail_glob` header conditions — see `docs/mailglob.txt` /
`docs/notes.md`.

`MatchSubjectStep` checks `Subject` (`re.IGNORECASE | re.DOTALL`, mirroring
`mail_glob`'s `/is`):

| Field     | Default | Meaning |
|-----------|---------|---------|
| `pattern` | —       | required. Regex matched anywhere in the subject line |

```json
{ "type": "match_subject_step", "config": { "pattern": "Daily.*Report" } }
```

`MatchMessageIdStep` checks `Message-ID` (including the surrounding `<>`)
with `re.IGNORECASE` only, mirroring `mail_glob`'s `/i`-only
`message_id_regex`:

| Field     | Default | Meaning |
|-----------|---------|---------|
| `pattern` | —       | required. Regex matched anywhere in the Message-ID header |

```json
{ "type": "match_message_id_step", "config": { "pattern": "@reports\\.example\\.com>$" } }
```

Chain with `match_sender_address_step`/`match_recipient_address_step` to AND
all four conditions — each stops its own branch on mismatch, same net effect
as `mail_glob`'s combined check.

## Archive extraction (`extract_archive_step`)

If the current attachment's filename matches `archive_pattern`, extracts its
members in memory (trying no password, then each configured password in
order) and stores them in context — same shape as `email.attachments`, so a
nested `foreach` can feed them straight into `attachment_pattern_step`/
`save_attachment_step`. Otherwise, or if every password fails, `output_var`
is set to `[]` and the branch continues rather than stopping.

Shells out to `7z` (matching `mailglob.txt`'s approach), same as the Perl
original — the attachment is written to a temp file, extracted flat
(basename-only, no member paths) into a temp dir via `7z e`, and the temp
dir is removed afterwards. Since `7z` detects format from file content
rather than the filename, pointing `archive_pattern` at e.g. `*.7z` or
`*.tar.gz` works without any code change — only the entry-point filename
check is pattern-based, not the extraction itself.

Config:

| Field             | Default                | Meaning |
|-------------------|-------------------------|---------|
| `archive_pattern` | `*.zip`                 | Unix-style wildcard deciding whether `current` is treated as an archive |
| `passwords`       | (empty)                 | JSON array of strings, tried in order after an unencrypted attempt |
| `output_var`      | `extracted_attachments` | Context key the extracted member list is stored under |
| `max_depth`       | `5`                     | Caps recursion into archives found inside archives (zip-of-zip) |
| `max_seconds`     | `60`                    | Aborts a single archive's extraction attempt if `7z` runs longer than this |

`passwords` is stored as a JSON-array-of-strings string (e.g.
`["secret1","secret2"]`), but the editor UI renders it as a one-column row
list (add/remove a password per row) instead of a raw text input — see
`frontend/src/components/DelimitedListEditor.tsx`. Malformed JSON raises a
`ValueError` from the parser (`extract_archive_step.py:91-95`) rather than
silently misparsing.

Requires the `7z` binary on `PATH` (`p7zip-full` in the Docker image); a
missing binary logs a distinct `ARCHIVE_TOOL_MISSING` event rather than
looking like a bad password.

Example — mirrors `reporting_xyz`'s encrypted-zip-to-CSV feed from
`docs/mailglob.txt` (renamed to a fictional `meridian`/`NODE1` feed — see
`docs/handoff.md` for why):

```json
[
  { "type": "extract_attachment_step" },
  { "type": "foreach", "over": "attachments", "steps": [
      { "type": "extract_archive_step", "config": { "passwords": "[\"secret1\",\"secret2\"]" } },
      { "type": "foreach", "over": "extracted_attachments", "steps": [
          { "type": "attachment_pattern_step", "config": { "pattern": "*_NODE1_SecurityPositions.csv" } },
          { "type": "save_attachment_step", "config": {
              "destination": "./out/meridian-feed",
              "filename_template": "FEED_PositionFile_${date}.csv"
          } }
      ]}
  ]}
]
```

This single-pattern shape needs one `foreach`/`attachment_pattern_step`/
`save_attachment_step` triplet per pattern — see
`attachment_pattern_map_step` below for collapsing multiple patterns (like
`reporting_xyz`'s full 7-pattern `select` hash) into one filter step.

## Multi-pattern filename mapping (`attachment_pattern_map_step`)

Covers the case `attachment_pattern_step` doesn't: multiple filename
patterns, each renamed to its own target, in one step instead of one
`foreach`/`attachment_pattern_step`/`save_attachment_step` triplet per
pattern. Matches the current attachment against an ordered list of
`{pattern, template}` pairs (same `fnmatch` matching as
`attachment_pattern_step`/`extract_archive_step`). Every pattern that
matches — not just the first — contributes one renamed in-memory copy of the
attachment (same content, filename resolved from that pattern's template) to
`output_var` (default `matched_attachments`), the same
`ExtractedAttachment` stand-in shape `extract_archive_step` already produces
for archive members. A following `foreach` over `output_var` +
**unmodified** `save_attachment_step` then iterates and saves each copy,
picking up the resolved name via `save_attachment_step`'s default
`filename_template: "${attachment_name}"` — no change to `save_attachment_step`
itself was needed.

Config:

| Field          | Default               | Meaning |
|----------------|------------------------|---------|
| `pattern_map`  | —                      | required. JSON array of `{pattern, template}` objects, checked in order; every match contributes a copy |
| `output_var`   | `matched_attachments`  | Context key the matched-copy list is stored under |

`pattern_map` is stored as a JSON-array-of-objects string (e.g.
`[{"pattern":"*_A.csv","template":"A_${date}.csv"}]`), but the editor UI
renders it as a two-column row list (pattern / filename template, add/remove
per row) instead of a raw text input — see
`frontend/src/components/DelimitedListEditor.tsx`. Malformed JSON raises a
`ValueError` from the parser (`_parse_pattern_map()`,
`attachment_pattern_map_step.py:102-109`) rather than silently misparsing.

`output_var` is set to an empty list (branch continues, nothing to iterate,
nothing saved) when:
- no pattern matches the current attachment's filename, or
- every pattern that matches has its template half left empty (`pattern=>`) —
  "matched but explicitly skip saving," mirroring `mail_glob`'s `select` hash
  supporting an empty-string target (`docs/mailglob.txt`).

Example — the same `reporting_xyz` feed as above, with all 7 pattern→target
pairs collapsed into one `attachment_pattern_map_step` instead of 7 sibling
`foreach`/`attachment_pattern_step`/`save_attachment_step` blocks (full
worked example: `example-data/workflows/meridian_feed.json`):

```json
[
  { "type": "extract_attachment_step" },
  { "type": "foreach", "over": "attachments", "steps": [
      { "type": "extract_archive_step", "config": { "passwords": "[\"secret1\",\"secret2\"]" } },
      { "type": "foreach", "over": "extracted_attachments", "steps": [
          { "type": "attachment_pattern_map_step", "config": {
              "pattern_map": "[{\"pattern\":\"*_NODE1_SecurityPositions.csv\",\"template\":\"FEED_PositionFile_${date}.csv\"},{\"pattern\":\"*_NODE2_SecurityPositions.csv\",\"template\":\"FEED_PositionFile_2_${date}.csv\"}]"
          } },
          { "type": "foreach", "over": "matched_attachments", "steps": [
              { "type": "save_attachment_step", "config": {
                  "destination": "./out/meridian-feed"
              } }
          ]}
      ]}
  ]}
]
```

Because every match produces its own copy, one archive member can now match
several `pattern_map` entries and be saved once per match (e.g. once as a
dated feed file and again as an audit copy under a different name) — the
old first-match-wins behavior only ever produced a single save.
## Checkpoints (`timeout`)

Monitors that a matching email is processed on a recurring schedule.
`TimeoutStep` only records an arrival (`last_seen_at = now`);
`scripts/check_checkpoints.py` (run by `main_loop.py`) evaluates it and moves
the schedule.

**What counts as an arrival.** The workflow has to *reach* the step. Any
earlier step that `@stop`s (`match_*` filters, ...) or raises prevents it, so
placement decides what gets validated. Steps after it can't undo an arrival.
Arrival time is processing time, not the email's `Date`.

Placed at the end of a workflow, a checkpoint therefore doubles as a partial
validation: the email matched every filter and nothing failed. It does not
confirm that the expected attachments arrived — `foreach` clears `@stop` when
the loop ends, so an email with no matching attachment still records an
arrival.

```json
[
  { "type": "match_sender_address_step", "config": { "pattern": "@bank\\.example$" } },
  { "type": "match_subject_step", "config": { "pattern": "Daily.*Report" } },
  { "type": "timeout", "config": { "checkpoint": "bank-daily", "reference_timestamp": "2026-01-01T09:00:00Z", "normal_interval_hours": 24 } }
]
```

Config:

| Field                   | Meaning |
|-------------------------|---------|
| `checkpoint`            | required. Globally unique name; workflows using the same name share one checkpoint |
| `reference_timestamp`   | required. First deadline, and anchor of the schedule grid (`reference + k × normal`). UTC |
| `normal_interval_hours` | required. Expected period |
| `late_interval_hours`   | optional. Re-check cadence after a miss; defaults to normal |

The checkpoint is created on its first arrival, and config is read only then
— to change it, delete the checkpoint on the Checkpoints page. Nothing is
monitored before the first arrival, or after `make clean-mail` until the next
one: if it never comes, no miss is reported.

**Schedule.** With deadline `D`, the window is `(D − normal, D]`. Once `D`
passes, the checker asks whether anything arrived in the window:

- **yes** → `ok`; `D` moves to the next grid slot after now
- **no** → `missed`; `D += late`. Repeats while nothing arrives. An arrival
  in the (extended) window is marked `ok` once that `D` passes, which returns
  `D` to the grid.
