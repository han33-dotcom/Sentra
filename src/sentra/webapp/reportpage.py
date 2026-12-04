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
INTRO = ("Wellness information for authorized colleagues, compared with each person's own pattern; not a medical "
         'assessment or diagnosis. A report follows the same access rules as the other pages.')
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


def reports(data, reader, access, query, refresh=False):
    """Values for `reports.html`."""
    value, offered, (days, demo, include), name = report(data, reader, access, query, refresh)
    return {'intro': INTRO, 'recall': RECALL, 'periods': PERIODS, 'days': days, 'demo': demo, 'offered': offered,
            'include': include, 'blocks': blocks(value), 'name': name}


def download(data, reader, access, form, kind):
    """(payload, file name, media type) for the report the form describes, rebuilt now."""
    value, _, _, name = report(data, reader, access, form)
    suffix, mime = KINDS[kind]
    payload = markdown(value).encode('utf-8') if kind == 'md' else pdf(value)
    return payload, name + suffix, mime


PAGES = {'reports': reports}
