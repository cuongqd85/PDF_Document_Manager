# Hướng Dẫn Deploy Free Vision Proxy Lên Cloudflare Workers (Gói Miễn Phí \$0)

Hạ tầng này giúp người dùng mới mở app **PDF Document Manager** là quét chính xác được ngay file scan bằng AI mà chưa cần tự tạo API Key, trong khi mọi API Key dùng chung được giấu kín tuyệt đối trên Cloudflare `Secrets`.

> [!NOTE]
> Thiết kế sử dụng **SQLite-backed Durable Objects (`new_sqlite_classes`)** — hoạt động đầy đủ trên gói **Cloudflare Workers Free Plan** (`100.000 requests/ngày`), **không** dùng Workers KV vì KV Free bị giới hạn `1.000` lượt ghi/ngày.

---

## 1. Công thức tính `GLOBAL_DAILY_LIMIT` (An toàn upstream)

Đặt trần toàn cục trong [wrangler.toml](wrangler.toml) theo công thức:

`GLOBAL_DAILY_LIMIT = floor(0.8 * SUM(upstream_RPD))`

Ví dụ với pool miễn phí:
- `1 Groq key`: `~1.000 RPD`
- `2 Google AI Studio keys` (2 Project khác nhau × ~`750` RPD mỗi Project): `~1.500 RPD`
- Tổng RPD ước tính `~2.500` $\rightarrow$ đặt `GLOBAL_DAILY_LIMIT = "2000"`.

> [!IMPORTANT]
> **Lưu ý điều khoản dịch vụ (ToS):** Khi dùng các gói API miễn phí làm nguồn dùng chung qua Proxy công khai, chủ dự án cần kiểm tra điều khoản của Google AI Studio / Groq / OpenRouter / Mistral tại thời điểm phát hành và không gửi tài liệu có dấu **Mật / Tuyệt mật** qua Proxy công cộng.

---

## 2. Triển khai từng bước trên Windows PowerShell (5 phút)

### Bước 1: Cài Node.js LTS & Wrangler CLI
```powershell
npm install -g wrangler
wrangler login
```

### Bước 2: Nạp các API Key Bí mật vào Cloudflare Secrets
Di chuyển vào thư mục `cloudflare_proxy`:
```powershell
cd cloudflare_proxy
```

Tạo một chuỗi ngẫu nhiên dùng làm `IP_HASH_PEPPER` (ẩn danh 1 chiều Client ID & IP) rồi nạp toàn bộ Secret (có thể nhập nhiều key cách nhau bằng dấu phẩy `,` hoặc xuống dòng):
```powershell
# Tạo chuỗi pepper ngẫu nhiên 32 byte
python -c "import secrets; print(secrets.token_hex(32))"

wrangler secret put IP_HASH_PEPPER
wrangler secret put GROQ_API_KEYS
wrangler secret put GEMINI_API_KEYS
wrangler secret put OPENROUTER_API_KEYS
# Tùy chọn mở rộng thêm nguồn dự phòng miễn phí (nạp biến nào kích hoạt hãng đó):
wrangler secret put MISTRAL_API_KEYS
wrangler secret put HF_API_KEYS           # Hugging Face Inference (token hf_...)
wrangler secret put GITHUB_MODELS_KEYS    # GitHub Models PAT (github_pat_...)
wrangler secret put NVIDIA_API_KEYS       # NVIDIA NIM (nvapi-...)
```

> [!TIP]
> **Cloudflare Workers AI (`[ai]` — 10.000 Neurons/ngày miễn phí vĩnh viễn):** Đã gắn sẵn binding `AI` trong `wrangler.toml` để tự động làm tầng dự phòng cuối cùng bằng `@cf/meta/llama-3.2-11b-vision-instruct` khi các key ngoài bị hết hạn mức hoặc lỗi mạng — **không cần tạo thêm API key hay xác minh SĐT**.

### Bước 3: Deploy lên Cloudflare Workers
```powershell
wrangler deploy
```
Sau khi deploy xong, Wrangler sẽ in URL dạng:
`https://pdm-free-vision-proxy.<subdomain>.workers.dev`

Gắn đường dẫn `https://pdm-free-vision-proxy.<subdomain>.workers.dev/v1` vào `DEFAULT_PROXY_URL` trong [constants.py](../src/pdf_doc_manager/constants.py) hoặc đặt biến môi trường `PDM_PROXY_URL` trước khi chạy app để kiểm thử.

---

## 3. Lệnh Kiểm Thử Trực Tiếp Bằng PowerShell

```powershell
$BASE = "https://pdm-free-vision-proxy.<subdomain>.workers.dev/v1"
$CID = "test-client-id-0000000000000001"

# 1. Kiểm tra Health & số lượt còn lại của bản cài / IP
Invoke-RestMethod -Uri "$BASE/health" -Headers @{ "X-Client-ID" = $CID }

# 2. Kiểm tra chặn payload > 256 KB (kỳ vọng HTTP 413)
$big = @{ image_b64 = ("/9j/" + ("A" * 300000)); mime_type = "image/jpeg" } | ConvertTo-Json
try { Invoke-RestMethod -Method POST -Uri "$BASE/extract" -Body $big -ContentType "application/json" -Headers @{ "X-Client-ID" = $CID } } catch { $_.Exception.Response.StatusCode }
```

---

## 4. Xoay vòng Key Không Gián Đoạn (`Zero-Downtime Secret Rotation`)
Khi cần thay hoặc bổ sung API Key mới cho Groq / Gemini / OpenRouter:
```powershell
wrangler secret put GROQ_API_KEYS
```
Cloudflare Workers tự cập nhật Secret ngay lập tức mà không cần thay đổi tệp `wrangler.toml` hay ngừng dịch vụ.
