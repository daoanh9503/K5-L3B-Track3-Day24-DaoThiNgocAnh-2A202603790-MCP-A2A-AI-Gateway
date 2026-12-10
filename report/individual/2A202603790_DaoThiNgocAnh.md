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

- `fault=0`: đúng (0 retry, 0 fallback).
- `fault=0.05`: dự đoán ~24 retry, thực tế 20 retry, 0 fallback. Phần chênh nằm trong dao động ngẫu nhiên của 457 lần thử Bernoulli (độ lệch chuẩn ≈ √(457·0,05·0,95) ≈ 4,7).
- `fault=0.2`: dự đoán ~110 retry, thực tế 109, khớp. Dự đoán 2–4 case fallback, thực tế **7**: dự đoán này sai. Hai nguyên nhân:
  (1) Số request hỏng hẳn tuân theo phân phối gần Poisson với trung bình ≈ 3,7. Ra 7 là đuôi phân phối, xác suất khoảng 8 %, nên con số này có thể xảy ra chứ không phải lỗi cơ chế.
  (2) Trong `workflow.py` mọi agent gọi `gateway.call` (không dùng `try_call`), nên **chỉ một** request hỏng là đủ để cả case fallback. Mỗi case gọi trung bình 4,57 request, nên xác suất một case fallback là 1 − (1 − 0,008)^4,57 ≈ 3,6 %. Ước tính đúng phải là ~3,6 case, cộng thêm dao động ngẫu nhiên.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | 2ee1c0f8d44b | 457 | 457 | 0 | 0 | 0 |
| `fault=0.05` | 2ee1c0f8d44b | 457 | 477 | 20 | 0 | 0 |
| `fault=0.2` | 2ee1c0f8d44b | 438 | 547 | 109 | 7 | 7 |

Lần chạy cuối (`final`, server không lỗi, cùng `workflow_sha` 2ee1c0f8d44b): 457 requests, 457 server_calls, 0 retries, 0 fallback. `submission.zip` được đóng gói từ lần chạy này.

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che lỗi tới mức `fault` nào?** Ở `fault=0.05`, 20 retry che toàn bộ lỗi: `failures` = 0 và `fallback_cases` = 0/100, kết quả giống hệt `fault=0`. Ở `fault=0.2`, server trả 503 tổng cộng 116 lần (109 lần được retry + 7 lần thử cuối vẫn lỗi). Retry cứu được 431 trên 438 request (98,4 %). Tuy vậy 7 request vẫn lỗi cả 3 lần (`failures.transient` = 7), làm 7/100 case fallback. Như vậy fallback bắt đầu xuất hiện trong khoảng giữa `fault=0.05` (0 case) và `fault=0.2` (7 case).
- **Vì sao `server_calls` > `requests` khi có lỗi?** `requests` đếm lời gọi logic từ agent, còn `server_calls` đếm cả các lần thử lại. Do đó `server_calls` = `requests` + `retries`:
  - `fault=0.05`: 477 = 457 + 20, lớn hơn 20 lời gọi (+4,4 %);
  - `fault=0.2`: 547 = 438 + 109, lớn hơn 109 lời gọi (+24,9 %).

  Ở `fault=0.2`, `requests` giảm từ 457 xuống 438 (−19), vì 7 case fallback dừng giữa chừng và không gọi các tool còn lại.
- **Case nào fallback ở `fault=0.2`, và ảnh hưởng gì?** 7 case fallback: L3A_MOCK_032, 038, 057, 067, 068, 083, 096. Lỗi rơi vào `get_order_items` ×4, `get_payments`, `get_order` và `get_refunds`. Mỗi case này bị CLI ghi `insufficient_evidence` (`fallback.py`). Hệ thống không đoán dữ liệu, nhưng kết luận đúng của case bị mất: ví dụ 083 thật ra là `refund_failed` với khoản hoàn 516,10 BRL. Vì vậy sau thí nghiệm mình chạy lại `final` với server không lỗi, và lần đó có 0 fallback.

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -             
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -             
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -             
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- `server_503_twice`: client naive crash ngay ở lần 503 đầu tiên (`RuntimeError: ... 503 service unavailable`). `ResilientGateway._call_with_retry` dùng `classify()` để xác định lỗi là `TRANSIENT` (khớp `TRANSIENT_MARKERS` với "503"/"unavailable"), rồi retry với exponential backoff và jitter (`RetryPolicy.delay`). Kết quả: thành công ở lần thử thứ 3, với 4 server calls và 2 retry.
- `duplicate_calls`: client naive gọi server 5 lần cho cùng một lời gọi. Resilient chỉ gọi 2 lần, 3 lời gọi còn lại được gộp (`dedup` = 3) nhờ `idempotency_key(case_id, tool, args)`, cache và cơ chế gộp in-flight.
- `full_outage`: client naive crash. Resilient retry tới giới hạn rồi raise `GatewayError(transient)`, CLI chuyển case thành `insufficient_evidence` thay vì dừng cả lần chạy. Đây chính là cơ chế đã cứu 93 case còn lại ở `fault=0.2`.

## 3. Phân tích 3 case

### 3.1 Một case `insufficient_evidence`: L3A_MOCK_007

- **Lời khách:** "I paid for order 17730abf... and never heard back. What happened?"
- **Trace:**
  1. `task_assigned` cho order-agent (`LOOKUP_ORDER`);
  2. order-agent gọi `get_order`, server trả `data.found=false` (ref `ev_MOCK_-aqqLxbHD4cYdDF9GykmXGKvZlzOdS8N`);
  3. `handoff` mang mã `ORDER_NOT_FOUND`;
  4. verifier trả `PASS`.
