# Follow-ups

Task: [#31](https://github.com/han33-dotcom/Sentra/issues/31). The **Follow-ups** page in the
private viewer records a brief observation, assigns an authorized reviewer, and tracks each
follow-up as open, ongoing or resolved with its full history. Notes are wellness notes for
health-and-safety conversations, not medical records.

## Who can do what

| Signed-in user | Reads | Records and updates |
| --- | --- | --- |
| Organization officer | Their organization's group follow-ups, and follow-ups about participants who currently share individual details with them | Yes |
| Organization reviewer | Same as an officer | Updates only follow-ups currently assigned to them; never opens one |
| Team operator | Every follow-up (operator access) | Opens one about a participant with **Follow up** on Wellbeing Insights (migration 021) and moves any open follow-up between stages (migration 022); no other recording or updates |

- A follow-up is about the organization as a group, or about one participant who currently
  shares individual details with that organization (`individual` consent, open membership,
  not withdrawn). `group_only` participants never get individual follow-ups.
- If a participant later withdraws or reduces sharing, their follow-ups disappear from the
  organization's view, and the database refuses further updates about them. Team operators
  and later reports see such a follow-up as closed ("Sharing ended"), never open forever.
- The assignee must be an active officer or reviewer of the same organization.

## Notes

Brief, at most 500 characters, plain text. The page shows the guidance: wellness wording
only, about what was observed and what was agreed, with no diagnoses, medical details, names
or contact information. Notes are shown as plain text, never as formatted Markdown.

## Write path (`sql/010_follow_ups.sql`)

- Tables `org.follow_ups` and `org.follow_up_events` are append-only; every change is a new
  event, and update, delete and truncate are rejected even on the admin path.
- Writes go only through `org.open_follow_up(...)` and `org.update_follow_up(...)`. These
  security-definer functions re-check the officer, assignee, consent and note rules from the
  database's own rows. They are executable only by a new, separate `sentra_followups` role,
  which has no table privileges. **`sentra_viewer` stays read-only.**
- The signed-in e-mail comes from the viewer's Google sign-in and is passed to the function.
  The database checks that it belongs to an active officer (or the current assignee), but it
  cannot verify who is calling: anyone holding the `sentra_followups` password can record events
  as any officer. The secret must live only in the viewer's managed secrets, and the history's
  `actor` is only as trustworthy as that secret.

## Team follow-ups from Wellbeing Insights (`sql/021_team_follow_ups.sql`)

- **Follow up** on an insight card opens an `open` follow-up about that participant with one click.
  It goes to the organization the participant currently shares individual details with, assigned to
  its first active officer (else reviewer). The note is the card's sentence with the participant code,
  never a recorded name, prefixed "From Wellbeing Insights, <date>:". The page then opens Follow-ups.
- Team operators are an application allowlist, not `org.org_users` rows, so they use
  `org.open_follow_up_by_team(...)`. It keeps every check of `org.check_follow_up` except "the
  author is an officer": active assignee of the organization, current `individual` consent, a
  1-500 character note. The operator is recorded as `opened_by` and the first event's `actor`.
  Only `sentra_followups` can execute it, and the app calls it only after a fresh team access
  decision and a CSRF-checked post. The organization's officers update the follow-up as usual.
- A card with a follow-up already open or ongoing shows **View follow-up** instead.

## Stages (`sql/022_follow_up_stages.sql`)

- Each follow-up sits in one of five stages: Signal flagged, Recheck readings, Talk with the person,
  Suggest physician review, Resolved. The Follow-ups page shows them as a board with each follow-up
  under its stage. Drag a person to another stage, or use the stage buttons on the follow-up.
- A move is a new event (history stays append-only) with its `stage` and the matching status:
  flagged is `open`, recheck/talk/physician are `ongoing`, resolved is `resolved`. The note defaults to
  "Moved to <stage>." The assignee does not change.
- `org.set_follow_up_stage(actor, id, stage, note, by_team)`: officers and the current assignee move
  their organization's follow-ups under `org.check_follow_up`; team operators move any follow-up, with
  the current assignee standing in as the permitted actor so consent, assignee and note rules still apply.
  A follow-up whose sharing ended cannot be moved.
- Events before stages have no stage; the page infers one from the status (open is flagged, ongoing is
  recheck or the last ongoing stage, resolved is resolved). Wellbeing Insights shows the stage too.

## Reading

- Scope and status come first: an organization user's read is limited to their organization and to
  participants who currently share individual details, and every read to the selected filter (open and
  ongoing, resolved, or all). Only then is the page limited to the 50 follow-ups shown first (open and
  ongoing before resolved, most recently updated first). Each filter is its own page, so many open items
  never hide the resolved ones.
- A follow-up about someone who no longer shares individual details with that organization is flagged by
  the database read itself (`sharing_ended`) and counts as resolved, shown as "Sharing ended".
- Each follow-up's current status, assignee and note come from its latest event. "Latest" is the event
  order (`event_id`), which the row lock serializes; `recorded_at` is the transaction's start time, shown
  for display only; the history shows its latest 10 events and says when more exist.
- The page and its history are read in one repeatable-read, read-only transaction, so a change committed
  meanwhile cannot show an older status next to newer history.
- Egress is reserved for the page and the history at their maximum size (about 3 KB per row) before
  reading, outside that transaction.
- If the current assignee is no longer active, the update form asks who takes it over instead of picking
  someone.

## Operator setup (private)

1. Apply `sql/010_follow_ups.sql` after 007, as `postgres`, and set the `sentra_followups`
   password privately. The functions need their owner to read `org` tables under forced RLS,
   as `postgres` does on Supabase.
2. Add a `[followups]` section to the Streamlit secrets with only `user`
   (`sentra_followups.<project-ref>`) and `password`. Host, port, database and certificate come
   from the viewer section.

Until both are done, the page reads nothing (no follow-ups yet) and recording says it is not
configured. Writes are a few hundred bytes each; reads use the viewer's existing egress
reservation.

## Limitations

- Wellness wording is guidance; the database cannot judge note content.
- Reports (#42) will summarize follow-ups within the same boundaries.
