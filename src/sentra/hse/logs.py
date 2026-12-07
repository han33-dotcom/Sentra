"""The HSE log types: their fields, validation and import templates. One definition serves the forms, the
CSV/Excel import and the downloadable templates, so they can never disagree.

Every record links to a worker (by badge ID) and, through the worker, to a site. Fitness for work is one of
three outcomes only; no diagnosis or medical detail has a field anywhere.
"""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import re

TASK_TYPES = ('work_at_height', 'confined_space', 'hot_work', 'lifting', 'electrical', 'excavation', 'general')
TASK_LABELS = {'work_at_height': 'Work at height', 'confined_space': 'Confined space', 'hot_work': 'Hot work',
               'lifting': 'Lifting operations', 'electrical': 'Electrical isolation', 'excavation': 'Excavation',
               'general': 'General work'}
RISK_LEVELS = ('high', 'medium', 'low')
INCIDENT_TYPES = ('near_miss', 'incident')
INCIDENT_LABELS = {'near_miss': 'Near miss', 'incident': 'Incident'}
SEVERITIES = ('low', 'medium', 'high')
FITNESS = ('fit', 'restricted', 'unfit')
FITNESS_LABELS = {'fit': 'Fit', 'restricted': 'Fit with restrictions', 'unfit': 'Unfit'}


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str = 'text'  # text | date | time | number | choice | worker | site
    required: bool = True
    choices: tuple = ()
    example: str = ''
    max_len: int = 80


@dataclass(frozen=True)
class Log:
    slug: str
    title: str
    singular: str
    fields: tuple
    hint: str


LOGS = {
    'workers': Log('workers', 'Workers', 'worker', (
        Field('badge_id', 'Badge ID', example='RV-1001', max_len=32),
        Field('name', 'Name', example='Sam Haddad'),
        Field('trade', 'Trade / role', example='Scaffolder'),
        Field('subcontractor', 'Subcontractor', required=False, example='Atlas Scaffolding'),
        Field('site', 'Site', 'site', example='riverside'),
        Field('wearable_code', 'Wearable code', required=False, example='d01', max_len=16),
    ), 'One row per worker. The wearable code links the worker to their device; leave it empty if they have none.'),
    'shifts': Log('shifts', 'Shifts', 'shift', (
        Field('badge_id', 'Badge ID', 'worker', example='RV-1001'),
        Field('date', 'Date', 'date', example='2026-12-07'),
        Field('start', 'Start', 'time', example='07:00'),
        Field('end', 'End', 'time', example='17:30'),
        Field('overtime_hours', 'Overtime (hours)', 'number', required=False, example='0'),
    ), 'Time and attendance. An end earlier than the start is read as a shift ending the next morning.'),
    'tasks': Log('tasks', 'Tasks & permits', 'task', (
        Field('badge_id', 'Badge ID', 'worker', example='RV-1001'),
        Field('date', 'Date', 'date', example='2026-12-07'),
        Field('task_type', 'Task type', 'choice', choices=TASK_TYPES, example='confined_space'),
        Field('risk_level', 'Risk level', 'choice', choices=RISK_LEVELS, example='high'),
        Field('permit_ref', 'Permit number', required=False, example='PTW-0412', max_len=32),
    ), 'Task assignments and permits to work. High-risk examples: work at height, confined space, hot work, '
       'lifting, electrical.'),
    'trainings': Log('trainings', 'Training', 'certificate', (
        Field('badge_id', 'Badge ID', 'worker', example='RV-1001'),
        Field('training_type', 'Certificate / training', 'choice', choices=TASK_TYPES[:-1] + ('first_aid', 'site_induction'),
              example='confined_space'),
        Field('expiry', 'Expiry date', 'date', example='2027-03-31'),
    ), 'Training and certifications. Use the task type a certificate covers, e.g. confined_space.'),
    'incidents': Log('incidents', 'Incidents', 'incident', (
        Field('badge_id', 'Badge ID', 'worker', example='RV-1001'),
        Field('date', 'Date', 'date', example='2026-12-03'),
        Field('incident_type', 'Type', 'choice', choices=INCIDENT_TYPES, example='near_miss'),
        Field('severity', 'Severity', 'choice', choices=SEVERITIES, example='low'),
        Field('description', 'Short description', example='Dropped spanner from platform, no one below', max_len=200),
    ), 'Incidents and near misses involving the worker. Keep descriptions short and factual; no medical detail.'),
    'fitness': Log('fitness', 'Fitness for work', 'status', (
        Field('badge_id', 'Badge ID', 'worker', example='RV-1001'),
        Field('date', 'Date from', 'date', example='2026-12-01'),
        Field('status', 'Status', 'choice', choices=FITNESS, example='fit'),
    ), 'Fit, fit with restrictions (restricted) or unfit only. Never record a diagnosis or medical details.'),
}
TRAINING_LABELS = {**TASK_LABELS, 'first_aid': 'First aid', 'site_induction': 'Site induction'}
_TIME = re.compile(r'^(\d{1,2}):(\d{2})(?::\d{2})?$')
_EXCEL_EPOCH = date(1899, 12, 30)


