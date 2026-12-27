# 📌 PROJECT STATE — PDF Document Manager (Windows)

> File **Sổ Bàn Giao Sống** gắn liền thư mục dự án trên Google Drive & GitHub. Mọi máy tính và mọi tài khoản Antigravity đọc file này khi vào phiên và cập nhật lại khi chốt phiên — **không phụ thuộc lịch sử chat nội bộ, không cần bật máy cũ**.

- **Mã dự án (Repo):** `PDF_Document_Manager`
- **Phiên bản hiện tại:** `v2.0.4`
- **Phân loại:** Desktop App / Xử lý văn bản PDF & OCR
- **GitHub:** https://github.com/cuongqd85/PDF_Document_Manager (nhánh `main`, commit `361cec8`)
- **Đường dẫn làm việc chính:** `G:\My Drive\Ca nhan\Antigravaty\PDF_Document_Manager`
- **Thư mục Google Drive:** `G:\My Drive\Ca nhan\Antigravaty\PDF_Document_Manager`
- **Cập nhật lần cuối:** `2026-12-27 20:11:03 +07:00` bởi máy `DESKTOP-P8KVU5O`
- **Ngữ cảnh chat gần nhất:** Phiên gần nhất: **PDF Document Manager Architecture Audit** (`2026-12-12 14:02`, máy `DESKTOP-P8KVU5O`, 1182 bước) — xem chi tiết tại `.antigravity/LAST_CHAT_HANDOFF.md`.

---

## 📥 Chỉ đạo mới từ Web / Điện thoại (Cloud Directives)
<!-- CLOUD_DIRECTIVES_START -->
_(Chưa có chỉ đạo mới từ Web Command Center — có thể thêm 24/7 tại https://khcc-social-pilot.cuongqd.workers.dev/#hub hoặc Telegram `/cmd PDF_Document_Manager <nội dung>`)_
<!-- CLOUD_DIRECTIVES_END -->

---

## ✅ Đã hoàn thành (Completed)
- Phát hành v2.0.4 (16/12/2026): tự khởi động cùng Windows qua HKCU (--start-minimized), tắt thông báo popup khi thu gọn xuống khay hệ thống, Hybrid Offline OCR + Gemini Vision AI.

---

## 🚧 Đang làm dở (In Progress)
- Hiện sạch thay đổi theo mốc đóng gói `CP-2026-12-27-01` (sẵn sàng tiếp tục triển khai).

---

## 🎯 Bước tiếp theo (Next Actions)
- [ ] Đóng gói bản Portable v2.0.4+ hoặc tiếp tục phát triển v2.1.0 trực tiếp trên nhánh main (đã đồng bộ đầy đủ từ GitHub lên Drive, giữ nguyên thư mục release/ cũ trên Drive).

---

## 🧠 Quyết định kỹ thuật & Lưu ý quan trọng (Decisions & Constraints)
- Luôn chạy `git pull` trước khi sửa code nếu chuyển giữa nhiều máy; chờ biểu tượng Google Drive đồng bộ xong (dấu tích xanh) trước khi tắt máy.
- Không đưa file bí mật (`.env.local`, `secrets/`, `*.jks`, token) vào `PROJECT_STATE.md` hay GitHub.
