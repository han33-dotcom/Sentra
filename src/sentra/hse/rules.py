"""Layer 2: combine wellbeing-vs-own-normal with the HSE logs into prioritised insights.

Thresholds live in `rules.json` (v0, pending expert sign-off). Every insight keeps the factors that
triggered it: the rule, the plain phrase and the values compared, so a manager's feedback can be tied back
to the rule later. Phrases are de-identified: no name, badge, site or reading.
"""
from datetime import date, datetime, timedelta

from .logs import FITNESS_LABELS, INCIDENT_LABELS, TASK_LABELS, TRAINING_LABELS
from .wellbeing import RULES

PRIORITY_ORDER = {'high': 0, 'medium': 1, 'low': 2}
ACTIONS = {
    'check_in': 'Check in',
    'pair_up': 'Pair up',
    'extra_break': 'Extra break',
    'reassign': 'Reassign',
    'renew_certificate': 'Renew certificate',
    'review_hours': 'Review hours',
}


def shift_hours(shift):
    start = datetime.strptime(shift['start'], '%H:%M')
    end = datetime.strptime(shift['end'], '%H:%M')
    hours = (end - start).total_seconds() / 3600
    return hours + 24 if hours <= 0 else hours


def hours_context(shifts, as_of, cfg=None):
    """Hours worked in the window ending on `as_of` and consecutive days worked up to it."""
    cfg = cfg or RULES['hours']
    start = as_of - timedelta(days=cfg['window_days'] - 1)
    worked = {}
    for s in shifts:
        day = date.fromisoformat(s['date'])
        if day <= as_of:
            worked[day] = worked.get(day, 0) + shift_hours(s)
    hours = round(sum(h for d, h in worked.items() if d >= start), 1)
    run, day = 0, as_of if as_of in worked else as_of - timedelta(days=1)
    while day in worked:
        run, day = run + 1, day - timedelta(days=1)
    return {'hours_week': hours, 'consecutive_days': run, 'shift_today': as_of in worked}


def certificate(trainings, kind, as_of):
    """(state, days left) for the latest certificate of `kind`: valid | expiring | expired | missing."""
    matching = [t for t in trainings if t['training_type'] == kind]
    if not matching:
        return 'missing', None
    left = (max(date.fromisoformat(t['expiry']) for t in matching) - as_of).days
    if left < 0:
        return 'expired', left
    return ('expiring' if left <= RULES['cert_expiring_days'] else 'valid'), left


def fitness_on(fitness, as_of):
    current = [f for f in fitness if date.fromisoformat(f['date']) <= as_of]
    return max(current, key=lambda f: (f['date'], f['id']))['status'] if current else None


def evaluate(wellbeing, logs, as_of, cfg=None):
    """Factors that fire for one worker on `as_of`. `logs` holds the worker's shifts, tasks, trainings,
    incidents and fitness rows (any dates)."""
    cfg = cfg or RULES
    pri = cfg['priorities']
    factors = []

    def fire(rule, phrase, **detail):
        factors.append({'rule': rule, 'priority': pri[rule], 'phrase': phrase, 'detail': detail})

    below = wellbeing['state'] == 'below_normal'
    streak = wellbeing.get('streak', 0)
    today_tasks = [t for t in logs['tasks'] if t['date'] == as_of.isoformat()]
    risky = [t for t in today_tasks if t['risk_level'] in cfg['high_risk_levels']]
    hours = hours_context(logs['shifts'], as_of, cfg['hours'])
    long_week = hours['hours_week'] >= cfg['hours']['long_week_hours']
    many_days = hours['consecutive_days'] > cfg['hours']['max_consecutive_days']
    recent = [i for i in logs['incidents']
              if 0 <= (as_of - date.fromisoformat(i['date'])).days <= cfg['incident_lookback_days']]
    status = fitness_on(logs['fitness'], as_of)

    wellbeing_phrases = list(wellbeing.get('phrases', ()))
    task_names = sorted({TASK_LABELS[t['task_type']].lower() for t in risky})
    task_phrase = f'assigned to {" and ".join(task_names)} today' if risky else None
    hour_phrases = []
    if long_week:
        hour_phrases.append(f'{hours["hours_week"]:g} hours worked in the last {cfg["hours"]["window_days"]} days')
    if many_days:
        hour_phrases.append(f'{hours["consecutive_days"]} days in a row worked')

    if below and risky:
        fire('decline_high_risk', task_phrase, streak=streak, tasks=task_names)
    if risky and status in ('restricted', 'unfit'):
        fire('unfit_high_risk', f'fitness for work is "{FITNESS_LABELS[status].lower()}"', status=status, tasks=task_names)
    for task in risky:
        need = cfg['required_certificate'].get(task['task_type'])
        if not need:
            continue
        state, left = certificate(logs['trainings'], need, as_of)
        label = TRAINING_LABELS[need].lower()
        if state in ('missing', 'expired'):
            fire('expired_cert_high_risk', f'no valid {label} certificate on record' if state == 'missing'
                 else f'{label} certificate expired {-left} day{"s" * (-left != 1)} ago', certificate=need, state=state,
                 days_left=left)
        elif state == 'expiring':
            fire('expiring_cert_high_risk', f'{label} certificate expires in {left} day{"s" * (left != 1)}',
                 certificate=need, state=state, days_left=left)
    if below and streak >= cfg['decline_streak_days_for_hours'] and (long_week or many_days):
        fire('decline_long_hours', '; '.join(hour_phrases), streak=streak, **hours)
    if below and recent:
        latest = max(recent, key=lambda i: i['date'])
        ago = (as_of - date.fromisoformat(latest['date'])).days
        when = 'today' if ago == 0 else 'yesterday' if ago == 1 else f'{ago} days ago'
        fire('decline_after_incident', f'{INCIDENT_LABELS[latest["incident_type"]].lower()} {when}',
             incident_type=latest['incident_type'], severity=latest['severity'], days_ago=ago)
    if (long_week or many_days) and not below:
        fire('long_hours', '; '.join(hour_phrases), **hours)
    if below and streak >= cfg['decline_streak_days_alone'] and not factors:
        fire('decline_only', wellbeing_phrases[0] if wellbeing_phrases else 'below their normal', streak=streak)
    return factors, {'hours': hours, 'tasks_today': today_tasks, 'fitness': status, 'incidents_recent': recent}


def combine(factors, wellbeing):
    """Merge one worker's factors: highest priority wins; the features are what the explainer may see."""
    if not factors:
        return None
    priority = min((f['priority'] for f in factors), key=PRIORITY_ORDER.get)
    ordered = sorted(factors, key=lambda f: PRIORITY_ORDER[f['priority']])
    features = []
    if wellbeing['state'] == 'below_normal':
        features.extend(wellbeing['phrases'])
    for f in ordered:
        for phrase in f['phrase'].split('; '):
            if phrase and phrase not in features:
                features.append(phrase)
    return {'priority': priority, 'factors': ordered, 'features': features[:5], 'top_rule': ordered[0]['rule']}


def rank_key(item):
    return (PRIORITY_ORDER[item['priority']], -len(item['factors']), -item.get('streak', 0), item.get('name', ''))
