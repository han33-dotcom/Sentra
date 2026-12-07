"""Wellbeing Insights, worker timeline, Health Data and HSE Logs pages (docs/hse-insights.md).

`register` adds the routes to a FastAPI app. The caller supplies `gate(request)`, which returns
(viewer, None) for a permitted user or (None, response) otherwise, and `board(request, viewer)`, which returns
the wellness board limited to people that viewer may see individually. The main web app passes its own
sign-in and access decisions (`app.py`); the local demo (`sentra.hse.serve`) passes a synthetic team viewer
and a synthetic board.

viewer: {'email', 'is_team', 'can_edit', 'csrf', 'label', 'home'}
Raw readings appear only on Health Data, and only for team operators.
"""
from datetime import date, timedelta
import math
from email import policy
from email.parser import BytesParser
import secrets
from urllib.parse import parse_qs, urlencode

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ..errors import SentraError
from ..hse import engine
from ..hse.imports import MAX_BYTES, parse, read_table
from ..hse.logs import FITNESS_LABELS, INCIDENT_LABELS, LOGS, TASK_LABELS, TRAINING_LABELS, validate
from ..hse.rules import ACTIONS
from ..hse.wellbeing import RULES

NAV = (('insights', 'Wellbeing Insights', '/hse/insights'), ('logs', 'HSE Logs', '/hse/logs'),
       ('health', 'Health Data', '/hse/health'))
PRIORITY_LABEL = {'high': 'Needs attention', 'medium': 'Check today', 'low': 'Keep an eye'}
LOG_ABOUT = {  # one line per box on the HSE Logs overview
    'workers': 'Who works where: badge, trade, subcontractor and linked wearable.',
    'shifts': 'Hours worked, to spot long weeks and many days in a row.',
    'tasks': 'Permits and high-risk work planned for each day.',
    'trainings': 'Certificates and when they expire.',
    'incidents': 'Incidents and near misses.',
    'fitness': 'Fit, restricted or not fit for work. No medical details.',
}
FOLLOW_LABEL = {'open': 'Follow-up open', 'ongoing': 'Follow-up in progress', 'resolved': 'Follow-up resolved'}
STATE_LABEL = {'doing_well': 'In line with their normal', 'below_normal': 'Below their normal',
               'learning': "Still learning this worker's normal", 'no_recent_data': 'No recent wearable data',
               'no_device': 'No wearable linked'}
def signal_note(code, days, as_of):
    """The follow-up note for a Recent signals box: the participant code and its signals in plain words."""
    counts = {}
    for sd in days:
        for flag in sd['flags']:
            counts[flag] = counts.get(flag, 0) + 1
    parts = [f"{SIGNAL_LABEL.get(f, f).lower()} on {n} day{'s' if n != 1 else ''}" for f, n in counts.items()]
    return (f"From Wellbeing Insights, {as_of.isoformat()}: {code} had recent signals in the last 7 days: "
            + '; '.join(parts) + '.')[:500]


NOTICE = ('Wellbeing indicators compare each worker with their own recent normal. They are not a medical '
          'assessment or diagnosis. Rules: ' + RULES['_status'] + '.')
TEAM_ONLY = 'Health Data shows raw wearable readings and is for Sentra team operators only.'
NOT_CONFIGURED = 'HSE logs are not set up on this server yet (SENTRA_WEB_HSE_DB).'
DISPLAY = {'workers': ('name', 'badge_id', 'trade', 'subcontractor', 'site', 'wearable_code')}
HEALTH_COLUMNS = (  # board key, label, formatter
    ('sleep', 'Sleep', lambda v: f'{v // 60}h {v % 60:02d}m'), ('deep', 'Deep sleep (min)', str),
    ('rem', 'REM (min)', str), ('rhr', 'Resting HR (bpm)', str), ('hrv', 'HRV (ms)', str),
    ('sleep_hr', 'Sleeping HR (bpm)', str), ('br', 'Breathing (/min)', str), ('temp', 'Skin temp (°C)', str),
    ('steps', 'Steps', lambda v: f'{v:,}'), ('wear', 'Wear (min)', str), ('rec', 'Recovery (%)', str),
    ('strain', 'Strain', str), ('spo2', 'SpO2 (%)', str))
FLAG_LABEL = {'short_sleep': 'Short sleep', 'rhr_up': 'Resting HR above usual', 'hrv_down': 'HRV below usual',
              'sleep_hr_up': 'Sleeping HR above usual'}
