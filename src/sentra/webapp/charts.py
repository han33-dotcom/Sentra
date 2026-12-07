"""Server-drawn charts for the web viewer (#216), as inline SVG: no script, no CDN, nothing for the CSP to allow.

`daily` draws the same marks as the Streamlit viewer's Altair `readable_chart`: one circle per returned point on a
date axis that lists every selected day, so a day without a value stays an empty slot (no line, no interpolation).
Like Altair's default quantitative scale, the value axis includes zero. `timeline` is the audit details scatter
(`plot_selected`): returned values against their Beirut time. Each circle carries its exact value as a tooltip.
"""
from datetime import date, datetime, time
import math

from markupsafe import Markup, escape

from ..viewer_data import BEIRUT

COLOR = '#716187'
GRID = '#efedf2'
TEXT = '#686471'
WIDTH, LEFT, RIGHT, TOP, BOTTOM = 720, 70, 16, 12, 46


def ticks(low, high, count=5):
    """Round axis ticks covering [low, high]."""
    if low == high:
        low, high = (0.0, 1.0) if low == 0 else (min(0.0, low), max(0.0, high))
    span = high - low
    step = 10 ** math.floor(math.log10(span / count))
    for multiple in (1, 2, 2.5, 5, 10):
        if span / (step * multiple) <= count:
            step *= multiple
            break
    first = math.floor(low / step + 1e-9) * step
    values = []
    value = first
    while value < high - step * 1e-9:
        values.append(value)
        value = first + step * len(values)
    values.append(value)
    return values


def tick_text(value, step):
    decimals = 0
    while decimals < 6 and abs(step * 10 ** decimals - round(step * 10 ** decimals)) > 1e-6:
        decimals += 1
    return f'{value:,.{decimals}f}'


def exact(value):
    return format(value, '.12g')


def _frame(height, low, high, title):
    """Value axis with grid lines; returns (parts, y)."""
    marks = ticks(low, high)
    low, high = marks[0], marks[-1]
    inner = height

    def y(value):
        return TOP + inner * (1 - (value - low) / (high - low))

    step = marks[1] - marks[0] if len(marks) > 1 else 1
    parts = []
    for value in marks:
        parts.append(f'<line x1="{LEFT}" x2="{WIDTH - RIGHT}" y1="{y(value):.1f}" y2="{y(value):.1f}" stroke="{GRID}"/>')
        parts.append(f'<text x="{LEFT - 8}" y="{y(value) + 4:.1f}" text-anchor="end">{escape(tick_text(value, step))}</text>')
    middle = TOP + inner / 2
    parts.append(f'<text transform="translate(14 {middle:.1f}) rotate(-90)" text-anchor="middle">'
                 f'{escape(title)}</text>')
    return parts, y


def _svg(parts, height, alt):
    total = height + TOP + BOTTOM
    return Markup(f'<svg class="chart" viewBox="0 0 {WIDTH} {total}" role="img" aria-label="{escape(alt)}" '
                  f'font-size="11" fill="{TEXT}">' + ''.join(parts) + '</svg>')


def daily(points, days, label, unit, height, alt):
    """Circles on a categorical axis of every selected day (`readable_chart`); missing days stay empty."""
    shown = [p for p in points if p['Date'] in days]
    values = [p['Value'] for p in shown]
    parts, y = _frame(height, min([0.0] + values), max([0.0] + values), f'{label} ({unit})')
    width = WIDTH - LEFT - RIGHT
    band = width / max(1, len(days))
    stride = max(1, math.ceil(len(days) * 44 / width))  # skip labels that would overlap
    for index, day in enumerate(days):
        if index % stride == 0:
            parts.append(f'<text x="{LEFT + band * (index + .5):.1f}" y="{TOP + height + 16}" text-anchor="middle">'
                         f'{escape(day[5:])}</text>')
    parts.append(f'<text x="{LEFT + width / 2:.1f}" y="{TOP + height + 38}" text-anchor="middle">Date · Asia/Beirut</text>')
    for point in shown:
        x = LEFT + band * (days.index(point['Date']) + .5)
        parts.append(f'<circle cx="{x:.1f}" cy="{y(point["Value"]):.1f}" r="4.5" fill="{COLOR}" '
                     f'data-date="{escape(point["Date"])}" data-value="{exact(point["Value"])}">'
                     f'<title>Date in Beirut: {escape(point["Date"])} · {escape(label)} ({escape(unit)}): '
                     f'{exact(point["Value"])}</title></circle>')
    return _svg(parts, height, alt)


def moment(value):
    """A Beirut ISO timestamp, or a civil date (drawn at its Beirut midnight)."""
    parsed = datetime.fromisoformat(value)
    if isinstance(parsed, datetime) and parsed.tzinfo is None and len(value) <= 10:
        parsed = datetime.combine(date.fromisoformat(value), time.min, BEIRUT)
    return parsed


