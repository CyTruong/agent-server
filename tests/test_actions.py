"""The eight skills against a fake PC and fake models."""
import asyncio

import pytest

from executor.actions import Actions, parse_combo, parse_dialogs
from executor.device import Device
from executor.protocol import parse_thao_tac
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

def test_nhap_clicks_pastes_and_reads_back(env):
    pc, models, actions = env
    models.field = "Công ty TNHH Thương mại An Phát"
    out = run(actions, op("nhap", gia_tri="Công ty TNHH Thương mại An Phát"))
    assert out.trang_thai == "ok"
    assert [c[0] for c in pc.inputs()] == ["click", "hotkey", "type"]
    assert pc.inputs()[0][1] == {"x": 960, "y": 540, "button": 1}   # 640,360 on 1280x720
    assert pc.inputs()[1][1] == {"combo": "ctrl+a"}
    assert pc.typed() == "Công ty TNHH Thương mại An Phát"
    assert out.doc_lai == "Công ty TNHH Thương mại An Phát"
    assert out.do_tin_cay == 0.9 and out.toa_do == {"x": 960, "y": 540}
    assert out.cua_so == "Tờ khai nhập khẩu"
    assert out.frame_before and out.frame_after and out.hop_thoai == []
    assert actions.d.touched


def test_long_value_is_pasted_in_exact_chunks(env):
    pc, models, actions = env
    value = "Địa chỉ: số 12, đường Nguyễn Thị Minh Khai, phường Đa Kao, quận 1, TP. Hồ Chí Minh"
    run(actions, op("nhap", gia_tri=value))
    assert len([c for c in pc.calls if c[0] == "type"]) > 1
    assert pc.typed() == value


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
    pc.title = "Zalo"
    out = run(actions, op("nhap", gia_tri="x"))
    assert out.trang_thai == "cua_so_sai" and out.cua_so == "Zalo"
    assert pc.inputs() == [] and not actions.d.touched


def test_title_is_read_by_the_model_on_an_old_pc_agent(env):
    pc, models, actions = env
    pc.title = None
    models.title = "To khai nhap khau - Phan mem HQ"
    out = run(actions, op("nhap", gia_tri="x"))
    assert out.trang_thai == "ok" and out.cua_so.startswith("To khai")


# --- bam / phim -------------------------------------------------------------------

def test_button_press_lists_the_new_dialog_and_does_not_close_it(env):
    pc, models, actions = env
    models.label = "Ghi"

    def dialog_opens(tool, args):
        pc.dialog = True
    pc.on_input = dialog_opens
    pc_titles = iter(["Tờ khai nhập khẩu", "Thông báo"])
    pc.title = "Tờ khai nhập khẩu"

    async def title(*a, **k):
        return next(pc_titles, "Thông báo")
    actions.d.foreground_title = title
    models.dialogs = '[{"tieu_de": "Thông báo", "noi_dung": "Ghi thành công", "nut": ["OK"]}]'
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
    pc.title = "Zalo"                      # chup works on any window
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


def test_parse_dialogs_is_defensive():
    assert parse_dialogs("không có gì") == []
    assert parse_dialogs("Kết quả: [] ") == []
    assert parse_dialogs('```json\n[{"tieu_de": "Lỗi", "noi_dung": "Sai", "nut": "OK"}]\n```') == [
        {"tieu_de": "Lỗi", "noi_dung": "Sai", "nut": []}]


def test_blank_title_from_the_model_is_not_allowed(env):
    pc, models, actions = env
    pc.title = None
    models.title = "   \n  "
    out = run(actions, op("nhap", gia_tri="x"))
    assert out.trang_thai == "cua_so_sai" and out.cua_so is None and pc.inputs() == []


def test_typing_alone_does_not_trigger_the_dialog_check(env):
    """nhap without Tab/Enter changes only its own field: no extra model call."""
    pc, models, actions = env
    pc.on_input = lambda tool, args: None
    out = run(actions, op("nhap", gia_tri="x"))
    assert out.trang_thai == "ok" and out.hop_thoai == []
    assert not any(p.startswith("Ảnh 1 là màn hình TRƯỚC") for _, p in models.calls)
