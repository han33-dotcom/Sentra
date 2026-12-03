"""Team data explorer pages in the web app (#216), ported from the Streamlit tests. Synthetic rows only.

The same synthetic reader as `test_viewer_app` feeds both viewers, so tables, chart points and downloaded files
can be compared with the Streamlit functions directly.
"""
from datetime import date, datetime, timedelta, timezone
import gzip
import html
import re
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from sentra.errors import SentraError
from sentra.webapp import explorer
from test_viewer_app import FakeReader as StreamlitReader
from test_webapp import FakeGoogle, ORIGIN, TEAM, USERS, CONSENTS, claims, settings

TODAY = date(2026, 10, 9)


class Reader(StreamlitReader):
    """The Streamlit tests' synthetic reader, built the way `WebData.reader` builds a `ViewerReader`."""
    made = []
    reads = []

    def __init__(self, credentials, limits, principal, *, can_view=None, can_count=None):
        self.principal, self.can_view, self.closed = principal, can_view, False
        Reader.made.append(self)

    def organization_rows(self):
        Reader.reads.append('organization_rows')
        return USERS, CONSENTS

    def close(self):
        self.closed = True

    def __getattribute__(self, name):
        if name in ('catalog', 'metrics', 'records', 'recoveries', 'measurements', 'sessions', 'manifests',
                    'status', 'usage', 'original', 'board'):
            Reader.reads.append(name)
        return object.__getattribute__(self, name)


class ExplorerTestCase(unittest.TestCase):
    reader = Reader

    def setUp(self):
        from sentra.webapp.app import create_app
        from sentra.webapp.data import WebData
        Reader.made, Reader.reads = [], []
        self.data = WebData({'db': {'user': 'sentra_viewer.test'}}, object(), reader=self.reader)
        self.google = FakeGoogle()
        self.client = TestClient(create_app(settings(), data=self.data, google=self.google), base_url=ORIGIN)
        today = patch.object(explorer, 'beirut_today', return_value=TODAY)
        today.start()
        self.addCleanup(today.stop)

    def sign_in(self, address='team@example.test'):
        self.google.next_claims = claims(address)
        self.client.get('/login', follow_redirects=False)
        return self.client.get('/auth/callback', follow_redirects=False)

    def get(self, slug='daily-activity', **params):
        return self.client.get(f'/p/{slug}', params=params)

    def loaded(self, slug='daily-activity', start='2026-10-01', end='2026-10-07', **params):
        return self.get(slug, participant='p99', provider='whoop', scope='p99:whoop', start=start, end=end,
                        load='1', **params)

    def csrf(self, page):
        return re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)

    def download(self, page, kind, slug='daily-activity', **extra):
        fields = {'csrf': self.csrf(page), 'kind': kind, 'participant': 'p99', 'provider': 'whoop',
                  'dataset': 'sleep', 'start': '2026-10-01', 'end': '2026-10-07', **extra}
        return self.client.post(f'/p/{slug}/download', data=fields, headers={'origin': ORIGIN})

    def table(self, text, caption):
        """Header and rows of the first table after `caption`, as text."""
        part = text[text.index(caption):]
        grid = part[part.index('<table>'):part.index('</table>')]
        head = [html.unescape(h) for h in re.findall(r'<th scope="col">(.*?)</th>', grid)]
        rows = [[html.unescape(v) for v in re.findall(r'<td>(.*?)</td>', row)]
                for row in re.findall(r'<tr>((?:<td>.*?</td>)+)</tr>', grid)]
        return head, rows


