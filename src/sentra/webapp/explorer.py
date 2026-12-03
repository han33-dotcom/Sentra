"""Team data explorer pages (#216): Daily activity, Sleep, Workouts and Data availability.

A copy of the Streamlit viewer's explorer (`viewer_app.main`, `readable_view`, `audit_view`): the same reads,
the same row/size limits and messages, the same curated tables, chart points and downloads, and the same
wording. Only Sentra team operators open these pages (#216); organization users get nothing here.
Selections travel in the page address (participant ID, provider, dates, filters), never in server state, and
each request re-reads through a reader bound to that request's access decision.
"""
from datetime import date, datetime, timedelta, timezone
import json
import re

from ..curated import curate, curated_csv, record_day, stamp
from ..datasets import canonical
from ..errors import SentraError
from ..metric_dictionary import METRICS
from ..viewer_data import (BEIRUT, MAX_BYTES, MAX_ROWS, Selection, civil_day, fetch_status, latest_available_day,
                           latest_timing, measurement_csv, sampling_summary)
from . import charts

VIEWS = {'daily-activity': 'Daily activity', 'sleep': 'Sleep', 'workouts': 'Workouts',
         'data-availability': 'Data availability'}
PROVIDER_NAMES = {'google_health': 'Google Health / Fitbit', 'whoop': 'WHOOP'}
ALL_FIELDS = 'All returned fields'
TEAM_ONLY = 'These pages are for Sentra team operators.'
TOO_LARGE = 'Overview too large. Narrow the dates; no partial result returned.'
STOPPED = 'Viewer request stopped. No partial download prepared; ask the operator to check configuration and capacity.'
BOTH_DATES = 'Choose both dates to load a selection.'
FILENAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,180}')
MIMES = ('text/csv', 'application/gzip')


def beirut_today():
    return datetime.now(timezone.utc).astimezone(BEIRUT).date()


def provider_name(provider):
    return PROVIDER_NAMES.get(provider, provider)


def freshness(latest, today):
    """`measurement_freshness`: (caption, (kind, text) or None)."""
    caption = 'Latest measurement day: ' + (latest.isoformat() if latest else 'Not supplied')
    if latest and latest < today:
        return caption, ('info', f'The latest available measurements are {(today - latest).days} calendar days old. '
                                 "These are historical records; today's coverage is not established.")
    if latest and latest > today:
        return caption, ('warning', 'The latest measurement date is in the future. Ask the operator to check the source dates.')
    if latest is None:
        return caption, ('info', 'Measurement dates are unavailable. A successful collection or recent publication '
                                 'does not establish recent measurements.')
    return caption, None


def cell(value):
    """`display_table`'s text: Beirut timestamps, exact numbers as text, missing stays empty."""
    if isinstance(value, datetime):
        return value.astimezone(BEIRUT).isoformat()
    if isinstance(value, (dict, list)):
        return str(value)
    return str(value) if value is not None else None


def table(rows, columns=None):
    """Columns in first-seen order (as a DataFrame from records); absent fields stay empty."""
    columns = columns or list(dict.fromkeys(k for row in rows for k in row))
    return {'columns': columns, 'rows': [[cell(row.get(k)) for k in columns] for row in rows]}


def day_text(value):
    try:
        return date.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


