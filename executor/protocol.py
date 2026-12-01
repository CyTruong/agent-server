"""Messages of the executor protocol v1 (docs/EXECUTOR_PROTOCOL.md,
docs/executor-protocol.schema.json). Pure data, no I/O."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

V = 1

# Skills this machine carries out (sent in `chao.ky_nang`).
KY_NANG = ("nhap", "chon", "bam", "tick", "phim", "doc", "cho", "chup", "mo_cua_so")
# Once one of these has touched the software it is never repeated (§5.2).
NOT_REPEATABLE = ("bam", "phim")
# Skills that need `dich.mo_ta`.
NEEDS_TARGET = ("nhap", "chon", "bam", "tick", "doc", "cho")
BANG_MA = ("unicode",)

TRANG_THAI = ("ok", "khong_thay", "khong_lam_duoc", "het_gio", "cua_so_sai", "da_dung",
              "loi_thiet_bi", "khong_ho_tro")
LY_DO_DUNG = ("nguoi_quan_sat", "theo_yeu_cau", "loi_thiet_bi", "mat_cua_so")

HET_HAN_DEFAULT, HET_HAN_MIN, HET_HAN_MAX = 30, 1, 300
CHUP_VALUES = ("truoc_sau", "sau", "khong")
RESEND_AFTER_S = 10   # ket_qua without da_nhan is sent again after this long
MAX_MESSAGE = 256 * 1024


class ProtocolError(ValueError):
    """A message that cannot be answered (no id to answer to)."""


def message(loai: str, **fields) -> dict:
    return {"loai": loai, "v": V, **fields}


@dataclass
class ThaoTac:
    id: str
    phien_id: str
    ky_nang: str
    stt: int = 0
    tong: int = 0
    dich: dict = field(default_factory=dict)
    gia_tri: Any = None
    tuy_chon: dict = field(default_factory=dict)
    het_han_s: float = HET_HAN_DEFAULT
    chup: str = "truoc_sau"

    @property
    def mo_ta(self) -> str:
        return str(self.dich.get("mo_ta") or "").strip()

    @property
    def nhan(self) -> str:
        return str(self.dich.get("nhan") or "").strip()

    def goi_y(self) -> tuple | None:
        """The hinted point (screen pixels) if it is well formed."""
        hint = self.dich.get("goi_y")
        if isinstance(hint, dict):
            x, y = hint.get("x"), hint.get("y")
            if isinstance(x, (int, float)) and isinstance(y, (int, float)) and x >= 0 and y >= 0:
                return int(x), int(y)
        return None


def _int(value, default=0) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default


def parse_thao_tac(msg: dict) -> ThaoTac:
    """A `thao_tac` as received. Unknown fields are ignored. Raises ProtocolError
    only when there is no id; anything else wrong is reported in the ket_qua."""
    op_id = msg.get("id")
    if not isinstance(op_id, str) or not op_id:
        raise ProtocolError("thao_tac thiếu id")
    het_han = msg.get("het_han_s", HET_HAN_DEFAULT)
    if not isinstance(het_han, (int, float)) or isinstance(het_han, bool):
        het_han = HET_HAN_DEFAULT
    chup = msg.get("chup") if msg.get("chup") in CHUP_VALUES else "truoc_sau"
    return ThaoTac(
        id=op_id,
        phien_id=str(msg.get("phien_id") or ""),
        ky_nang=str(msg.get("ky_nang") or ""),
        stt=_int(msg.get("stt")),
        tong=_int(msg.get("tong")),
        dich=msg.get("dich") if isinstance(msg.get("dich"), dict) else {},
        gia_tri=msg.get("gia_tri"),
        tuy_chon=msg.get("tuy_chon") if isinstance(msg.get("tuy_chon"), dict) else {},
        het_han_s=float(min(HET_HAN_MAX, max(HET_HAN_MIN, het_han))),
        chup=chup,
    )


def ket_qua(op_id: str, phien_id: str, trang_thai: str, *, da_tac_dong: bool = False,
            doc_lai: Any = None, do_tin_cay: float | None = None, toa_do: dict | None = None,
            cua_so: str | None = None, hop_thoai: list | None = None,
            anh_truoc: str | None = None, anh_sau: str | None = None, thoi_gian_ms: int = 0,
            loi: dict | None = None, loi_anh: str | None = None) -> dict:
    assert trang_thai in TRANG_THAI, trang_thai
    out = message("ket_qua", id=op_id, phien_id=phien_id, trang_thai=trang_thai,
                  da_tac_dong=bool(da_tac_dong), doc_lai=doc_lai, do_tin_cay=do_tin_cay,
                  toa_do=toa_do, cua_so=cua_so, hop_thoai=list(hop_thoai or []),
                  anh_truoc=anh_truoc, anh_sau=anh_sau, thoi_gian_ms=int(thoi_gian_ms),
                  loi=loi)
    if loi_anh:
        out["loi_anh"] = loi_anh
    return out


def loi(ma: str, mo_ta: str) -> dict:
    return {"ma": ma, "mo_ta": mo_ta}