class AccessTests(ExplorerTestCase):
    def test_only_team_operators_open_the_pages_and_downloads(self):
        for email in ('officer@a.test', 'reviewer@a.test'):
            with self.subTest(email=email):
                self.client.cookies.clear()
                self.sign_in(email)
                Reader.reads.clear()
                for slug in explorer.VIEWS:
                    page = self.loaded(slug, audit='1')
                    self.assertEqual(page.status_code, 403)
                    self.assertIn(explorer.TEAM_ONLY, page.text)
                    self.assertNotIn('p99', page.text)
                    file = self.download(page, 'readable', slug)
                    self.assertEqual(file.status_code, 403)
                    self.assertNotIn('attachment', file.headers.get('content-disposition', ''))
                # Only the sign-in check read organization rows; no explorer data was read.
                self.assertEqual(set(Reader.reads), {'organization_rows'})

    def test_signed_out_requests_read_nothing(self):
        page = self.client.get('/p/sleep', params={'load': '1'}, follow_redirects=False)
        self.assertEqual(page.status_code, 303)
        file = self.client.post('/p/sleep/download', data={'kind': 'readable'}, headers={'origin': ORIGIN},
                                follow_redirects=False)
        self.assertEqual(file.status_code, 303)
        self.assertEqual(Reader.reads, [])

    def test_downloads_need_the_page_token_and_the_page_origin(self):
        self.sign_in()
        page = self.loaded()
        refused = self.client.post('/p/daily-activity/download', data={'csrf': 'forged', 'kind': 'readable'},
                                   headers={'origin': ORIGIN})
        self.assertEqual(refused.status_code, 403)
        other = self.client.post('/p/daily-activity/download', data={'csrf': self.csrf(page), 'kind': 'readable'},
                                 headers={'origin': 'https://elsewhere.example.test'})
        self.assertEqual(other.status_code, 403)

    def test_every_reader_is_closed(self):
        self.sign_in()
        page = self.loaded(audit='1')
        self.download(page, 'filtered')
        self.assertTrue(Reader.made)
        self.assertTrue(all(reader.closed for reader in Reader.made))


class SelectionTests(ExplorerTestCase):
    def test_defaults_to_the_latest_available_week_and_loads_nothing_until_asked(self):
        self.sign_in()
        page = self.get()
        self.assertEqual(page.status_code, 200)
        self.assertIn('value="2026-10-01"', page.text)
        self.assertIn('value="2026-10-07"', page.text)
        self.assertIn('Start with your selected days', page.text)
        self.assertNotIn('records', Reader.reads)
        self.assertIn('Latest measurement day: 2026-10-07', page.text)
        self.assertIn('The latest available measurements are 2 calendar days old.', page.text)

    def test_dates_follow_participant_and_survive_moving_between_pages(self):
        class TwoPeople(Reader):
            def catalog(self):
                return super().catalog() + [{'participant_id': 'p98', 'provider': 'google_health',
                                             'dataset': 'daily_steps', 'latest_civil_day': '2026-09-30'}]
        self.data.reader_class = TwoPeople
        self.sign_in()
        page = self.get()
        self.assertIn('value="2026-09-24"', page.text)  # p98 first, its latest week
        page = self.get(participant='p99', scope='p98:google_health', start='2026-09-24', end='2026-09-30')
        self.assertIn('value="2026-10-01"', page.text)  # a new participant starts on its own latest week
        page = self.get(participant='p99', provider='whoop', scope='p99:whoop', start='2026-10-03', end='2026-10-05')
        sleep_link = re.search(r'href="(/p/sleep[^"]*)"', page.text).group(1)
        sleep = self.client.get(html.unescape(sleep_link))
        self.assertIn('value="2026-10-03"', sleep.text)
        self.assertIn('value="2026-10-05"', sleep.text)
        self.assertIn('<option selected>p99</option>', sleep.text)

    def test_latest_week_and_last_seven_days_shortcuts(self):
        self.sign_in()
        page = self.get(participant='p99', provider='whoop', scope='p99:whoop', start='2026-10-03', end='2026-10-05')
        links = {html.unescape(m.group(2)): html.unescape(m.group(1))
                 for m in re.finditer(r'<a class="button" href="\?([^"]+)">([^<]+)</a>', page.text)}
        self.assertIn('start=2026-10-01&end=2026-10-07', links['Latest available week'])
        self.assertIn('start=2026-10-03&end=2026-10-09', links['Last 7 calendar days'])

    def test_incomplete_or_too_long_dates_load_nothing(self):
        self.sign_in()
        page = self.get(participant='p99', provider='whoop', scope='p99:whoop', start='2026-10-01', load='1')
        self.assertIn(explorer.BOTH_DATES, page.text)
        long = self.loaded(start='2026-09-01', end='2026-10-07')
        self.assertIn('a date range of 1–31 days', long.text)
        self.assertNotIn('records', Reader.reads)

    def test_no_catalog_is_explicit(self):
        class Empty(Reader):
            def catalog(self):
                return []
        self.data.reader_class = Empty
        self.sign_in()
        page = self.get()
        self.assertIn('No collected datasets are available yet.', page.text)
        self.assertIn('Check again', page.text)

    def test_moving_between_pages_reuses_the_loaded_selection(self):
        self.sign_in()
        self.loaded()
        reads = Reader.reads.count('records')
        self.loaded('sleep')
        self.assertEqual(Reader.reads.count('records'), reads)
        self.get(participant='p99', provider='whoop', scope='p99:whoop', start='2026-10-01', end='2026-10-07',
                 load='1', refresh='1')
        self.loaded('sleep')
        self.assertGreater(Reader.reads.count('records'), reads)


