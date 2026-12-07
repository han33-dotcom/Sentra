"""Follow-ups (#219): the Streamlit `follow_ups_page` and `save_follow_up`, in the navy app.

Reads use `ViewerReader.follow_up_rows` scoped by the access decision before its page limit, and the shared
rules in `sentra.follow_ups` (who sees, records and updates what). Writes go through the separate follow-up
role (`FollowUpWriter`, migration 010), which re-checks every rule in the database; the page only decides what
to offer. Every form post is CSRF-checked by the app and re-resolves access before writing.
"""
from ..errors import SentraError
from ..follow_ups import (GUIDANCE, NOTE_LIMIT, STAGE_TITLE, STATUSES, assignees, can_record, can_stage, can_update,
                          clean_note, current_stage, history, visible)
from ..viewer_data import BEIRUT

SLUGS = ('follow-ups',)
# How a team responds after a signal: each follow-up sits in one of these stages (migration 022) and the page
# shows them as a board, with every follow-up under the stage it is in.
STAGES = (
    ('flagged', "A provisional signal appears for a person, compared with their own usual pattern."),
    ('recheck', 'Check the next nights of data and whether the device was worn properly.'),
    ('talk', 'A short, private conversation about how they feel and their recent sleep.'),
    ('physician', 'If the change persists or the person feels unwell, suggest seeing a physician.'),
    ('resolved', 'Readings are back to usual or the conversation closed the matter.'),
)
GROUP = 'group'
FILTERS = {'open': ('Open and ongoing', ('open', 'ongoing')), 'resolved': ('Resolved', ('resolved',)),
           'all': ('All', None)}
INTRO = 'Follow-ups are not medical records or diagnoses.'  # shown as the page footnote
NOT_CONFIGURED = ('Follow-up recording is not configured yet. Ask the operator to apply migration 010 and add the '
                  'followups secret.')
NO_ASSIGNEE = 'Choose who the follow-up is assigned to.'
SAVED = {'recorded': 'Follow-up recorded.', 'updated': 'Follow-up updated.', 'moved': 'Follow-up moved.'}
TEAM_NOTE = 'Team operators can read follow-ups; organization officers record and update them.'
REVIEWER_NOTE = 'Officers record follow-ups; you can update the ones assigned to you.'


def shown_filter(query):
    return query.get('show') if query.get('show') in FILTERS else 'open'


def hidden(data):
    """Organizations whose follow-ups the deployed site leaves out (SENTRA_WEB_HIDDEN_ORGS, e.g. finished test
    organizations, 2026-12-07). Display only: the records stay in the database, unchanged."""
    return getattr(data, 'hidden_orgs', ())


def load(reader, access, show, hide=()):
    """Follow-ups this user may read under one filter, newest first (scope and status before the page limit)."""
    statuses = FILTERS[show][1]
    if access.is_team:
        rows, events = reader.follow_up_rows(statuses=statuses)
    else:
        rows, events = reader.follow_up_rows(access.org_id, sorted(access.individuals), statuses=statuses)
    items = visible(history(rows, events), access)
    return [i for i in items if (statuses is None or i['status'] in statuses) and i['org_id'] not in hide]


def people(data, access):
    """Active officers and reviewers of the user's organization (assignees)."""
    return assignees(data.org_rows(access.email)[0], access.org_id) if access.org_id else []


def stamp(value):
    return value.astimezone(BEIRUT).strftime('%Y-%m-%d %H:%M')


def follow_ups(data, reader, access, query, refresh=False):
    """Values for `follow_ups.html`."""
    show = shown_filter(query)
    staff = people(data, access)
    items = []
    for item in load(reader, access, show, hidden(data)):
        items.append({
            'id': item['follow_up_id'],
            'about': 'Participant ' + item['participant_id'] if item['participant_id'] else 'Group',
            'status': item['status'], 'assignee': item['assignee'], 'note': item['note'],
            'updated': stamp(item['updated_at']), 'org': item['org_id'] if access.is_team else None,
            'closed_reason': item['closed_reason'],
            'events': [{'at': stamp(e['recorded_at']), 'by': e['actor'], 'status': e['status'], 'stage': e.get('stage'),
                        'assignee': e['assignee'], 'note': e['note']} for e in item['events']],
            'partial': None if item['history_complete'] else
            f"Showing the latest {len(item['events'])} of {item['event_count']} events.",
            'editable': can_update(access, item), 'assignee_active': item['assignee'] in staff,
            'stage': current_stage(item), 'can_stage': can_stage(access, item),
            'who': item['participant_id'] or 'Group'})
    about = query.get('about') if query.get('about') in access.individuals else GROUP
    board = [{'key': key, 'title': STAGE_TITLE[key], 'text': text, 'members': [i for i in items if i['stage'] == key]}
             for key, text in STAGES]
    return {'stages': board, 'stage_title': STAGE_TITLE, 'intro': INTRO, 'guidance': GUIDANCE, 'limit': NOTE_LIMIT, 'statuses': STATUSES,
            'filters': {k: v[0] for k, v in FILTERS.items()}, 'show': show, 'items': items,
            'recorder': can_record(access), 'subjects': sorted(access.individuals), 'about': about,
            'people': staff, 'saved': SAVED.get(query.get('saved')),
            'role_note': None if can_record(access) else TEAM_NOTE if access.is_team else REVIEWER_NOTE}