class Choice:
    """The sidebar choices of the Streamlit explorer, read from the page address with the same defaults."""

    def __init__(self, catalog, query, today):
        self.today = today
        self.participants = sorted({r['participant_id'] for r in catalog})
        self.participant = query.get('participant') if query.get('participant') in self.participants else self.participants[0]
        self.providers = sorted({r['provider'] for r in catalog if r['participant_id'] == self.participant})
        self.provider = query.get('provider') if query.get('provider') in self.providers else self.providers[0]
        self.datasets = sorted({r['dataset'] for r in catalog
                                if r['participant_id'] == self.participant and r['provider'] == self.provider})
        self.dataset = query.get('dataset') if query.get('dataset') in self.datasets else self.datasets[0]
        self.latest = latest_available_day(catalog, self.participant, self.provider)
        end = min(self.latest, today) if self.latest else today
        self.latest_week = (end - timedelta(days=6), end)
        self.last_week = (today - timedelta(days=6), today)
        self.scope = f'{self.participant}:{self.provider}'
        # A new participant or provider starts on its latest available week, and nothing stays loaded.
        same = query.get('scope') == self.scope
        if same and ('start' in query or 'end' in query):
            self.start, self.end = day_text(query.get('start')), day_text(query.get('end'))
        else:
            self.start, self.end = self.latest_week
        self.load = same and query.get('load') == '1'
        self.audit = same and query.get('audit') == '1'
        self.context = same and query.get('context') == '1'
        self.metric = query.get('metric') or ALL_FIELDS
        self.search = (query.get('search') or '')[:100]
        self.chart = query.get('chart')

    def filter_metrics(self, definitions):
        """Audit metric choices: known kinds first; an unknown choice falls back to all fields."""
        self.metrics = sorted({r['metric'] for r in definitions}, key=lambda name: (
            all(r['value_kind'] == 'unknown' for r in definitions if r['metric'] == name), name))
        if self.metric not in self.metrics:
            self.metric = ALL_FIELDS

    def selection(self):
        if not self.start or not self.end:
            raise SentraError(BOTH_DATES)
        return Selection(self.participant, self.provider, self.dataset, self.start, self.end + timedelta(days=1),
                         '' if self.metric == ALL_FIELDS else self.metric, self.search)

    def params(self, **changes):
        """The address parameters for this choice; `changes` override (None removes)."""
        values = {'participant': self.participant, 'provider': self.provider, 'scope': self.scope,
                  'start': self.start.isoformat() if self.start else '', 'end': self.end.isoformat() if self.end else '',
                  'dataset': self.dataset, 'metric': '' if self.metric == ALL_FIELDS else self.metric,
                  'search': self.search, 'load': '1' if self.load else None, 'audit': '1' if self.audit else None,
                  'chart': self.chart}
        values.update(changes)
        return {k: v for k, v in values.items() if v not in (None, '')}


def metric_scope(choice):
    return Selection(choice.participant, choice.provider, choice.dataset, choice.today - timedelta(days=7),
                     choice.today + timedelta(days=1))


def too_large(records):
    return len(records) > MAX_ROWS or sum(len(canonical(r['record']).encode()) for r in records) > MAX_BYTES


def load_overview(reader, selection, datasets):
    """The Streamlit "Load selected data" read: every overview dataset for the dates, all or nothing."""
    records, availability = [], []
    for name in datasets:
        if name.startswith('minute_') or name == 'original_heart-rate':
            continue
        selected = Selection(selection.participant, selection.provider, name, selection.start, selection.end)
        records.extend(reader.records(selected))
        if too_large(records):
            raise SentraError(TOO_LARGE)
        state = reader.status(selected)
        fetch, last_success = fetch_status(state, name)
        availability.append({'Dataset': name.replace('_', ' ').replace('-', ' '), 'Fetch state': fetch,
                             'Last successful collection': last_success})
    recovered = reader.recoveries(selection, records)
    known = {(r['provider'], r['dataset'], r['record_key']) for r in records}
    records.extend(r for r in recovered if (r['provider'], r['dataset'], r['record_key']) not in known)
    if too_large(records):
        raise SentraError(TOO_LARGE)
    catalog = reader.catalog()
    overview = {'curated': curate(records, selection.start, selection.end), 'records': records,
                'availability': availability,
                'connections': [r for r in catalog if r['participant_id'] == selection.participant
                                and r['provider'] == selection.provider]}
    return overview, catalog


def load_audit(reader, selection):
    """The Streamlit "Load audit details" read."""
    rows = reader.measurements(selection)
    return {'rows': rows, 'sessions': reader.sessions(selection, rows), 'manifests': reader.manifests(selection, rows),
            'status': reader.status(selection), 'usage': reader.usage(), 'limits': reader.limits}


PREFERRED_METRIC = {'Daily activity': ['Steps', 'WHOOP strain'], 'Sleep': ['Asleep'],
                    'Workouts': ['Active duration', 'WHOOP strain']}
PREFERRED_COLUMNS = {
    'Daily activity': ['Date', 'Steps', 'Distance', 'Total energy', 'WHOOP strain', 'WHOOP recovery'],
    'Sleep': ['Date', 'Asleep', 'WHOOP recovery', 'WHOOP sleep performance', 'Type', 'Start', 'End', 'Status'],
    'Workouts': ['Date', 'Type', 'Active duration', 'Session duration', 'Distance', 'WHOOP strain', 'Start', 'End', 'Status']}
TABLE_TITLES = {'Daily activity': 'Daily records', 'Sleep': 'Sleep sessions', 'Workouts': 'Workout sessions'}


def selected_days(selection):
    return [(selection.start + timedelta(days=i)).isoformat() for i in range((selection.end - selection.start).days)]


