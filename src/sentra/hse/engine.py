"""Builds the Wellbeing Insights for a site and a date, and the worker timeline, from the HSE store and the
published wellness board. The board is read as published; nothing is written back to it."""
from collections import defaultdict
from datetime import date, timedelta
import json

from .logs import FITNESS_LABELS, INCIDENT_LABELS, TASK_LABELS, TRAINING_LABELS
from .rules import ACTIONS, PRIORITY_ORDER, certificate, combine, evaluate, hours_context, rank_key
from .wellbeing import RULES, assess, series

KINDS = ('shifts', 'tasks', 'trainings', 'incidents', 'fitness')


def people_by_code(board):
    return {p['id']: p for p in (board or {}).get('people', ())}


def first_name(name):
    return (name or '').split(' ')[0] or name


def site_logs(store, site, as_of):
    """Every log row the rules can use, grouped by worker: one query per log type."""
    lookback = (as_of - timedelta(days=max(RULES['incident_lookback_days'], 35))).isoformat()
    grouped = defaultdict(lambda: {k: [] for k in KINDS})
    for kind in KINDS:
        since = None if kind in ('trainings', 'fitness') else lookback
        for row in store.records(kind, site=site, since=since, until=None if kind == 'trainings' else as_of.isoformat()):
            grouped[row['worker_id']][kind].append(row)
    return grouped


def build(store, board, site, as_of, explainer, *, save=True):
    """Ranked cards, the site summary strip and every worker's status for one site and date."""
    people = people_by_code(board)
    workers = store.workers(site)
    logs = site_logs(store, site, as_of)
    items, statuses = [], []
    for worker in workers:
        person = people.get(worker['wearable_code']) if worker['wearable_code'] else None
        wellbeing = assess(person, as_of) if worker['wearable_code'] else assess(None, as_of)
        factors, context = evaluate(wellbeing, logs[worker['id']], as_of)
        combined = combine(factors, wellbeing)
        statuses.append({'worker': worker, 'wellbeing': wellbeing, 'context': context,
                         'priority': combined['priority'] if combined else None})
        if not combined:
            continue
        text = explainer(combined)
        name = first_name(worker['name'])
        item = {'worker_id': worker['id'], 'site': site, 'date': as_of.isoformat(),
                'data_through': wellbeing.get('data_through'), 'priority': combined['priority'],
                'factors': combined['factors'], 'sentence': text['sentence'].replace('{name}', name),
                'reasons': [r.replace('{name}', name) for r in text['reasons']], 'action': text['action'],
                'source': text['source'], 'rules_version': RULES['rules_version']}
        if save:
            item['id'] = store.save_insight(item)
        items.append({**item, 'action_label': ACTIONS[item['action']],
                      'action_detail': text.get('action_detail', '').replace('{name}', name),
                      'name': worker['name'], 'code': worker['wearable_code'], 'trade': worker['trade'], 'subcontractor': worker['subcontractor'],
                      'streak': wellbeing.get('streak', 0), 'wellbeing': wellbeing,
                      'spark': series(person, as_of, 14) if person else []})
    if save:
        store.clear_insights(site, as_of.isoformat(), [i['worker_id'] for i in items])
    items.sort(key=rank_key)
    verdicts = store.verdicts([i['id'] for i in items if 'id' in i]) if save else {}
    for item in items:
        item['verdict'] = verdicts.get(item.get('id'))
    urgent = [i for i in items if i['priority'] in ('high', 'medium')]
    cards = urgent[:RULES['max_cards']]
    for item in items:
        if len(cards) >= max(3, len(urgent)) or len(cards) >= RULES['max_cards']:
            break
        if item not in cards:
            cards.append(item)
    high_risk_today = sum(1 for s in statuses for t in s['context']['tasks_today']
                          if t['risk_level'] in RULES['high_risk_levels'])
    summary = {
        'need_attention': sum(1 for s in statuses if s['priority'] in ('high', 'medium')),
        'to_watch': sum(1 for s in statuses if s['priority'] == 'low'
                        or (s['priority'] is None and s['wellbeing']['state'] == 'below_normal')),
        'doing_well': sum(1 for s in statuses if s['priority'] is None and s['wellbeing']['state'] == 'doing_well'),
        'learning': sum(1 for s in statuses if s['priority'] is None
                        and s['wellbeing']['state'] in ('learning', 'no_recent_data', 'no_device')),
        'high_risk_today': high_risk_today,
        'open': sum(1 for i in items if i['verdict'] not in ('action_taken', 'not_relevant')),
        'workers': len(workers),
        'long_hours': sum(1 for s in statuses
                          if s['context']['hours']['hours_week'] >= RULES['hours']['long_week_hours']
                          or s['context']['hours']['consecutive_days'] > RULES['hours']['max_consecutive_days']),
    }
    data_days = [s['wellbeing'].get('data_through') for s in statuses if s['wellbeing'].get('data_through')]
    return {'cards': cards, 'more': len(items) - len(cards), 'summary': summary, 'statuses': statuses,
            'data_through': max(data_days) if data_days else None,
            'trend': site_trend(people, workers, as_of)}