SIGNAL_LABEL = {'short_sleep': 'Slept less than usual', 'rhr_up': 'Resting heart rate higher',  # plain words (Insights)
                'hrv_down': 'Recovery lower', 'sleep_hr_up': 'Heart rate higher overnight'}


def _date(text, default):
    try:
        return date.fromisoformat(text) if text else default
    except ValueError:
        return default


def label_value(field, value):
    if value is None or value == '':
        return '—'
    if field == 'task_type':
        return TASK_LABELS.get(value, value)
    if field == 'training_type':
        return TRAINING_LABELS.get(value, value)
    if field == 'incident_type':
        return INCIDENT_LABELS.get(value, value)
    if field == 'status':
        return FITNESS_LABELS.get(value, value)
    return value


def chart(timeline):
    """Server-drawn SVG: wellbeing vs own normal with HSE events on the same days. No numbers on it."""
    width, left, right, top = 880, 112, 12, 16
    n = max(len(timeline), 1)
    step = (width - left - right) / n
    plot_h, lane_h = 150, 26
    mid = top + plot_h / 2

    def y(score):
        return mid - max(-3, min(3, score)) / 3 * (plot_h / 2 - 6)

    parts = [f'<svg class="tl" viewBox="0 0 {width} {top + plot_h + 4 * lane_h + 34}" role="img" '
             f'aria-label="Wellbeing compared with their normal, with shifts, high-risk tasks and incidents">']
    band_top, band_bottom = y(1), y(-1)
    parts.append(f'<rect class="tl-band" x="{left}" y="{band_top:.1f}" width="{width - left - right}" height="{band_bottom - band_top:.1f}" rx="8"/>')
    parts.append(f'<text class="tl-axis" x="{left - 10}" y="{mid + 4:.1f}" text-anchor="end">Their normal</text>')
    parts.append(f'<text class="tl-axis" x="{left - 10}" y="{top + 10}" text-anchor="end">Better</text>')
    parts.append(f'<text class="tl-axis" x="{left - 10}" y="{top + plot_h - 2}" text-anchor="end">Lower</text>')
    path, segment = [], []
    for i, point in enumerate(timeline):
        cx = left + step * (i + 0.5)
        if point.get('score') is None:
            if segment:
                path.append(segment)
            segment = []
            continue
        segment.append((cx, y(point['score'])))
    if segment:
        path.append(segment)
    for seg in path:
        if len(seg) > 1:
            parts.append('<polyline class="tl-line" points="' + ' '.join(f'{x:.1f},{yy:.1f}' for x, yy in seg) + '"/>')
    for i, point in enumerate(timeline):
        cx = left + step * (i + 0.5)
        day = date.fromisoformat(point['d'])
        title = day.strftime('%a %d %b')
        if point.get('score') is None:
            state = 'still learning' if point.get('learning') else 'no wearable data'
            parts.append(f'<circle class="tl-none" cx="{cx:.1f}" cy="{mid:.1f}" r="2.5"><title>{title}: {state}</title></circle>')
            continue
        bits = []
        if point.get('sleep_low'):
            bits.append('sleeping less than usual')
        if point.get('recovery_low'):
            bits.append('recovery lower than usual')
        text = ', '.join(bits) if point['below'] and bits else ('below their normal' if point['below'] else 'in line with their normal')
        parts.append(f'<circle class="tl-dot{" below" if point["below"] else ""}" cx="{cx:.1f}" cy="{y(point["score"]):.1f}" '
                     f'r="{5 if point["below"] else 4}"><title>{title}: {text}</title></circle>')
    lanes = (('Worked', 'shift'), ('High-risk task', 'task_high'), ('Incident', 'incident'), ('Fitness', 'fitness'))
    for row, (label, kind) in enumerate(lanes):
        ly = top + plot_h + 10 + row * lane_h
        parts.append(f'<text class="tl-axis" x="{left - 10}" y="{ly + 12}" text-anchor="end">{label}</text>')
        parts.append(f'<line class="tl-lane" x1="{left}" x2="{width - right}" y1="{ly + 8}" y2="{ly + 8}"/>')
        for i, point in enumerate(timeline):
            hits = [e for e in point.get('events', ()) if e['kind'] == kind]
            if not hits:
                continue
            cx = left + step * (i + 0.5)
            tip = '; '.join(e['label'] for e in hits).replace('<', '&lt;')
            if kind == 'shift':
                shape = f'<rect class="ev-shift" x="{cx - step * 0.38:.1f}" y="{ly + 3}" width="{step * 0.76:.1f}" height="10" rx="3">'
                parts.append(f'{shape}<title>{tip}</title></rect>')
            elif kind == 'task_high':
                parts.append(f'<path class="ev-task" d="M{cx:.1f} {ly + 1} l7 7 l-7 7 l-7 -7 z"><title>{tip}</title></path>')
            elif kind == 'incident':
                parts.append(f'<path class="ev-incident" d="M{cx:.1f} {ly + 1} l7 13 h-14 z"><title>{tip}</title></path>')
            else:
                parts.append(f'<circle class="ev-fitness" cx="{cx:.1f}" cy="{ly + 8}" r="6"><title>{tip}</title></circle>')
    base = top + plot_h + 4 * lane_h + 26
    for i, point in enumerate(timeline):
        day = date.fromisoformat(point['d'])
        if i == len(timeline) - 1 or (len(timeline) - 1 - i) % 7 == 0:
            cx = left + step * (i + 0.5)
            parts.append(f'<text class="tl-axis" x="{cx:.1f}" y="{base}" text-anchor="middle">{day:%d %b}</text>')
    parts.append('</svg>')
    return ''.join(parts)