class ReadableTests(ExplorerTestCase):
    def test_sleep_table_chart_and_summary_match_streamlit(self):
        from sentra.curated import curate
        from sentra.viewer_app import readable_chart
        from sentra.viewer_data import Selection
        self.sign_in()
        page = self.loaded('sleep')
        self.assertEqual(page.status_code, 200)
        head, rows = self.table(page.text, 'Sleep sessions')
        self.assertEqual(head[:2], ['Date', 'Asleep'])
        self.assertEqual(rows[0][head.index('Asleep')], '6 h 00 min')
        self.assertEqual(rows[0][head.index('Start')], '07 Oct 01:00 +0300')
        self.assertIn('<p class="metric-value" title="Latest unambiguous returned value in this selection; display '
                      'precision is rounded.">6 h 00 min</p>', page.text)
        self.assertIn('<p class="metric-value">1 / 7</p>', page.text)
        # Chart points equal the Streamlit Altair chart's data and date domain; missing days stay empty.
        selection = Selection('p99', 'whoop', 'sleep', date(2026, 10, 1), date(2026, 10, 8))
        curated = curate(StreamlitReader().records(selection), selection.start, selection.end)
        points = [p for p in curated['points'] if p['View'] == 'Sleep' and p['Metric'] == 'Asleep']
        spec = readable_chart(points, selection, 'Asleep', 'hours', 220).to_dict()
        expected = [(row['Date'], row['Value']) for rows in spec['datasets'].values() for row in rows]
        drawn = [(d, float(v)) for d, v in re.findall(r'<circle [^>]*data-date="([^"]+)" data-value="([^"]+)"',
                                                      page.text)]
        self.assertEqual(drawn, expected)
        self.assertEqual(len(spec['encoding']['x']['scale']['domain']), 7)

    def test_chart_choice_is_kept_on_the_page_and_reset_by_new_filters(self):
        self.sign_in()
        page = self.loaded('sleep', chart='WHOOP sleep performance')
        self.assertIn('<option selected>WHOOP sleep performance</option>', page.text)
        self.assertIn('data-value="80"', page.text)
        reset = self.loaded('sleep')
        self.assertIn('<option selected>Asleep</option>', reset.text)

    def test_daily_activity_without_mapped_values_says_so(self):
        self.sign_in()
        page = self.loaded()
        self.assertIn('No mapped values returned for these dates. Check Data availability or Audit details.', page.text)

    def test_data_availability_lists_evidence_unmapped_fields_and_definitions(self):
        self.sign_in()
        page = self.loaded('data-availability')
        self.assertIn('Collection evidence', page.text)
        head, rows = self.table(page.text, 'aria-label="Fetch state by dataset"')
        self.assertEqual(head, ['Dataset', 'Fetch state', 'Last successful collection'])
        self.assertEqual(rows[0][:2], ['sleep', 'No successful fetch recorded'])
        self.assertEqual(rows[0][2], '')  # missing stays missing
        self.assertIn('Metric definitions and units', page.text)

    def test_session_times_distinguish_repeated_beirut_hour(self):
        class RepeatedHour(Reader):
            def records(self, selection):
                rows = super().records(selection)
                rows[0]['record'].update(interval_start='2026-10-24T20:50:00Z', interval_end='2026-10-24T21:10:00Z')
                return rows
        self.data.reader_class = RepeatedHour
        self.sign_in()
        page = self.loaded('sleep', start='2026-10-24', end='2026-10-24')
        head, rows = self.table(page.text, 'Sleep sessions')
        self.assertEqual(rows[0][head.index('Start')], '24 Oct 23:50 +0300')
        self.assertEqual(rows[0][head.index('End')], '24 Oct 23:10 +0200')

    def test_full_record_context_on_request(self):
        self.sign_in()
        self.assertNotIn('class="context"', self.loaded().text)
        page = self.loaded(context='1')
        self.assertIn('class="context"', page.text)
        self.assertIn('sleep_performance_percentage', page.text)


