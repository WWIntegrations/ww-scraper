"""What is masked by default and what is not: a phone number is told from other numbers by how it is written and by what stands
next to it. Most of the cases are ones that were wrong before 2.0."""
import time

import pytest

from ww_scraper.pii import find_phones, redact_obj, redact_pii


def _cases(text):
    return [case.strip() for line in text.splitlines() for case in line.split("|") if case.strip()]


PHONES = _cases("""
    +48 501 234 567 | +48501234567 | +48 601-234-567 | 0048 601 234 567 | 48 601 234 567
    (+48) 601 234 567 | 601 234 567 | 601-234-567
    601.234.567 | 601–234–567 | 601 234 567 | (22) 123 45 67 | (022) 123-45-67 | (0-22) 123 45 67 | 58 123 45 67 | 58 12 34 567
    01 23 45 67 89 | 01.23.45.67.89 | +33 1 23 45 67 89 | +1 (555) 123-4567 | (555) 123-4567 | 1-800-555-0199 | +1.555.123.4567
    +44 (0)20 7946 0958 | +49 (0) 30 123456 | (01914) 960 000 | 079 123 45 67 | 0475 12 34 56 | 111 222 333 | 123 456 789
    [call us](tel:+48601234567) | Jan Kowalski, 601 234 567, Gdynia | (601 234 567) | call: 601 234 567!
    tel. 601234567 | Tel.: 030 1234567 | telefon: 583012345 | tel:601234567 | phone 555-123-4567
    Mobile: 07911 123456 | kom. 601234567
    ☎ 583012345 | 📞 58 301 23 45 | fax 22 123 45 68 | WhatsApp +48 601 234 567 | **tel.** 601234567 | tel. nr 601234567
    phone number: 5551234567 | Tél. : 0123456789 | Telefon/Fax: 58 3012345 | tel./fax 58 301 23 45""")
# as many digits, and no phone number
OTHERS = _cases("""
    2026-12-24 10:00 | 24.12.2026 10:00 | 24-12-2026 18:30:00 | 2026-12-24T10:00 | 24/12/2026 10:00 | 24.12.2026-31.12.2026
    24.12.2026 - 31.12.2026 | Room 101 24.12.2026 10:00 | 24.12.26 10.00 | 24 12 2026 10:00 | 2026.12.24 10.00 | 12-24-2026 10:00
    2026-12-24 10:00:00 2026-12-25 11:00:00 | od 24.12.2026 do 31.12.2026 10:00 | 2024 2025 2026
    2024-2025-2026 | (2024) 2025-2026
    2019 2020 2021 2022 2023 | Nature (2019) 1234-1240 | 123 456 789 zł | 123 456 789,50 zł | € 123 456 789 | EUR 123.456.789
    1 234 567 890 zł | +12 345 678 zł | 100 000 000 | 1 000 000 000 | +10 000 000 | 200 300 400 mm | 1920 1080 1280 720 px
    NIP 123-456-78-90 | NIP: 123-456-78-90 | NIP PL 123-456-78-90 | REGON 123 456 789 | KRS 0000 123 456 | ISBN 978 83 240 1234
    SKU 100 200 300 | SKU: 100-200-300 | 52.2297 21.0122 | 52.2297, 21.0122 | 192.168.100.200 | 168.100.189.8 | 168.100.189.0/28
    36 38 40 42 44 46 | 116 122 128 134 140 | 28 30 32 34 38 | 32 40 48 56 64 80 96 112
    100 160 250 400 630 1000 | 100 200 300 400
    10.15 11.15 12.15 13.15 14.15 | 12.99 15.99 19.99 | 10.00-18.00 20.00 | 72 65 65 42 53 44 20 54 68 | 4111 1111 1111 1111
    https://a.example/?id=123-456-789 | v10.15.7 | tel. 112 | tel. 19 115""")


@pytest.mark.parametrize("text", PHONES)
def test_a_phone_number_is_masked(text):
    out = redact_pii(text)
    assert "[phone]" in out and sum(ch.isdigit() for ch in out) == 0, out


@pytest.mark.parametrize("text", OTHERS)
def test_a_number_of_something_else_stays(text):
    assert redact_pii(text) == text and redact_pii(f"Text before {text} and after.") == f"Text before {text} and after."


@pytest.mark.parametrize("text, masked", [
    ("24.12.2026 601 234 567", "24.12.2026 [phone]"), ("601 234 567 24.12.2026 10:00", "[phone] 24.12.2026 10:00"),
    ("+48 601 234 567 24.12.2026", "[phone] 24.12.2026"), ("tel. 601234567 24.12.2026", "tel. [phone] 24.12.2026"),
    ("10:00 601 234 567", "10:00 [phone]"), ("Office 8.00-16.00 601 234 567", "Office 8.00-16.00 [phone]"),
    ("tel. 601234567, 602345678 lub 603456789", "tel. [phone], [phone] lub [phone]"),
    ("601 234 567 602 345 678 603 456 789", "[phone] [phone] [phone]"), ("22 123 45 67 22 123 45 68", "[phone] [phone]"),
    ("601 234 567\n602 345 678", "[phone]\n[phone]"), ("2024\n2025\n2026 123", "2024\n2025\n2026 123"),
    ("NIP 123-456-78-90, tel. 58 301 23 45", "NIP 123-456-78-90, tel. [phone]")])
def test_what_stands_next_to_a_phone_number_stays(text, masked):
    assert redact_pii(text) == masked


def test_fields_that_number_things_keep_their_digits():
    item = {"sku": "100 200 300", "gtin": "590 123 412", "mpn": "601-234-567", "vatId": "123-456-78-90",
            "version": "10.12.2026.123", "url": "https://a.example/601-234-567", "startDate": "2027-01-15 18:30",
            "name": "601 234 567", "phones": ["601 234 567"], "price": 601234567,
            "seller": {"sku": "100 200 300", "text": "a@b.pl 601 234 567"}}
    assert redact_obj(item) == {**item, "name": "[phone]", "phones": ["[phone]"],
                                "seller": {"sku": "100 200 300", "text": "[email] [phone]"}}


@pytest.mark.parametrize("piece", ["601 234 567 ", "24.12.2026 ", "24.12.2026 10 ", "https://a/?b=123-456-789&", "tel. ",
                                   "tel 12 ", "36 38 40 42 44 ", "+4 ", "1 ", "12.", "NIP ", "(12) ", "tel. 601234567, "])
def test_phone_numbers_are_found_in_linear_time(piece):
    text = piece * (400_000 // len(piece))
    t0 = time.process_time()
    for _ in find_phones(text):
        pass
    assert time.process_time() - t0 < 4
