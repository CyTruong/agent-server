# Model thị giác cho máy thực thi

Máy thực thi dùng **một** model thị giác (mặc định `qwen3.5:9b`) cho cả hai việc:

- **Định vị**: chỉ ra điểm click của phần tử theo `dich.mo_ta` (`grounding.ground`).
- **Đọc chữ**: nhãn quanh điểm tìm được, giá trị trong ô, trạng thái ô tick, tiêu đề
  cửa sổ (khi PC không có `uia title`), hộp thoại mới (`grounding.ask` / `read_region`).

## 1. Dùng chung model với AgentOffice (cấu hình hiện tại)

Trên server, AgentOffice chạy Ollama trong Docker (`agentoffice-ollama-1`, cổng
`127.0.0.1:11435`) với `qwen3.5:9b`, `num_ctx` 8192, `think: false`. Ollama **nạp lại
model** khi một lần gọi xin `num_ctx` khác (hoặc model khác), nên máy thực thi gọi đúng
các tham số đó:

    OLLAMA_HOST=http://127.0.0.1:11435
    OLLAMA_MODEL=qwen3.5:9b
    OLLAMA_NUM_CTX=8192
    GROUND_MODEL=            # trống = dùng chính OLLAMA_MODEL

Mọi lần gọi đều dùng `think=false`, cùng `num_ctx`; tuỳ chọn `temperature` không làm
nạp lại model. Test `tests/test_grounding.py` giữ bảo đảm này.

- Cổng 11435 chỉ nghe `127.0.0.1` của server, nên `linux-agent` phải chạy **trên chính
  server** (hoặc qua SSH tunnel khi thử nghiệm).
- Nếu AgentOffice đổi model hoặc `num_ctx`, PHẢI đổi `.env` theo, nếu không mỗi lần
  hai bên luân phiên gọi sẽ nạp lại model (~35 giây trên RTX 3060).
- Hai bên dùng chung GPU: khi AgentOffice đang chạy một yêu cầu dài, thao tác của máy
  thực thi phải chờ (và ngược lại). `OLLAMA_TIMEOUT` (180 s) đã tính cả thời gian chờ.

## 2. Toạ độ

Qwen-VL trả toạ độ **0..1000** theo ảnh đã gửi (`{"point_2d": [x, y]}`), agent đổi ra
pixel màn hình thật. `GROUND_COORD=auto` tự chọn `norm1000` cho Qwen và `image` cho
UI-TARS; chỉ đặt cứng khi dùng model khác.

Đo ngày 2026-11-30 trên server (RTX 3060, form 1600×900, 10 phần tử): cả 10 điểm nằm
trong phần tử, sai lệch < 1 %; mỗi lần định vị ~2,3 s, đọc một vùng ~0,3–1 s khi model
đã nạp sẵn.

**Không thêm chữ nhãn vào câu hỏi định vị.** Với Qwen, câu "ô nhập Mã số thuế (label
'Mã số thuế')" làm model chỉ vào **chữ nhãn** thay vì ô nhập bên cạnh (2/6 so với 6/6
khi chỉ dùng `mo_ta`). Vì vậy:

- `dich.mo_ta` PHẢI tự chứa chữ nhận dạng phần tử: "ô nhập Mã số thuế", "nút Ghi",
  "ô đánh dấu Hàng tạm nhập", "nút OK trong hộp thoại Thông báo".
- `dich.nhan` chỉ dùng để **xác minh** sau khi định vị: agent đọc chữ quanh điểm tìm
  được (rộng sang trái và lên trên, nơi nhãn hay nằm); không thấy nhãn → `khong_thay`
  (`nhan_khong_khop`), không chạm phần mềm.

Model **không nói "không thấy"** một cách đáng tin: hỏi một nút không có trên màn hình,
nó vẫn chỉ vào một nút khác. Bước xác minh bằng `nhan` là thứ chặn cú bấm nhầm, nên
AgentOffice NÊN luôn gửi `nhan`.

## 3. Luồng định vị của một thao tác

1. Có `dich.goi_y` + `dich.nhan`: đọc vùng quanh `goi_y`; thấy nhãn → dùng luôn, bỏ qua
   bước định vị (~1 s thay vì ~3 s).
2. Không thì `ground(mo_ta)` → điểm. Không có điểm → `khong_thay`, không đoán.
3. Có `nhan`: đọc lại vùng quanh điểm, phải thấy `nhan`.
4. Sau thao tác: đọc chữ trong ô (`doc_lai`); nếu màn hình đổi ngoài chỗ vừa thao tác,
   hoặc tiêu đề cửa sổ đổi, thì so ảnh trước/sau để liệt kê hộp thoại mới.

Log ghi `định vị: pt=(x,y) norm1000 gửi=WxH -> màn hình(sx,sy)` và `model đọc ảnh: N ký
tự`; nội dung đọc được không bao giờ vào log. Để xem vùng đã đọc, bật tạm
`SAVE_IMAGES=true` (ảnh chứa dữ liệu nghiệp vụ: tắt và xoá `IMAGE_DIR` sau khi xong).

## 4. Tuỳ chọn: model định vị riêng (UI-TARS)

Chỉ dùng khi GPU chứa được **cả hai** model cùng lúc. Trên GPU 12 GB, mỗi lần đổi model
đẩy model kia ra (~5–35 s mỗi lần) và làm AgentOffice phải nạp lại.

    ollama pull hf.co/Mungert/UI-TARS-1.5-7B-GGUF:Q4_K_M

    GROUND_MODEL=hf.co/Mungert/UI-TARS-1.5-7B-GGUF:Q4_K_M
    GROUND_NUM_CTX=4096
    GROUND_COORD=auto        # UI-TARS-1.5: pixel ảnh đã gửi

Với UI-TARS, agent dùng câu hỏi dạng `click(start_box=...)` và có thêm gợi ý chữ nhãn,
cửa sổ.