class DownloadTests(ExplorerTestCase):
    def test_readable_csv_is_the_streamlit_file(self):
        from sentra.curated import curate, curated_csv
        from sentra.viewer_data import Selection
        self.sign_in()
        page = self.loaded()
        file = self.download(page, 'readable')
        self.assertEqual(file.status_code, 200)
        self.assertEqual(file.headers['content-disposition'],
                         'attachment; filename="p99-whoop-2026-10-01-2026-10-08-readable.csv"')
        self.assertEqual(file.headers['cache-control'], 'no-store')
        selection = Selection('p99', 'whoop', 'sleep', date(2026, 10, 1), date(2026, 10, 8))
        expected = curated_csv(curate(StreamlitReader().records(selection), selection.start, selection.end)['export'])
        self.assertEqual(file.content, expected)
        self.assertIn(b'sentra_calculation', file.content)

    def test_filtered_csv_keeps_exact_values_and_original_response_is_unchanged(self):
        from sentra.viewer_data import measurement_csv
        self.sign_in()
        page = self.loaded(audit='1')
        self.assertIn('Download filtered CSV', page.text)
        file = self.download(page, 'filtered')
        self.assertEqual(file.headers['content-disposition'],
                         'attachment; filename="p99-whoop-sleep-2026-10-01-2026-10-08.csv"')
        self.assertEqual(file.content, measurement_csv(StreamlitReader().measurements(None)))
        self.assertIn(b'70.12345678901234', file.content)
        original = self.download(page, 'original', response='a' * 64)
        self.assertEqual(original.status_code, 200)
        self.assertEqual(original.headers['content-type'], 'application/gzip')
        self.assertEqual(original.headers['content-disposition'],
                         f'attachment; filename="p99-whoop-sleep-{"b" * 64}.json.gz"')
        self.assertEqual(gzip.decompress(original.content), b'{"synthetic":true}')

    def test_over_limit_selection_stops_with_the_same_message_and_no_file(self):
        from sentra.viewer_data import MAX_ROWS
        class TooMany(Reader):
            def records(self, selection):
                row = super().records(selection)[0]
                return [{**row, 'record_key': f'k{i}'} for i in range(MAX_ROWS + 1)]
        self.data.reader_class = TooMany
        self.sign_in()
        page = self.loaded()
        self.assertEqual(page.status_code, 400)
        self.assertIn(explorer.TOO_LARGE, page.text)
        self.assertNotIn('Download readable CSV', page.text)
        file = self.download(page, 'readable')
        self.assertEqual(file.status_code, 400)
        self.assertIn(explorer.TOO_LARGE, file.text)
        self.assertNotIn('content-disposition', file.headers)

    def test_oversized_extract_and_outside_response_give_no_file(self):
        self.sign_in()
        page = self.loaded(audit='1')
        with patch.object(explorer, 'measurement_csv',
                          side_effect=SentraError('Extract too large. Narrow the filters; no partial CSV prepared.')):
            file = self.download(page, 'filtered')
        self.assertEqual(file.status_code, 400)
        self.assertIn('Extract too large', file.text)
        self.assertNotIn('content-disposition', file.headers)
        outside = self.download(page, 'original', response='c' * 64)
        self.assertEqual(outside.status_code, 400)
        self.assertNotIn('content-disposition', outside.headers)

    def test_a_download_for_another_selection_than_the_catalog_allows_is_refused(self):
        self.sign_in()
        page = self.loaded()
        for change in ({'participant': 'p01'}, {'provider': 'google_health'}, {'dataset': 'workout'},
                       {'metric': '/not-a-metric'}, {'end': '2026-12-01'}):
            with self.subTest(change=change):
                file = self.download(page, 'readable', **change)
                self.assertEqual(file.status_code, 400)
                self.assertNotIn('content-disposition', file.headers)

    def test_unexpected_failure_is_the_streamlit_message_without_details(self):
        class Broken(Reader):
            def records(self, selection):
                raise RuntimeError('password=hidden')
        self.data.reader_class = Broken
        self.sign_in()
        page = self.loaded()
        self.assertEqual(page.status_code, 503)
        self.assertIn(html.escape(explorer.STOPPED), page.text.replace('&#39;', "'"))
        self.assertNotIn('password', page.text)


