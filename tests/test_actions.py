"""The eight skills against a fake PC and fake models."""
import asyncio

import pytest

from executor.actions import Actions, exe_name, parse_combo
from executor.device import Device
from executor.protocol import parse_thao_tac
from executor.window import parse_dialog
from fakes import FakeModels, FakePC, op, tars_count

ALLOWED = ["Tờ khai nhập khẩu", "Thông báo"]


@pytest.fixture
def env(monkeypatch):
    pc = FakePC()
    models = FakeModels().install(monkeypatch)
    return pc, models, Actions(Device(pc))


def run(actions, msg, allowed=ALLOWED):
    return asyncio.run(actions.run(parse_thao_tac(msg), allowed))


# --- nhap ---------------------------------------------------------------------

def test_nhap_clicks_types_and_reads_back(env):
    pc, models, actions = env
    models.field = "Công ty TNHH Thương mại An Phát"
    out = run(actions, op("nhap", gia_tri="Công ty TNHH Thương mại An Phát"))
    assert out.trang_thai == "ok"
    # Every input is the device's (BLE HID): click, Ctrl+A, then the text typed key by
    # key (the device turns Vietnamese into Telex/VNI keys). No clipboard.
    assert pc.inputs() == [("click", {"x": 960, "y": 540, "button": 1}),   # 640,360 on 1280x720
                           ("hotkey", {"combo": "ctrl+a"}),
                           ("type", {"text": "Công ty TNHH Thương mại An Phát"})]
    assert not any(t.startswith("clip") for t, _ in pc.calls)
    assert pc.typed() == "Công ty TNHH Thương mại An Phát"
    assert out.doc_lai == "Công ty TNHH Thương mại An Phát"
    assert out.do_tin_cay == 0.9 and out.toa_do == {"x": 960, "y": 540}
    assert out.cua_so == "Tờ khai nhập khẩu"
    assert out.frame_before and out.frame_after and out.hop_thoai == []
    assert actions.d.touched


def test_long_value_is_typed_in_chunks_cut_between_words(env):
    """A Vietnamese word's tone key is typed at its end: a chunk never cuts a word."""
    pc, models, actions = env
    value = "Địa chỉ: số 12, đường Nguyễn Thị Minh Khai, phường Đa Kao, quận 1, TP. Hồ Chí Minh"
    run(actions, op("nhap", gia_tri=value))
    chunks = [a["text"] for t, a in pc.calls if t == "type"]
    assert len(chunks) > 1 and all(len(c.encode()) <= 60 for c in chunks)
    assert all(c.endswith(" ") for c in chunks[:-1])          # each ends after a word
    assert pc.typed() == value


def test_split_for_type():
    from typing_input import split_for_type
    assert split_for_type("") == [""]
    assert split_for_type("Xin chao") == ["Xin chao"]
    long_word = "Nghiêng" * 12                                  # one word over 60 bytes
    parts = split_for_type("a " + long_word + " b")
    assert "".join(parts) == "a " + long_word + " b"
    assert all(len(x.encode()) <= 60 for x in parts)
    text = "  hai  dấu cách  "                                    # spaces kept exactly
    assert "".join(split_for_type(text, 8)) == text


def test_text_the_device_cannot_type_is_khong_ho_tro(env):
    """The device's typing mode (its web page) cannot type it, e.g. Vietnamese with
    mode 'ascii': it refuses the chunk -> khong_ho_tro, the reason passed on."""
    pc, models, actions = env
    pc.refuse["type"] = "cannot type (ascii): Vietnamese letters need typing mode telex or vni"
    out = run(actions, op("nhap", gia_tri="Công ty"))
    assert out.trang_thai == "khong_ho_tro" and out.loi["ma"] == "bang_ma"
    assert "telex or vni" in out.loi["mo_ta"] and pc.typed() == ""


def test_a_device_error_while_typing_stays_loi_thiet_bi(env):
    pc, models, actions = env
    pc.refuse["type"] = "HID queue full"
    out = run(actions, op("nhap", gia_tri="x"))
    assert out.trang_thai == "loi_thiet_bi"


def test_empty_value_clears_the_field(env):
    pc, models, actions = env
    models.field = "(trống)"
    out = run(actions, op("nhap", gia_tri=""))
    assert ("key", {"name": "delete"}) in pc.inputs() and pc.typed() == ""
    assert out.doc_lai == ""


