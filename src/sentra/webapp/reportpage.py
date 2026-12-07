"""Reports (#220): the Streamlit `reports_page` in the navy app, previewed and downloaded as Markdown or PDF.

The report comes from `sentra.reports.build` unchanged, with the same inputs as Streamlit: the overview's group
data (`embedded.organization`), the individually scoped board, the follow-ups this user may read, and for a
demonstration copy only people who agreed to demonstrations. It is rebuilt from the current access decision on
every request, so the preview and both downloads always follow the latest sharing and withdrawals. The preview
and the two files come from the same `reports.blocks`, so they carry the same content.
"""
from datetime import datetime

from ..access import demonstration_ids
from ..follow_ups import history, visible
from ..reports import blocks, build, markdown, pdf
from ..trends import PERIODS
from ..viewer_data import BEIRUT
from .embedded import organization

SLUGS = ('reports',)
INTRO = 'Wellness information, not a medical assessment or diagnosis.'  # shown as the page footnote
RECALL = 'Downloads cannot be recalled. Share only with authorized colleagues; recipients delete copies within 30 days.'
KINDS = {'md': ('.md', 'text/markdown; charset=utf-8'), 'pdf': ('.pdf', 'application/pdf')}


def choice(query):
    """(days, demonstration copy, chosen people) from the address or a download form."""
    try:
        days = int(query.get('days', PERIODS[0]))
    except (TypeError, ValueError):
        days = PERIODS[0]
    people = query.get('person') or []
    return (days if days in PERIODS else PERIODS[0]), query.get('demo') == '1', [p for p in people if isinstance(p, str)]


def report(data, reader, access, query, refresh=False):
    """(report, offered people, chosen settings, file name) for this user, as Streamlit's `reports_page`."""
    days, demo, chosen = choice(query)
    _, enrolled, scope, people, catalog = organization(data, reader, access, refresh)
    board = data.board(reader, access, refresh=refresh)
    if access.is_team:
        rows, events = reader.follow_up_rows()
    else:
        rows, events = reader.follow_up_rows(access.org_id, sorted(access.individuals))
    items = visible(history(rows, events), access)
    demonstration = None
    if demo:
        demonstration = demonstration_ids(data.org_rows(access.email)[1]) if access.is_team else access.demonstrators
    offered = sorted(p['id'] for p in board['people'] if p.get('id') in scope and access.can_view_individual(p['id'])
                     and (demonstration is None or p['id'] in demonstration))
    include = sorted(set(chosen) & set(offered))
    now = datetime.now(BEIRUT)
    value = build(access, board=board, group_people=people, scope=scope, enrolled=enrolled, catalog=catalog,
                  include=set(include), days=days, today=now.date(), generated_at=now.isoformat(timespec='minutes'),
                  follow_ups=items, demonstration=demonstration)
    name = f"sentra-report-{access.org_id or 'team'}-{now:%Y-%m-%d}-{days}d{'-demo' if demo else ''}"
    return value, offered, (days, demo, include), name


OPEN_SECTIONS = 2  # the preview opens Participation and Group summary; the rest start collapsed
# "How to read this" for each section of the on-page preview (HSE merge): plain words for a manager with no
# medical background. Wellness wording only; it explains the report's own terms and adds no figures.
READ = {
    'Participation': ('Enrolled: people signed up. Connected: people whose wearable account is linked.',
                      'Recently contributing: people whose wearable sent data in the last few days. Assessable: '
                      'people with enough recent days to be compared with their own usual pattern.'),
    'Group summary': ('One typical value for the whole group. "Median" means the middle value: half the people '
                      'are above it and half below, so one unusual person does not move it.',
                      'Contributors is how many people it is based on. Small groups are not shown, to protect privacy.'),
    'Group trends': ("How the group's typical value moved over the period: its lowest and highest day.",
                     'Days with too few people are left out rather than guessed.'),
    'Individuals': ("Usual (own baseline) is that person's typical level over the previous four weeks. The "
                    'report compares each person only with themselves, never with other people.',
                    '"Typical difference" is how far this period sat from their usual. "Rule checked / met" counts '
                    'the days that could be checked and the days a wellness signal appeared.'),
    'Follow-ups': ('How many follow-up conversations are open, ongoing or resolved. The notes themselves are '
                   'kept out of reports.',),
    'Limitations': ('What the data cannot tell you. Missing days stay missing; nothing is filled in.',),
}


def sections(items):
    """(header, sections): the report's blocks before its first section, then one section per 'h2' heading.

    Only the on-page preview is grouped this way, to keep it short; the downloads keep the full layout."""
    header, grouped = [], []
    for block in items:
        if block[0] == 'h2':
            grouped.append({'title': block[1], 'blocks': [], 'open': len(grouped) < OPEN_SECTIONS,
                            'read': READ.get(block[1], ())})
        elif grouped:
            grouped[-1]['blocks'].append(block)
        else:
            header.append(block)
    return header, grouped


def reports(data, reader, access, query, refresh=False):
    """Values for `reports.html`."""
    value, offered, (days, demo, include), name = report(data, reader, access, query, refresh)
    header, grouped = sections(blocks(value))
    return {'intro': INTRO, 'recall': RECALL, 'periods': PERIODS, 'days': days, 'demo': demo, 'offered': offered,
            'include': include, 'header': header, 'sections': grouped, 'name': name}


def download(data, reader, access, form, kind, rename=None):
    """(payload, file name, media type) for the report the form describes, rebuilt now; `rename` shows the
    participant codes in its text by display name, as on the page (names.py)."""
    value, _, _, name = report(data, reader, access, form)
    if rename:
        value = renamed(value, rename)
    suffix, mime = KINDS[kind]
    payload = markdown(value).encode('utf-8') if kind == 'md' else pdf(value)
    return payload, name + suffix, mime



def renamed(value, rename):
    """`value` with every text renamed; keys and other values unchanged."""
    if isinstance(value, str):
        return rename(value)
    if isinstance(value, dict):
        return {k: renamed(v, rename) for k, v in value.items()}
    if isinstance(value, tuple) and hasattr(value, '_fields'):
        return type(value)(*(renamed(v, rename) for v in value))
    if isinstance(value, (list, tuple)):
        return type(value)(renamed(v, rename) for v in value)
    return value


PAGES = {'reports': reports}