RING = (('need_attention', 'Need attention', 'seg-alert'), ('to_watch', 'To watch', 'seg-watch'),
        ('doing_well', 'Doing well', 'seg-good'), ('learning', 'Not enough data', 'seg-none'))


def ring(summary):
    """Status ring for one site: how many workers are in each group. Counts only, no readings."""
    total = sum(summary[key] for key, _, _ in RING)
    r, size = 46, 120
    length = 2 * math.pi * r
    parts = [f'<svg class="ring" viewBox="0 0 {size} {size}" role="img" aria-label="'
             + ', '.join(f'{summary[k]} {label.lower()}' for k, label, _ in RING) + '">',
             f'<circle class="seg-track" cx="60" cy="60" r="{r}"/>']
    offset = 0.0
    for key, label, css in RING:
        share = summary[key] / total if total else 0
        if share:
            gap = 2.5 if share < 1 else 0
            dash = max(share * length - gap, 0.1)
            parts.append(f'<circle class="{css}" cx="60" cy="60" r="{r}" stroke-dasharray="{dash:.2f} {length:.2f}" '
                         f'stroke-dashoffset="{-offset:.2f}" transform="rotate(-90 60 60)"><title>{summary[key]} {label.lower()}</title></circle>')
        offset += share * length
    parts.append(f'<text class="ring-num" x="60" y="62" text-anchor="middle">{total}</text>'
                 '<text class="ring-cap" x="60" y="80" text-anchor="middle">workers</text></svg>')
    return ''.join(parts)