def test_after_typing_tab_is_pressed(env):
    pc, models, actions = env
    run(actions, op("nhap", gia_tri="x", tuy_chon={"sau_khi_nhap": "tab"}))
    assert pc.inputs()[-1] == ("key", {"name": "tab"})


def test_hint_whose_label_reads_back_skips_ui_tars(env):
    pc, models, actions = env
    msg = op("nhap", gia_tri="x")
    msg["dich"]["goi_y"] = {"x": 812, "y": 344}
    out = run(actions, msg)
    assert tars_count(models) == 0
    assert pc.inputs()[0][1] == {"x": 812, "y": 344, "button": 1}
    assert out.toa_do == {"x": 812, "y": 344}


def test_spot_without_the_label_is_not_touched(env):
    pc, models, actions = env
    models.label = "Mã số thuế"
    out = run(actions, op("nhap", gia_tri="x"))
    assert out.trang_thai == "khong_thay" and out.loi["ma"] == "nhan_khong_khop"
    assert pc.inputs() == [] and not actions.d.touched


def test_ui_tars_finding_nothing_is_khong_thay(env):
    pc, models, actions = env
    models.points = []
    out = run(actions, op("nhap", gia_tri="x"))
    assert out.trang_thai == "khong_thay" and pc.inputs() == []


def test_multiline_value_is_refused_before_touching(env):
    pc, models, actions = env
    out = run(actions, op("nhap", gia_tri="dòng 1\ndòng 2"))
    assert out.trang_thai == "khong_lam_duoc" and pc.calls == []


def test_other_code_page_is_not_supported(env):
    pc, models, actions = env
    out = run(actions, op("nhap", gia_tri="x", tuy_chon={"bang_ma": "tcvn3"}))
    assert out.trang_thai == "khong_ho_tro" and pc.calls == []


# --- the window in front --------------------------------------------------------

def test_wrong_window_touches_nothing(env):
    pc, models, actions = env
    models.title = "Zalo"
    out = run(actions, op("nhap", gia_tri="x"))
    assert out.trang_thai == "cua_so_sai" and out.cua_so == "Zalo"
    assert pc.inputs() == [] and not actions.d.touched


def test_title_is_read_off_the_screenshot_only(env):
    """No UI Automation: the window title comes from the model reading the screenshot."""
    pc, models, actions = env
    models.title = "To khai nhap khau - Phan mem HQ"
    out = run(actions, op("nhap", gia_tri="x"))
    assert out.trang_thai == "ok" and out.cua_so.startswith("To khai")
    assert not any(tool == "uia" for tool, _ in pc.calls)


# --- bam / phim -------------------------------------------------------------------

def test_button_press_lists_the_new_dialog_and_does_not_close_it(env):
    pc, models, actions = env
    models.label = "Ghi"

    def dialog_opens(tool, args):
        pc.dialog = True
        models.title = "Thông báo"           # the model reads a small window in front
        models.win_box = [250, 250, 750, 750]
    pc.on_input = dialog_opens
    models.dialog_body = '{"noi_dung": "Ghi thành công", "nut": ["OK"]}'
    out = run(actions, op("bam", dich={"mo_ta": "nút Ghi", "nhan": "Ghi"}))
    assert out.trang_thai == "ok" and out.doc_lai is None
    assert [c[0] for c in pc.inputs()] == ["click"]
    assert out.hop_thoai == [{"tieu_de": "Thông báo", "noi_dung": "Ghi thành công", "nut": ["OK"]}]
    assert out.cua_so == "Thông báo"


def test_double_click_is_not_supported(env):
    pc, models, actions = env
    out = run(actions, op("bam", dich={"mo_ta": "dòng 1"}, tuy_chon={"kieu_bam": "doi"}))
    assert out.trang_thai == "khong_ho_tro" and pc.calls == []


def test_right_click(env):
    pc, models, actions = env
    run(actions, op("bam", dich={"mo_ta": "dòng 1"}, tuy_chon={"kieu_bam": "phai"}))
    assert pc.inputs()[0][1]["button"] == 2


