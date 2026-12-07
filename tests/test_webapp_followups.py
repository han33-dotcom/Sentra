"""Follow-ups in the web app (#219), ported from `test_follow_up_pages`. Synthetic identities, rows and writer.

The reader returns rows like the database (scope and status before the page limit); the writer is a fake that
records calls. The page must keep each user to their organization and permitted participants, offer recording
only to officers and updates only to officers and the assignee, and re-check access on every post.
"""
import re
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from sentra.errors import SentraError
from sentra.webapp import followups
from test_privacy_matrix import consents
from test_webapp import FakeGoogle, ORIGIN, settings
from test_webapp_embedded import EmbeddedTestCase, EveryoneReader

AT = datetime(2026, 11, 4, 9, tzinfo=timezone.utc)


def row(fid, org, pid, assignee='reviewer@a.test', status='open', ended=False):
    return {'follow_up_id': fid, 'org_id': org, 'participant_id': pid, 'opened_by': 'officer@a.test', 'opened_at': AT,
            'status': status, 'assignee': assignee, 'note': f'**note {fid}** <b>x</b>', 'updated_at': AT,
            'event_count': 1, 'latest_event_id': fid, 'sharing_ended': ended}


# p92 shares group only (test_privacy_matrix.CONSENT), so the reader flags their follow-up as sharing ended.
ROWS = [row(1, 'org-a', 'p91'), row(2, 'org-a', 'p92', ended=True), row(3, 'org-b', None, 'officer@b.test'),
        row(4, 'org-a', None, 'officer@a.test')]



def create_app_with(data, google, **changes):
    from sentra.webapp.app import create_app
    return create_app(settings(team_emails=('team@example.test',), **changes), data=data, google=google)


def shown(r):
    return 'resolved' if r['sharing_ended'] else r['status']


class FollowUpReader(EveryoneReader):
    scopes = []
    rows = ROWS

    def follow_up_rows(self, org_id=None, participants=None, statuses=None):
        FollowUpReader.scopes.append((org_id, participants, statuses))
        rows = [dict(r) for r in FollowUpReader.rows if (org_id is None or r['org_id'] == org_id)
                and (participants is None or r['participant_id'] is None or r['participant_id'] in participants)
                and (statuses is None or shown(r) in statuses)]
        rows = sorted(rows, key=lambda r: (shown(r) == 'resolved', -r['latest_event_id']))[:50]
        events = [{'event_id': r['follow_up_id'], 'follow_up_id': r['follow_up_id'], 'recorded_at': AT,
                   'actor': 'officer@a.test', 'status': 'open', 'assignee': r['assignee'], 'note': r['note']}
                  for r in rows]
        return rows, events


class FakeWriter:
    calls = None
    fail = None

    def __init__(self, settings):
        assert settings['db']['user'].startswith('sentra_followups')

    def open(self, *args):
        if FakeWriter.fail:
            raise FakeWriter.fail
        FakeWriter.calls.append(('open',) + args)

    def update(self, *args):
        if FakeWriter.fail:
            raise FakeWriter.fail
        FakeWriter.calls.append(('update',) + args)

    def set_stage(self, *args):
        if FakeWriter.fail:
            raise FakeWriter.fail
        FakeWriter.calls.append(('stage',) + args)

    def close(self):
        pass


