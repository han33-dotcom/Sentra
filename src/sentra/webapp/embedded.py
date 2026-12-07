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

from ..access import K_ANONYMITY
from ..curated import stamp
from ..organization import is_number, team_scope, valid_days
from ..processing.board import FIELDS, render as render_board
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


# The Wellness board sits in the main app (#237), so it takes the app's light look. The board reads every color,
# its charts included, from these variables; `:root:root:root` outranks its own light and dark themes. Only
# look changes (colours, font, card corners, no coloured card borders): the statuses keep their meaning (green, amber, red)
# and nothing in the board moves.
LIGHT_BOARD = ('<style>:root:root:root{--bg:#f5f5f7;--surface:#fff;--ink:#1d1d1f;--muted:#6e6e73;'
               '--line:#e5e5ea;--soft:#f2f2f7;--none:#e8e8ed;--good:#34c759;--warn:#ff9f0a;--crit:#ff3b30;'
               '--body:-apple-system,BlinkMacSystemFont,"SF Pro Text","Helvetica Neue","Segoe UI",Roboto,Arial,sans-serif;'
               '--display:var(--body);color-scheme:light}'
               'html,body{background:var(--bg);-webkit-font-smoothing:antialiased}'
               '.card,.panel{border:0;border-radius:18px;box-shadow:0 1px 2px rgba(0,0,0,.04),0 8px 24px rgba(0,0,0,.06)}'
               '.asof,.seg,.chip{border-radius:999px}h1{font-weight:700;letter-spacing:-.02em}</style>')


def light(page):
    """Add LIGHT_BOARD just after the board's own stylesheet, so it wins: the app's light look, no coloured borders."""
    if '</style>' not in page:
        raise ValueError('embedded page must have a stylesheet')
    return page.replace('</style>', '</style>' + LIGHT_BOARD, 1)


READINGS = frozenset(k for k in FIELDS if not k.endswith(('_b', '_z')))  # measured values, not baselines or scores


def collecting_since(people, days=None):
    """The first day on which at least K_ANONYMITY people have any processed reading (#241), or None.

    Grids and trends start there instead of showing weeks before most people joined. Only the view
    starts later: no reading is dropped, filled in or changed, and earlier days stay on the Raw data pages.
    With `days`, only those days are considered."""
    counts = {}
    for person in people:
        for day in valid_days(person):
            if (days is None or day['d'] in days) and any(is_number(day.get(k)) for k in READINGS):
                counts[day['d']] = counts.get(day['d'], 0) + 1
    return min((d for d, n in counts.items() if n >= K_ANONYMITY), default=None)


def from_day(page, day):
    """Tell the board to start its timeline and trends at `day` (an ISO date it reads from `data-from`)."""
    if day is None:
        return page
    if '<html lang="en">' not in page:
        raise ValueError('embedded page must start with <html lang="en">')
    return page.replace('<html lang="en">', f'<html lang="en" data-from="{date.fromisoformat(day).isoformat()}">', 1)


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
    since = collecting_since(shown.get('people') or ())
    captions = ["Wellness indicators against each person's own recent pattern; not a medical assessment. "
                f'Thresholds: {shown.get("thresholds_status") or "v0 — pending medical expert sign-off"}.']
    if since:
        captions.append(f'The day-by-day view and trends start on {since}, the first day with {K_ANONYMITY} or more '
                        'people; earlier days stay on the Raw data pages.')
    return shown, {
        'since': since,
        'captions': captions,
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
        shown, values = board(data, reader, access)
        page = light(from_day(render_board(shown), values['since']))
    else:
        page = render_reviewer(reviewer(data, reader, access)[0])
    return with_nonce(fit_frame(page), nonce), view_policy(nonce, slug)
