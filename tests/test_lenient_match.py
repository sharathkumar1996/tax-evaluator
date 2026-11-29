"""Lenient marking of names, descriptions and dates; '*' and 'A | B' in the key; name/SSN boxes never unexpected."""
import datetime as dt

from grader_core import _identity_line, _match


def test_descriptions_with_extra_or_fewer_words_match():
    assert _match("Ether 1.5 ETH", "1.5 ETH", 0)
    assert _match("1.5 ETH (Ether)", "1.5 ETH", 0)
    assert _match("Software subscription", "Video editing software subscription", 0)
    assert _match("Video editing software subscription", "Software subscription", 0)
    assert _match("kevin m. brooks", "Kevin M Brooks", 0)
    assert _match("Kevin Brooks", "Kevin M Brooks", 0)


def test_different_text_still_wrong():
    assert not _match("Hardware", "Software subscription", 0)
    assert not _match("Kevin", "Kevin M Brooks", 0)        # one word is not enough when the student wrote less
    assert not _match("Bitcoin 1.5 BTC", "1.5 ETH", 0)


def test_dates_in_any_common_format():
    assert _match("3/2/2023", "03/02/2023", 0)
    assert _match("03-02-23", "03/02/2023", 0)
    assert _match("03/02/2023", dt.datetime(2023, 3, 2), 0)
    assert not _match("02/03/2023", "03/02/2023", 0)


def test_any_value_and_alternatives():
    assert _match("", "*", 0) and _match("512100", "*", 0) and _match("Unchecked", "ANY", 0)
    assert _match("512100", "512100 | 512191", 0) and _match("512191", "512100 | 512191", 0)
    assert not _match("541430", "512100 | 512191", 0)


def test_numbers_ssn_yes_no_unchanged():
    assert _match("2,201", 2200, 1) and not _match("2,202", 2200, 1)
    assert _match("427613058", "427-61-3058", 0) and not _match("427613059", "427-61-3058", 0)
    assert not _match("No", "Yes", 0) and not _match("Unchecked", "Yes", 0)
    assert _match("", "", 0) and not _match("3415 Elm Hollow Dr", "", 0)


def test_name_and_ssn_boxes_are_identity_lines():
    for ln in ("name", "ssn", "name (page 2)", "ssn (page 2)"):
        assert _identity_line(ln)
    assert not _identity_line("1a") and not _identity_line("e")


def test_numbers_are_never_lenient():
    assert not _match("2200 gain", 2200, 1)
    assert not _match("512100 video editing", "512100", 0)
    assert not _match("approx 17,300", 17300, 1)
    assert not _match("", 2200, 1) and not _match("2,202", 2200, 1)
    assert _match("$2,200", 2200, 0) and _match("2200.00", "2200", 0)
    assert not _match("75205", "75204", 0)
    assert not _match("2.5 ETH", "1.5 ETH", 0)         # a number inside a description must still be right
