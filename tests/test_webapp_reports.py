"""Reports in the web app (#220): preview and Markdown/PDF downloads with Streamlit's boundaries. Synthetic only."""
import re

from fastapi.testclient import TestClient

from test_privacy_matrix import EVERYONE, consents
from test_webapp import ORIGIN, settings
from test_webapp_embedded import EmbeddedTestCase, EveryoneReader, ids
from test_webapp_followups import FollowUpReader



class ReportTests(EmbeddedTestCase):
    def setUp(self):
        super().setUp()
        from sentra.webapp.app import create_app
        from sentra.webapp.data import WebData
        FollowUpReader.scopes = []
        self.data = WebData({'db': {'user': 'sentra_viewer.test'}}, object(), reader=FollowUpReader)
        self.client = TestClient(create_app(settings(team_emails=('team@example.test',)), data=self.data,
                                            google=self.google), base_url=ORIGIN)

    def page(self, **params):
        response = self.client.get('/p/reports', params=params)
        self.assertEqual(response.status_code, 200)
        return response.text

    def offered(self, text):
        return set(re.findall(r'name="person" value="(p9\d)"', text))

    def download(self, kind, **form):
        text = self.page()
        form.setdefault('csrf', re.search(r'name="csrf" value="([^"]+)"', text).group(1))
        return self.client.post('/p/reports/download', data={**form, 'kind': kind}, headers={'origin': ORIGIN})

    def test_officer_report_offers_and_includes_only_individually_shared_people(self):
        self.sign_in('officer@a.test')
        text = self.page(person=['p91', 'p92', 'p96'])
        self.assertEqual(self.offered(text), {'p91'})
        self.assertIn('<h4>p91</h4>', text)
        self.assertEqual(ids(re.sub(r'name="person" value="p9\d"', '', text)) - {'p91'}, set())
        self.assertIn('<body class="navy">', text)

    def test_team_report_covers_all_organizations_but_not_withdrawn_people(self):
        self.sign_in('team@example.test')
        text = self.page()
        self.assertIn('All organizations (team operator)', text)
        self.assertEqual(self.offered(text), set(EVERYONE) - {'p97'})

    def test_each_preview_section_explains_its_terms_in_plain_words(self):
        from sentra.webapp import reportpage
        self.sign_in('team@example.test')
        text = self.page()
        titles = re.findall(r'<summary>([^<]+)</summary>', text)
        self.assertTrue({'Participation', 'Group summary', 'Individuals'} <= set(titles))
        self.assertTrue(set(titles) - {'More options'} <= set(reportpage.READ))
        self.assertEqual(text.count('<h3>How to read this</h3>'), len(set(titles) - {'More options'}))
        for lines in reportpage.READ.values():
            self.assertNotRegex(' '.join(lines), r'(?i)diagnos[ie]s|disease|patient|clinical')

    def test_demonstration_copy_offers_only_people_who_agreed(self):
        EveryoneReader.consents = consents(demonstration=('p91', 'p92'))
        self.sign_in('team@example.test')
        text = self.page(demo='1')
        self.assertEqual(self.offered(text), {'p91', 'p92'})
        self.assertIn('Demonstration copy.', text)

    def test_markdown_download_is_the_previewed_report(self):
        self.sign_in('officer@a.test')
        response = self.download('md', days='7', person='p91')
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment; filename="sentra-report-org-a-', response.headers['content-disposition'])
        self.assertTrue(response.headers['content-disposition'].endswith('-7d.md"'))
        body = response.content.decode('utf-8')
        self.assertTrue(body.startswith('# Sentra wellness report'))
        self.assertIn('### p91', body)
        self.assertEqual(ids(body), {'p91'})
        preview = self.page(days='7', person='p91')
        headings = re.findall(r'^## (.+)$', body, re.M)
        self.assertEqual(re.findall(r'<summary>([^<]+)</summary>', preview.split('aria-label="Report preview"')[1]),
                         headings)  # every report section is in the preview, collapsible, in the same order

    def test_preview_opens_only_the_first_sections_and_keeps_choices_in_one_card(self):
        self.sign_in('officer@a.test')
        text = self.page(days='7')
        opened = re.findall(r'<details class="nv-section"( open)?>', text)
        self.assertEqual(opened[:2], [' open', ' open'])
        self.assertTrue(all(not flag for flag in opened[2:]))
        maker = text.split('aria-labelledby="choose"')[1].split('</section>')[0]
        for part in ('name="days"', 'name="person"', 'name="demo"', 'value="pdf"', 'value="md"'):
            self.assertIn(part, maker)

    def test_pdf_download_carries_the_same_boundaries(self):
        self.sign_in('officer@a.test')
        response = self.download('pdf', days='7', person=['p91', 'p96'])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['content-type'], 'application/pdf')
        self.assertTrue(response.content.startswith(b'%PDF'))
        self.assertIn(b'p91', response.content)  # pages are uncompressed (reports.pdf)
        self.assertNotIn(b'p96', response.content)

    def test_withdrawal_applies_to_the_next_download(self):
        self.sign_in('officer@a.test')
        token = re.search(r'name="csrf" value="([^"]+)"', self.page()).group(1)
        EveryoneReader.consents = consents({'p91': ('org-a', 'individual', True)})
        body = self.client.post('/p/reports/download', data={'csrf': token, 'kind': 'md', 'days': '7', 'person': 'p91'},
                                headers={'origin': ORIGIN}).content.decode('utf-8')
        self.assertNotIn('p91', body)

    def test_download_needs_the_session_token_and_a_known_format(self):
        self.sign_in('officer@a.test')
        self.assertEqual(self.download('md', csrf='forged').status_code, 403)
        self.assertEqual(self.download('docx').status_code, 404)
