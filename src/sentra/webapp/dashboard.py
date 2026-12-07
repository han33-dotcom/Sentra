"""Navy demo dashboard (#232): the viewer's main page, one screen that shows Sentra's collected data.

The reviewer redesign overview (#169, walkthrough 1) reduced to the medical advisor's consultation notes:
- a status strip (latest measurement day, board publication, connected participants per device);
- "Data collected": one row per individually visible participant code, one cell per day; a day without
  processed readings stays empty and nothing is filled in;
- group trends per device (Fitbit and WHOOP are never pooled) for sleep, resting heart rate, heart rate
  during sleep and blood oxygen, with the group's usual level; a device-day below k contributors is left out;
- "Recent signals" first: the board's own provisional signals on the latest two measurement days, with the
  response path; older signals in the window stay in a collapsed archive at the end of the page.

Everything comes from the published board and the same access decisions as the other pages
(`embedded.organization`): group figures from group contributors, rows only for people this user may see
individually. Board values pass through unchanged; the page computes no new rule. Wellness wording only.
"""
from datetime import date, timedelta
from statistics import median

from ..access import K_ANONYMITY, publishable
from ..curated import stamp
from ..observations import SIGNALS
from ..organization import KNOWN_DEVICES, is_number, latest_group_day, shown_count, valid_days
from ..processing.board import FIELDS
from ..processing.pipeline import ASSESSMENT_VERSION
from . import charts
from .embedded import collecting_since, organization
from .explorer import beirut_today

SLUGS = ('dashboard',)
MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')
DAYS = 30  # coverage and trend window, ending on the latest measurement day
MIN_DAYS = 14  # #241: the window starts when the group was collecting, but never shows fewer days
PERIODS = (14, 30)  # the expanded chart's choice of window, in days
RECENT = 2  # "Recent signals": the latest measurement day and the one before it
PROVIDERS = {'google_health': 'Fitbit', 'whoop': 'WHOOP'}
DEVICE_COLORS = {'Fitbit': '#4fa8ff', 'WHOOP': '#9d8cff'}
READINGS = frozenset(k for k in FIELDS if not k.endswith(('_b', '_z')))  # measured values, not baselines or scores
# board key, title, unit, usual-level key, scale from the board unit, decimals
# Per-chart minimum contributors where it differs from K_ANONYMITY. Heart rate during sleep comes only from
# Fitbit minute heart rate, which 4 of the 5 Fitbit participants provide; the team chose 4 for this one chart
# (2026-12-06). Every other group figure keeps K_ANONYMITY.
MINIMUM = {'sleep_hr': 4}
MEASURES = (
    ('sleep', 'Sleep', 'h', 'sleep_b', 1 / 60, 1),
    ('rhr', 'Resting heart rate', 'bpm', 'rhr_b', 1, 0),
    ('sleep_hr', 'Heart rate during sleep', 'bpm', 'sleep_hr_b', 1, 0),
    ('spo2', 'Blood oxygen at night', '%', None, 1, 1),
)
# "What this measures" on the expanded chart (#260): plain wording for managers, wellness only, no reference
# ranges or medical claims.
EXPLAIN = {
    'sleep': ('Hours actually asleep each night, not time in bed, as measured by the wearable.',
              "Shorter sleep than a person's usual can affect alertness and focus on the next shift."),
    'rhr': ("The heart rate when the body is fully at rest, as estimated by the wearable each day.",
            "A rise above someone's own usual level can come with poor sleep, stress, tiredness or a cold."),
    'sleep_hr': ('The average heart rate while asleep. Only Fitbit provides this reading.',
                 "A night above someone's usual can follow a late meal, alcohol, stress or a hard day."),
    'spo2': ('How much oxygen the blood carries during sleep. Only WHOOP provides this reading here.',
             'Values stay within a narrow band; small night-to-night changes are normal.'),
}
# "How to read this chart" on the expanded chart (HSE merge): what the lines and ticks mean, in plain words.
READ_CHART = ('Each line is the typical (middle) value of one wearable type for that day. Fitbit and WHOOP are '
              'drawn separately because they measure in slightly different ways.',
              "The grey ticks show the group's usual level. A line far from its ticks means the group as a whole was "
              'different from usual that day; it says nothing about any one person.',
              'Gaps mean too few people had a reading that day, so nothing is shown rather than a guess.')
INTRO = ("Wellness information from participants' own wearables, compared with each person's usual pattern. "
         'Not a medical assessment or diagnosis.')