def site_trend(people, workers, as_of, days=14):
    """Per day: workers with a usable reading and how many of them were below their own normal.

    Counts only, for the site chart; days without a reading count for nobody (never as fine)."""
    out = [{'d': (as_of - timedelta(days=days - 1 - i)).isoformat(), 'with_data': 0, 'below': 0} for i in range(days)]
    for worker in workers:
        person = people.get(worker['wearable_code']) if worker['wearable_code'] else None
        if person is None:
            continue
        for slot, point in zip(out, series(person, as_of, days)):
            if point['score'] is not None:
                slot['with_data'] += 1
                slot['below'] += point['below']
    return out


def worker_view(store, board, worker_id, as_of, days=28):
    """The worker page: their state, a wellbeing-vs-normal series and the HSE events on the same days."""
    worker = store.worker(worker_id)
    if worker is None:
        return None
    person = people_by_code(board).get(worker['wearable_code']) if worker['wearable_code'] else None
    wellbeing = assess(person, as_of)
    start = as_of - timedelta(days=days - 1)
    rows = {k: store.records(k, worker_id=worker_id) for k in KINDS}
    factors, context = evaluate(wellbeing, rows, as_of)
    combined = combine(factors, wellbeing)
    points = series(person, as_of, days) if person else []
    by_day = {p['d']: p for p in points} or {(start + timedelta(days=i)).isoformat(): {'d': (start + timedelta(days=i)).isoformat()}
                                              for i in range(days)}
    events = defaultdict(list)
    for s in rows['shifts']:
        if s['date'] in by_day:
            events[s['date']].append({'kind': 'shift', 'label': f"Shift {s['start']}–{s['end']}"})
    for t in rows['tasks']:
        if t['date'] in by_day:
            events[t['date']].append({'kind': 'task_high' if t['risk_level'] in RULES['high_risk_levels'] else 'task',
                                      'label': f"{TASK_LABELS[t['task_type']]} ({t['risk_level']} risk)"})
    for i in rows['incidents']:
        if i['date'] in by_day:
            events[i['date']].append({'kind': 'incident', 'label': f"{INCIDENT_LABELS[i['incident_type']]}: {i['description']}"})
    for f in rows['fitness']:
        if f['date'] in by_day:
            events[f['date']].append({'kind': 'fitness', 'label': f"Fitness for work: {FITNESS_LABELS[f['status']]}"})
    timeline = []
    for d in sorted(by_day):
        point = by_day[d]
        hours = sum(1 for e in events[d] if e['kind'] == 'shift')
        timeline.append({**point, 'events': events[d], 'worked': bool(hours)})
    certificates = []
    for kind in sorted({t['training_type'] for t in rows['trainings']}):
        state, left = certificate(rows['trainings'], kind, as_of)
        certificates.append({'label': TRAINING_LABELS[kind], 'state': state, 'days_left': left})
    insight = None
    with store.connect() as db:
        row = db.execute('SELECT * FROM insights WHERE worker_id = ? AND date = ?', (worker_id, as_of.isoformat())).fetchone()
    if row:
        insight = {**dict(row), 'reasons': json.loads(row['reasons']), 'factors': json.loads(row['factors']),
                   'action_label': ACTIONS.get(row['action'], row['action'])}
    return {'worker': worker, 'wellbeing': wellbeing, 'timeline': timeline, 'hours': hours_context(rows['shifts'], as_of),
            'fitness': context['fitness'], 'certificates': certificates, 'insight': insight,
            'priority': combined['priority'] if combined else None, 'start': start, 'end': as_of}


def recent_signals(board, workers, as_of, days=7):
    """The board's own signals (flags) for these workers over the last `days` days, newest first."""
    people = people_by_code(board)
    start = (as_of - timedelta(days=days - 1)).isoformat()
    out = []
    for worker in workers:
        person = people.get(worker['wearable_code']) if worker['wearable_code'] else None
        for day in (person or {}).get('days', ()):
            if start <= day['d'] <= as_of.isoformat() and day.get('f'):
                out.append({'worker_id': worker['id'], 'name': worker['name'], 'code': worker['wearable_code'],
                            'd': day['d'], 'flags': list(day['f'])})
    return sorted(out, key=lambda s: (s['d'], s['name']), reverse=True)


def signals_by_person(signals):
    """recent_signals grouped into one entry per person, the person with the newest signal first."""
    people = {}
    for s in signals:  # already newest first
        person = people.setdefault(s['worker_id'], {'worker_id': s['worker_id'], 'name': s['name'],
                                                    'code': s.get('code'), 'days': []})
        person['days'].append({'d': s['d'], 'flags': s['flags']})
    return list(people.values())


def health_rows(board, code, days=28, end=None):
    """Raw board values for the Health Data page (team operators only)."""
    person = people_by_code(board).get(code)
    if person is None:
        return None
    rows = [d for d in person['days'] if end is None or d['d'] <= end.isoformat()][-days:]
    return {'device': person.get('device'), 'rows': list(reversed(rows))}


def sorted_priority(value):
    return PRIORITY_ORDER.get(value, 3)
