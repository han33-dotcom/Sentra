"""Organization overview, Profiles and Trends (#218), copied from the Streamlit viewer.

`overview`, `profiles` and `trends` port `organization_overview`, `profiles_page` and `trends_page` (with
`observations_section` and `trend_chart`), reusing `sentra.organization`, `sentra.observations` and
`sentra.trends` unchanged. Each returns the values its template shows. Group data comes from
`embedded.organization` (the Streamlit `organization_data`); individual data only from the board filtered to
people this user may see individually (`WebData.board`).
"""
from ..access import K_ANONYMITY
from ..observations import observations
from ..organization import METRICS, group_summary, latest_group_day, participation, profile, shown_count
from ..trends import PERIODS, SIGNAL_FLAGS, group_trend, personal_trend, publishable_end
from . import charts
from .embedded import organization
from .explorer import beirut_today

SLUGS = ('organization-overview', 'profiles', 'trends')
WELLNESS = ("Wellness information for health-and-safety conversations, compared with each person's own pattern; "
            'not a medical assessment or diagnosis.')
TREND_WELLNESS = "Wellness information compared with each person's own pattern; not a medical assessment or diagnosis."
NOBODY = 'No participant with published days has shared individual details with you.'
NO_DAYS = 'No processed days are published yet.'
OBSERVATION_KINDS = {'wellness': 'Wellness observation', 'assessment': 'Assessment limits', 'collection': 'Data collection'}
PERIOD_CHOICES = {'day': 'Latest day', 'week': 'Last 7 days'}
TILES = (('Enrolled', 'enrolled', 'Current consent in an open membership.'),
         ('Connected', 'connected', 'At least one wearable connection authorized.'),
         ('Recently contributing', 'recently_contributing', 'Measurements within the last {days} days.'),
         ('Assessable', 'assessable', 'A complete assessment on the latest published day within the last {days} days.'))


def g(value):
    """Python's `:g`, as the Streamlit tables format numbers."""
    return f'{value:g}'


def overview(data, reader, access, query, refresh=False):
    """`organization_overview`: participation counts and the per-device group summary."""
    group, enrolled, scope, people, catalog = organization(data, reader, access, refresh)
    counts = participation(scope, catalog, people, today=beirut_today(),
                           assessment_version=group.get('assessment_version'))
    counts['enrolled'] = len(enrolled)
    tiles = [{'label': label, 'help': text.format(days=counts['recent_days']),
              # Organization users see small activity counts only as '<k'; they could single out group-only people.
              'value': str(counts[key] if access.is_team or key == 'enrolled' else shown_count(counts[key]))}
             for label, key, text in TILES]
    values = {'captions': [WELLNESS], 'tiles': tiles, 'pilot': None, 'summary': None,
              'period': query.get('period') if query.get('period') in PERIOD_CHOICES else 'day',
              'periods': PERIOD_CHOICES}
    if access.is_team and (pilot := len(scope - enrolled)):
        values['pilot'] = (f'Team view: also includes {pilot} pilot participant(s) with data but no recorded consent. '
                           'Withdrawn participants are excluded.')
    end = latest_group_day(people)
    if not end:
        values['info'] = NO_DAYS
        return values
    rows = group_summary(people, scope, end=end, days=1 if values['period'] == 'day' else 7)
    values['summary'] = {
        'columns': ['Measure', 'Device', 'Group median', 'Contributors', 'Note'],
        'rows': [[r['label'], r['device'] or '',
                  f"{g(r['value'])} {r['unit']}" if r['status'] == 'available' else 'Not shown',
                  str(shown_count(r['contributors'])), r['reason'] or ''] for r in rows]}
    values['after'] = (f'Published days through {end.isoformat()}. Each device is summarized separately, and each '
                       f'statistic needs at least {K_ANONYMITY} eligible contributors of its own; smaller groups are never '
                       'shown. Assessable counts use complete, recent assessments from the current board contract.')
    return values


def individuals(data, reader, access, refresh=False):
    """The board with only people this user may see individually (`reader.board()` in Streamlit)."""
    board = data.board(reader, access, refresh=refresh)
    return board, sorted((p for p in board['people'] if access.can_view_individual(p.get('id'))), key=lambda p: p['id'])


def chosen(people, value):
    return next((p for p in people if p['id'] == value), people[0])


def profiles(data, reader, access, query, refresh=False):
    """`profiles_page` with `observations_section`."""
    board, people = individuals(data, reader, access, refresh)
    if not people:
        return {'info': NOBODY}
    person = chosen(people, query.get('participant'))
    today = beirut_today()
    summary = profile(person, today=today)
    through = summary['data_through']
    items = observations(person, today=today, assessment_version=board.get('assessment_version'))
    return {
        'participants': [p['id'] for p in people], 'participant': person['id'],
        'profile_captions': [f"Device: {summary['device'] or 'Not supplied'} · Latest published day: "
                     + (f"{through.isoformat()} ({summary['days_old']} days ago)" if through else 'none')
                     + f" · Days with data in the last 7: {summary['days_with_data_last_7']}"],
        'table': {'columns': ['Measure', 'Latest', 'Usual (own baseline)', 'Difference', 'Note'],
                  'rows': [[m['label'],
                            '' if m['value'] is None else f"{g(m['value'])} {m['unit']}",
                            '' if m['baseline'] is None else f"{g(m['baseline'])} {m['unit']}",
                            '' if m['difference'] is None else f"{m['difference']:+g} {m['unit']}",
                            m['note'] or ''] for m in summary['metrics']]},
        'after': "Compared with this person's own recent pattern; not a medical assessment. Missing values stay missing.",
        'observations': [{'kind': OBSERVATION_KINDS[i['kind']].upper() + (f" · {i['day'].isoformat()}" if i['day'] else ''),
                          'title': i['title'], 'detail': i['detail'],
                          'readings': [[k, v] for k, v in i['readings']], 'limitations': list(i['limitations'])}
                         for i in items],
    }


