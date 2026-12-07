"""Behaviour of sql/010_follow_ups.sql on a real PostgreSQL server (#31).

Opt-in: set SENTRA_TEST_DATABASE_URL to an admin connection on a throwaway PostgreSQL 15+ server
(never the shared Supabase project). Each run creates and drops its own database.
"""
import os
from pathlib import Path
import unittest
from unittest.mock import Mock
from uuid import uuid4

URL = os.environ.get('SENTRA_TEST_DATABASE_URL')
ROLES = ('anon', 'authenticated', 'sentra_collector', 'sentra_viewer')
OFFICER, REVIEWER, OTHER = 'officer@a.test', 'reviewer@a.test', 'officer@b.test'


@unittest.skipUnless(URL, 'set SENTRA_TEST_DATABASE_URL to a throwaway PostgreSQL server to run')
class FollowUpDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from psycopg.conninfo import make_conninfo
        cls.psycopg = psycopg
        cls.name = 'sentra_test_' + uuid4().hex[:12]
        with psycopg.connect(URL, autocommit=True) as server:
            for role in ROLES:
                if not server.execute('select 1 from pg_roles where rolname=%s', (role,)).fetchone():
                    server.execute(f'create role {role} nologin nosuperuser nobypassrls')
            if server.execute("select 1 from pg_roles where rolname='sentra_followups'").fetchone():
                server.execute('drop role sentra_followups')  # created by the migration under test
            server.execute(f'create database {cls.name}')
        cls.db = psycopg.connect(make_conninfo(URL, dbname=cls.name), autocommit=True)
        cls.db.execute("create schema audit; create table audit.participants(participant_id text primary key)")
        cls.db.execute("insert into audit.participants values ('p901'),('p902'),('p903')")
        for name in ('007_organization_access.sql', '010_follow_ups.sql', '021_team_follow_ups.sql',
                     '022_follow_up_stages.sql'):
            cls.db.execute(Path('sql', name).read_text(encoding='utf-8'))
        cls.db.execute("insert into org.organizations values ('org-a','A'),('org-b','B')")
        cls.db.execute("insert into org.org_users(org_id,email,role,active) values "
                       "('org-a',%s,'officer',true),('org-a',%s,'reviewer',true),('org-b',%s,'officer',true),"
                       "('org-a','former@a.test','officer',false)", (OFFICER, REVIEWER, OTHER))
        for pid, sharing in (('p901', 'individual'), ('p902', 'group_only')):
            m = cls.db.execute("insert into org.memberships(participant_id,org_id,joined_on) values (%s,'org-a',"
                               "'2026-11-01') returning membership_id", (pid,)).fetchone()[0]
            cls.db.execute("insert into org.consents(membership_id,participant_id,org_id,consent_version,sharing) "
                           "values (%s,%s,'org-a','1.0',%s)", (m, pid, sharing))

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        with cls.psycopg.connect(URL, autocommit=True) as server:
            server.execute(f'drop database {cls.name}')
            server.execute('drop role if exists sentra_followups')

    def as_role(self, role, sql, params=()):
        with self.db.transaction():
            self.db.execute(f'set local role {role}')
            return self.db.execute(sql, params).fetchall()

    def open(self, actor=OFFICER, org='org-a', pid='p901', assignee=REVIEWER, note='Asked about sleep pattern.'):
        return self.as_role('sentra_followups', 'select org.open_follow_up(%s,%s,%s,%s,%s)',
                            (actor, org, pid, assignee, note))[0][0]

    def update(self, fid, status, actor=OFFICER, assignee=REVIEWER, note='Checked in.'):
        self.as_role('sentra_followups', 'select org.update_follow_up(%s,%s,%s,%s,%s)', (actor, fid, status, assignee, note))

    def refused(self, call, *args, **kwargs):
        try:
            call(*args, **kwargs)
        except self.psycopg.Error:
            return True
        return False

    def test_officer_records_assigns_and_tracks_history(self):
        fid = self.open()
        self.update(fid, 'ongoing', note='Agreed to review next week.')
        self.update(fid, 'resolved', assignee=OFFICER, note='Pattern back to usual.')
        history = self.as_role('sentra_viewer', 'select status,assignee,actor from org.follow_up_events '
                               'where follow_up_id=%s order by event_id', (fid,))
        self.assertEqual(history, [('open', REVIEWER, OFFICER), ('ongoing', REVIEWER, OFFICER), ('resolved', OFFICER, OFFICER)])

    def test_the_current_assignee_records_progress_on_their_own_follow_up(self):
        fid = self.open(assignee=REVIEWER)
        self.update(fid, 'ongoing', actor=REVIEWER, note='Talked it through.')          # reviewer, assigned
        other = self.open(assignee=OFFICER)
        self.assertTrue(self.refused(self.update, other, 'resolved', actor=REVIEWER))  # not their assignment
        self.assertTrue(self.refused(self.open, actor=REVIEWER))                       # reviewers never open

    def test_group_follow_up_needs_no_participant(self):
        fid = self.open(pid=None, note='Several people reported short sleep after night shifts.')
        self.assertEqual(self.as_role('sentra_viewer', 'select participant_id from org.follow_ups where follow_up_id=%s',
                                      (fid,)), [(None,)])

    def test_only_active_officers_of_the_organization_can_write(self):
        self.assertTrue(self.refused(self.open, actor=REVIEWER))           # reviewers are assigned, not authors
        self.assertTrue(self.refused(self.open, actor='former@a.test'))    # inactive
        self.assertTrue(self.refused(self.open, actor=OTHER))              # another organization
        self.assertTrue(self.refused(self.open, assignee=OTHER))           # assignee outside the organization
        self.assertTrue(self.refused(self.open, note='   '))
        self.assertTrue(self.refused(self.open, note='x' * 501))

    def test_notes_need_individual_sharing_and_stop_after_withdrawal(self):
        self.assertTrue(self.refused(self.open, pid='p902'))   # group_only
        self.assertTrue(self.refused(self.open, pid='p903'))   # not enrolled
        fid = self.open(pid='p901')
        m = self.db.execute("select membership_id from org.memberships where participant_id='p901'").fetchone()[0]
        self.db.execute("insert into org.consents(membership_id,participant_id,org_id,consent_version,sharing,withdrawn,"
                        "recorded_at) values (%s,'p901','org-a','1.0','group_only',true,now()+interval '1 second')", (m,))
        try:
            self.assertTrue(self.refused(self.update, fid, 'ongoing'))
        finally:  # restore individual sharing for the other tests
            self.db.execute("insert into org.consents(membership_id,participant_id,org_id,consent_version,sharing,"
                            "recorded_at) values (%s,'p901','org-a','1.0','individual',now()+interval '2 seconds')", (m,))

    def team_open(self, actor='team@sentra.test', org='org-a', pid='p901', assignee=OFFICER, note='From Insights.'):
        return self.as_role('sentra_followups', 'select org.open_follow_up_by_team(%s,%s,%s,%s,%s)',
                            (actor, org, pid, assignee, note))[0][0]

    def test_team_operator_opens_one_under_the_same_consent_assignee_and_note_rules(self):  # migration 021
        fid = self.team_open()
        self.assertEqual(self.as_role('sentra_viewer', 'select org_id,participant_id,opened_by from org.follow_ups '
                                      'where follow_up_id=%s', (fid,)), [('org-a', 'p901', 'team@sentra.test')])
        self.assertEqual(self.as_role('sentra_viewer', 'select status,assignee,actor from org.follow_up_events '
                                      'where follow_up_id=%s', (fid,)), [('open', OFFICER, 'team@sentra.test')])
        self.update(fid, 'ongoing')                                           # the organization carries it on
        self.assertIsNotNone(self.team_open(assignee=REVIEWER))
        self.assertTrue(self.refused(self.team_open, pid='p902'))             # group_only
        self.assertTrue(self.refused(self.team_open, pid=None))               # one person only
        self.assertTrue(self.refused(self.team_open, assignee='former@a.test'))
        self.assertTrue(self.refused(self.team_open, assignee=OTHER))         # another organization's officer
        self.assertTrue(self.refused(self.team_open, note=' '))
        self.assertTrue(self.refused(self.team_open, actor=' '))
        for role in ('sentra_viewer', 'sentra_collector', 'anon', 'authenticated'):
            self.assertTrue(self.refused(self.as_role, role, 'select org.open_follow_up_by_team(%s,%s,%s,%s,%s)',
                                         ('team@sentra.test', 'org-a', 'p901', OFFICER, 'x')))

    def stage(self, fid, stage, actor=OFFICER, by_team=False, note='Moved on.'):
        return self.as_role('sentra_followups', 'select org.set_follow_up_stage(%s,%s,%s,%s,%s)',
                            (actor, fid, stage, note, by_team))

    def test_stages_move_a_follow_up_with_the_matching_status(self):  # migration 022
        fid = self.open(assignee=REVIEWER)
        self.stage(fid, 'talk')                                                 # the officer
        self.stage(fid, 'physician', actor=REVIEWER)                            # the current assignee
        self.stage(fid, 'resolved', actor='team@sentra.test', by_team=True)    # a team operator
        self.assertEqual(self.as_role('sentra_viewer', 'select actor,status,assignee,stage from org.follow_up_events '
                                      'where follow_up_id=%s order by event_id', (fid,)),
                         [(OFFICER, 'open', REVIEWER, None), (OFFICER, 'ongoing', REVIEWER, 'talk'),
                          (REVIEWER, 'ongoing', REVIEWER, 'physician'),
                          ('team@sentra.test', 'resolved', REVIEWER, 'resolved')])
        self.assertTrue(self.refused(self.stage, fid, 'later'))
        self.assertTrue(self.refused(self.stage, fid, 'talk', actor=OTHER))       # another organization
        self.assertTrue(self.refused(self.stage, fid, 'talk', actor='team@sentra.test'))  # not via the team path
        self.assertTrue(self.refused(self.stage, fid, 'talk', note=' '))
        self.assertTrue(self.refused(self.stage, 10 ** 9, 'talk'))
        for role in ('sentra_viewer', 'sentra_collector', 'anon', 'authenticated'):
            self.assertTrue(self.refused(self.as_role, role, 'select org.set_follow_up_stage(%s,%s,%s,%s,%s)',
                                         (OFFICER, fid, 'talk', 'x', False)))

    def test_concurrent_writes_follow_the_serialized_event_order(self):
        from psycopg.conninfo import make_conninfo
        fid = self.open(assignee=OFFICER)
        a = self.psycopg.connect(make_conninfo(URL, dbname=self.name))       # transaction A starts first
        b = self.psycopg.connect(make_conninfo(URL, dbname=self.name), autocommit=True)
        self.addCleanup(a.close); self.addCleanup(b.close)
        a.execute('set role sentra_followups'); a.execute('select 1')        # A's now() is fixed here
        b.execute('set role sentra_followups')
        b.execute('select org.update_follow_up(%s,%s,%s,%s,%s)', (OFFICER, fid, 'ongoing', REVIEWER, 'To reviewer.'))
        a.execute('select org.update_follow_up(%s,%s,%s,%s,%s)', (OFFICER, fid, 'resolved', OFFICER, 'Back to officer.'))
        a.commit()
        reader, _ = self.reader()
        current = {r['follow_up_id']: r for r in reader.follow_up_rows('org-a', ['p901'])[0]}[fid]
        self.assertEqual((current['status'], current['assignee']), ('resolved', OFFICER))  # A wrote last
        # The reviewer lost the assignment when A committed, despite A's earlier recorded_at.
        self.assertTrue(self.refused(self.update, fid, 'ongoing', actor=REVIEWER, assignee=REVIEWER))

    def reader(self):
        from unittest.mock import Mock
        from psycopg.conninfo import make_conninfo
        from sentra.shared import Limits
        from sentra.viewer_reader import ViewerReader
        db = self.psycopg.connect(make_conninfo(URL, dbname=self.name), autocommit=True)
        db.execute('set role sentra_viewer')
        self.addCleanup(db.close)
        budget = Mock()
        budget.execute.return_value.fetchone.return_value=(False,)
        return ViewerReader({}, Limits(), lambda: 'officer@a.test', db=db, budget_db=budget), budget

    def test_reader_scopes_before_the_page_limit_and_reports_the_latest_state(self):
        mine = self.open(pid=None, note='Group check-in planned.')
        for i in range(60):  # newer records in another organization exceed the page size
            self.open(actor=OTHER, org='org-b', pid=None, assignee=OTHER, note=f'b{i}')
        for i in range(12):  # history longer than the page shows, then a final resolution
            self.update(mine, 'ongoing', note=f'step {i}')
        self.update(mine, 'resolved', note='Closed after review.')
        reader, budget = self.reader()
        rows, events = reader.follow_up_rows('org-a', ['p901'])
        found = {r['follow_up_id']: r for r in rows}
        self.assertIn(mine, found)
        self.assertTrue(all(r['org_id'] == 'org-a' for r in rows))
        self.assertEqual((found[mine]['status'], found[mine]['note'], found[mine]['event_count']),
                         ('resolved', 'Closed after review.', 14))
        trail = [e for e in events if e['follow_up_id'] == mine]
        self.assertEqual((len(trail), trail[-1]['status']), (reader.FOLLOW_UP_HISTORY, 'resolved'))
        reserved = [c.args[1][0] for c in budget.execute.call_args_list if not c.args[0].startswith('select to_regprocedure')]
        self.assertGreaterEqual(reserved[1], reader.FOLLOW_UP_PAGE * reader.FOLLOW_UP_HISTORY * 2_000)  # 500 4-byte chars
        self.assertEqual(len(reader.follow_up_rows()[0]), reader.FOLLOW_UP_PAGE)  # team: all, still bounded

    def test_status_filter_applies_before_the_page_limit(self):
        done = self.open(pid=None, note='Group check-in done.')
        self.update(done, 'resolved', note='Closed after review.')
        for i in range(55):  # more open items than one page, all newer than the resolved one
            self.open(pid=None, note=f'open {i}')
        reader, _ = self.reader()
        resolved, events = reader.follow_up_rows('org-a', ['p901'], statuses=('resolved',))
        self.assertIn(done, [r['follow_up_id'] for r in resolved])
        self.assertTrue(all(r['status'] == 'resolved' for r in resolved))
        self.assertTrue(all(e['follow_up_id'] in {r['follow_up_id'] for r in resolved} for e in events))
        active, _ = reader.follow_up_rows('org-a', ['p901'], statuses=('open', 'ongoing'))
        self.assertEqual(len(active), reader.FOLLOW_UP_PAGE)
        self.assertTrue(all(r['status'] in ('open', 'ongoing') for r in active))

    def test_follow_ups_about_people_who_stopped_sharing_count_as_resolved(self):
        m = self.db.execute("insert into org.memberships(participant_id,org_id,joined_on) values ('p903','org-a',"
                            "'2026-11-01') returning membership_id").fetchone()[0]
        consent = ("insert into org.consents(membership_id,participant_id,org_id,consent_version,sharing) "
                   "values (%s,'p903','org-a','1.0',%s)")
        self.db.execute(consent, (m, 'individual'))
        fid = self.open(pid='p903', note='Asked about rest days.')
        self.db.execute(consent, (m, 'group_only'))  # sharing reduced; the follow-up stays open in the database
        reader, _ = self.reader()
        resolved = {r['follow_up_id']: r for r in reader.follow_up_rows(statuses=('resolved',))[0]}
        self.assertEqual((resolved[fid]['status'], resolved[fid]['sharing_ended']), ('open', True))
        self.assertNotIn(fid, [r['follow_up_id'] for r in reader.follow_up_rows(statuses=('open', 'ongoing'))[0]])

    def test_current_state_and_history_come_from_one_snapshot(self):
        from unittest.mock import Mock
        fid = self.open(pid=None, note='Snapshot check.')
        reader, budget = self.reader()
        calls = []
        def reserve(*args):
            if args[0].startswith('select to_regprocedure'):
                result=Mock(); result.fetchone.return_value=(False,); return result
            calls.append(args)
            if len(calls) == 2:  # another session commits while the page is being read
                self.update(fid, 'ongoing', note='Changed meanwhile.')
            return Mock()
        budget.execute.side_effect = reserve
        rows, events = reader.follow_up_rows('org-a', ['p901'], statuses=('open', 'ongoing'))
        current = {r['follow_up_id']: r for r in rows}[fid]
        trail = [e for e in events if e['follow_up_id'] == fid]
        self.assertEqual((current['status'], current['event_count']), (trail[-1]['status'], len(trail)))
        self.assertEqual(current['assignee'], trail[-1]['assignee'])

    def test_organization_read_excludes_notes_withdrawn_before_its_snapshot(self):
        self.db.execute("insert into audit.participants values ('p904')")
        membership = self.db.execute(
            "insert into org.memberships(participant_id,org_id,joined_on) values ('p904','org-a','2026-11-01') "
            "returning membership_id").fetchone()[0]
        consent = ("insert into org.consents(membership_id,participant_id,org_id,consent_version,sharing,withdrawn) "
                   "values (%s,'p904','org-a','1.0','individual',%s)")
        self.db.execute(consent, (membership, False))
        withdrawn = self.open(pid='p904', note='Synthetic individual note.')
        group = self.open(pid=None, note='Synthetic group note.')
        self.update(group, 'resolved')

        reader, budget = self.reader()
        calls = 0

        def reserve(*args):
            nonlocal calls
            if args[0].startswith('select to_regprocedure'):
                result=Mock(); result.fetchone.return_value=(False,); return result
            calls += 1
            if calls == 2:
                self.db.execute(consent, (membership, True))

        budget.execute.side_effect = reserve
        # The access decision still includes p904, but consent has changed before the data read.
        for statuses in (('resolved',), None):
            with self.subTest(statuses=statuses):
                rows, events = reader.follow_up_rows('org-a', ['p904'], statuses=statuses)
                row_ids = {row['follow_up_id'] for row in rows}
                event_ids = {event['follow_up_id'] for event in events}
                self.assertIn(group, row_ids)
                self.assertIn(group, event_ids)
                self.assertNotIn(withdrawn, row_ids)
                self.assertNotIn(withdrawn, event_ids)

        rows, events = reader.follow_up_rows(statuses=('resolved',))
        self.assertTrue(any(row['follow_up_id'] == withdrawn and row['sharing_ended'] for row in rows))
        self.assertIn(withdrawn, {event['follow_up_id'] for event in events})

    def test_history_is_append_only_and_roles_stay_narrow(self):
        fid = self.open()
        for sql in ('update org.follow_up_events set note=%s where follow_up_id=%s',
                    'delete from org.follow_up_events where follow_up_id=%s and %s is not null'):
            with self.subTest(sql=sql):
                self.assertTrue(self.refused(self.db.execute, sql, ('changed', fid)))   # even the admin path
        self.assertTrue(self.refused(self.db.execute, 'truncate org.follow_up_events'))
        self.assertTrue(self.refused(self.as_role, 'sentra_viewer', 'select org.open_follow_up(%s,%s,%s,%s,%s)',
                                     (OFFICER, 'org-a', 'p901', REVIEWER, 'x')))        # viewer stays read-only
        self.assertTrue(self.refused(self.as_role, 'sentra_viewer', "insert into org.follow_ups(org_id,opened_by) "
                                     "values ('org-a',%s)", (OFFICER,)))
        self.assertTrue(self.refused(self.as_role, 'sentra_followups', 'select * from org.follow_up_events'))
        self.assertTrue(self.refused(self.as_role, 'sentra_followups', "insert into org.follow_ups(org_id,opened_by) "
                                     "values ('org-a',%s)", (OFFICER,)))


if __name__ == '__main__':
    unittest.main()