def _date(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):  # Excel serial day
        return (_EXCEL_EPOCH + timedelta(days=int(value))).isoformat()
    text = str(value).strip()
    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%Y/%m/%d'):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            pass
    if re.fullmatch(r'\d+(\.0+)?', text):
        return _date(float(text))
    raise ValueError('use a date like 2026-12-07')


def _time(value):
    if isinstance(value, float) and 0 <= value < 1:  # Excel time fraction
        minutes = round(value * 24 * 60)
        return time(minutes // 60, minutes % 60).strftime('%H:%M')
    match = _TIME.match(str(value).strip())
    if not match or int(match[1]) > 23 or int(match[2]) > 59:
        raise ValueError('use a time like 07:30')
    return f'{int(match[1]):02d}:{match[2]}'


def _number(value):
    try:
        number = float(str(value).strip())
    except ValueError:
        raise ValueError('use a number, e.g. 2 or 1.5') from None
    if not 0 <= number <= 24:
        raise ValueError('use hours between 0 and 24')
    return round(number, 2)


def _choice(field, value):
    text = str(value).strip().lower().replace(' ', '_').replace('-', '_')
    aliases = {'fit_with_restrictions': 'restricted', 'near_miss': 'near_miss', 'nearmiss': 'near_miss',
               'height': 'work_at_height', 'confined': 'confined_space', 'electrical_isolation': 'electrical',
               'lifting_operations': 'lifting'}
    text = aliases.get(text, text)
    if text not in field.choices:
        raise ValueError('choose one of: ' + ', '.join(field.choices))
    return text


def validate(log, raw, *, sites, badges):
    """(clean row, {field key: message}). `sites` are known site IDs; `badges` known badge IDs."""
    clean, errors = {}, {}
    for field in log.fields:
        value = raw.get(field.key)
        if value is None or (isinstance(value, str) and not value.strip()):
            if field.required:
                errors[field.key] = 'required'
            else:
                clean[field.key] = None
            continue
        try:
            if field.kind == 'date':
                clean[field.key] = _date(value)
            elif field.kind == 'time':
                clean[field.key] = _time(value)
            elif field.kind == 'number':
                clean[field.key] = _number(value)
            elif field.kind == 'choice':
                clean[field.key] = _choice(field, value)
            else:
                text = ' '.join(str(value).split())
                if isinstance(value, float) and value.is_integer():
                    text = str(int(value))
                if len(text) > field.max_len:
                    raise ValueError(f'keep it under {field.max_len} characters')
                if field.kind == 'worker' and text not in badges:
                    raise ValueError('no worker with this badge ID; add the worker first')
                if field.kind == 'site' and text.lower() not in sites:
                    raise ValueError('unknown site; use one of: ' + ', '.join(sorted(sites)))
                clean[field.key] = text.lower() if field.kind == 'site' else text
        except ValueError as error:
            errors[field.key] = str(error)
    return clean, errors


def template_csv(log):
    """A header row plus one example row, for download."""
    def cell(text):
        return f'"{text}"' if ',' in text else text
    return ('\r\n'.join(','.join(cell(v) for v in row) for row in (
        [f.key for f in log.fields], [f.example for f in log.fields])) + '\r\n').encode('utf-8-sig')
