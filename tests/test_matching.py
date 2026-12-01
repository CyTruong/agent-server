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


def test_window_allowed_follows_protocol_4_3():
    """Entries shorter than 12 characters must match the whole title; only longer
    ones may be part of it."""
    allowed = ["Thông báo", "Untitled - Notepad", "Lỗi"]
    assert window_allowed("Thông báo cập nhật Windows", allowed) is None
    assert window_allowed("Lỗi kết nối mạng - Zalo", allowed) is None
    assert window_allowed("Thong bao", allowed) == "Thông báo"
    assert window_allowed("Lỗi", allowed) == "Lỗi"
    assert window_allowed("*Untitled - Notepad", allowed) == "Untitled - Notepad"
    assert window_allowed("Office Agent Workspace - Brave", allowed) is None
    assert window_allowed("Notepad", ["Untitled - Notepad"]) is None


def test_field_box_finds_the_border_and_ignores_text():
    import io

    from PIL import Image, ImageDraw

    from imaging import field_box
    im = Image.new("RGB", (1280, 720), (240, 240, 240))
    d = ImageDraw.Draw(im)
    d.text((100, 352), "Mã số thuế", fill="black")                 # the label, outside
    d.rectangle([300, 340, 900, 380], fill="white", outline=(120, 120, 120))
    d.text((310, 352), "Cong ty TNHH Thuong mai An Phat", fill="black")   # typed text
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=85)
    frame = buf.getvalue()
    assert field_box(frame, 600, 360) == (301, 341, 899, 379)
    assert field_box(frame, 315, 357) == (301, 341, 899, 379)   # on the text itself
    assert field_box(frame, 130, 357) is None                   # the label has no box


def test_value_in_keeps_accents():
    assert value_in("Hà Nội", "Hà Nam\nHà Nội")
    assert not value_in("Tâm", "Tám")
    assert value_in("A11", "A11 - Nhập kinh doanh")
    assert not value_in("A11", None)