- **Kết luận:** `insufficient_evidence`, `needs_investigation`, confidence 0,3, hoàn 0 BRL, hành động `REQUEST_ORDER_DETAILS`.
- **Vì sao không phải `unsupported_claim`:** không có evidence nào **nói ngược** lời khách. Evidence duy nhất là bằng chứng của sự vắng mặt (đơn không tồn tại), và ref này được trích dẫn. Workflow không gọi `get_payments` hay các tool khác bằng id đoán.

### 3.2 Một case có `data_conflicts`: L3A_MOCK_046

- **Lời khách:** "arrived 18 days late. I want compensation."
- **Evidence:**
  - `get_order`: `order_delivered_customer_date` = 2018-04-17 00:18:26.
  - `get_shipment`: `delivered_at` = 2018-04-18 05:18:26. Hai nguồn lệch nhau.
  - Shipment-agent gọi `get_policy(data_sources)`, trả về "Carrier tracking (shipment) is authoritative", nên chọn nguồn `shipment`. Mục `data_conflicts` ghi `{field: delivered_at, sources: [order, shipment], selected_source: shipment, resolution_code: CARRIER_TRACKING_AUTHORITATIVE}`.
- **Tính trễ:** ngày giao 18/04 so với ngày hẹn 05/04 là trễ 13 ngày lịch, không phải 18 ngày như khách nói. Lời khách là lời khai nên không dùng con số đó.
- **Ai chịu trách nhiệm:** seller bàn giao cho hãng lúc 2018-03-19 16:54:30, sau `shipping_limit_date` 2018-03-19 04:27:59. Cùng ngày nhưng muộn giờ nên vẫn là lỗi seller, suy ra `late_delivery_seller`, bên chịu trách nhiệm là seller `128639473a…`.
- **Số tiền hoàn:** theo `get_policy(late_delivery)` là toàn bộ phí ship, 18,23 BRL.
- **Confidence:** đặt 0,8 thay vì 0,9 vì có xung đột nguồn, dù đã được giải bằng policy.
- **Evidence trích dẫn:** 5 ref (order, items, shipment, policy data_sources, policy late_delivery).

### 3.3 Một case không chắc: L3A_MOCK_005 (`unavailable_order_paid`)

- **Lời khách:** "item out of stock and I was charged anyway."
- **Evidence:**
  - order `status=unavailable`;
  - `get_order_items` trả `items: []`;
  - `get_payments` cho thấy 1 lần capture 245,66 BRL;
  - `get_refunds` rỗng.
- **Kết luận:** `unavailable_order_paid`, hoàn đủ 245,66 BRL theo `get_policy(refund)`, `entity_id` = order_id.
- **Điểm không chắc:**
  1. **Bên chịu trách nhiệm:** mình ghi `seller` với `party_id=null`, vì `items: []` nên không có seller_id, và không được gọi `get_seller` bằng id đoán. Đáp án có thể muốn `platform`, vì policy không nói rõ ai chịu.
  2. Payment-agent bàn giao mã `OVERCHARGE`, vì tiền hàng tính từ items là 0. Coordinator đúng khi ưu tiên trạng thái `unavailable` trước nhánh payment, nhưng mã handoff này gây hiểu nhầm khi đọc trace.
- **Sẽ sửa:** payment-agent chỉ so sánh với tổng tiền hàng khi có item, nếu không có item thì trả mã `NO_ITEMS_TO_COMPARE`. Bên chịu trách nhiệm sẽ chọn lại khi đã biết điểm phần nhất quán của scorer.

## 4. Giới hạn

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Mỗi loại vấn đề có một dấu hiệu "sạch" (ví dụ duplicate luôn là cùng `authorization_id` và cùng số tiền). Bộ luật đơn giản đạt tới 9 case cho mỗi loại, nhưng dữ liệu thật có refund một phần, nhiều đơn trong một khiếu nại, nhiều lỗi cùng lúc: luật hiện tại chỉ chọn một `primary_issue` theo thứ tự ưu tiên và sẽ sai ở các case đó. |
| Lời khiếu nại sinh từ mẫu câu | Coordinator định tuyến bằng regex tiếng Anh (`charged`, `late`, `refund`...). Với khoảng 30 mẫu câu thì đủ, nhưng tin nhắn thật (tiếng Việt/Bồ Đào Nha, mơ hồ, nhiều ý) sẽ định tuyến sai. Lúc đó cần LLM qua `llm_gateway.py`, có rule fallback. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi là 503 độc lập, đồng đều trên mọi tool và không có độ trễ mạng thật. Kết luận "retry che được lỗi ở `fault=0.05`" không áp dụng cho lỗi tương quan (outage kéo dài, rate-limit theo đợt): khi đó cả 3 lần thử cùng lỗi và số fallback sẽ cao hơn nhiều so với 7/100 đo ở `fault=0.2`. |
| Chấm bằng scorer so với đáp án có sẵn | Điểm đo mức khớp với quy ước của đáp án (mã nguyên nhân, `party_type`, `entity_id` của refund line), không đo chất lượng chăm sóc khách hàng. Một lựa chọn hợp lý như `seller` thay vì `platform` ở case 3.3 vẫn có thể bị trừ điểm. |

## 5. Ghi nhận hỗ trợ

- **AI:** Claude Code (Claude Opus 5.5) đọc repo, viết `solve_case` trong `workflow.py` (coordinator, các specialist agent, verifier), chạy thí nghiệm, và soạn nháp `ARCHITECTURE.md` cùng báo cáo này. Mình đã đọc lại code và có thể giải thích từng nhánh quyết định.
- **Tài liệu:** README, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`, `RUBRIC.md`, `contracts/schemas/l3a-output-v2.schema.json`.
- **Người trao đổi:** không có.

## 6. Bonus (nếu làm)

Không làm.
