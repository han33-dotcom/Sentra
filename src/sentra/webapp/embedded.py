"""Wellness board and Reviewer (#217): the Streamlit viewer's two embedded pages, without an iframe height limit.

Streamlit wraps both pages in `components.html(..., height=...)`. Here each rendered document is served at
`/p/<slug>/view` with its own Content-Security-Policy (a per-response nonce for its inline script, the pinned
Chart.js file for the board, Google Fonts) and embedded same-origin in the page shell, which sizes the frame
to its content (`static/web.js`). The rest of the app keeps its strict policy.

Data and access are the Streamlit functions' (`wellness_board`, `reviewer_page`, `organization_data`):
the board lists only people this user may see individually; the reviewer's rows are only individually
visible people in the group scope, and its group figures are computed on the server from group contributors
and leave suppressed below k (`sentra.reviewer.live`).
"""
from datetime import date
import secrets

from ..curated import stamp
from ..organization import team_scope
from ..processing.board import render as render_board
from ..reviewer.live import payload, render as render_reviewer
from ..viewer_data import civil_day
from .explorer import beirut_today, freshness

SLUGS = ('wellness-board', 'reviewer')
CHART_JS = 'https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js'
FONTS = 'https://fonts.googleapis.com'
FONT_FILES = 'https://fonts.gstatic.com'
NOBODY = ('No participant with published days has shared individual details with you. Group figures still appear '
          'when enough people contribute.')
DETAIL_TEAM = ('Minute-level detail loads on request: open Sleep or Daily activity, choose the person and day, '
               'then Load selected data.')
DETAIL_ORG = 'Minute-level detail stays with Sentra team operators.'


def view_policy(nonce, slug):
    """The embedded document's own policy: only its nonce-marked script (and the board's pinned Chart.js)."""
    scripts = f"'nonce-{nonce}'" + (f' {CHART_JS}' if slug == 'wellness-board' else '')
    return (f"default-src 'none'; script-src {scripts}; style-src 'unsafe-inline' {FONTS}; font-src {FONT_FILES}; "
            "img-src data:; connect-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'")


# The frame is sized to its content (`static/web.js`), so a page that fills its own window (the reviewer's
# `body{min-height:100%}`) would grow the frame on every resize, opening an empty gap. Inside the frame the
# page is only as tall as its content.
FRAME_STYLE = '<style>html,body{min-height:0!important;height:auto!important}</style>'


def fit_frame(page):
    """Add FRAME_STYLE just before the page's own first stylesheet (its `!important` wins either way)."""
    if '<style>' not in page:
        raise ValueError('embedded page must have a stylesheet')
    return page.replace('<style>', FRAME_STYLE + '<style>', 1)


# The Wellness board sits in the navy app (#237), so it takes the app's colors. The board reads every color,
# its charts included, from these variables; `:root:root:root` outranks its own light and dark themes. Only
# colors change: the statuses keep their meaning (green, amber, red) and nothing else in the board moves.
NAVY_BOARD = ('<style>:root:root:root{--bg:#0b1230;--surface:#131c45;--ink:#eef1ff;--muted:#9aa4c9;'
              '--line:rgba(129,140,248,.22);--soft:rgba(129,140,248,.12);--none:#1c2448;'
              '--good:#3fd69a;--warn:#f6b74c;--crit:#f77b7b;color-scheme:dark}'
              'html,body{background:var(--bg)}</style>')


def navy(page):
    """Add NAVY_BOARD just after the board's own stylesheet, so it wins."""
    if '</style>' not in page:
        raise ValueError('embedded page must have a stylesheet')
    return page.replace('</style>', '</style>' + NAVY_BOARD, 1)


def with_nonce(page, nonce):
    """Mark the document's one inline script. Embedded data escapes every '<', so it cannot add another."""
    if page.count('<script>') != 1:
        raise ValueError('embedded page must have exactly one inline script')
    return page.replace('<script>', f'<script nonce="{nonce}">')


def board(data, reader, access, refresh=False):
    """`wellness_board`: the published board with only people this user may see individually, and its captions."""
    shown = data.board(reader, access, refresh=refresh)
    latest = civil_day(shown.get('data_through'))
    published = stamp(shown.get('built_at'))
    return shown, {
        'captions': ["Wellness indicators against each person's own recent pattern; not a medical assessment. "
                     f'Thresholds: {shown.get("thresholds_status") or "v0 — pending medical expert sign-off"}.'],
        'freshness': freshness(date.fromisoformat(latest) if latest else None, beirut_today()),
        'after': ['Board published: ' + (published.isoformat() + ' · Asia/Beirut' if published else 'Not supplied')
                  + '. Publication time is separate from measurement dates. Reloading checks the published board.'],
    }


def organization(data, reader, access, refresh=False):
    """`organization_data`: (group board, enrolled, scope, group people, group catalog) for this user."""
    email = access.email
    if access.is_team:
        catalog = data.kept((email, 'catalog'), reader.catalog, refresh=refresh)  # the explorer's team catalog
    else:
        catalog = data.kept((email, 'group_catalog', tuple(sorted(access.contributors))), reader.group_catalog,
                            refresh=refresh)
    group = data.group_board(reader, access, refresh=refresh)
    if access.is_team:
        # Withdrawn or closed consent leaves the team view too; pilot participants have no consent record.
        enrolled, scope = team_scope({r['participant_id'] for r in catalog} | {p.get('id') for p in group['people']},
                              data.org_rows(email)[1])
    else:
        enrolled = scope = set(access.contributors)
    people = [p for p in group['people'] if p.get('id') in scope and access.group_contributors([p.get('id')])]
    catalog = [r for r in catalog if r['participant_id'] in scope and access.group_contributors([r['participant_id']])]
    return group, enrolled, scope, people, catalog


def reviewer(data, reader, access, refresh=False):
    """`reviewer_page`: the payload (rows only for individually visible people) and its captions."""
    group, _, scope, group_people, catalog = organization(data, reader, access, refresh)
    people = [p for p in group_people if access.can_view_individual(p.get('id'))]
    shown = {p['id'] for p in people}
    viewer = 'Team view' if access.is_team else f'{access.org_id} · {access.role}'
    value = payload(board=group, people=people, group_people=group_people,
                    contributors=access.group_contributors(scope),
                    catalog=[r for r in catalog if r['participant_id'] in shown], today=beirut_today(), viewer=viewer)
    return value, {'info': None if people else NOBODY, 'after': [DETAIL_TEAM if access.is_team else DETAIL_ORG]}


def document(slug, data, reader, access):
    """(html, policy) for `/p/<slug>/view`."""
    nonce = secrets.token_urlsafe(18)
    if slug == 'wellness-board':
        page = navy(render_board(board(data, reader, access)[0]))
    else:
        page = render_reviewer(reviewer(data, reader, access)[0])
    return with_nonce(fit_frame(page), nonce), view_policy(nonce, slug)
