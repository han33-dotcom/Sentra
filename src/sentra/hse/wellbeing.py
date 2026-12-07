"""Layer 1: each worker against their OWN recent normal, from the published wellness board.

The board already carries every day's personal baseline (median of the previous 28 days, needing 7 days)
and robust z-scores (`processing/pipeline.py`). Nothing is recomputed here: this layer reads those values,
combines sleep, resting heart rate and HRV into one unitless "vs own normal" score per day, and describes it
in plain words. Missing days are no information: they never count as fine or as declining.
"""
from datetime import date, timedelta
import json
from pathlib import Path

RULES = json.loads((Path(__file__).with_name('rules.json')).read_text(encoding='utf-8'))
LEARNING = "Still learning this worker's normal"


def _day(text):
    return date.fromisoformat(text)


def day_score(day, cfg=None):
    """(score or None, below normal?). Score > 0 is better than usual, < 0 below their normal."""
    cfg = cfg or RULES['wellbeing']
    clip = cfg['z_clip']
    parts = []
    for key, sign in (('sleep_z', 1), ('rhr_z', -1), ('hrv_z', 1)):
        if day.get(key) is not None:
            parts.append(max(-clip, min(clip, sign * float(day[key]))))
    score = round(sum(parts) / len(parts), 2) if parts else None
    flagged = any(f in cfg['board_flags_count_as_below'] for f in day.get('f', ()))
    single = any(p <= -cfg['single_measure_z'] for p in parts)  # one measure clearly off, e.g. a much shorter night
    return score, bool(flagged or single or (score is not None and score <= cfg['below_normal_score']))


def _sleep_low(day, cfg):
    return 'short_sleep' in day.get('f', ()) or (day.get('sleep_z') is not None and day['sleep_z'] <= cfg['reason_sleep_z'])


def _recovery_low(day, cfg):
    flags = day.get('f', ())
    return ('rhr_up' in flags or 'hrv_down' in flags
            or (day.get('rhr_z') is not None and day['rhr_z'] >= cfg['reason_recovery_z'])
            or (day.get('hrv_z') is not None and day['hrv_z'] <= -cfg['reason_recovery_z']))


def assess(person, as_of, cfg=None):
    """The worker's wellbeing state on the latest board day on or before `as_of` (a date).

    state: doing_well | below_normal | learning | no_recent_data | no_device
    """
    cfg = cfg or RULES['wellbeing']
    if person is None:
        return {'state': 'no_device', 'streak': 0, 'phrases': [], 'label': 'No wearable linked'}
    days = [d for d in person.get('days', ()) if _day(d['d']) <= as_of]
    if not days:
        return {'state': 'no_recent_data', 'streak': 0, 'phrases': [], 'label': 'No recent wearable data'}
    latest = days[-1]
    latest_day = _day(latest['d'])
    out = {'data_through': latest['d'], 'streak': 0, 'phrases': [], 'below_recent': 0}
    if (as_of - latest_day).days > cfg['max_gap_days'] + 1:
        return {**out, 'state': 'no_recent_data', 'label': 'No recent wearable data'}
    with_base = sum(latest.get(k) is not None for k in ('sleep_b', 'rhr_b', 'hrv_b'))
    if len(days) < cfg['min_days_with_data'] or with_base < cfg['min_measures_with_baseline']:
        return {**out, 'state': 'learning', 'label': LEARNING}

    # streak: consecutive data days below normal, ending on the latest day; a gap longer than max_gap_days stops it
    streak, sleep_low, recovery_low, previous = [], 0, 0, None
    for day in reversed(days):
        current = _day(day['d'])
        if previous is not None and (previous - current).days > cfg['max_gap_days'] + 1:
            break
        if not day_score(day, cfg)[1]:
            break
        streak.append(day)
        sleep_low += _sleep_low(day, cfg)
        recovery_low += _recovery_low(day, cfg)
        previous = current
    window = [d for d in days if (latest_day - _day(d['d'])).days < cfg['recent_days']]
    below_recent = sum(day_score(d, cfg)[1] for d in window)
    out.update(streak=len(streak), below_recent=below_recent, recent_days=len(window))
    if not streak:
        return {**out, 'state': 'doing_well', 'label': 'In line with their normal'}
    nights = len(streak)
    span = f'for {nights} night{"s" * (nights > 1)}'
    sleep_main, recovery_main = sleep_low * 2 >= nights, recovery_low * 2 >= nights  # most of the streak, not one noisy day
    if sleep_main and recovery_main:
        phrase = f'sleeping less than usual and recovery lower than their normal {span}'
    elif sleep_main:
        phrase = (f'sleeping less than usual {span}' if sleep_low == nights
                  else f'sleeping less than usual on {sleep_low} of the last {nights} nights')
    elif recovery_main:
        phrase = f'recovery lower than their normal {span}'
    else:
        phrase = f'overall wellbeing below their normal {span}'
    phrases = [phrase]
    return {**out, 'state': 'below_normal', 'phrases': phrases,
            'label': 'Below their normal' + (f' for {nights} days' if nights > 1 else '')}


def series(person, end, days=28, cfg=None):
    """One point per calendar day for the worker chart: score (or None when no data) and below-normal flag."""
    cfg = cfg or RULES['wellbeing']
    by_day = {d['d']: d for d in (person or {}).get('days', ())}
    points = []
    for offset in range(days - 1, -1, -1):
        current = (end - timedelta(days=offset)).isoformat()
        day = by_day.get(current)
        score, below = day_score(day, cfg) if day else (None, False)
        learning = bool(day) and sum(day.get(k) is not None for k in ('sleep_b', 'rhr_b', 'hrv_b')) < cfg['min_measures_with_baseline']
        points.append({'d': current, 'score': None if learning else score, 'below': below and not learning,
                       'learning': learning, 'sleep_low': bool(day) and _sleep_low(day, cfg),
                       'recovery_low': bool(day) and _recovery_low(day, cfg)})
    return points