RESPONSE = ('What to do: recheck the readings and talk with the person; if a '
            'change persists or the person feels unwell, suggest a review with a physician.')
FOOTER = ('Missing or unusable readings are shown as missing, never filled in. Group figures need at least '
          f'{K_ANONYMITY} contributors per device and day ({MINIMUM["sleep_hr"]} for heart rate during sleep). Signals use provisional rules pending medical sign-off. Not a medical assessment or diagnosis.')
NOBODY = 'No participant has shared individual details with you, so only group figures are shown.'


def duration(minutes):
    minutes = round(minutes)
    return f'{minutes // 60} h {minutes % 60:02d} min'


def reading(value, unit):
    if not is_number(value):
        return '—'
    return duration(value) if unit == 'min' else f'{value:g} {unit}'


def label(iso):
    """'3 Nov' for an ISO day."""
    return f'{int(iso[8:])} {MONTHS[int(iso[5:7]) - 1]}'


def window(end, days):
    return [(end - timedelta(days=offset)).isoformat() for offset in reversed(range(days))]


def status(group, enrolled, people, catalog, access, today):
    """The strip: latest day, publication time and connected people per device (the Data through tile shows
    how recent the data is; there is no separate staleness banner)."""
    latest = latest_group_day(people)
    published = stamp(group.get('built_at'))
    connected = {}
    for row in catalog:
        device = PROVIDERS.get(row.get('provider'))
        if device and row.get('authorization_status') == 'authorized':
            connected.setdefault(device, set()).add(row['participant_id'])

    def count(value):
        return str(value if access.is_team else shown_count(value))

    tiles = [{'label': 'Data through', 'value': latest.strftime('%d %b %Y') if latest else 'No data yet'},
             {'label': 'Last update', 'value': published.strftime('%d %b, %H:%M') if published else 'Not supplied'},
             {'label': 'Participants', 'value': str(len(enrolled))}]
    tiles += [{'label': f'{device} connected', 'value': count(len(ids)), 'device': device}
              for device, ids in sorted(connected.items())]
    stale = None
    if latest is None:
        stale = 'No processed measurements are published yet.'
    return latest, tiles, stale


def coverage(shown, days):
    """One row per visible person: which days have any processed reading. Missing days stay empty."""
    rows = []
    for person in shown:
        present = {d['d'] for d in valid_days(person) if any(is_number(d.get(k)) for k in READINGS)}
        cells = [{'d': d, 'has': d in present} for d in days]
        rows.append({'id': person['id'], 'device': person.get('device') if person.get('device') in KNOWN_DEVICES
                     else 'Unknown', 'cells': cells, 'count': sum(c['has'] for c in cells)})
    return rows


def group_series(people, key, usual_key, scale, decimals, days, k=K_ANONYMITY):
    """Per device and day: the median reading and the median usual level, each only with k contributors."""
    by_device = {}
    for person in people:
        device = person.get('device')
        if device not in KNOWN_DEVICES:  # unknown devices may measure differently; never pooled
            continue
        slots = by_device.setdefault(device, {d: ([], []) for d in days})
        for day in valid_days(person):
            if day['d'] in slots:
                if is_number(day.get(key)):
                    slots[day['d']][0].append(day[key])
                if usual_key and is_number(day.get(usual_key)):
                    slots[day['d']][1].append(day[usual_key])
    rows, hidden = [], {}
    for device in sorted(by_device):
        series = []
        for d in days:
            values, usual = by_device[device][d]
            value = round(median(values) * scale, decimals) if publishable(len(values), k) else None
            base = round(median(usual) * scale, decimals) if value is not None and publishable(len(usual), k) else None
            series.append({'d': d, 'value': value, 'baseline': base, 'series': device})
        if any(r['value'] is not None for r in series):  # a device never at k is not listed at all
            rows += series
            hidden[device] = sum(r['value'] is None for r in series)
    return rows, hidden


def card(people, measure, days, height=170, label_gap=80):
    key, title, unit, usual_key, scale, decimals = measure
    k = MINIMUM.get(key, K_ANONYMITY)
    rows, hidden = group_series(people, key, usual_key, scale, decimals, days, k)
    value = {'key': key, 'title': title, 'unit': unit, 'chart': None, 'devices': sorted(hidden), 'k': k}
    if rows:
        value['chart'] = charts.trend(rows, title, unit, baseline=usual_key is not None, height=height,
                                      colors=DEVICE_COLORS, usual_label="Group's usual level", zero=False,
                                      lines=True, label_gap=label_gap, alt=f'Group {title.lower()} by day, per device')
    return value