def trend_choice(query):
    """(view, metric key, days) from the address, defaulting like the Streamlit widgets."""
    keys = [key for key, _, _, _ in METRICS]
    view = query.get('view') if query.get('view') in ('person', 'group') else 'person'
    key = query.get('metric') if query.get('metric') in keys else keys[0]
    try:
        days = int(query.get('days', PERIODS[0]))
    except ValueError:
        days = PERIODS[0]
    return view, key, days if days in PERIODS else PERIODS[0]


def trends(data, reader, access, query, refresh=False):
    """`trends_page`: one person against their own baseline, or permitted group medians per device."""
    view, key, days = trend_choice(query)
    values = {'captions': [TREND_WELLNESS], 'view': view, 'metric': key, 'days': days, 'periods': PERIODS,
              'metrics': [(k, label) for k, label, _, _ in METRICS]}
    if view == 'person':
        board, people = individuals(data, reader, access, refresh)
        if not people:
            return {**values, 'info': NOBODY}
        person = chosen(people, query.get('participant'))
        values.update(participants=[p['id'] for p in people], participant=person['id'])
        end = latest_group_day([person])
        if not end:
            return {**values, 'info': 'This participant has no published days yet.'}
        trend = personal_trend(person, key, end=end, days=days, assessment_version=board.get('assessment_version'))
        s = trend['summary']
        values['tiles'] = [
            {'label': 'Days with data', 'value': f"{s['days_with_data']} of {s['days']}"},
            {'label': 'Period median', 'value': '—' if s['median'] is None else f"{g(s['median'])} {s['unit']}"},
            {'label': 'Usual (own baseline)',
             'value': '—' if s['median_baseline'] is None else f"{g(s['median_baseline'])} {s['unit']}"},
            {'label': 'Typical difference',
             'value': '—' if s['median_difference'] is None else f"{s['median_difference']:+g} {s['unit']}",
             'help': f"Median of daily differences on the {s['days_compared']} days with both a reading and a baseline."}]
        values['chart'] = charts.trend(trend['points'], s['label'], s['unit'], baseline=True, color=charts.COLOR,
                                       alt=f"{s['label']} by day with this person's usual value")
        notes = [f"Days through {end.isoformat()}. Dots are daily readings; grey ticks are this person's usual value "
                 '(previous 28 days, at least 7 with a reading). Empty days had no reading and are not filled.']
        if key in SIGNAL_FLAGS and s['assessed_days'] is None:
            notes.append('Rule results are not shown for a board published under older rules.')
        elif s['assessed_days'] == 0:
            notes.append("Not enough information: no day in this period could be checked against this measure's rule "
                         '(no reading, or the personal normal was still building).')
        elif s['assessed_days']:
            notes.append(f"Checked against its provisional wellness rule on {s['assessed_days']} of {s['days']} days; "
                         f"met it on {s['signal_days']}. Unchecked days are not counted as calm.")
        values['after'] = notes
        return values
    group, _, scope, people, _ = organization(data, reader, access, refresh)
    # Organization users: the window ends on the latest publishable day, so suppressed readings never move it,
    # and "no readings" and "all suppressed" look the same.
    end = latest_group_day(people) if access.is_team else publishable_end(people, scope)
    hidden = f'No day in this period has {K_ANONYMITY} or more eligible contributors for this measure, so nothing is shown.'
    if not end:
        return {**values, 'info': NO_DAYS if access.is_team else hidden}
    trend = group_trend(people, scope, key, end=end, days=days)
    devices = trend['devices']
    if not access.is_team:
        # A device below k on every day would reveal a small group's (or one person's) wear pattern.
        devices = {d: series for d, series in devices.items() if any(r['status'] == 'available' for r in series)}
    if not devices:
        return {**values, 'info': 'No eligible contributor has this measurement.'
                if access.is_team and not trend['devices'] else hidden}
    rows = [{**r, 'series': device} for device, series in devices.items() for r in series]
    if any(r['value'] is not None for r in rows):
        values['chart'] = charts.trend(rows, trend['label'], trend['unit'], alt=f"Group {trend['label']} by day and device")
    else:
        values['info'] = hidden
    columns = ['Device', 'Days shown', 'Most contributors on a day']
    if access.is_team:
        columns.append('Days hidden (fewer than %d)' % K_ANONYMITY)
    table = []
    for device, series in devices.items():
        shown = [r['contributors'] for r in series if r['status'] == 'available']
        row = [device, str(len(shown)), str(max(shown)) if shown else f'<{K_ANONYMITY}']
        if access.is_team:
            row.append(str(sum(r['status'] == 'suppressed' for r in series)))
        table.append(row)
    values['table'] = {'columns': columns, 'rows': table}
    values['after'] = [f'Days through {end.isoformat()}. Each dot is the median of one value per contributing person '
                       f'that day, per device (Fitbit and WHOOP are never pooled). A day needs at least {K_ANONYMITY} '
                       'contributors; otherwise it is left out, and devices that never reach that are not listed. '
                       'Unknown devices are not included. Department comparisons are not available yet.']
    return values


PAGES = {'organization-overview': overview, 'profiles': profiles, 'trends': trends}