def record(data, access, form):
    """Open a follow-up for an officer; raises SentraError with the reason when nothing was saved."""
    if not can_record(access):
        raise SentraError('Only organization officers record follow-ups.')
    about = form.get('about') or GROUP
    if about != GROUP and about not in access.individuals:
        raise SentraError('Only participants who share individual details with your organization can be chosen.')
    assignee = form.get('assignee') or ''
    if assignee not in people(data, access):
        raise SentraError(NO_ASSIGNEE)
    note = clean_note(form.get('note'))
    with data.follow_up_writer() as writer:
        if writer is None:
            raise SentraError(NOT_CONFIGURED)
        writer.open(access.email, access.org_id, None if about == GROUP else about, assignee, note)


def team_open(data, access, participant, note):
    """Open a follow-up about one participant for a Sentra team operator (Wellbeing Insights, migration 021).

    It goes to the organization the participant currently shares individual details with, assigned to that
    organization's first active officer (else reviewer). The database re-checks consent, assignee and note."""
    if not access.is_team:
        raise SentraError('Only Sentra team operators open follow-ups from Wellbeing Insights.')
    if data is None:
        raise SentraError(NOT_CONFIGURED)
    users, consents = data.org_rows(access.email)
    orgs = sorted({c['org_id'] for c in consents if c.get('participant_id') == participant
                   and c.get('sharing') == 'individual' and not c.get('withdrawn') and c.get('membership_open')})
    if not orgs:
        raise SentraError(f'{participant} does not currently share individual details with an organization, '
                          'so a follow-up cannot be opened.')
    org = orgs[0]
    officers = sorted(u['email'] for u in users if u.get('org_id') == org and u.get('active') is True
                      and u.get('role') == 'officer')
    choices = officers or assignees(users, org)
    if not choices:
        raise SentraError('That organization has no active officer or reviewer to assign the follow-up to.')
    note = clean_note(note)
    with data.follow_up_writer() as writer:
        if writer is None:
            raise SentraError(NOT_CONFIGURED)
        writer.open_by_team(access.email, org, participant, choices[0], note)


def update(data, reader, access, follow_up_id, form):
    """Update a visible follow-up this user may change; raises SentraError when nothing was saved."""
    item = next((i for i in load(reader, access, 'all', hidden(data)) if i['follow_up_id'] == follow_up_id), None)
    if item is None or not can_update(access, item):
        raise SentraError('This follow-up cannot be updated from your account.')
    status = form.get('status')
    if status not in STATUSES:
        raise SentraError('Choose a status.')
    assignee = form.get('assignee') or ''
    if assignee not in people(data, access):
        raise SentraError(NO_ASSIGNEE)
    note = clean_note(form.get('note'))
    with data.follow_up_writer() as writer:
        if writer is None:
            raise SentraError(NOT_CONFIGURED)
        writer.update(access.email, follow_up_id, status, assignee, note)



def set_stage(data, reader, access, follow_up_id, form):
    """Move a visible follow-up to another stage; raises SentraError when nothing was saved."""
    item = next((i for i in load(reader, access, 'all', hidden(data)) if i['follow_up_id'] == follow_up_id), None)
    if item is None or not can_stage(access, item):
        raise SentraError('This follow-up cannot be moved from your account.')
    stage = form.get('stage')
    if stage not in STAGE_TITLE:
        raise SentraError('Choose a stage.')
    note = clean_note(form.get('note') or f'Moved to {STAGE_TITLE[stage]}.')
    with data.follow_up_writer() as writer:
        if writer is None:
            raise SentraError(NOT_CONFIGURED)
        # Team operators are not organization users: the database checks them through the assignee (022).
        writer.set_stage(access.email, follow_up_id, stage, note, access.is_team)


PAGES = {'follow-ups': follow_ups}