def trends(people, days):
    return [card(people, measure, days) for measure in MEASURES]


def expanded(people, key, end, query):
    """One measure drawn large over the chosen PERIODS window ending on the dashboard's last day, or None."""
    measure = next((m for m in MEASURES if m[0] == key), None)
    if measure is None:
        return None
    try:
        period = int(query.get('days', PERIODS[0]))
    except (TypeError, ValueError):
        period = PERIODS[0]
    if period not in PERIODS:
        period = PERIODS[0]
    days = window(end, period)
    value = card(people, measure, days, height=360, label_gap=60)
    value.update(explain=EXPLAIN.get(key, ()), read=READ_CHART, period=period, periods=PERIODS, first=label(days[0]),
                 last=label(days[-1]))
    return value


def signals(shown, days, assessment_version, latest):
    """The board's own signals in the window for visible people, newest first, split into (recent, archive).

    Recent means the latest RECENT measurement days (counted from the latest day with data, so a board that runs
    a day behind still shows its newest signals); everything older in the window is the archive."""
    if assessment_version != ASSESSMENT_VERSION:
        return [], [], 'Signals are not shown for a board published under older rules.'
    end = latest or date.fromisoformat(days[-1])
    recent = {(end - timedelta(days=offset)).isoformat() for offset in range(RECENT)}
    window_days = set(days) | recent
    items = []
    for person in shown:
        for day in valid_days(person):
            if day['d'] not in window_days:
                continue
            for flag in day.get('f') or ():
                if flag not in SIGNALS:
                    continue
                _, wording, value_key, usual_key, _, unit = SIGNALS[flag]
                items.append({'id': person['id'], 'device': person.get('device'), 'd': day['d'], 'day': label(day['d']),
                              'what': wording,
                              'value': reading(day.get(value_key), unit),
                              'usual': reading(day.get(usual_key or f'{value_key}_b'), unit),
                              'level': 'red' if day.get('lvl') == 'red' else 'amber'})
    items.sort(key=lambda i: (i['d'], i['id']), reverse=True)
    return [i for i in items if i['d'] in recent], [i for i in items if i['d'] not in recent], None


def dashboard(data, reader, access, query, refresh=False):
    """Values for `dashboard.html`."""
    group, enrolled, scope, people, catalog = organization(data, reader, access, refresh)
    from .sites import BY_ID  # the Sites overview (#264) imports this module
    site = BY_ID.get(query.get('site') or '')
    if site:  # a site is one device for now: only its people, connections and group figures
        people = [p for p in people if p.get('device') == site['device']]
        ids = {p.get('id') for p in people}
        catalog = [r for r in catalog if PROVIDERS.get(r.get('provider')) == site['device']]
        enrolled = [e for e in enrolled if e in ids]
    site_q = f"site={site['id']}&" if site else ''
    today = beirut_today()
    latest, tiles, stale = status(group, enrolled, people, catalog, access, today)
    end = max(latest, today - timedelta(days=1)) if latest else today - timedelta(days=1)
    days = window(end, DAYS)
    since = collecting_since(people, set(days))  # #241: start when the group was collecting, not weeks before
    if since and since > days[0]:
        days = days[min(days.index(since), DAYS - MIN_DAYS):]
    shown = sorted((p for p in people if access.can_view_individual(p.get('id'))), key=lambda p: p['id'])
    if query.get('expand'):
        big = expanded(people, query.get('expand'), end, query)
        if big is not None:
            return {'intro': INTRO, 'k': K_ANONYMITY, 'expanded': big, 'footer': FOOTER, 'site': site,
                    'site_q': site_q}
    look, archive, look_note = signals(shown, days, group.get('assessment_version'), latest)
    return {'intro': INTRO, 'k': K_ANONYMITY, 'tiles': tiles, 'stale': stale, 'days': days,
            'labels': {d: label(d) for d in days[::-7]}, 'first': label(days[0]), 'last': label(days[-1]),
            'trimmed': since is not None and len(days) < DAYS,
            'coverage': coverage(shown, days),
            'nobody': None if shown else NOBODY, 'trends': trends(people, days),
            'look': look, 'archive': archive, 'look_note': look_note, 'response': RESPONSE, 'footer': FOOTER,
            'site': site, 'site_q': site_q}


PAGES = {'dashboard': dashboard}