@pytest.mark.parametrize("combo,expected", [
    ("ctrl+s", ("hotkey", {"combo": "ctrl+s"})),
    ("enter", ("key", {"name": "enter"})),
    ("F5", ("hotkey", {"combo": "f5"})),
    ("alt+n", ("hotkey", {"combo": "alt+n"})),
    ("win+r", None),
    ("win", None),
    ("ctrl+alt+del", None),
    ("ctrl+alt+delete", None),
    ("ctrl+pageup", None),
    ("hyper+x", None),
])
def test_parse_combo(combo, expected):
    assert parse_combo(combo) == expected


def test_forbidden_key_is_refused(env):
    pc, models, actions = env
    out = run(actions, op("phim", dich={}, gia_tri="win+r"))
    assert out.trang_thai == "khong_ho_tro" and pc.calls == []


def test_key_goes_to_the_window_in_front(env):
    pc, models, actions = env
    out = run(actions, op("phim", dich={}, gia_tri="ctrl+s"))
    assert out.trang_thai == "ok" and pc.inputs() == [("hotkey", {"combo": "ctrl+s"})]


# --- tick ---------------------------------------------------------------------------

def test_tick_already_right_is_not_clicked(env):
    pc, models, actions = env
    models.ticks = ["CO"]
    out = run(actions, op("tick", dich={"mo_ta": "ô Đồng ý"}, gia_tri=True))
    assert out.trang_thai == "ok" and out.doc_lai is True
    assert pc.inputs() == [] and not actions.d.touched


def test_tick_is_clicked_and_read_again(env):
    pc, models, actions = env
    models.ticks = ["KHONG", "Có."]
    out = run(actions, op("tick", dich={"mo_ta": "ô Đồng ý"}, gia_tri=True))
    assert [c[0] for c in pc.inputs()] == ["click"] and out.doc_lai is True


def test_unreadable_tick_is_not_clicked(env):
    pc, models, actions = env
    models.ticks = ["KHONG_RO"]
    out = run(actions, op("tick", dich={"mo_ta": "ô Đồng ý"}, gia_tri=True))
    assert out.trang_thai == "khong_lam_duoc" and pc.inputs() == []


# --- chon ---------------------------------------------------------------------------

def test_pick_from_an_open_list(env):
    pc, models, actions = env
    models.label = "Loại hình\nA11 - Nhập kinh doanh"
    models.points = [(640, 360), (640, 420)]
    models.field = "A11 - Nhập kinh doanh"
    msg = op("chon", dich={"mo_ta": "ô chọn Loại hình", "nhan": "Loại hình"},
             gia_tri="A11 - Nhập kinh doanh")
    out = run(actions, msg)
    assert out.trang_thai == "ok"
    assert [a for t, a in pc.inputs()] == [{"x": 960, "y": 540, "button": 1},
                                          {"x": 960, "y": 630, "button": 1}]
    assert out.doc_lai == "A11 - Nhập kinh doanh"


def test_missing_item_closes_the_list(env, monkeypatch):
    import executor.actions as a
    monkeypatch.setattr(a, "LIST_SCROLLS", 1)
    pc, models, actions = env
    models.label = "Loại hình\nB13 - Xuất kinh doanh"
    msg = op("chon", dich={"mo_ta": "ô chọn Loại hình", "nhan": "Loại hình"},
             gia_tri="A11 - Nhập kinh doanh")
    out = run(actions, msg)
    assert out.trang_thai == "khong_lam_duoc" and out.loi["ma"] == "khong_co_muc"
    assert pc.inputs()[-1] == ("key", {"name": "esc"})
    assert ("scroll", {"amount": -3}) in pc.inputs()
    assert actions.d.touched


# --- doc / cho / chup -----------------------------------------------------------------

def test_read_touches_nothing(env):
    pc, models, actions = env
    models.label = "Mã số thuế"
    models.field = "0312345678"
    out = run(actions, op("doc", dich={"mo_ta": "ô Mã số thuế", "nhan": "Mã số thuế"}))
    assert out.doc_lai == "0312345678" and pc.inputs() == [] and out.hop_thoai == []


def test_wait_until_seen(env):
    pc, models, actions = env
    models.waits = ["KHONG", "CÓ\nGhi thành công"]
    out = run(actions, op("cho", dich={"mo_ta": "hộp thoại Thông báo"}))
    assert out.trang_thai == "ok" and out.doc_lai == "Ghi thành công"


def test_wait_times_out(env):
    pc, models, actions = env
    out = run(actions, op("cho", dich={"mo_ta": "hộp thoại Thông báo"}, het_han_s=1))
    assert out.trang_thai == "het_gio" and pc.inputs() == []