def timeline(values, height=260, alt='Returned values over time'):
    """Returned values against their Beirut time (`plot_selected`); no lines between points."""
    times = [moment(v['time']).timestamp() for v in values]
    numbers = [v['value'] for v in values]
    parts, y = _frame(height, min([0.0] + numbers), max([0.0] + numbers), 'value')
    first, last = min(times), max(times)
    if first == last:
        first, last = first - 3600, last + 3600
    width = WIDTH - LEFT - RIGHT

    def x(stamp):
        return LEFT + width * (stamp - first) / (last - first)

    for index in range(5):
        stamp = first + (last - first) * index / 4
        text = datetime.fromtimestamp(stamp, BEIRUT).strftime('%d %b %H:%M')
        parts.append(f'<text x="{x(stamp):.1f}" y="{TOP + height + 16}" text-anchor="middle">{escape(text)}</text>')
    parts.append(f'<text x="{LEFT + width / 2:.1f}" y="{TOP + height + 38}" text-anchor="middle">time · Asia/Beirut</text>')
    for stamp, value in zip(times, values):
        parts.append(f'<circle cx="{x(stamp):.1f}" cy="{y(value["value"]):.1f}" r="3.5" fill="{COLOR}" '
                     f'data-time="{escape(value["time"])}" data-value="{exact(value["value"])}">'
                     f'<title>{escape(value["time"])}: {exact(value["value"])}</title></circle>')
    return _svg(parts, height, alt)


SERIES = ('#4c78a8', '#f58518', '#54a24b', '#e45756')  # Altair's default category colours (group trends)
USUAL = '#a59fb0'


def trend(rows, label, unit, *, baseline=False, color=None, height=240, alt='Daily values', colors=None,
          usual_label='Own baseline', zero=True, lines=False, label_gap=44):
    """`trend_chart` (#218): one dot per daily value on a full date axis (empty days stay empty), optional grey
    ticks for the person's own baseline, and one colour per series (device) with a legend when `color` is None.
    `colors` fixes a series' colour by name; `usual_label` names the grey ticks in their tooltips; `zero=False`
    fits the value axis to the data instead of starting it at zero. `lines=True` joins a series' values on
    consecutive days only, so a missing day still breaks the line and nothing is drawn across it (#241).
    `label_gap` is the room one date label needs; pages that draw larger chart text pass more."""
    days = list(dict.fromkeys(r['d'] for r in rows))
    shown = [r for r in rows if r['value'] is not None]
    usual = [r for r in rows if baseline and r.get('baseline') is not None]
    numbers = [r['value'] for r in shown] + [r['baseline'] for r in usual]
    floor = [0.0] if zero or not numbers else []
    parts, y = _frame(height, min(floor + numbers), max(floor + numbers), f'{label} ({unit})')
    width = WIDTH - LEFT - RIGHT
    band = width / max(1, len(days))
    stride = max(1, math.ceil(len(days) * label_gap / width))

    def x(day):
        return LEFT + band * (days.index(day) + .5)

    for index, day in enumerate(days):
        if index % stride == 0:
            parts.append(f'<text x="{x(day):.1f}" y="{TOP + height + 16}" text-anchor="middle">{escape(day[5:])}</text>')
    parts.append(f'<text x="{LEFT + width / 2:.1f}" y="{TOP + height + 38}" text-anchor="middle">Date · Asia/Beirut</text>')
    for r in usual:
        parts.append(f'<line class="usual" x1="{x(r["d"]) - 7:.1f}" x2="{x(r["d"]) + 7:.1f}" y1="{y(r["baseline"]):.1f}" '
                     f'y2="{y(r["baseline"]):.1f}" stroke="{USUAL}" stroke-width="2" data-date="{escape(r["d"])}" '
                     f'data-usual="{exact(r["baseline"])}"><title>Date in Beirut: {escape(r["d"])} · {escape(usual_label)} '
                     f'({escape(unit)}): {exact(r["baseline"])}</title></line>')
    names = list(dict.fromkeys(r.get('series', 'Value') for r in shown))
    colours = {name: color or (colors or {}).get(name) or SERIES[i % len(SERIES)] for i, name in enumerate(names)}
    if lines:
        for name in names:
            points = {r['d']: r['value'] for r in shown if r.get('series', 'Value') == name}
            for before, after in zip(days, days[1:]):
                if before in points and after in points:
                    parts.append(f'<line class="trend" x1="{x(before):.1f}" y1="{y(points[before]):.1f}" '
                                 f'x2="{x(after):.1f}" y2="{y(points[after]):.1f}" stroke="{colours[name]}" '
                                 'stroke-width="2" stroke-opacity=".7"/>')
    for r in shown:
        name = r.get('series', 'Value')
        parts.append(f'<circle cx="{x(r["d"]):.1f}" cy="{y(r["value"]):.1f}" r="4.5" fill="{colours[name]}" '
                     f'data-date="{escape(r["d"])}" data-series="{escape(name)}" data-value="{exact(r["value"])}">'
                     f'<title>Date in Beirut: {escape(r["d"])} · {escape(name)} · {escape(label)} ({escape(unit)}): '
                     f'{exact(r["value"])}</title></circle>')
    if color is None and names:
        for i, name in enumerate(names):
            left = LEFT + 110 * i
            parts.append(f'<circle cx="{left + 5}" cy="{TOP - 2}" r="4.5" fill="{colours[name]}"/>'
                         f'<text x="{left + 14}" y="{TOP + 2}">{escape(name)}</text>')
    return _svg(parts, height, alt)
