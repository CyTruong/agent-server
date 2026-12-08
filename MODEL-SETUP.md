# Model thị giác cho máy thực thi

Máy thực thi dùng **một** model thị giác (mặc định `qwen3.5:9b`) cho cả hai việc:

- **Định vị**: chỉ ra điểm click của phần tử theo `dich.mo_ta` (`grounding.ground`).
- **Đọc chữ**: nhãn quanh điểm tìm được, giá trị trong ô, trạng thái ô tick, tiêu đề
  cửa sổ, hộp thoại mới (`grounding.ask` / `read_region`). Máy thực thi không dùng UI
  Automation: mọi thông tin về PC đến từ ảnh chụp.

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

0. Model đọc cửa sổ ở trước trên ảnh: JSON `{tieu_de, ung_dung, bbox_2d}` (~2,4 s); phải
   thuộc `cua_so_cho_phep`.
1. Có `dich.goi_y` + `dich.nhan`: đọc vùng quanh `goi_y`; thấy nhãn → dùng luôn, bỏ qua
   bước định vị (~1 s thay vì ~3 s).
2. Không thì `ground(mo_ta)` → điểm. Không có điểm, hoặc điểm ngoài khung cửa sổ → `khong_thay`.
3. Có `nhan`: đọc lại vùng quanh điểm, phải thấy `nhan`.
4. Trước khi gõ: model gọi tên phần tử dưới dấu đỏ (~0,4 s); nút / nhãn / menu… → không gõ.
5. Ngay trước mỗi lệnh chuột/phím: chụp lại; màn hình khác thì đọc lại cửa sổ.
6. Sau thao tác: đọc chữ trong khung ô (dò viền bằng xử lý ảnh); màn hình đổi → đọc lại cửa
   sổ, có cửa sổ mới ở trước thì đọc nội dung + nút của nó (hộp thoại).

Đo 2026-12-01 với qwen3.5:9b: hỏi khung phần tử (`bbox_2d`) kém hơn hỏi điểm (6/10 so với
10/10), và hỏi "có phải ô nhập không" (CO/KHONG) gần như luôn trả KHONG; vì vậy định vị vẫn
hỏi điểm, khung ô tìm bằng xử lý ảnh, và kiểm "gõ được" hỏi **loại** phần tử.

Log ghi `định vị: pt=(x,y) norm1000 gửi=WxH -> màn hình(sx,sy)` và `model đọc ảnh: N ký
tự`; nội dung đọc được không bao giờ vào log. Để xem vùng đã đọc, bật tạm
`SAVE_IMAGES=true` (ảnh chứa dữ liệu nghiệp vụ: tắt và xoá `IMAGE_DIR` sau khi xong).

## 4. Tuỳ chọn: UI-TARS trên một máy GPU khác

Dùng khi qwen3.5 hay trả `khong_thay` với phần tử **không có chữ** (biểu tượng trên thanh
công cụ) hoặc giao diện rất dày. Đọc chữ vẫn dùng `qwen3.5:9b` chung với AgentOffice;
chỉ bước định vị đi sang máy GPU, nên không model nào phải nạp đi nạp lại.

**Không** nạp UI-TARS vào Ollama dùng chung trên server: Ollama ở đó giữ một model mỗi
lúc (`OLLAMA_MAX_LOADED_MODELS=1`) và 12 GB không đủ cho cả hai, nên mỗi thao tác sẽ đổi
model (qwen3.5 nạp lại ~37 s) và AgentOffice chậm theo.

### 4.1. Trên máy GPU

1. Cài Ollama (Linux: `curl -fsSL https://ollama.com/install.sh | sh`; Windows: bản cài
   từ ollama.com). Cần GPU còn trống khoảng 6–7 GB.
2. Cho Ollama nghe mạng và giữ model trong GPU:

       # Linux (systemd): sudo systemctl edit ollama, thêm:
       [Service]
       Environment="OLLAMA_HOST=0.0.0.0:11434"
       Environment="OLLAMA_KEEP_ALIVE=-1"
       # rồi: sudo systemctl restart ollama
       # Windows: đặt 2 biến môi trường hệ thống trên rồi khởi động lại Ollama.

3. Tải model:

       ollama pull hf.co/Mungert/UI-TARS-1.5-7B-GGUF:Q4_K_M

   Nếu bản Ollama không nhận ảnh với bản này: tải GGUF + `mmproj` rồi `ollama create`
   (Modelfile 2 dòng `FROM`), đặt tên có chữ `tars` (vd. `ui-tars`).
