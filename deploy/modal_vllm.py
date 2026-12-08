"""MẪU: phục vụ một model thị giác trên Modal cho linux-agent (LLM_PROVIDER=modal).

vLLM chạy trong một container GPU của Modal, mở API kiểu OpenAI (/v1/chat/completions,
/v1/models) sau proxy auth của Modal: chỉ ai có token của workspace mới gọi được.

Chạy trên máy có Modal CLI (pip install modal; modal setup):
    modal deploy deploy/modal_vllm.py
Modal in ra URL dạng https://<workspace>--momo-llm-serve.modal.run -> đặt vào .env:
    LLM_PROVIDER=modal
    MODAL_URL=https://<workspace>--momo-llm-serve.modal.run
    MODAL_MODEL=Qwen/Qwen3-VL-8B-Instruct          (= MODEL_NAME dưới đây)
    MODAL_TOKEN_ID=wk-...    MODAL_TOKEN_SECRET=ws-...
Token: Modal dashboard -> Settings -> Proxy Auth Tokens (hoặc
`modal workspace proxy-tokens create`). Rồi: systemctl --user restart linux-agent.

Đây là mẫu CHƯA deploy thử: phiên bản vLLM / model / GPU cần kiểm lại theo
https://modal.com/docs/examples/vllm_inference trước khi dùng. Model phải đọc được ảnh;
lời nhắc và cách đọc toạ độ của agent được chỉnh trên Qwen-VL (toạ độ 0..1000 ->
GROUND_COORD=auto). Đổi sang model khác thì đo lại trước khi dùng thật.
"""
import json
import subprocess

import modal

MODEL_NAME = "Qwen/Qwen3-VL-8B-Instruct"
GPU = "L40S"                   # 48 GB: model 8B bf16 + bộ nhớ đệm KV
MAX_MODEL_LEN = 16384          # ảnh 1920 px + lời nhắc vừa đủ; tăng nếu báo vượt ngữ cảnh
MAX_IMAGES = 4                 # agent gửi tối đa 2 ảnh mỗi lần (vai trò khung: gốc + đánh dấu)
PORT = 8000
MINUTES = 60

image = (
    modal.Image.from_registry("nvidia/cuda:12.9.0-devel-ubuntu22.04", add_python="3.12")
    .entrypoint([])
    .uv_pip_install("vllm==0.21.0")
)
hf_cache = modal.Volume.from_name("huggingface-cache", create_if_missing=True)
vllm_cache = modal.Volume.from_name("vllm-cache", create_if_missing=True)

app = modal.App("momo-llm")


@app.function(
    image=image,
    gpu=GPU,
    # máy nguội sau 15 phút không gọi (tiết kiệm tiền); lần gọi sau phải nạp lại model
    # (vài phút: MODAL_TIMEOUT của agent phải đủ dài). min_containers=1 = luôn ấm (tốn tiền).
    scaledown_window=15 * MINUTES,
    volumes={"/root/.cache/huggingface": hf_cache, "/root/.cache/vllm": vllm_cache},
)
@modal.concurrent(max_inputs=16)
@modal.web_server(port=PORT, startup_timeout=10 * MINUTES, requires_proxy_auth=True)
def serve():
    subprocess.Popen([
        "vllm", "serve", MODEL_NAME,
        "--served-model-name", MODEL_NAME,
        "--host", "0.0.0.0", "--port", str(PORT),
        "--max-model-len", str(MAX_MODEL_LEN),
        "--limit-mm-per-prompt", json.dumps({"image": MAX_IMAGES, "video": 0}),
    ])