def test_screenshot_only(env):
    pc, models, actions = env
    models.title = "Zalo"                  # chup works on any window
    out = run(actions, op("chup", dich={}))
    assert out.trang_thai == "ok" and out.frame_after and out.frame_before is None
    assert pc.inputs() == []


def test_no_screenshots_kept_when_asked(env):
    pc, models, actions = env
    out = run(actions, op("nhap", gia_tri="x", chup="khong"))
    assert out.frame_before is None and out.frame_after is None


# --- failures ---------------------------------------------------------------------------

def test_device_timeout_on_click_counts_as_touched(env):
    pc, models, actions = env
    pc.fail["click"] = asyncio.TimeoutError()
    out = run(actions, op("bam", dich={"mo_ta": "nút Ghi"}))
    assert out.trang_thai == "loi_thiet_bi" and actions.d.touched
    assert [c[0] for c in pc.calls].count("click") == 1     # never repeated


def test_screenshot_failure_is_a_device_error(env):
    pc, models, actions = env
    pc.fail["screenshot"] = RuntimeError("relay not connected")
    out = run(actions, op("doc", dich={"mo_ta": "ô"}))
    assert out.trang_thai == "loi_thiet_bi" and not actions.d.touched


def test_unknown_skill(env):
    pc, models, actions = env
    out = run(actions, op("keo_tha", dich={"mo_ta": "x"}))
    assert out.trang_thai == "khong_ho_tro" and pc.calls == []


def test_parse_dialog_is_defensive():
    assert parse_dialog('```json\n{"noi_dung": "Sai", "nut": "OK"}\n```', "Lỗi") == {
        "tieu_de": "Lỗi", "noi_dung": "Sai", "nut": []}
    assert parse_dialog("Mã số thuế không hợp lệ", "Lỗi")["noi_dung"] == "Mã số thuế không hợp lệ"
    assert parse_dialog(None, "Lỗi") == {"tieu_de": "Lỗi", "noi_dung": "", "nut": []}


def test_blank_title_from_the_model_is_not_allowed(env):
    pc, models, actions = env
    models.title = "   \n  "
    out = run(actions, op("nhap", gia_tri="x"))
    assert out.trang_thai == "cua_so_sai" and out.cua_so is None and pc.inputs() == []


def test_typing_alone_does_not_trigger_the_dialog_check(env):
    """nhap without Tab/Enter changes only its own field: no extra model call."""
    pc, models, actions = env
    pc.on_input = lambda tool, args: None
    out = run(actions, op("nhap", gia_tri="x"))
    assert out.trang_thai == "ok" and out.hop_thoai == []
    assert not any(p.startswith("Ảnh là một hộp thoại") for _, p in models.calls)


# --- report 2026-12-01 §2: never type into the wrong window ---------------------------

NOTEPAD = ["Untitled - Notepad", "Không có tiêu đề - Notepad"]
NHAP_NOTEPAD = dict(dich={"mo_ta": "vùng soạn thảo văn bản của Notepad"}, gia_tri="Xin chao")


def test_the_incident_browser_in_front_touches_nothing(env):
    """2026-12-01: a browser in front, Notepad asked for -> cua_so_sai, nothing
    clicked, nothing selected, nothing pasted."""
    pc, models, actions = env
    models.title, models.app = "Momo - Khung hình nhận được", "Brave"
    out = run(actions, op("nhap", **NHAP_NOTEPAD), NOTEPAD)
    assert out.trang_thai == "cua_so_sai" and pc.inputs() == [] and not actions.d.touched
    assert out.cua_so == "Momo - Khung hình nhận được - Brave"


def test_notepad_tab_title_counts_as_the_windows_title(env):
    """Windows 11 Notepad shows only its tab ("Untitled"); with the application the
    model names, that is Windows' title "Untitled - Notepad"."""
    pc, models, actions = env
    models.title, models.app, models.kind = "Untitled", "Notepad", "document_area"
    out = run(actions, op("nhap", **NHAP_NOTEPAD), NOTEPAD)
    assert out.trang_thai == "ok" and out.cua_so == "Untitled - Notepad"