4. **Chặn cổng 11434** cho mọi máy trừ server chạy linux-agent: API Ollama không có
   xác thực, và ảnh gửi sang là ảnh màn hình chứa dữ liệu nghiệp vụ (HTTP không mã hoá).
   Tốt nhất đi qua Tailscale/WireGuard hoặc LAN riêng.

       # Linux (ufw), 100.65.208.44 = server:
       sudo ufw allow from 100.65.208.44 to any port 11434 proto tcp
       sudo ufw deny 11434/tcp

### 4.1b. Cách đang dùng: Docker + Tailscale trên máy Windows (MSI, RTX 2060 6 GB)

File [tools/ui-tars/docker-compose.yml](../tools/ui-tars/docker-compose.yml): Ollama 0.40.9
(cùng bản với server), GPU, giữ model trong GPU, cổng **chỉ mở trên IP Tailscale** của máy
(đặt trong `tools/ui-tars/.env`, xem `.env.example`).

    cd tools/ui-tars
    docker compose up -d
    docker exec ui-tars-ollama ollama pull hf.co/Mungert/UI-TARS-1.5-7B-GGUF:Q4_K_M

Đo ngày 2026-12-01: model 5,63 GB, trên GPU 6 GB chỉ ~65 % nằm trong VRAM (phần còn lại
chạy CPU); form 1600×900 tiếng Việt 10/10 điểm trúng (lệch thường < 3 px), ~3–4 s mỗi lần
khi đã nạp, lần đầu ~15 s. Nếu bật thêm container dùng GPU (vd. embeddings của
agentoffice-dev) thì phần chạy CPU tăng, chậm hơn.

Để server gọi được vào máy này cần **hai lớp cho phép**:

1. Windows Firewall: luật vào `UI-TARS Ollama (Tailscale, chi server)` (TCP 11434, IP
   Tailscale của máy, chỉ từ `100.65.208.44`) - đã tạo.
2. **ACL của Tailscale**: server là thiết bị gắn tag `tag:server-doitacchanthuc`; ACL hiện
   chỉ cho thiết bị của user kết nối vào máy này. Thêm vào policy (admin console →
   Access controls), rồi lưu:

       // "grants" (cú pháp mới):
       {"src": ["tag:server-doitacchanthuc"], "dst": ["100.124.54.113"], "ip": ["tcp:11434"]}
       // hoặc "acls" (cú pháp cũ):
       {"action": "accept", "src": ["tag:server-doitacchanthuc"], "dst": ["100.124.54.113:11434"]}

Docker Desktop phải đang chạy và Tailscale đã có IP thì container mới mở được cổng
(container tự khởi động lại, `restart: unless-stopped`).

### 4.2. Trên server (`.env` của linux-agent)

    GROUND_HOST=192.168.1.50                       # IP máy GPU (hoặc IP:port, http://...)
    GROUND_MODEL=hf.co/Mungert/UI-TARS-1.5-7B-GGUF:Q4_K_M   # đúng như `ollama list`
    GROUND_NUM_CTX=4096
    GROUND_STYLE=auto        # tên có "tars" -> câu hỏi click(start_box=...)
    GROUND_COORD=auto        # UI-TARS-1.5: pixel ảnh đã gửi

Giữ nguyên `OLLAMA_HOST` / `OLLAMA_MODEL` / `OLLAMA_NUM_CTX` (qwen3.5 dùng chung).

### 4.3. Kiểm tra

    ~/cy/llm/venv/bin/python agent.py check

In ra model nào chạy ở máy nào, cảnh báo nếu không kết nối được hoặc thiếu model, rồi cho
model định vị thử nút "Ghi" trên một ảnh mẫu 1280×720:

- `định vị thử: OK` → xong.
- Điểm lệch theo tỉ lệ (vd. luôn lệch về góc trên trái) → đổi `GROUND_COORD`
  (`image` ↔ `norm1000`).
- `None` → xem log `định vị: ...`; kiểm tra `GROUND_MODEL` đúng tên, `GROUND_STYLE`.

Lần đầu mất thêm thời gian nạp model trên máy GPU. Khi agent chạy, dòng khởi động cũng in
cấu hình này và cảnh báo tương tự (agent vẫn chạy; thao tác cần định vị sẽ `khong_thay`
nếu máy GPU không trả lời, trừ khi `goi_y` + `nhan` khớp).

Với UI-TARS, agent dùng câu hỏi `click(start_box=...)` và có thêm gợi ý chữ nhãn, cửa sổ
(UI-TARS cần gợi ý này; Qwen thì không, xem §2).

