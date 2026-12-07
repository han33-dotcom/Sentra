"""Display names for participant codes (user request, 2026-12-07): pages show p1 to p10, not the stored codes.

Display only. Stored data, the database, collection, form values, links, downloads and page scripts keep the
real codes; only the visible text of HTML pages is renamed, after the page is rendered. The list comes from
SENTRA_WEB_DISPLAY_NAMES ("p01=p1,p02=p2,..."); without it the stored codes are shown as before.
"""
import re

TAG = re.compile(r'(<script\b.*?</script>|<style\b.*?</style>|<[^>]*>)', re.S | re.I)
NAME = re.compile(r'^[A-Za-z0-9_-]{1,40}$')
SHOWN_ATTRIBUTE = re.compile(r'''(\s(?:title|aria-label|alt)=)("[^"]*"|'[^']*')''', re.I)  # read by people


def parse(text):
    """'p01=p1,p02=p2' -> {'p01': 'p1', 'p02': 'p2'}; raises ValueError on a malformed or ambiguous list."""
    pairs = {}
    for item in (text or '').split(','):
        if not item.strip():
            continue
        code, _, shown = (part.strip() for part in item.partition('='))
        if not NAME.match(code) or not NAME.match(shown) or code in pairs:
            raise ValueError
        pairs[code] = shown
    # Two codes with one name, or a name that is another person's stored code, would mislead.
    if len(set(pairs.values())) != len(pairs) or any(v in pairs and v != code for code, v in pairs.items()):
        raise ValueError
    return pairs


def renamer(pairs):
    """A function renaming codes in an HTML page's visible text and tooltips, or None with nothing to rename."""
    if not pairs:
        return None
    codes = '|'.join(sorted(map(re.escape, pairs), key=len, reverse=True))
    word = re.compile(rf'(?<![\w-])({codes})(?![\w-])')  # whole codes only: p100-night-... ids stay as they are

    def shown(code):
        return pairs.get(code, code)

    def text(value):
        return word.sub(lambda m: pairs[m.group(1)], value)

    def tag(part):  # tooltips and labels are read by people; values, links and ids are not touched
        if part[:7].lower() == '<script' or part[:6].lower() == '<style':
            return part
        return SHOWN_ATTRIBUTE.sub(lambda m: m.group(1) + text(m.group(2)), part)

    def rename(html):
        parts = TAG.split(html)
        return ''.join(tag(part) if i % 2 else text(part) for i, part in enumerate(parts))
    rename.shown = shown
    return rename
