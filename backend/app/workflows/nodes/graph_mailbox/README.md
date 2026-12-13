# graph_mailbox.poll / read_message / fetch_attachment

Read-only Microsoft Graph mailbox polling for workflows, over an organization
application account: an Entra app whose secret lives in the vault, with the
`Mail.Read` application permission, administrator consent and one target
mailbox. Cadence comes from the workflow's schedule trigger; these nodes only
pull.

## Ports

| Node | Input | Output |
|---|---|---|
| `graph_mailbox.poll` | `cursor`, `max_messages` | `messages`, `next_cursor`, `baseline`, `has_more`, `mailbox` |
| `graph_mailbox.read_message` | `message_id` | metadata, text body, attachment list |
| `graph_mailbox.fetch_attachment` | `message_id`, `attachment_id`, `max_bytes` | run `file`, name, type, size |

## The cursor contract

Persist `next_cursor` only after the returned messages are durably
registered (for example upserted into a table by `dedupe_key`). A failed poll
returns no cursor, so the stored position never advances past unregistered
mail, and a retry redelivers the same batch with the same dedupe keys. With
no cursor and no activation time the first poll only baselines and returns
nothing already in the folder. Resetting is passing no cursor with an
activation time: mail from that moment replays, dedupe keys unchanged.

## What it refuses

There is no mailbox-mutating operation in this surface: the service
allowlists three reads and sends only `GET` requests to code-owned Graph
paths for the account's own mailbox. Delegated and personal accounts, an
account of another organization, and a broader role without `Mail.Read` are
refused. The folder, activation time and sender/subject filters in the node
config bound every read server-side. An attachment over `max_bytes` fails
explicitly and stores nothing; bytes are handed to downstream steps (for
example a malware scan) before any parser consumes them. The nodes are off
until the organization opts in (`graph_mailbox_enabled` in organization
settings, default off); there is no deployment flag.

## Retries

Poll and read are idempotent. Fetch stores a new run file per attempt, so it
is `at_least_once`. Throttling and provider failures surface as retryable
errors carrying Graph's status and `Retry-After`, never its error text.