## 5. Tuỳ chọn: model chạy trên Modal (modal.com) thay cho Ollama

`LLM_PROVIDER=modal`: **mọi** lần gọi model (đọc chữ, định vị, vai trò khung của
`scan_form`) đi tới một model phục vụ trên Modal qua API kiểu OpenAI
(`POST <MODAL_URL>/v1/chat/completions`; code ở `llm_modal.py`). `OLLAMA_*`, `GROUND_HOST`,
`GROUND_MODEL` không dùng nữa; GPU của server rảnh cho AgentOffice.

> **Ảnh chụp màn hình (dữ liệu nghiệp vụ) sẽ rời server tới Modal.** Chỉ bật khi chủ dữ
> liệu đồng ý, và luôn bật proxy auth (endpoint công khai = ai có URL cũng gọi được).

1. Dựng model trên Modal: mẫu `deploy/modal_vllm.py` (vLLM + Qwen3-VL-8B-Instruct, GPU
   L40S, `requires_proxy_auth=True`) -> `modal deploy deploy/modal_vllm.py`, ghi lại URL.
   Mẫu chưa deploy thử: kiểm lại phiên bản vLLM / model theo tài liệu Modal.
2. Tạo proxy auth token: Modal dashboard -> Settings -> Proxy Auth Tokens (`wk-...`, `ws-...`).
3. `.env` của linux-agent (xem `.env.example`, mục "model chạy trên Modal"):

   ```
   LLM_PROVIDER=modal
   MODAL_URL=https://<workspace>--momo-llm-serve.modal.run
   MODAL_MODEL=Qwen/Qwen3-VL-8B-Instruct
   MODAL_TOKEN_ID=wk-...
   MODAL_TOKEN_SECRET=ws-...
   MODAL_TIMEOUT=300
   ```
4. `systemctl --user restart linux-agent`; log khởi động in
   `đọc chữ: <model> @ Modal <url> (OpenAI API; ảnh chụp màn hình gửi tới Modal)`, rồi
   `CẢNH BÁO: ...` nếu thiếu/sai token (401/403), model không có trên server, hoặc máy
   Modal đang nguội (503: lần gọi đầu sẽ chờ nạp model, tới `MODAL_TIMEOUT`).
5. Ngay sau đó agent **gọi thử** Modal (chạy nền, các máy vẫn nối AgentOffice ngay): 1 lần
   đọc chữ + 1 lần định vị trên ảnh mẫu tự vẽ (không có dữ liệu nghiệp vụ). Log:
   `[modal] đọc chữ thử: OK ...`, `[modal] định vị thử: OK ...`, rồi
   `[modal] gọi thử: OK - Modal sẵn sàng`; không đạt thì `[modal] CẢNH BÁO: gọi thử Modal
   KHÔNG đạt` kèm lý do (agent vẫn chạy). Lần gọi thử cũng đánh thức máy Modal đang nguội.
   Tắt bằng `MODAL_STARTUP_TEST=false`. Xem log: `journalctl --user -u linux-agent -f`.
   Gọi thử bằng tay bất cứ lúc nào: `python agent.py check` (cùng hai bước, trả mã 0/1).

Hành vi khi gọi: 503/502/504/429 (máy nguội, đang khởi động, quá tải) được thử lại tới hết
thời gian; câu trả lời quá 150 s thì Modal trả 303 sang URL kết quả và agent tự theo; lỗi
khác (401, 404...) báo ngay, chỉ kèm mã HTTP và lý do ngắn của server (không bao giờ kèm
lời nhắc hay câu trả lời). `num_ctx` do server quyết (`--max-model-len`), không theo từng
lần gọi. Đổi model thì bộ nhớ vai trò khung (`data/roles`) hỏi lại một lần.

**Thinking luôn tắt**, không có biến để bật: mọi lần gọi gửi
`chat_template_kwargs: {"enable_thinking": false, "thinking": false}`, kể cả khi nơi gọi xin
`think` (suy nghĩ làm kết quả nhận diện kém đi và chậm hơn nhiều). Nếu server vẫn trả phần
suy nghĩ (`<think>...</think>` trong câu trả lời, hoặc `reasoning_content`), agent bỏ phần đó,
chỉ dùng câu trả lời, và ghi một dòng cảnh báo (không kèm nội dung) để sửa template /
`--reasoning-parser` bên Modal. Nên chọn model bản *Instruct* (không suy nghĩ), như mẫu.

Quay về Ollama: `LLM_PROVIDER=ollama` (hoặc xoá dòng) rồi khởi động lại.
