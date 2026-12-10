# Báo cáo Day 24 · Track 3 · Đào Thị Ngọc Anh · 2A202603790

Fork: https://github.com/daoanh9503/K5-L3B-Track3-Day24-DaoThiNgocAnh-2A202603790-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: commit có message "Du doan thi nghiem" (xem `git log`), tạo trước lần chạy `fault=...` đầu tiên.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm. Lần `dev` (workflow giống hệt) có 457 requests, 0 retry, nên lần này cũng 0 retry và 0 fallback. |
| `fault=0.05` | ~24 | 0 | Mỗi request thử tối đa 3 lần (`RetryPolicy.max_attempts=3`). Số retry kỳ vọng mỗi request là p + p² = 0,0525, nhân 457 ≈ 24. Request chỉ hỏng khi cả 3 lần cùng lỗi: p³ = 1,25·10⁻⁴, nhân 457 ≈ 0,06, nên dự đoán 0 fallback. |
| `fault=0.2` | ~110 | 2–4 | Retry kỳ vọng mỗi request là 0,2 + 0,04 = 0,24, nhân ~457 ≈ 110. Request hỏng hẳn với xác suất 0,2³ = 0,008, nhân 457 ≈ 3,7 request. Mỗi request hỏng làm `gateway.call` raise `GatewayError`, nên case đó rơi về fallback. Dự đoán 2–4 case fallback; `server_calls` ≈ 457 + 110 ≈ 567, tức lớn hơn `requests`. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>