def test_window_switched_while_locating_stops_before_the_click(env, monkeypatch):
    """The 2026-12-01 failure: allowed when looked at, then another window came to the
    front during the seconds of pointing. The guard looks again right before the click."""
    import executor.actions as a
    monkeypatch.setattr(a, "GUARD_MAX_AGE", 0)
    pc, models, actions = env
    models.windows = [("Tờ khai nhập khẩu", [0, 0, 1000, 1000])]   # the first look only

    real_ground = actions.d.ground

    async def ground_then_switch(*args, **kw):
        point = await real_ground(*args, **kw)
        pc.dialog = True                                   # the screen changes...
        models.title = "Office Agent Workspace - Brave"    # ...to another window
        return point
    actions.d.ground = ground_then_switch
    out = run(actions, op("nhap", gia_tri="x"))
    assert out.trang_thai == "cua_so_sai" and "ngay trước lệnh click" in out.loi["mo_ta"]
    assert pc.inputs() == [] and not actions.d.touched
    assert out.cua_so == "Office Agent Workspace - Brave"


def test_guard_needs_no_model_call_when_the_screen_did_not_change(env, monkeypatch):
    import executor.actions as a
    monkeypatch.setattr(a, "GUARD_MAX_AGE", 0)
    pc, models, actions = env
    out = run(actions, op("nhap", gia_tri="x"))
    assert out.trang_thai == "ok"
    from executor.window import WINDOW_PROMPT
    looks = sum(1 for _, p in models.calls if p == WINDOW_PROMPT[:40])
    assert looks == 1                       # only the first look: later screens were the same
    assert sum(1 for t, _ in pc.calls if t == "screenshot") >= 4   # but each input looked


def test_point_outside_the_allowed_window_is_not_clicked(env):
    """Report §2.2: Notepad on the left half, the model points to the right half."""
    pc, models, actions = env
    models.win_box = [0, 0, 500, 1000]       # window = left half of the screen
    models.points = [(1000, 360)]            # 1500 px on the 1920 screen: outside
    out = run(actions, op("bam", dich={"mo_ta": "nút Ghi"}))
    assert out.trang_thai == "khong_thay" and out.loi["ma"] == "ngoai_cua_so"
    assert pc.inputs() == [] and not actions.d.touched


def test_text_is_not_typed_where_text_does_not_go(env):
    """Report §2.3: the spot looks like a web page's text / a button -> no Ctrl+A."""
    pc, models, actions = env
    models.kind = "label"
    out = run(actions, op("nhap", gia_tri="x"))
    assert out.trang_thai == "khong_thay" and out.loi["ma"] == "khong_phai_o_nhap"
    assert pc.inputs() == [] and not actions.d.touched


def test_unknown_kind_is_not_typed_into(env):
    pc, models, actions = env
    models.kind = ""
    out = run(actions, op("nhap", gia_tri="x"))
    assert out.trang_thai == "khong_thay" and pc.inputs() == []


# --- §4: only a new window counts as a dialog ---------------------------------------------

def test_change_inside_the_same_window_is_not_a_dialog(env):
    """A web page list / red text changing under the same window: hop_thoai stays
    empty (2026-12-01: five rows of a page reported as dialogs)."""
    pc, models, actions = env
    models.label = "Ghi"
    pc.on_input = lambda tool, args: setattr(pc, "dialog", True)   # the screen changes
    out = run(actions, op("bam", dich={"mo_ta": "nút Ghi", "nhan": "Ghi"}))
    assert out.trang_thai == "ok" and out.hop_thoai == []
    assert out.cua_so == "Tờ khai nhập khẩu"


def test_title_change_of_the_same_window_is_not_a_dialog(env):
    """Windows 11 Notepad names its tab after the first line once text is typed."""
    pc, models, actions = env
    models.title, models.app, models.kind = "Untitled", "Notepad", "document_area"

    def typed(tool, args):
        if tool == "type":
            pc.dialog = True
            models.title = "Xin chao"
    pc.on_input = typed
    out = run(actions, op("nhap", **NHAP_NOTEPAD), NOTEPAD)
    assert out.trang_thai == "ok" and out.hop_thoai == []
    assert out.cua_so == "Xin chao - Notepad"


# --- §5: read back inside the field ---------------------------------------------------------