def trend(points):
    """Bars per day: workers with wearable data (light) and how many were below their own normal (dark)."""
    width, height, bottom, left = 360, 150, 22, 4
    top = 8
    n = max(len(points), 1)
    step = (width - left) / n
    most = max([p['with_data'] for p in points] + [1])
    scale = (height - bottom - top) / most
    parts = [f'<svg class="trend" viewBox="0 0 {width} {height}" role="img" '
             'aria-label="Workers below their own normal, per day, over the last two weeks">']
    for i, p in enumerate(points):
        x = left + i * step + step * 0.18
        w = step * 0.64
        day = date.fromisoformat(p['d'])
        base = height - bottom
        tip = f"{day:%a %d %b}: {p['below']} of {p['with_data']} below their normal" if p['with_data'] else f'{day:%a %d %b}: no wearable data'
        h_all = max(p['with_data'] * scale, 3)
        parts.append(f'<g><title>{tip}</title><rect class="bar-all" x="{x:.1f}" y="{base - h_all:.1f}" width="{w:.1f}" height="{h_all:.1f}" rx="4"/>')
        if p['below']:
            h = p['below'] * scale
            parts.append(f'<rect class="bar-below" x="{x:.1f}" y="{base - h:.1f}" width="{w:.1f}" height="{h:.1f}" rx="4"/>')
        parts.append('</g>')
        if i in (0, n // 2, n - 1):
            parts.append(f'<text class="tl-axis" x="{x + w / 2:.1f}" y="{height - 6}" text-anchor="middle">{day:%d %b}</text>')
    parts.append('</svg>')
    return ''.join(parts)


def spark(points):
    """Tiny 14-day strip for a card: one bar per day, taller when further from their normal. No numbers."""
    if not points:
        return ''
    width, height = 112, 28
    step = width / len(points)
    mid = height / 2
    parts = [f'<svg class="spark" viewBox="0 0 {width} {height}" aria-hidden="true">',
             f'<line class="spark-mid" x1="0" x2="{width}" y1="{mid}" y2="{mid}"/>']
    for i, p in enumerate(points):
        x = i * step + step * 0.2
        if p.get('score') is None:
            parts.append(f'<circle class="spark-none" cx="{x + step * 0.3:.1f}" cy="{mid}" r="1.3"/>')
            continue
        v = max(-3, min(3, p['score'])) / 3 * (mid - 2)
        h = max(abs(v), 2)
        y = mid - h if v > 0 else mid
        parts.append(f'<rect class="spark-bar{" below" if p["below"] else ""}" x="{x:.1f}" y="{y:.1f}" '
                     f'width="{step * 0.6:.1f}" height="{h:.1f}" rx="1.5"/>')
    parts.append('</svg>')
    return ''.join(parts)


async def form_fields(request):
    """Urlencoded or multipart form fields; files as (filename, bytes). Standard library only."""
    body = await request.body()
    kind = request.headers.get('content-type', '')
    if kind.startswith('multipart/form-data'):
        message = BytesParser(policy=policy.HTTP).parsebytes(b'Content-Type: ' + kind.encode() + b'\r\n\r\n' + body)
        fields, files = {}, {}
        for part in message.iter_parts():
            name = part.get_param('name', header='content-disposition')
            if part.get_filename() is not None:
                files[name] = (part.get_filename(), part.get_payload(decode=True) or b'')
            else:
                fields[name] = (part.get_payload(decode=True) or b'').decode('utf-8', 'replace')
        return fields, files
    return {k: v[0] for k, v in parse_qs(body.decode('utf-8', 'replace')).items()}, {}


def register(app, templates, *, gate, board, store, explainer, today, synthetic=False, follow_ups=None,
             open_follow_up=None):
    """Add the HSE routes. `store` may be None (not configured); `today()` gives the site's current date.

    `follow_ups(request, viewer)` gives ({wearable code: {'status', 'assignee'}} for follow-ups still open or
    ongoing, link(code, existing) -> address or None); without it the cards offer no follow-up.
    `open_follow_up(request, viewer, code, note)` opens one with a click and returns where to see it, raising
    SentraError when nothing was saved; without it the Follow up button only links to the form."""

    templates.env.filters['initials'] = lambda name: ''.join(w[0] for w in (name.split()[0], name.split()[-1])).upper()         if ' ' in name.strip() else name.strip()[:3]
    templates.env.filters['nice_date'] = lambda text: date.fromisoformat(text).strftime('%a %d %b') if text else '—'

    def render(request, viewer, template, current, status=200, **values):
        sites = store.sites() if store else []
        return templates.TemplateResponse(request, template, {
            'viewer': viewer, 'nav': NAV, 'current': current, 'sites': sites, 'notice': NOTICE,
            'synthetic': synthetic, 'csrf': viewer['csrf'], 'priority_label': PRIORITY_LABEL,
            'follow_label': FOLLOW_LABEL, 'state_label': STATE_LABEL, **values},
            status_code=status)

    def choose(request, viewer):
        sites = store.sites()
        site = request.query_params.get('site')
        site = site if site in {s['id'] for s in sites} else (sites[0]['id'] if sites else None)
        return site, _date(request.query_params.get('date'), today())

    def check(form, viewer):
        return secrets.compare_digest(form.get('csrf', ''), viewer['csrf'])

    def not_configured(request, viewer, current):
        return render(request, viewer, 'hse_message.html', current, 503, message=NOT_CONFIGURED)

    @app.get('/hse', response_class=HTMLResponse)
    def hse_home(request: Request):
        return RedirectResponse('/hse/insights', status_code=303)

    @app.get('/hse/insights', response_class=HTMLResponse)
    def insights(request: Request):
        viewer, refused = gate(request)
        if refused:
            return refused
        if store is None:
            return not_configured(request, viewer, 'insights')
        site, day = choose(request, viewer)
        if site is None:
            return render(request, viewer, 'hse_message.html', 'insights', message='Add a site and workers in HSE Logs first.')
        try:
            people = board(request, viewer)
            result = engine.build(store, people, site, day, explainer)
        except SentraError as error:
            return render(request, viewer, 'hse_message.html', 'insights', 400, message=str(error))
        active, link = follow_ups(request, viewer) if follow_ups else ({}, lambda code, existing: None)
        for card in result['cards']:
            card['follow_up'] = active.get(card['code']) if card['code'] else None
            card['follow_href'] = link(card['code'], bool(card['follow_up'])) if card['code'] else None
            card['follow_add'] = bool(open_follow_up and card['code'] and not card['follow_up'])
            if card['follow_add']:  # the note names the participant code, never a recorded name
                card['follow_note'] = f"From Wellbeing Insights, {day.isoformat()}: " +                     card['sentence'].replace(engine.first_name(card['name']), card['code'])
        result['summary']['following'] = sum(1 for st in result['statuses']
                                             if st['worker']['wearable_code'] in active)
        signals = engine.signals_by_person(engine.recent_signals(people, store.workers(site), day))
        for person in signals:  # the same follow-up stage and one-click Follow up as the cards
            code = person['code']
            person['follow_up'] = active.get(code) if code else None
            person['follow_href'] = link(code, bool(person['follow_up'])) if code else None
            person['follow_add'] = bool(open_follow_up and code and not person['follow_up'])
            if person['follow_add']:
                person['follow_note'] = signal_note(code, person['days'], day)
        return render(request, viewer, 'hse_insights.html', 'insights', site=site, day=day, result=result,
                      today=today(), ring=ring(result['summary']),
                      trend=trend(result['trend']), spark=spark, ring_parts=RING, signal_label=SIGNAL_LABEL,
                      signals=signals)

    @app.get('/hse/workers/{worker_id}', response_class=HTMLResponse)
    def worker(request: Request, worker_id: int):
        viewer, refused = gate(request)
        if refused:
            return refused
        if store is None:
            return not_configured(request, viewer, 'insights')
        day = _date(request.query_params.get('date'), today())
        days = 14 if request.query_params.get('days') == '14' else 28
        view = engine.worker_view(store, board(request, viewer), worker_id, day, days)
        if view is None:
            return render(request, viewer, 'hse_message.html', 'insights', 404, message='Worker not found.')
        return render(request, viewer, 'hse_worker.html', 'insights', view=view, day=day, days=days,
                      chart=chart(view['timeline']), actions=ACTIONS)

    @app.get('/hse/health', response_class=HTMLResponse)
    def health(request: Request):
        viewer, refused = gate(request)
        if refused:
            return refused
        if not viewer['is_team']:
            return render(request, viewer, 'hse_message.html', 'health', 403, message=TEAM_ONLY)
        if store is None:
            return not_configured(request, viewer, 'health')
        workers = [w for w in store.workers() if w['wearable_code']]
        chosen = next((w for w in workers if str(w['id']) == request.query_params.get('worker')), workers[0] if workers else None)
        days = 14 if request.query_params.get('days') == '14' else 28
        data = engine.health_rows(board(request, viewer), chosen['wearable_code'], days, today()) if chosen else None
        columns = []
        if data:
            present = {k for row in data['rows'] for k in row}
            columns = [c for c in HEALTH_COLUMNS if c[0] in present]
        usual = data['rows'][0] if data and data['rows'] else {}
        return render(request, viewer, 'hse_health.html', 'health', workers=workers, chosen=chosen, data=data,
                      columns=columns, usual=usual, days=days, flag_label=FLAG_LABEL)

    @app.get('/hse/logs', response_class=HTMLResponse)
    def logs_page(request: Request):
        viewer, refused = gate(request)
        if refused:
            return refused
        if store is None:
            return not_configured(request, viewer, 'logs')
        slug = request.query_params.get('log')
        if slug not in LOGS:  # the overview: one box per log; a box opens that log's details
            return render(request, viewer, 'hse_logs_home.html', 'logs', logs=LOGS, counts=store.summary(),
                          about=LOG_ABOUT)
        return logs_view(request, viewer, slug)

    def logs_view(request, viewer, slug, status=200, **values):
        log = LOGS.get(slug, LOGS['shifts'])
        site = request.query_params.get('site') or ''
        kind = log.slug
        if kind == 'workers':
            rows = store.workers(site or None)
        else:
            rows = store.records(kind, site=site or None, limit=60)
        columns = DISPLAY.get(kind, ('name',) + tuple(f.key for f in log.fields if f.key != 'badge_id'))
        workers = store.workers()
        return render(request, viewer, 'hse_logs.html', 'logs', status, log=log, logs=LOGS, rows=rows,
                      columns=columns, workers=workers, site=site, label_value=label_value,
                      today=today().isoformat(), **values)

    @app.get('/hse/logs/{slug}/template.csv')
    def template(request: Request, slug: str):
        viewer, refused = gate(request)
        if refused:
            return refused
        log = LOGS.get(slug)
        if log is None:
            return Response('Not found', status_code=404)
        from ..hse.logs import template_csv
        return Response(template_csv(log), media_type='text/csv',
                        headers={'Content-Disposition': f'attachment; filename="sentra-hse-{slug}-template.csv"'})

    @app.post('/hse/logs/{slug}/add')
    async def add(request: Request, slug: str):
        viewer, refused = gate(request)
        if refused:
            return refused
        form, _ = await form_fields(request)
        log = LOGS.get(slug)
        if log is None or store is None or not check(form, viewer):
            return render(request, viewer, 'hse_message.html', 'logs', 403, message='Please save from the Sentra page.')
        if not viewer['can_edit']:
            return render(request, viewer, 'hse_message.html', 'logs', 403, message='Your role can read HSE logs but not change them.')
        clean, errors = validate(log, form, sites={s['id'] for s in store.sites()}, badges=set(store.badges()))
        if errors:
            return logs_view(request, viewer, slug, 400, form_errors=errors, form_values=form)
        store.save(slug, [clean])
        return RedirectResponse(f'/hse/logs?log={slug}&saved=1', status_code=303)

    @app.post('/hse/logs/{slug}/import')
    async def import_file(request: Request, slug: str):
        viewer, refused = gate(request)
        if refused:
            return refused
        form, files = await form_fields(request)
        log = LOGS.get(slug)
        if log is None or store is None or not check(form, viewer):
            return render(request, viewer, 'hse_message.html', 'logs', 403, message='Please import from the Sentra page.')
        if not viewer['can_edit']:
            return render(request, viewer, 'hse_message.html', 'logs', 403, message='Your role can read HSE logs but not change them.')
        name, payload = files.get('file', (None, b''))
        try:
            rows = read_table(name, payload)
        except SentraError as error:
            return logs_view(request, viewer, slug, 400, import_errors=[(1, '', str(error))])
        clean, errors = parse(log, rows, sites={s['id'] for s in store.sites()}, badges=set(store.badges()))
        if errors:
            return logs_view(request, viewer, slug, 400, import_errors=errors[:200], import_total=len(errors))
        count = store.save(slug, clean)
        return RedirectResponse(f'/hse/logs?log={slug}&imported={count}', status_code=303)

    @app.post('/hse/insights/follow-up')
    async def add_follow_up(request: Request):
        viewer, refused = gate(request)
        if refused:
            return refused
        form, _ = await form_fields(request)
        if store is None or open_follow_up is None or not check(form, viewer):
            return render(request, viewer, 'hse_message.html', 'insights', 403, message='Please save from the Sentra page.')
        code = form.get('code', '')
        if code not in {w['wearable_code'] for w in store.workers() if w['wearable_code']}:
            return render(request, viewer, 'hse_message.html', 'insights', 400, message='Choose a person from Wellbeing Insights.')
        try:
            where = open_follow_up(request, viewer, code, form.get('note', ''))
        except SentraError as error:
            return render(request, viewer, 'hse_message.html', 'insights', 400, message=str(error))
        return RedirectResponse(where, status_code=303)

    @app.post('/hse/sites/add')
    async def add_site(request: Request):
        viewer, refused = gate(request)
        if refused:
            return refused
        form, _ = await form_fields(request)
        if store is None or not check(form, viewer) or not viewer['can_edit']:
            return render(request, viewer, 'hse_message.html', 'logs', 403, message='Please save from the Sentra page.')
        site_id = ''.join(c for c in form.get('site_id', '').lower() if c.isalnum() or c == '-')[:24]
        name = ' '.join(form.get('name', '').split())[:60]
        if not site_id or not name:
            return logs_view(request, viewer, 'workers', 400, site_error='Give the site a short ID and a name.')
        store.add_site(site_id, name)
        return RedirectResponse('/hse/logs?log=workers&saved=1', status_code=303)

    return MAX_BYTES
