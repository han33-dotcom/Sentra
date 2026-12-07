"""The viewer's pages, in the same order and with the same names as the Streamlit viewer's menu."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Page:
    slug: str
    title: str
    task: int  # the task that copies this page from Streamlit (#212)


PAGES = (
    Page('sites', 'Sites', 264),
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
# The navy app's own pages (#234); every other page is under "Raw data", in the original layout.
MAIN = tuple(BY_SLUG[slug] for slug in ('sites', 'dashboard', 'wellness-board', 'follow-ups', 'reports'))
RAW = tuple(page for page in PAGES if page not in MAIN)
DETAIL = ('reports',)  # main pages listed under Detail in the menu, with Health Data and Raw data
HOME = PAGES[0]  # the Sites overview (#264), then the navy dashboard (#232); Streamlit opened on Daily activity