def test_editing_area_is_read_from_the_point_down(env):
    """No border to find (Windows 11 Notepad): the area is read from the point to the
    right and down, with the document prompt."""
    import executor.actions as a
    pc, models, actions = env
    models.kind, models.field = "document_area", "Xin chao"
    out = run(actions, op("nhap", dich={"mo_ta": "vùng soạn thảo"}, gia_tri="Xin chao"))
    assert out.doc_lai == "Xin chao"
    assert any(p == a.DOC_TEXT_PROMPT[:40] for _, p in models.calls)


def test_bordered_field_is_read_inside_its_box(env):
    """A field with border lines: only its inside is captured and read."""
    import io

    from PIL import Image, ImageDraw
    pc, models, actions = env
    im = Image.new("RGB", (1280, 720), (240, 240, 240))
    ImageDraw.Draw(im).rectangle([400, 340, 900, 380], fill="white", outline=(90, 90, 90))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=90)
    form = buf.getvalue()
    pc.frame_for = lambda region: form                        # every full screenshot
    models.field = "0312345678"
    out = run(actions, op("nhap", gia_tri="0312345678"))
    assert out.doc_lai == "0312345678"
    regions = [a["region"] for t, a in pc.calls if t == "screenshot" and a.get("region")]
    x, y, w, h = regions[-1]                  # the read-back capture: the field's inside
    assert 600 <= x <= 606 and 510 <= y <= 516 and 740 <= w <= 750 and 50 <= h <= 60


# --- §3: mo_cua_so -------------------------------------------------------------------------

MO = dict(dich={"mo_ta": "cửa sổ Untitled - Notepad", "cua_so": "Untitled - Notepad"},
          tuy_chon={"tien_trinh": ["notepad.exe"], "cho_s": 5}, het_han_s=30, chup="sau")


def test_open_window_already_in_front_touches_nothing(env):
    pc, models, actions = env
    models.title, models.app = "Untitled", "Notepad"
    out = run(actions, op("mo_cua_so", **MO), NOTEPAD)
    assert out.trang_thai == "ok" and out.cua_so == "Untitled - Notepad"
    assert pc.inputs() == [] and not actions.d.touched and out.frame_after


BRAVE = ("Momo - Khung hình nhận được", [0, 0, 1000, 950], "Brave")
RUN_BOX = ("Run", [0, 700, 300, 900], "Windows")


def test_open_window_from_its_taskbar_button(env):
    """Not in front: the icon the model picks on the numbered taskbar is hovered, its
    preview names an allowed window, it is clicked and the window comes up."""
    from fakes import desktop
    pc, models, actions = env
    pc.frame_for = lambda region: desktop(running=(965,), hover=pc.last_move)
    models.windows = [BRAVE]
    models.title, models.app = "Untitled", "Notepad"
    models.icon = "4"                          # the model picks the 4th icon
    models.preview = "Untitled - Notepad"
    out = run(actions, op("mo_cua_so", **MO), NOTEPAD)
    assert out.trang_thai == "ok" and out.cua_so == "Untitled - Notepad"
    moves = [a for t, a in pc.calls if t == "move"]
    clicks = [a for t, a in pc.calls if t == "click"]
    assert len(moves) == 1 and abs(moves[0]["x"] - 965 * 1.5) <= 3
    assert len(clicks) == 1 and clicks[0]["x"] == moves[0]["x"] and clicks[0]["y"] >= 1032
    assert actions.d.touched and not any(t == "hotkey" for t, _ in pc.calls)


def test_open_window_hovers_until_the_preview_is_right(env):
    """A wrong pick costs hovers, never a wrong click: the preview decides."""
    from fakes import desktop
    pc, models, actions = env
    pc.frame_for = lambda region: desktop(running=(500, 560, 620, 965), hover=pc.last_move)
    models.windows = [BRAVE]
    models.title, models.app = "Untitled", "Notepad"
    models.icon = "1"                          # the model picks the 1st icon (wrong)
    models.preview = ["Momo - Brave", "KHONG", "Zalo - Nhóm", "Untitled - Notepad"]
    out = run(actions, op("mo_cua_so", **MO), NOTEPAD)
    assert out.trang_thai == "ok"
    moves = [a["x"] / 1.5 for t, a in pc.calls if t == "move"]
    assert len(moves) == 4 and all(abs(m - x) <= 3 for m, x in zip(moves, [500, 560, 620, 965]))
    clicks = [a for t, a in pc.calls if t == "click"]
    assert len(clicks) == 1 and abs(clicks[0]["x"] / 1.5 - 965) <= 3