def readable(selection, overview, name, chart=None):
    """`readable_view` as a view model for one page."""
    curated = overview['curated']
    model = {'name': name}
    if name != 'Data availability':
        rows = curated[name]
        if not rows or (name == 'Daily activity' and not any(r.get('Metric') for r in curated['export'] if r['View'] == name)):
            model['empty'] = 'No mapped values returned for these dates. Check Data availability or Audit details.'
        else:
            points = [p for p in curated['points'] if p['View'] == name]
            metrics = sorted({p['Metric'] for p in points})
            if metrics:
                default = next((m for m in PREFERRED_METRIC[name] if m in metrics), metrics[0])
                chosen = chart if chart in metrics else default
                selected = [p for p in points if p['Metric'] == chosen]
                unit = selected[0]['Unit']
                last = max(selected, key=lambda p: p['Date'])
                info = next((r for r in curated['export'] if r['View'] == name and r['Metric'] == chosen
                             and r['Date'] == last['Date']), None)
                days = selected_days(selection)
                values = [p['Value'] for p in selected]
                model['chart'] = {
                    'metrics': metrics, 'chosen': chosen,
                    'svg': charts.daily(selected, days, chosen, unit, 220,
                                        f'{chosen}: returned points across the selected calendar days. Missing days are empty.'),
                    'latest': info['Display'] if info else f'{last["Value"]:,.2f} {unit}', 'latest_day': last['Date'],
                    'days': f'{len({p["Date"] for p in selected})} / {len(days)}',
                    'range': f'{min(values):,.2f}–{max(values):,.2f}', 'unit': unit,
                    'about': info['Explanation'] + ' · ' + info['Classification'].replace('_', ' ') if info else None}
                if name == 'Sleep' and chosen != 'WHOOP recovery':
                    recovery = [p for p in points if p['Metric'] == 'WHOOP recovery']
                    if recovery:
                        model['recovery'] = {
                            'svg': charts.daily(recovery, days, 'WHOOP recovery', '%', 140,
                                                'WHOOP recovery associated with selected sleep sessions by sleep ID.'),
                            'caption': f'{len({p["Date"] for p in recovery})}/{len(days)} days · linked by returned '
                                       'sleep ID · WHOOP vendor score'}
            columns = list(dict.fromkeys(PREFERRED_COLUMNS[name] + [k for r in rows for k in r]))
            shown = [{k: (r[k].strftime('%d %b %H:%M %z') if k in ('Start', 'End') and isinstance(r[k], datetime) else r[k])
                      for k in columns if k in r} for r in rows]
            model['records'] = {'title': TABLE_TITLES[name], 'count': len(rows), 'table': table(shown)}
    else:
        evidence = [{'Dataset': item['dataset'].replace('_', ' ').replace('-', ' '),
                     'Authorization': item.get('authorization_status'),
                     'Last successful collection': item.get('last_success_at'),
                     'Latest measurement point': item.get('latest_point_time'),
                     'Latest interval end': item.get('latest_interval_end'),
                     'Latest vendor civil day': item.get('latest_civil_day'),
                     'Returned fields': item.get('measurement_rows')} for item in overview['connections']]
        model['evidence'] = table(evidence)
        model['availability'] = table(overview['availability'])
        model['unmapped'] = table(curated['unmapped'])
        model['unmapped_count'] = len(curated['unmapped'])
        model['definitions'] = table([
            {'Provider': p, 'Dataset': d, 'Source field': path, 'Metric': m.label, 'Original unit': m.unit,
             'Display unit': m.display_unit or ('hours/minutes' if m.duration else m.unit),
             'Classification': m.kind, 'Explanation': m.explanation, 'Definition': m.reference}
            for (p, d, path), m in METRICS.items() if p == selection.provider])
    collected = [r.get('last_success_at') for r in overview['connections'] if r.get('last_success_at')]
    model['last_collection'] = (max(collected, key=lambda v: v.timestamp()).astimezone(BEIRUT).isoformat()
                                if collected else 'Not supplied')
    records = overview['records']
    latest = max((stamp(r['record'].get('measured_at')) or stamp(r['record'].get('interval_end'))
                  for r in records if stamp(r['record'].get('measured_at')) or stamp(r['record'].get('interval_end'))),
                 key=lambda v: v.timestamp(), default=None)
    model['latest_end'] = latest.isoformat() if latest else 'No physical time supplied'
    model['latest_civil'] = max((record_day(r) for r in records if r['record'].get('civil_date') and record_day(r)),
                                default=None)
    return model


