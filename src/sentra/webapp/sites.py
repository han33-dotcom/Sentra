"""Sites overview (#264): the navy home page, a city map with one zone per site, before the dashboards.

There is no site field in the data yet, so for now a site is a wearable device: the Fitbit participants form
one site and the WHOOP participants the other. That keeps 5 people per device at each site, so the group
charts still work on a site's dashboard. The site names and map positions are demonstration values and the
page says so. Everything else comes from the published board with the same access decisions as the
dashboard (`embedded.organization`): headcounts follow the k rule for organization users, and dots and signal
counts cover only people this user may see individually. Clicking a site opens the dashboard for that site
(`/p/dashboard?site=<id>`).
"""
from datetime import timedelta

from ..access import K_ANONYMITY
from ..curated import stamp
from ..organization import latest_group_day, shown_count
from .dashboard import DAYS, signals, window
from .embedded import organization
from .explorer import beirut_today

SLUGS = ('sites',)
# id, display name, device, zone centre (x, y) and size (w, h) on the 1000 x 560 map
SITES = (
    {'id': 'riverside', 'name': 'Riverside Plant', 'device': 'Fitbit', 'x': 300, 'y': 250, 'w': 200, 'h': 160},
    {'id': 'harbor', 'name': 'Harbor Depot', 'device': 'WHOOP', 'x': 700, 'y': 250, 'w': 200, 'h': 160},
)
BY_ID = {site['id']: site for site in SITES}
INTRO = 'Every site you monitor, at a glance. Choose a site to open its dashboard.'
SAMPLE = ('Demonstration grouping: participants are grouped by wearable (Fitbit or WHOOP) and the site names are '
          'sample values.')


def site_of(person):
    return next((s for s in SITES if s['device'] == person.get('device')), None)


def sites(data, reader, access, query, refresh=False):
    """Values for `sites.html`."""
    group, enrolled, scope, people, catalog = organization(data, reader, access, refresh)
    latest = latest_group_day(people)
    today = beirut_today()
    end = max(latest, today - timedelta(days=1)) if latest else today - timedelta(days=1)
    shown = sorted((p for p in people if access.can_view_individual(p.get('id'))), key=lambda p: p['id'])
    recent, _, note = signals(shown, window(end, DAYS), group.get('assessment_version'), latest)
    flagged = {}
    for item in recent:
        flagged[item['id']] = flagged.get(item['id'], 0) + 1

    def count(value):
        return str(value if access.is_team else shown_count(value))

    cards = []
    for site in SITES:
        members = [p for p in people if site_of(p) is site]
        visible = [p for p in shown if site_of(p) is site]
        dots = [{'id': p['id'], 'signals': flagged.get(p['id'], 0)} for p in visible]
        total = sum(d['signals'] for d in dots)
        cards.append({**site, 'people': count(len(members)), 'signals': total, 'dots': dots,
                      'href': f"/p/dashboard?site={site['id']}"})
    published = stamp(group.get('built_at'))
    tiles = [{'label': 'Sites', 'value': str(len(SITES))},
             {'label': 'Participants', 'value': count(len(enrolled))},
             {'label': 'Recent signals', 'value': str(len(recent)), 'amber': bool(recent)},
             {'label': 'Data through', 'value': latest.strftime('%d %b %Y') if latest else 'No data yet'}]
    return {'intro': INTRO, 'sample': SAMPLE, 'tiles': tiles, 'sites': cards, 'k': K_ANONYMITY,
            'signals_note': note, 'updated': published.strftime('%d %b, %H:%M') if published else None,
            'map': [{k: s[k] for k in ('id', 'name', 'x', 'y', 'w', 'h', 'people', 'signals', 'dots', 'href')}
                    for s in cards]}


PAGES = {'sites': sites}
