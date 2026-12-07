"""HSE records, generated insights and manager feedback, in one local SQLite file.

Kept apart from the Supabase health data on purpose: no migration or database role is needed, worker names
never enter the health database, and the health data never enters this file (only the wearable code that
links a worker to a board participant). The path comes from `SENTRA_WEB_HSE_DB`.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import sqlite3
import threading

from ..errors import SentraError

SCHEMA = """
CREATE TABLE IF NOT EXISTS sites (id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS workers (
  id INTEGER PRIMARY KEY, badge_id TEXT NOT NULL UNIQUE, name TEXT NOT NULL, trade TEXT NOT NULL,
  subcontractor TEXT, site TEXT NOT NULL REFERENCES sites(id), wearable_code TEXT);
CREATE TABLE IF NOT EXISTS shifts (
  id INTEGER PRIMARY KEY, worker_id INTEGER NOT NULL REFERENCES workers(id), site TEXT NOT NULL,
  date TEXT NOT NULL, start TEXT NOT NULL, "end" TEXT NOT NULL, overtime_hours REAL);
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY, worker_id INTEGER NOT NULL REFERENCES workers(id), site TEXT NOT NULL,
  date TEXT NOT NULL, task_type TEXT NOT NULL, risk_level TEXT NOT NULL, permit_ref TEXT);
