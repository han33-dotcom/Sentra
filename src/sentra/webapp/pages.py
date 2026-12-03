"""The viewer's pages, in the same order and with the same names as the Streamlit viewer's menu."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Page:
    slug: str
    title: str
    task: int  # the task that copies this page from Streamlit (#212)


PAGES = (
    Page('dashboard', 'Dashboard', 232),
    Page('daily-activity', 'Daily activity', 216),
    Page('sleep', 'Sleep', 216),
    Page('workouts', 'Workouts', 216),
    Page('data-availability', 'Data availability', 216),
    Page('wellness-board', 'Wellness board', 217),
    Page('reviewer', 'Reviewer', 217),
    Page('organization-overview', 'Organization overview', 218),
    Page('profiles', 'Profiles', 218),
    Page('trends', 'Trends', 218),
    Page('follow-ups', 'Follow-ups', 219),
    Page('reports', 'Reports', 220),
)
BY_SLUG = {page.slug: page for page in PAGES}
HOME = PAGES[0]  # the navy demo dashboard (#232); Streamlit opened on Daily activity