def plot_values(rows):
    """`plot_selected`: (values, None) for one numeric metric/unit/resolution, else (None, reason)."""
    groups = {(r['metric'], r.get('unit'), r.get('resolution_seconds')) for r in rows if r.get('value') is not None}
    if len(groups) != 1:
        return None, 'Select one numeric metric and resolution to show a chart with consistent units.'
    values = []
    for r in rows:
        if r.get('value') is None:
            continue
        moment = r.get('measured_at') or r.get('interval_start')
        if moment:
            moment = moment.astimezone(BEIRUT).isoformat()
        else:
            moment = civil_day(r.get('civil_date'))
            if not moment:
                continue
        values.append({'time': moment, 'value': float(r['value'])})
    return values, None


def audit(selection, result):
    """`audit_view` as a view model."""
    rows = result['rows']
    summary = sampling_summary(rows)
    model = {'summary': summary}
    if rows:
        timing = latest_timing(rows)
        model['timings'] = []
        for field, label in (('latest_point_time', 'Latest selected measurement point'),
                             ('latest_interval_end', 'Latest selected interval end'),
                             ('latest_civil_day', 'Latest selected vendor civil day')):
            value = timing[field]
            if isinstance(value, datetime):
                value = value.astimezone(BEIRUT).isoformat()
            model['timings'].append(label + ': ' + (str(value) if value is not None else 'Not supplied in this selection.'))
        values, reason = plot_values(rows)
        model['plot'] = charts.timeline(values) if values else None
        model['plot_note'] = reason
        model['rows'] = table(rows)
    model['sessions'] = table(result['sessions'])
    model['intervals'] = str(summary['observed_intervals_seconds'][:50])
    model['connection'] = table(result['status']['connection'])
    model['runs'] = table(result['status']['runs'])
    sources = result['manifests']
    model['manifests'] = table(sources)
    model['choices'] = [(r['response_id'], r['requested_resolution'] + ' · ' + str(r['collected_at']) + ' · '
                         + r['response_id'][:12]) for r in sources]
    usage, limits = result['usage'], result['limits']
    model['storage'] = []
    for key, label, ceiling in (('database_bytes', 'Database', limits.database_bytes - limits.reserve_bytes),
                                ('object_bytes', 'Original files', limits.object_bytes - limits.reserve_bytes),
                                ('egress_bytes', 'Monthly reserved egress', limits.monthly_egress_bytes)):
        actual = usage[key]
        model['storage'].append({'text': f'{label}: {actual / 1_000_000:.2f} MB / safety threshold {ceiling / 1_000_000:.0f} MB',
                                 'share': min(1.0, actual / ceiling),
                                 'warning': label + ' is approaching its safety threshold. Collection/downloads stop '
                                            'before configured limits.' if actual >= ceiling * .8 else None})
    model['verified'] = str(usage.get('budget_verified_at'))
    model['observation'] = str(usage.get('observation'))
    return model


def record_context(records):
    """`st.json(overview['records'])`: the full returned records, exact values as text."""
    return json.dumps(records, indent=2, default=lambda v: v.isoformat() if isinstance(v, (date, datetime)) else str(v))


def checked(payload, filename, mime):
    """The private download limits of `inline_download`, for a file sent as an attachment."""
    if (not isinstance(payload, bytes) or len(payload) > MAX_BYTES or not FILENAME.fullmatch(filename)
            or mime not in MIMES):
        raise SentraError('Invalid or oversized private download.')
    return payload


def readable_file(selection, overview):
    name = f'{selection.participant}-{selection.provider}-{selection.start}-{selection.end}-readable.csv'
    return checked(curated_csv(overview['curated']['export']), name, 'text/csv'), name


def filtered_file(reader, selection):
    name = f'{selection.participant}-{selection.provider}-{selection.dataset}-{selection.start}-{selection.end}.csv'
    return checked(measurement_csv(reader.measurements(selection)), name, 'text/csv'), name


def original_file(reader, selection, response_id):
    rows = reader.measurements(selection)
    sources = {r['response_id']: r for r in reader.manifests(selection, rows)}
    if response_id not in sources:
        raise SentraError('Original response is outside the current filtered selection.')
    name = f'{selection.participant}-{selection.provider}-{selection.dataset}-{sources[response_id]["content_sha256"]}.json.gz'
    return checked(reader.original(response_id, selection), name, 'application/gzip'), name
