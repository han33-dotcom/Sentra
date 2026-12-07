"""CSV and Excel (.xlsx) import for the HSE logs, with row-level errors.

The import is all or nothing: if any row has an error, nothing is saved and every error is listed by
spreadsheet row number and column. Excel files are read with the standard library (the first sheet only),
so no new dependency is needed.
"""
import csv
import io
import re
from xml.etree import ElementTree
import zipfile

from ..errors import SentraError
from .logs import validate

MAX_ROWS = 2000
MAX_BYTES = 2 * 1024 * 1024
_NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
_REL = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'


def _csv_rows(payload):
    text = payload.decode('utf-8-sig', errors='replace')
    try:
        dialect = csv.Sniffer().sniff(text.splitlines()[0] if text else ',', delimiters=',;\t')
    except csv.Error:
        dialect = csv.excel
    return [row for row in csv.reader(io.StringIO(text), dialect)]


def _column(ref):
    letters = re.match(r'[A-Z]+', ref).group(0)
    index = 0
    for char in letters:
        index = index * 26 + ord(char) - 64
    return index - 1


def _xlsx_rows(payload):
    try:
        book = zipfile.ZipFile(io.BytesIO(payload))
        names = set(book.namelist())
        shared = []
        if 'xl/sharedStrings.xml' in names:
            for item in ElementTree.fromstring(book.read('xl/sharedStrings.xml')).findall('m:si', _NS):
                shared.append(''.join(t.text or '' for t in item.iter('{%s}t' % _NS['m'])))
        sheet = 'xl/worksheets/sheet1.xml'
        if sheet not in names:
            sheet = sorted(n for n in names if n.startswith('xl/worksheets/sheet'))[0]
        rows = []
        for row in ElementTree.fromstring(book.read(sheet)).iter('{%s}row' % _NS['m']):
            values = {}
            for cell in row.findall('m:c', _NS):
                kind, raw = cell.get('t'), cell.find('m:v', _NS)
                if kind == 'inlineStr':
                    value = ''.join(t.text or '' for t in cell.iter('{%s}t' % _NS['m']))
                elif raw is None:
                    continue
                elif kind == 's':
                    value = shared[int(raw.text)]
                elif kind in ('str', 'b', 'e'):
                    value = raw.text or ''
                else:
                    number = float(raw.text)
                    value = int(number) if number.is_integer() and 'E' not in raw.text else number
                values[_column(cell.get('r'))] = value
            if values:
                rows.append([values.get(i, '') for i in range(max(values) + 1)])
        return rows
    except (zipfile.BadZipFile, KeyError, IndexError, ValueError, ElementTree.ParseError):
        raise SentraError('This file could not be read as an Excel workbook. Save it as .xlsx or CSV.') from None


def read_table(filename, payload):
    """Rows (lists of cells) from a CSV or .xlsx upload."""
    if len(payload) > MAX_BYTES:
        raise SentraError('The file is larger than 2 MB. Split it into smaller files.')
    name = (filename or '').lower()
    if name.endswith('.xlsx'):
        return _xlsx_rows(payload)
    if name.endswith('.csv') or name.endswith('.txt'):
        return _csv_rows(payload)
    raise SentraError('Upload a .csv or .xlsx file.')


def parse(log, rows, *, sites, badges):
    """(clean rows, errors). Errors are (spreadsheet row number, column, message); row 1 is the header."""
    rows = [r for r in rows if any(str(c).strip() for c in r)]
    if not rows:
        return [], [(1, '', 'The file is empty. Start from the template.')]
    header = [str(c).strip().lower().replace(' ', '_') for c in rows[0]]
    keys = [f.key for f in log.fields]
    missing = [f.key for f in log.fields if f.required and f.key not in header]
    if missing:
        return [], [(1, ', '.join(missing), 'Missing column. Use the template for this log.')]
    if len(rows) - 1 > MAX_ROWS:
        return [], [(1, '', f'More than {MAX_ROWS} rows. Split the file.')]
    clean, errors = [], []
    known = set(badges)
    for number, row in enumerate(rows[1:], start=2):
        raw = {key: row[header.index(key)] if key in header and header.index(key) < len(row) else '' for key in keys}
        good, problems = validate(log, raw, sites=sites, badges=known)
        for key, problem in problems.items():
            errors.append((number, key, problem))
        if not problems:
            if log.slug == 'workers':
                if good['badge_id'] in known and good['badge_id'] not in badges:
                    errors.append((number, 'badge_id', 'this badge ID appears twice in the file'))
                    continue
                known.add(good['badge_id'])
            clean.append(good)
    return clean, errors
