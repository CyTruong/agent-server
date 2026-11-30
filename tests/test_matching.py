import unicodedata

import pytest

from matching import loosely_contains, name_match, value_in, window_allowed


@pytest.mark.parametrize("name,text,expected", [
    ("Trường", "Trường", "exact"),
    ("trường", "TRƯỜNG", "exact"),
    ("Trường", "Phạm Nhật Trường", "suffix"),
    ("Trường", "Trường Đại học ABC", "partial"),
    ("Hải", "Hai", "accent"),
    ("Tâm", "Tám", "accent"),
    ("Trường", "Tường", "fuzzy"),
    ("Trường", "Bình", "none"),
])
def test_name_match(name, text, expected):
    assert name_match(name, text) == expected


def test_name_match_accepts_decomposed_text():
    assert name_match("Trường", unicodedata.normalize("NFD", "Trường")) == "exact"


@pytest.mark.parametrize("expected,text,ok", [
    ("Tên người nhập khẩu", "Tên người nhập khẩu:", True),
    ("Tên người nhập khẩu", "Ten nguoi nhap khau", True),          # accents misread
    ("Tên người nhập khẩu", "Tên ngưòi nhập khấu", True),
    ("Tên người nhập khẩu", "Tên ngươi nhâp khâu\nMã số thuế", True),
    ("Mã số thuế", "Tên người nhập khẩu", False),
    ("Ghi", "", False),
    ("", "bất kỳ", False),
])
def test_loosely_contains(expected, text, ok):
    assert loosely_contains(expected, text) is ok


def test_window_allowed():
    allowed = ["Tờ khai nhập khẩu", "Thông báo"]
    assert window_allowed("Tờ khai nhập khẩu - ECUS5 VNACCS", allowed) == "Tờ khai nhập khẩu"
    assert window_allowed("To khai nhap khau", allowed) == "Tờ khai nhập khẩu"
    assert window_allowed("Thông báo", allowed) == "Thông báo"
    assert window_allowed("Zalo", allowed) is None
    assert window_allowed(None, allowed) is None
    assert window_allowed("Tờ khai nhập khẩu", []) is None


def test_value_in_keeps_accents():
    assert value_in("Hà Nội", "Hà Nam\nHà Nội")
    assert not value_in("Tâm", "Tám")
    assert value_in("A11", "A11 - Nhập kinh doanh")
    assert not value_in("A11", None)