def test_open_window_hovers_only_buttons_of_running_programs(env):
    """A pinned button that is not running would START a program when clicked: never
    hovered, never clicked."""
    from fakes import desktop
    pc, models, actions = env
    pc.frame_for = lambda region: desktop(running=(620, 965), hover=pc.last_move)
    models.windows = [BRAVE]
    models.title, models.app = "Untitled", "Notepad"
    models.icon = "0"                          # the model cannot tell
    models.preview = ["Zalo - Nhóm", "Untitled - Notepad"]
    out = run(actions, op("mo_cua_so", **MO), NOTEPAD)
    assert out.trang_thai == "ok"
    moves = [a["x"] / 1.5 for t, a in pc.calls if t == "move"]
    assert len(moves) == 2 and abs(moves[0] - 620) <= 3 and abs(moves[1] - 965) <= 3


def test_open_window_running_with_another_title_is_not_started_again(env):
    """The program runs but no preview shows an allowed title: no click, no Win+R (a
    second copy is never started)."""
    from fakes import desktop
    pc, models, actions = env
    pc.frame_for = lambda region: desktop(running=(965,), hover=pc.last_move)
    models.windows = [BRAVE]
    models.icon = "4"
    models.preview = "Bao cao thang 11.txt - Notepad"
    out = run(actions, op("mo_cua_so", **MO), NOTEPAD)
    assert out.trang_thai == "khong_thay" and out.loi["ma"] == "khong_co_cua_so_duoc_phep"
    assert pc.inputs() == [] and "Bao cao" in out.loi["mo_ta"]    # hovered only


def test_a_wrong_pick_of_a_running_button_does_not_stop_the_start(env):
    """Live 2026-12-01: Paint not on the taskbar, the model still picked a browser's
    button. Its preview does not name the program, so it is started with Win+R."""
    from fakes import desktop
    pc, models, actions = env
    pc.frame_for = lambda region: desktop(running=(965,), hover=pc.last_move)
    models.windows = [BRAVE, RUN_BOX]
    models.title, models.app = "Untitled", "Notepad"
    models.icon = "4"
    models.preview = "youtube.com - Google Chrome"
    out = run(actions, op("mo_cua_so", **MO), NOTEPAD)
    assert out.trang_thai == "ok"
    assert ("hotkey", {"combo": "win+r"}) in pc.inputs()
    assert not [a for t, a in pc.calls if t == "click"]      # the browser was never clicked


# --- mo_cua_so: start a program that is not running, with Win+R ---------------------------

def test_open_window_starts_notepad_with_win_r(env):
    """Notepad pinned but not running: Win+R, the Run box is seen, 'notepad' pasted and
    read back, Enter, the new window comes up."""
    from fakes import desktop
    pc, models, actions = env
    pc.frame_for = lambda region: desktop(hover=pc.last_move)   # nothing running
    models.windows = [BRAVE, RUN_BOX]
    models.title, models.app = "Untitled", "Notepad"
    models.icon = "4"                          # Notepad's pinned icon
    out = run(actions, op("mo_cua_so", **MO), NOTEPAD)
    assert out.trang_thai == "ok" and out.cua_so == "Untitled - Notepad"
    assert pc.inputs() == [("hotkey", {"combo": "win+r"}), ("hotkey", {"combo": "ctrl+a"}),
                           ("type", {"text": "notepad"}), ("key", {"name": "enter"})]
    assert actions.d.touched


def test_open_window_starts_what_mo_app_says_not_what_the_server_says(env, monkeypatch):
    """AgentOffice names only the .exe; what is typed comes from MO_APP on this machine."""
    import executor.actions as a
    from fakes import desktop
    monkeypatch.setattr(a, "MO_APP", {"notepad.exe": "notepad",
                                      "ecus5vnaccs.exe": '"C:\\ECUS5\\ECUS5VNACCS.exe"'})
    pc, models, actions = env
    pc.frame_for = lambda region: desktop()
    models.windows = [BRAVE, RUN_BOX]
    models.title, models.app = "Tờ khai nhập khẩu", "ECUS5"
    models.run_text = "C:\\ECUS5\\ECUS5VNACCS.exe"           # the model drops the quotes
    msg = op("mo_cua_so", dich={"cua_so": "Tờ khai nhập khẩu"},
             tuy_chon={"tien_trinh": ["ECUS5VNACCS.exe"]}, het_han_s=30)
    out = run(actions, msg)
    assert out.trang_thai == "ok"
    assert pc.typed() == '"C:\\ECUS5\\ECUS5VNACCS.exe"'


