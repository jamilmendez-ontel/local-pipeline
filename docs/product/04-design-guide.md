# 04 · Design Guide

> **Owner:** Jamil Mendez · **Last reviewed:** 2026-12-14 against `main` @ `d41adba`
> The pipeline has no screens. This guide covers what people do see: emails, exports and names.

## 1. Principles
- An email must say what happened and what to do without opening a log.
- Silence means healthy only for the watchers. A load that people wait for should report problems.
- Say when data is partial. Never show a partial load as a success.

## 2. Run emails
Built in `swift_api_pipeline/pipeline_notifier.py`.

| Element | Rule |
|---|---|
| Subject | `Pipeline <STATUS>: <name> (<duration>)` |
| Header band | Green `#2e7d32` for SUCCESS, red `#c62828` for everything else |
| Body | Start, end and duration in Eastern time, the error, then row counts before and after |
| Attachment | The full run log |
| Sender name | Set with `gmail_client.masked_sender`, never a bare address |
| Values from outside | Escape them before they go into HTML |

## 3. Watcher emails
- Send only when there is something to act on, once per problem, and say when it is over.
- Put the fix first: the SQL to review, the link to open, the file to correct.
- A watcher that proposes a data change never makes it.

## 4. Reports and workbooks
Reports, PDFs and styled emails follow the Ontel Design System and the current Ontel logo set. Do not invent a new look.
Excel exports keep stable column names and order, because people and scripts read them. A new TS project without rows is left out and named, not exported empty.

## 5. Naming
| Thing | Pattern |
|---|---|
| Workflow file | `pipeline-<source>.yml`, `<subject>-watch.yml`, `sync-<subject>.yml` |
| Pipeline name in `pipeline_runs` | snake_case, unchanged once readers depend on it |
| Tables and views | `raw_*`, `stg_*`, `ref_*`, `v_*`, `mv_*` |
| Migration | `NNN_what_it_does.sql`, with `NNN_..._ROLLBACK.sql` when it changes live objects |

## 6. Writing
- Plain words and short sentences. No em-dash in prose.
- Label every time with its zone: ET or PHT. Convert UTC before showing it.
- Use the real Swift task name in lists of entries. Use the cleaned name only to group.
- Logs and docs in this public repository carry no member names.

## 7. Known design debts
| Debt | Effect |
|---|---|
| A successful run with 0 new rows looks the same as a normal one | A missing file is easy to overlook |
| The run summary of the old full sequence shows SUCCESS for a degraded asset-task run | Misleading, though no workflow uses it |