class AuditTests(ExplorerTestCase):
    def test_audit_details_summary_tables_and_storage(self):
        self.sign_in()
        page = self.loaded(audit='1')
        self.assertIn('<p class="metric-label">Returned fields</p><p class="metric-value">1</p>', page.text)
        self.assertIn('Latest selected measurement point: 2026-10-07T15:00:00+03:00', page.text)
        head, rows = self.table(page.text, 'aria-label="Returned fields"')
        self.assertEqual(rows[0][head.index('value')], '70.12345678901234')
        self.assertEqual(rows[0][head.index('measured_at')], '2026-10-07T15:00:00+03:00')
        self.assertIn('data-time="2026-10-07T15:00:00+03:00" data-value="70.123456789"', page.text)
        self.assertIn('Database: 268.00 MB / safety threshold 5800 MB', page.text)
        self.assertNotIn('approaching its safety threshold', page.text)

    def test_storage_near_its_threshold_is_flagged(self):
        class Full(Reader):
            def usage(self):
                return {**super().usage(), 'database_bytes': 5_000_000_000}
        self.data.reader_class = Full
        self.sign_in()
        page = self.loaded(audit='1')
        self.assertIn('Database is approaching its safety threshold.', page.text)

    def test_no_matching_fields_is_explicit(self):
        class Nothing(Reader):
            def measurements(self, selection):
                return []
            def manifests(self, selection, rows):
                return []
        self.data.reader_class = Nothing
        self.sign_in()
        page = self.loaded(audit='1', search='no match')
        self.assertIn('No returned fields match these filters.', page.text)
        self.assertNotIn('Download filtered CSV', page.text)
        self.assertNotIn('Download original response', page.text)


class ChartTests(unittest.TestCase):
    def test_missing_days_stay_empty_and_value_axis_includes_zero(self):
        from sentra.webapp.charts import daily
        days = ['2026-10-04', '2026-10-05', '2026-10-06']
        svg = daily([{'Date': '2026-10-05', 'Value': 6.0}], days, 'Asleep', 'hours', 220, 'synthetic')
        self.assertEqual(re.findall(r'data-date="([^"]+)"', svg), ['2026-10-05'])
        self.assertIn('>10-04<', svg)
        self.assertIn('>10-06<', svg)
        self.assertIn('>0<', svg)
        self.assertNotIn('<path', svg)
        self.assertNotIn('<script', svg)

    def test_labels_are_escaped(self):
        from sentra.webapp.charts import daily
        svg = daily([{'Date': '2026-10-05', 'Value': 1.0}], ['2026-10-05'], '<b>x</b>', 'h', 100, '"alt"')
        self.assertNotIn('<b>', svg)
        self.assertIn('&lt;b&gt;', svg)


if __name__ == '__main__':
    unittest.main()