class FollowUpTests(EmbeddedTestCase):
    def setUp(self):
        super().setUp()
        from sentra.webapp.app import create_app
        from sentra.webapp.data import WebData
        FollowUpReader.scopes, FollowUpReader.rows = [], ROWS
        FakeWriter.calls, FakeWriter.fail = [], None
        self.data = WebData({'db': {'user': 'sentra_viewer.test'}}, object(), reader=FollowUpReader, writer=FakeWriter,
                            follow_ups={'user': 'sentra_followups.test', 'password': 'synthetic'})
        self.client = TestClient(create_app(settings(team_emails=('team@example.test',)), data=self.data,
                                            google=self.google), base_url=ORIGIN)

    def page(self, **params):
        response = self.client.get('/p/follow-ups', params=params)
        self.assertEqual(response.status_code, 200)
        return response.text

    @staticmethod
    def titles(text):
        return re.findall(r'<h3>Follow-up (\d+ · [^<]+?) <span', text)

    def csrf(self, text):
        return re.search(r'name="csrf" value="([^"]+)"', text).group(1)

    def post(self, path, **form):
        form.setdefault('csrf', self.csrf(self.page()))
        return self.client.post(path, data=form, headers={'origin': ORIGIN}, follow_redirects=False)

    def test_officer_sees_only_permitted_notes_as_plain_text(self):
        self.sign_in('officer@a.test')
        text = self.page()
        self.assertEqual(self.titles(text), ['4 · Group', '1 · Participant p91'])
        self.assertEqual(FollowUpReader.scopes[-1], ('org-a', ['p91'], ('open', 'ongoing')))
        self.assertIn('**note 1** &lt;b&gt;x&lt;/b&gt;', text)  # never rendered as markup
        self.assertIn('<body class="navy">', text)

    def test_follow_up_stages_board_lists_the_five_stages_in_order(self):
        from sentra.webapp.followups import STAGES
        self.sign_in('officer@a.test')
        text = self.page()
        from sentra.follow_ups import STAGE_TITLE
        titles = [STAGE_TITLE[key] for key, _ in STAGES]
        self.assertEqual(titles, ['Signal flagged', 'Recheck readings', 'Talk with the person',
                                  'Suggest physician review', 'Resolved'])
        positions = [text.index(f'<strong>{title}</strong>') for title in titles]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn('lifestyle', text)  # neither a stage nor in the intro

    def test_officer_records_a_follow_up(self):
        self.sign_in('officer@a.test')
        response = self.post('/p/follow-ups/record', about='p91', assignee='reviewer@a.test',
                             note='Agreed to  review sleep\n next week.')
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers['location'], '/p/follow-ups?saved=recorded')
        self.assertEqual(FakeWriter.calls, [('open', 'officer@a.test', 'org-a', 'p91', 'reviewer@a.test',
                                             'Agreed to review sleep next week.')])
        self.assertIn('Follow-up recorded.', self.page(saved='recorded'))

    def test_group_follow_up_and_unshared_people_are_refused(self):
        self.sign_in('officer@a.test')
        self.post('/p/follow-ups/record', about='group', assignee='officer@a.test', note='Team briefing on sleep.')
        self.assertEqual(FakeWriter.calls[-1][3], None)
        refused = self.post('/p/follow-ups/record', about='p92', assignee='officer@a.test', note='Note.')
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(len(FakeWriter.calls), 1)
        self.assertIn('share individual details', refused.text)

    def test_officer_updates_status_and_assignee(self):
        self.sign_in('officer@a.test')
        response = self.post('/p/follow-ups/4/update', status='ongoing', assignee='reviewer@a.test', note='Checked in today.')
        self.assertEqual(response.headers['location'], '/p/follow-ups?saved=updated')
        self.assertEqual(FakeWriter.calls, [('update', 'officer@a.test', 4, 'ongoing', 'reviewer@a.test', 'Checked in today.')])

    def test_team_drags_or_clicks_a_follow_up_to_another_stage(self):
        self.sign_in('team@example.test')
        text = self.page()
        self.assertIn('data-stage-board', text)
        self.assertIn('<form id="stage-move" method="post" hidden>', text)
        movable = re.findall(r'draggable="true" data-follow-up="(\d+)"', text)
        self.assertTrue(movable)
        response = self.post(f'/p/follow-ups/{movable[0]}/stage', stage='talk')
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers['location'], f'/p/follow-ups?saved=moved#follow-up-{movable[0]}')
        self.assertEqual(FakeWriter.calls, [('stage', 'team@example.test', int(movable[0]), 'talk',
                                             'Moved to Talk with the person.', True)])
        self.assertEqual(self.post(f'/p/follow-ups/{movable[0]}/stage', stage='later').status_code, 400)

    def test_officer_moves_stages_and_closed_follow_ups_stay_put(self):
        self.sign_in('officer@a.test')
        self.post('/p/follow-ups/4/stage', stage='physician', note='Suggested a check-up.')
        self.assertEqual(FakeWriter.calls, [('stage', 'officer@a.test', 4, 'physician', 'Suggested a check-up.', False)])
        self.sign_in('team@example.test')
        self.assertEqual(self.post('/p/follow-ups/2/stage', stage='talk').status_code, 400)  # sharing ended

    def test_stage_follows_events_before_stages_existed(self):
        from sentra.follow_ups import current_stage
        self.assertEqual(current_stage({'status': 'open', 'events': [{'status': 'open'}]}), 'flagged')
        self.assertEqual(current_stage({'status': 'ongoing', 'events': [{'status': 'open'}, {'status': 'ongoing'}]}),
                         'recheck')
        self.assertEqual(current_stage({'status': 'ongoing', 'stage': None, 'events': [
            {'status': 'ongoing', 'stage': 'talk'}, {'status': 'ongoing'}]}), 'talk')  # a status-only update keeps it
        self.assertEqual(current_stage({'status': 'resolved', 'stage': 'talk', 'events': []}), 'resolved')  # closed

    def test_reviewer_updates_only_their_assigned_follow_up_and_records_none(self):
        self.sign_in('reviewer@a.test')
        text = self.page()
        self.assertNotIn('/p/follow-ups/record', text)
        self.assertEqual(re.findall(r'/p/follow-ups/(\d+)/update', text), ['1'])
        self.post('/p/follow-ups/1/update', status='resolved', assignee='reviewer@a.test', note='Back to usual.')
        self.assertEqual(FakeWriter.calls, [('update', 'reviewer@a.test', 1, 'resolved', 'reviewer@a.test', 'Back to usual.')])
        refused = self.post('/p/follow-ups/4/update', status='resolved', assignee='reviewer@a.test', note='No.')
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(self.post('/p/follow-ups/record', about='group', assignee='reviewer@a.test',
                                   note='No.').status_code, 400)
        self.assertEqual(len(FakeWriter.calls), 1)

    def test_team_reads_every_organization_and_records_nothing(self):
        self.sign_in('team@example.test')
        text = self.page()
        self.assertEqual(len(self.titles(text)), 3)  # p92's follow-up is closed: sharing ended
        self.assertNotIn('action="/p/follow-ups/record"', text)
        self.assertNotIn('/update"', text)  # status and assignee stay with the organization
        self.assertNotIn(followups.TEAM_NOTE, text)  # no notes under the title
        resolved = self.page(show='resolved')
        self.assertEqual(self.titles(resolved), ['2 · Participant p92'])
        self.assertIn('Sharing ended', resolved)
        self.assertEqual(self.post('/p/follow-ups/record', about='group', assignee='officer@a.test',
                                   note='No.').status_code, 400)
        self.assertEqual(FakeWriter.calls, [])

    def test_hidden_organizations_are_left_out_everywhere_and_cannot_be_changed(self):
        self.client = TestClient(create_app_with(self.data, self.google, hidden_orgs=('org-b',)), base_url=ORIGIN)
        self.sign_in('team@example.test')
        text = self.page(show='all')
        self.assertNotIn('3 · Group', ' '.join(self.titles(text)))
        self.assertEqual(len(self.titles(text)), 3)
        self.assertEqual(self.post('/p/follow-ups/3/stage', stage='resolved').status_code, 400)
        self.assertEqual(FakeWriter.calls, [])

    def test_hidden_organizations_setting_reads_ids_only(self):
        from sentra.webapp.settings import organizations
        self.assertEqual(organizations(' a-1, b_2 ,a-1,'), ('a-1', 'b_2'))
        self.assertEqual(organizations(''), ())
        with self.assertRaises(ValueError):
            organizations('a b')

    def test_each_filter_reads_its_own_page(self):
        self.sign_in('officer@a.test')
        FollowUpReader.rows = ([row(100 + i, 'org-a', None, 'officer@a.test') for i in range(50)]
                               + [row(5, 'org-a', None, 'officer@a.test', status='resolved')])
        self.assertEqual(self.titles(self.page(show='resolved')), ['5 · Group'])
        self.assertEqual(FollowUpReader.scopes[-1], ('org-a', ['p91'], ('resolved',)))
        self.assertEqual(len(self.titles(self.page())), 50)

    def test_an_inactive_assignee_is_never_silently_replaced(self):
        self.sign_in('officer@a.test')
        FollowUpReader.rows = [row(7, 'org-a', None, 'former@a.test')]
        text = self.page()
        self.assertIn('no longer active', text)
        self.assertIn('<option value="" selected disabled>', text)
        refused = self.post('/p/follow-ups/7/update', status='open', assignee='', note='Checked in.')
        self.assertIn(followups.NO_ASSIGNEE, refused.text)
        self.assertEqual(FakeWriter.calls, [])
        self.post('/p/follow-ups/7/update', status='open', assignee='reviewer@a.test', note='Checked in.')
        self.assertEqual(FakeWriter.calls, [('update', 'officer@a.test', 7, 'open', 'reviewer@a.test', 'Checked in.')])

    def test_write_failures_are_explained_and_nothing_is_claimed(self):
        self.sign_in('officer@a.test')
        FakeWriter.fail = SentraError('This participant does not currently share individual details with this organization.')
        response = self.post('/p/follow-ups/record', about='p91', assignee='officer@a.test', note='Short note.')
        self.assertEqual(response.status_code, 400)
        self.assertIn('does not currently share', response.text)
        self.assertNotIn('Follow-up recorded.', response.text)
        empty = self.post('/p/follow-ups/record', about='p91', assignee='officer@a.test', note='   ')
        self.assertIn('Write a note of 1 to 500 characters.', empty.text)

    def test_unconfigured_writer_says_so(self):
        self.sign_in('officer@a.test')
        self.data.follow_ups = None
        response = self.post('/p/follow-ups/record', about='p91', assignee='officer@a.test', note='Short note.')
        self.assertIn('not configured yet', response.text)

    def test_posts_need_the_session_token_and_a_current_role(self):
        self.sign_in('officer@a.test')
        forged = self.post('/p/follow-ups/record', csrf='forged', about='group', assignee='officer@a.test', note='x')
        self.assertEqual(forged.status_code, 403)
        token = self.csrf(self.page())
        EveryoneReader.consents = consents({'p91': ('org-a', 'individual', True)})  # p91 withdraws
        refused = self.post('/p/follow-ups/record', csrf=token, about='p91', assignee='officer@a.test', note='x')
        self.assertEqual(refused.status_code, 400)
        self.client.post('/logout', data={'csrf': token}, headers={'origin': ORIGIN})
        signed_out = self.client.post('/p/follow-ups/record', data={'csrf': token, 'note': 'x'},
                                      headers={'origin': ORIGIN}, follow_redirects=False)
        self.assertEqual(signed_out.status_code, 303)
        self.assertEqual(FakeWriter.calls, [])

    def test_dashboard_follow_up_link_preselects_the_person(self):
        self.sign_in('officer@a.test')
        self.assertIn('<option value="p91" selected>', self.page(about='p91'))
        self.assertIn('<option value="group" selected>', self.page(about='p92'))  # not shared individually
