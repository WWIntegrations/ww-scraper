"""E-mail addresses and phone numbers in text, and the masks that replace them before anything is stored.

A heuristic, on by default. Turning it off is the operator's decision (and their legal basis under GDPR).

A phone number is told from other numbers by how it is written and by what stands next to it: a date
with its time, an amount, a list of years, sizes or prices, a pair of coordinates, a tax number or an
IP address is none, although it has as many digits. Where that cannot be told, it is masked.
"""
from __future__ import annotations

import re
import string

EMAIL_MASK = "[email]"
PHONE_MASK = "[phone]"

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")      # one address
_EMAIL_NAME = frozenset(string.ascii_letters + string.digits + "._%+-")
_EMAIL_HOST = re.compile(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")

_SEP = r"[ \t\u00a0\u2009\u202f\u2010-\u2013.-]"          # what may stand between the groups of a number: never a new line
_IN = _SEP[:-1].replace("[", "[/()") + "]"
_PHONE_RE = re.compile(
    r"(?<![\w/.-])(?<!\d:)(?:"
    r"\+\d(?:" + _IN + r"{0,3}\d){7,14}(?!\d)"                                            # +33 1 23 45 67 89
    r"|\((?!(?:19|20)\d\d\))(?:0-)?\d{2,5}\)" + _SEP + r"{0,2}\d{2,4}(?:" + _SEP + r"\d{2,4}){1,4}"        # (22) 123 45 67
    r"|(?:1-)?\d{2,4}(?:" + _SEP + r"\d{2,4}){2,4}"                                                  # 601 234 567
    r")(?![\w/-]|\.\d)"
)
# said to be one: here the digits may stand in any groups, or in none
_NUMBER = re.compile(r"\(?\+?\(?\d(?:" + _IN + r"{0,3}\d){6,14}(?!\d)")
_CALLED = re.compile(
    r"(?:(?<![^\W_])(?:t[ée]l(?:[ée]phone|[ée]fono|efone|efoon|efon\w{0,3})?|phone|mob|mobile?|móvil|cell|cellulare|handy|kom"
    r"|komórk[aię]|fon|fax|faks|whatsapp|hotline|infolini[aęi])(?![^\W_])\.?(?:\s(?:nr|no|numer|number)\b\.?)?|[☎☏✆📞📱])"
    r"[\s:*_]{0,4}\Z", re.I)
_BEFORE = " \t\r\n\u00a0:*_.☎☏✆📞📱"
_ALSO = re.compile(r"\s{0,2}(?:[,;/|]|\b(?:lub|albo|oraz|or|and|und|oder|i)\b)?\s{0,2}")
_RUN = re.compile(r"\d" + _IN.replace("[", r"[\d") + "{6,}")   # digits and what may stand between them

_DAY, _MONTH, _YEAR = "(?:0?[1-9]|[12][0-9]|3[01])", "(?:0?[1-9]|1[0-2])", "(?:1[6-9]|2[01])[0-9]{2}"
_TIME = r"(?:[01]?[0-9]|2[0-4])[:.][0-5][0-9](?:[:.][0-5][0-9])?"
_DATE = re.compile(
    rf"(?<![\w/.-])(?:(?:{_YEAR}([.-]){_MONTH}\1{_DAY}|{_DAY}([.-]){_MONTH}\2{_YEAR}|{_MONTH}([.-]){_DAY}\3{_YEAR})"
    rf"(?:,?\s{_TIME})?"
    rf"|(?:{_YEAR}\s{_MONTH}\s{_DAY}|{_DAY}\s{_MONTH}\s{_YEAR}|{_DAY}([.-]){_MONTH}\4[0-9]{{2}}),?\s{_TIME})(?![0-9])")
_LONGEST_DATE = 24
_YEARS = re.compile(r"(?:(?:19|20)[0-9]{2}[\s.-])+(?:19|20)[0-9]{2}")
_DECIMALS = re.compile(r"\d{1,4}\.\d{2,4}(?:\s\d{1,4}\.\d{2,4})+(?:\s\d{1,4})?")       # prices, times or coordinates in a row
_IPV4_RE = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")
_SIGNED = re.compile(r"\+(?:\d{4}-\d{5}|\d{6}-\d{7}|\d+\.\d{1,2})")               # +5421-01838 is a place on the map
_UNIT = re.compile(r"(?:[.,]\d{1,2})?\s?(?:zł|zl|pln|eur|usd|gbp|chf|czk|sek|nok|dkk|huf|uah|kč|mln|mld|million|billion"
                   r"|[cmk]?m[²³]|[cm]m|km|kg|szt|pcs|px|ha|kwh|mwh|[€$£¥₴%])(?![^\W\d_])", re.I)
_CURRENCY = re.compile(r"(?:[€$£¥₴]|(?<![^\W_])(?:pln|eur|usd|gbp|chf|czk))\s?\Z", re.I)
# numbers a firm publishes, and numbers of things
_OTHER = re.compile(r"(?<![^\W_])(?:nip|regon|krs|vat|ust|siren|isbn|issn|ean|gtin|upc|sku|mpn)"
                    r"(?:[\s.:#-]|id|nr|no|pl){0,8}\Z", re.I)
_LINK = re.compile(r"[\s()<>\"']")
_ROW = re.compile(r"\d+(?:" + _SEP + r"\d+){3,12}")
# how long the groups are, where several phone numbers follow each other
_SHAPES = {(3, 3, 3), (2, 3, 2, 2), (3, 2, 2, 2), (3, 3, 2, 2), (3, 3, 4), (3, 4, 4), (4, 3, 3), (2, 3, 3, 3), (4, 2, 2, 2)}


def _digits(text: str) -> int:
    return sum(ch.isdigit() for ch in text)


def _is_amount(text: str, start: int, end: int) -> bool:
    return bool(_UNIT.match(text, end) or _CURRENCY.search(text, max(0, start - 5), start))


def _is_other_number(text: str, start: int, end: int) -> bool:
    """Digits that are written like a phone number, but are a number of something."""
    number = text[start:end]
    if _is_amount(text, start, end):
        return True
    if number[0] in "+(":
        return bool(_SIGNED.fullmatch(number))
    if _IPV4_RE.fullmatch(number) or _YEARS.fullmatch(number) or _DECIMALS.fullmatch(number) \
            or _OTHER.search(text, max(0, start - 16), start):
        return True
    link = text.rfind("://", max(0, start - 300), start)
    return (number.startswith("000") or number.endswith(("000 000", "000.000"))
            or link != -1 and not _LINK.search(text[link:start]))


def _of_a_row(groups: list) -> int:
    """Four or more numbers one after the other: how many of them make one phone number. None do, where they are
    sizes, steps or a line of a table."""
    steps = {int(b) - int(a) for a, b in zip(groups, groups[1:])}
    if groups[0][0] != "0" and (len(steps) == 1 or len(groups) > 4 and min(steps) > 0):
        return 0                                                # 36 38 40 42 44
    shape = tuple(len(g) for g in groups)
    if len(shape) < 6 or groups[0][0] == "0" != groups[0][1] and shape[:5] == (2,) * 5:
        return min(len(shape), 5)
    return next((n for n in (3, 4) if shape[:n] in _SHAPES), 0)


def _phones_between(text: str, at: int, end: int):
    while m := _PHONE_RE.search(text, at, end):
        start, at = m.span()
        date = _DATE.search(text, start, at + _LONGEST_DATE)
        if date and date.start() < at:                          # what stands before it may be a phone number all the same
            at = date.end()
            m = _PHONE_RE.match(text, start, date.start())
            if m is None:
                continue
        elif row := _ROW.match(text, start, end):               # never one that begins with a plus or a bracket
            groups = re.split(r"\D", row[0])
            size = _of_a_row(groups)
            if not size:
                at = row.end()
                continue
            if size < len(groups) and len(groups) > 5:
                m = re.compile(r"\d+(?:\D\d+){%d}" % (size - 1)).match(text, start)
                at = m.end()
        if (9 if re.search(r"\D", m[0][1:]) else 8) <= _digits(m[0]) <= 15 and not _is_other_number(text, *m.span()):
            yield m.span()


def find_phones(text: str):
    """(start, end) of every phone number in the text."""
    called = -1                                                 # where the last one ended that was said to be one
    for run in _RUN.finditer(text):
        start, end = run.span()
        while start and text[start - 1] in "+(" and run.start() - start < 2:
            start -= 1
        while text[start - 1:start] in _BEFORE and _CALLED.search(text, max(0, start - 40), start) \
                or 0 < called <= start < called + 9 and _ALSO.fullmatch(text, called, start):
            m = _NUMBER.match(text, start)
            date = _DATE.search(text, start, m.end() + _LONGEST_DATE) if m else None
            if date and date.start() < m.end():
                m = _NUMBER.match(text, start, date.start())
            if m is None or _is_amount(text, *m.span()):
                break
            yield m.span()
            start = called = m.end()
            while start < end and text[start] in " \t":
                start += 1
        if start < run.start() or not run[0].isdigit():
            yield from _phones_between(text, start, min(len(text), end + 2))


def find_addresses(text: str):
    """(start, end) of every e-mail address, going from "@" to "@". _EMAIL_RE finds the same in a
    page, but tries again at every letter of a long word: a megabyte of letters took it hours."""
    done, at = 0, text.find("@")
    while at != -1:
        start = at
        while start > done and text[start - 1] in _EMAIL_NAME:
            start -= 1
        host = _EMAIL_HOST.match(text, at + 1) if start < at else None
        if host:
            done = host.end()
            yield start, done
        at = text.find("@", max(at + 1, done))


def _masked(text: str, spans, mask: str) -> str:
    parts, done = [], 0
    for start, end in spans:
        parts += (text[done:start], mask)
        done = end
    return "".join(parts) + text[done:] if parts else text


def redact_pii(text, phones: bool = True):
    """Replace e-mail addresses (and, unless phones=False, phone numbers) in text."""
    if not isinstance(text, str) or not text:
        return text
    text = _masked(text, find_addresses(text), EMAIL_MASK)
    return _masked(text, find_phones(text), PHONE_MASK) if phones else text


# fields that hold addresses of pages or numbers of things
_NO_PHONES = re.compile(r"(?:ur[il]s?|href|src|canonical|link|location|sku|gtin\d*|mpn|isbn|version|(?:vat|tax|osm)_?id"
                        r"|nip|regon|krs)$", re.I)


def redact_obj(obj, _key: str = ""):
    """Recursively redact strings in dicts/lists. Fields and values that are addresses of pages, and fields
    that number things, keep their digits (only e-mails are masked there)."""
    if isinstance(obj, str):
        plain = _NO_PHONES.search(_key or "") or obj.startswith(("http://", "https://"))
        return redact_pii(obj, phones=not plain)
    if isinstance(obj, dict):
        return {k: redact_obj(v, str(k)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact_obj(v, _key) for v in obj]
    return obj