def test_open_window_does_not_start_a_program_outside_mo_app(env):
    from fakes import desktop
    pc, models, actions = env
    pc.frame_for = lambda region: desktop()
    models.windows = [BRAVE]
    msg = op("mo_cua_so", dich={"cua_so": "Zalo"}, tuy_chon={"tien_trinh": ["zalo.exe"]})
    out = run(actions, msg, ["Zalo"])
    assert out.trang_thai == "khong_thay" and out.loi["ma"] == "khong_co_trong_danh_sach"
    assert pc.inputs() == [] and not actions.d.touched


def test_nothing_is_typed_when_the_run_box_does_not_show(env):
    """Win+R did nothing visible (policy, a full-screen app): the command must not be
    pasted into whatever is in front."""
    from fakes import desktop
    pc, models, actions = env
    pc.frame_for = lambda region: desktop()
    models.title, models.app = BRAVE[0], BRAVE[2]        # the browser stays in front
    out = run(actions, op("mo_cua_so", **MO), NOTEPAD)
    assert out.trang_thai == "khong_lam_duoc" and out.loi["ma"] == "khong_mo_duoc_hop_run"
    assert pc.inputs() == [("hotkey", {"combo": "win+r"})]


def test_enter_is_not_pressed_when_the_run_box_shows_something_else(env):
    from fakes import desktop
    pc, models, actions = env
    pc.frame_for = lambda region: desktop()
    models.windows = [BRAVE, RUN_BOX]
    models.run_text = "cmd /c notepad"
    out = run(actions, op("mo_cua_so", **MO), NOTEPAD)
    assert out.trang_thai == "khong_lam_duoc" and out.loi["ma"] == "lenh_run_khong_khop"
    assert pc.inputs()[-1] == ("key", {"name": "esc"})
    assert ("key", {"name": "enter"}) not in pc.inputs()


def test_win_key_from_the_server_is_still_refused(env):
    pc, models, actions = env
    out = run(actions, op("phim", dich={}, gia_tri="win+r"))
    assert out.trang_thai == "khong_ho_tro" and pc.calls == []


def test_same_command_and_parse_apps():
    from config import parse_apps
    from executor.actions import same_command
    assert same_command("notepad", "notepad")
    assert same_command("Notepad\n", "notepad")
    assert same_command("C:\\ECUS5\\ECUS5VNACCS.exe", '"C:\\ECUS5\\ECUS5VNACCS.exe"')
    assert not same_command("cmd /c notepad", "notepad")
    assert not same_command("notepad x", "notepad")
    assert not same_command("(trống)", "notepad") and not same_command(None, "notepad")
    assert parse_apps('notepad.exe=notepad; ECUS5VNACCS.exe="C:\\E\\x.exe" ; bad ; x.bat=y') == {
        "notepad.exe": "notepad", "ecus5vnaccs.exe": '"C:\\E\\x.exe"'}
    assert parse_apps("") == {}


def test_preview_titles_cut_short_still_count():
    from executor.actions import preview_matches
    allowed = ["Gõ dòng chữ xin chào CY vào Notepad - Notepad", "Thông báo"]
    assert preview_matches("Gõ dòng chữ xin chào CY và...", allowed)
    assert preview_matches("Go dong chu xin chao CY vao…", allowed)
    assert preview_matches("*Gõ dòng chữ xin chào CY...", allowed)    # as read live 2026-12-01
    assert preview_matches("*G6 dòng chữ xin chào CY...", allowed)    # a misread letter, live
    assert not preview_matches("TÔI MẮC ÍA MỚI GIẢI...", allowed)
    assert not preview_matches("Gõ dòng…", allowed)                 # too little left
    assert not preview_matches("Thông...", allowed)
    assert not preview_matches("Office Agent Workspace - Brave", allowed)
    assert preview_matches("Gõ dòng chữ xin chào CY vào Notepad - Notepad", allowed)


def test_exe_name():
    assert exe_name("notepad.exe") == "Notepad"
    assert exe_name("C:\\ECUS5\\ECUS5VNACCS.exe") == "ECUS5VNACCS"