CREATE TABLE IF NOT EXISTS trainings (
  id INTEGER PRIMARY KEY, worker_id INTEGER NOT NULL REFERENCES workers(id), site TEXT NOT NULL,
  training_type TEXT NOT NULL, expiry TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS incidents (
  id INTEGER PRIMARY KEY, worker_id INTEGER NOT NULL REFERENCES workers(id), site TEXT NOT NULL,
  date TEXT NOT NULL, incident_type TEXT NOT NULL, severity TEXT NOT NULL, description TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS fitness (
  id INTEGER PRIMARY KEY, worker_id INTEGER NOT NULL REFERENCES workers(id), site TEXT NOT NULL,
  date TEXT NOT NULL, status TEXT NOT NULL CHECK (status IN ('fit', 'restricted', 'unfit')));
CREATE TABLE IF NOT EXISTS insights (
  id INTEGER PRIMARY KEY, worker_id INTEGER NOT NULL REFERENCES workers(id), site TEXT NOT NULL,
  date TEXT NOT NULL, data_through TEXT, priority TEXT NOT NULL, factors TEXT NOT NULL, sentence TEXT NOT NULL,
  reasons TEXT NOT NULL, action TEXT NOT NULL, source TEXT NOT NULL, rules_version TEXT NOT NULL,
  created_at TEXT NOT NULL, UNIQUE (worker_id, date));
CREATE TABLE IF NOT EXISTS feedback (
  id INTEGER PRIMARY KEY, insight_id INTEGER NOT NULL REFERENCES insights(id),
  verdict TEXT NOT NULL CHECK (verdict IN ('useful', 'not_relevant', 'action_taken')),
  by_email TEXT, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS explanations (key TEXT PRIMARY KEY, body TEXT NOT NULL, at TEXT NOT NULL);
"""
LOG_COLUMNS = {
    'shifts': ('date', 'start', 'end', 'overtime_hours'),
    'tasks': ('date', 'task_type', 'risk_level', 'permit_ref'),
    'trainings': ('training_type', 'expiry'),
    'incidents': ('date', 'incident_type', 'severity', 'description'),
    'fitness': ('date', 'status'),
}
VERDICTS = ('useful', 'not_relevant', 'action_taken')


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


class Store:
    def __init__(self, path):
        self.path = str(path)
        self._lock = threading.Lock()
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self):
        with self._lock:
            db = sqlite3.connect(self.path)
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys = ON')
            try:
                yield db
                db.commit()
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()

    # ------------------------------------------------------------------ reads -
    def sites(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute('SELECT id, name FROM sites ORDER BY name')]

    def workers(self, site=None):
        sql, args = 'SELECT * FROM workers', ()
        if site:
            sql, args = sql + ' WHERE site = ?', (site,)
        with self.connect() as db:
            return [dict(r) for r in db.execute(sql + ' ORDER BY name', args)]

    def worker(self, worker_id):
        with self.connect() as db:
            row = db.execute('SELECT * FROM workers WHERE id = ?', (worker_id,)).fetchone()
        return dict(row) if row else None

    def badges(self):
        with self.connect() as db:
            return {r['badge_id']: r['id'] for r in db.execute('SELECT id, badge_id FROM workers')}

    def records(self, kind, *, site=None, worker_id=None, since=None, until=None, limit=None):
        if kind not in LOG_COLUMNS:
            raise SentraError('Unknown log.')
        where, args = [], []
        if site:
            where.append('l.site = ?'), args.append(site)
        if worker_id:
            where.append('l.worker_id = ?'), args.append(worker_id)
        day = 'expiry' if kind == 'trainings' else 'date'
        if since:
            where.append(f'l.{day} >= ?'), args.append(since)
        if until:
            where.append(f'l.{day} <= ?'), args.append(until)
        sql = (f'SELECT l.*, w.name, w.badge_id FROM {kind} l JOIN workers w ON w.id = l.worker_id'
               + (' WHERE ' + ' AND '.join(where) if where else '') + f' ORDER BY l.{day} DESC, l.id DESC')
        if limit:
            sql += f' LIMIT {int(limit)}'
        with self.connect() as db:
            return [dict(r) for r in db.execute(sql, args)]

    # ----------------------------------------------------------------- writes -
    def add_site(self, site_id, name):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO sites (id, name) VALUES (?, ?)', (site_id, name))

    def rename_site(self, site_id, name):
        """Change a site's shown name in place; its workers and logs keep pointing at the same id."""
        with self.connect() as db:
            db.execute('UPDATE sites SET name = ? WHERE id = ?', (name, site_id))

    def summary(self):
        """{log kind: (number of records, latest date or None)} for the HSE Logs overview."""
        out = {}
        with self.connect() as db:
            out['workers'] = (db.execute('SELECT COUNT(*) FROM workers').fetchone()[0], None)
            for kind, columns in LOG_COLUMNS.items():
                latest = 'MAX(date)' if 'date' in columns else 'MAX(expiry)'
                count, last = db.execute(f'SELECT COUNT(*), {latest} FROM {kind}').fetchone()  # fixed table names
                out[kind] = (count, last)
        return out

    def add_participants(self, people):
        """Register wearable participants not yet linked to a worker: [(participant code, site id)].

        The worker's badge and name are the pseudonymous code until the HSE team records a real name in the
        worker register; a code that is already linked to any worker is left alone."""
        added = 0
        with self.connect() as db:
            linked = {r[0] for r in db.execute('SELECT wearable_code FROM workers WHERE wearable_code IS NOT NULL')}
            for code, site in people:
                if code in linked:
                    continue
                added += db.execute('INSERT OR IGNORE INTO workers (badge_id, name, trade, subcontractor, site, '
                                    "wearable_code) VALUES (?, ?, '', NULL, ?, ?)", (code, code, site, code)).rowcount
        return added

    def save(self, kind, rows):
        """Insert validated rows (from `logs.validate`/`imports.parse`). Workers are matched on badge ID."""
        with self.connect() as db:
            if kind == 'workers':
                for r in rows:
                    db.execute('INSERT INTO workers (badge_id, name, trade, subcontractor, site, wearable_code) '
                               'VALUES (:badge_id, :name, :trade, :subcontractor, :site, :wearable_code) '
                               'ON CONFLICT (badge_id) DO UPDATE SET name = excluded.name, trade = excluded.trade, '
                               'subcontractor = excluded.subcontractor, site = excluded.site, '
                               'wearable_code = excluded.wearable_code', r)
                return len(rows)
            columns = LOG_COLUMNS[kind]
            people = {r['badge_id']: (r['id'], r['site']) for r in db.execute('SELECT id, badge_id, site FROM workers')}
            quoted = ', '.join(f'"{c}"' for c in columns)
            for r in rows:
                worker_id, site = people[r['badge_id']]
                db.execute(f'INSERT INTO {kind} (worker_id, site, {quoted}) VALUES (?, ?, {", ".join("?" * len(columns))})',
                           (worker_id, site, *(r.get(c) for c in columns)))
            return len(rows)

    def save_insight(self, item):
        """Insert or refresh one worker's insight for a date; existing feedback stays attached."""
        with self.connect() as db:
            db.execute(
                'INSERT INTO insights (worker_id, site, date, data_through, priority, factors, sentence, reasons, action, '
                'source, rules_version, created_at) VALUES (:worker_id, :site, :date, :data_through, :priority, :factors, '
                ':sentence, :reasons, :action, :source, :rules_version, :created_at) ON CONFLICT (worker_id, date) DO '
                'UPDATE SET data_through = excluded.data_through, priority = excluded.priority, factors = excluded.factors, '
                'sentence = excluded.sentence, reasons = excluded.reasons, action = excluded.action, '
                'source = excluded.source, rules_version = excluded.rules_version',
                {**item, 'factors': json.dumps(item['factors']), 'reasons': json.dumps(item['reasons']),
                 'created_at': now()})
            return db.execute('SELECT id FROM insights WHERE worker_id = ? AND date = ?',
                              (item['worker_id'], item['date'])).fetchone()['id']

    def clear_insights(self, site, day, keep):
        """Drop insights for `day` that no longer fire, unless a manager already gave feedback on them."""
        with self.connect() as db:
            marks = ', '.join('?' * len(keep)) or 'NULL'
            db.execute(f'DELETE FROM insights WHERE site = ? AND date = ? AND worker_id NOT IN ({marks}) '
                       'AND id NOT IN (SELECT insight_id FROM feedback)', (site, day, *keep))

    def feedback(self, insight_id, verdict, email):
        if verdict not in VERDICTS:
            raise SentraError('Unknown feedback.')
        with self.connect() as db:
            if not db.execute('SELECT 1 FROM insights WHERE id = ?', (insight_id,)).fetchone():
                raise SentraError('This insight no longer exists. Reload the page.')
            db.execute('INSERT INTO feedback (insight_id, verdict, by_email, at) VALUES (?, ?, ?, ?)',
                       (insight_id, verdict, email, now()))

    def verdicts(self, insight_ids):
        if not insight_ids:
            return {}
        with self.connect() as db:
            rows = db.execute(f'SELECT insight_id, verdict FROM feedback WHERE insight_id IN '
                              f'({", ".join("?" * len(insight_ids))}) ORDER BY id', tuple(insight_ids))
            return {r['insight_id']: r['verdict'] for r in rows}  # the latest verdict wins

    def feedback_summary(self):
        """Verdict counts per rule, for tuning thresholds later."""
        with self.connect() as db:
            rows = db.execute('SELECT i.factors, f.verdict FROM feedback f JOIN insights i ON i.id = f.insight_id')
            summary = {}
            for r in rows:
                for factor in json.loads(r['factors']):
                    counts = summary.setdefault(factor['rule'], dict.fromkeys(VERDICTS, 0))
                    counts[r['verdict']] += 1
            return summary

    def explanation(self, key):
        with self.connect() as db:
            row = db.execute('SELECT body FROM explanations WHERE key = ?', (key,)).fetchone()
        return json.loads(row['body']) if row else None

    def keep_explanation(self, key, body):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO explanations (key, body, at) VALUES (?, ?, ?)',
                       (key, json.dumps(body), now()))
