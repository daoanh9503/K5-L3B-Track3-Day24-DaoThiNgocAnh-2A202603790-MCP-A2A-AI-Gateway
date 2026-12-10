# Architecture Record · Day 24 · Track 3

Đào Thị Ngọc Anh · 2A202603790. Code: [`src/student_agent/workflow.py`](src/student_agent/workflow.py).

## 1. System overview

```text
inputs/<case_id>.json
   │  (day24 run: case_received)
   ▼
Coordinator (solve_case) ── classify_claim(message): chỉ để định tuyến, không phải evidence
   │ task_assigned
   ├─► order-agent    : get_order, get_order_items ── ORDER_FOUND / ORDER_NOT_FOUND
   │     └─ not found → verifier → insufficient_evidence (trích ref found=false)
   ├─► refund-agent   : get_refunds  (khi đơn canceled/unavailable hoặc khách hỏi refund)
   ├─► payment-agent  : get_payments (luôn gọi: cần tổng capture)
   ├─► shipment-agent : get_shipment (+ get_policy(data_sources) khi hai nguồn lệch)
   └─► policy-agent   : get_policy(topic) cho luật áp dụng ── policy_decided
   │ handoff (decision_code + evidence_refs)
   ▼
Coordinator ghép output nháp ─► Verifier (không gọi tool) ── verification_completed PASS/DOWNGRADED_*
   ▼
outputs/<case_id>.json, traces/trace.jsonl  (CLI: case_finalized)

Mọi tool call đi qua ResilientGateway (idempotency, retry, timeout) → MCP Evidence Gateway.
```

Thứ tự quyết định `primary_issue` trong coordinator (nhánh đầu tiên khớp thì dừng):

1. không có order trong evidence → `insufficient_evidence`
2. refund `failed` → `refund_failed`; refund `pending` → `refund_pending`
3. order `canceled` / `unavailable` và đã capture → `canceled_order_paid` / `unavailable_order_paid`
4. hai capture cùng `authorization_id` và cùng số tiền → `duplicate_charge`
5. tổng capture > tổng (price + freight) → `payment_mismatch`
6. nhiều capture, tổng bằng tiền hàng + ship, và khách khiếu nại về tiền → `valid_split_payment`
7. còn lại kiểm giao hàng: trễ (theo ngày lịch) → `late_delivery_seller` nếu `handed_to_carrier_at` > `shipping_limit_date` muộn nhất (so cả giờ), ngược lại `late_delivery_logistics`; giao đúng hạn → `unsupported_claim`; không có evidence giao hàng → `insufficient_evidence`.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | `case` (message, `referenced_order_ids`) | Định tuyến theo intent từ lời khách, chọn nhánh quyết định từ kết quả specialist, ghép output. **Không gọi tool.** | `task_assigned` cho từng agent; output nháp gửi verifier |
| Order/item | `order_id` | `get_order`, `get_order_items`: đơn có tồn tại, trạng thái, item, seller, tổng tiền hàng + ship, `shipping_limit_date` muộn nhất | `handoff` `ORDER_FOUND`/`ORDER_NOT_FOUND` |
| Payment | `order_id`, tổng tiền hàng | `get_payments`: tổng capture, phát hiện capture trùng / thu thừa / trả nhiều phần | `handoff` `DUPLICATE_CAPTURE`/`OVERCHARGE`/`VALID_SPLIT`/`PAYMENT_MATCHES_ORDER` |
| Refund | `order_id` | `get_refunds`: refund failed/pending | `handoff` `REFUND_FAILED`/`REFUND_PENDING`/`NO_REFUND` |
| Shipment | `order_id`, order data, limit muộn nhất | `get_shipment`; khi `delivered_at` hai nguồn lệch thì `get_policy(data_sources)`; tính trễ theo ngày lịch và lỗi bàn giao theo giờ | `handoff` `DELIVERED_LATE`/`DELIVERED_ON_TIME`/`SHIPMENT_NOT_FOUND`, kèm `data_conflicts` |
| Policy | topic, mã quyết định | `get_policy(topic)` (`refund`, `refund_sla`, `payments`, `late_delivery`) | `policy_decided` + `handoff` |
| Verifier | output nháp, tập ref đã nhận trong case | Kiểm invariant mục 6. **Không gọi tool.** | `verification_completed` `PASS` hoặc `DOWNGRADED_<lý do>` |

Quyền gọi tool: mỗi agent chỉ gọi tool trong miền của mình (cột Trách nhiệm). Ngoại lệ có chủ đích: shipment-agent được gọi `get_policy(data_sources)` vì chỉ nó phát hiện được xung đột ngày giao. `get_seller`, `get_customer`, `get_product` không cần cho 11 loại vấn đề nên không agent nào gọi.

## 3. Giao tiếp giữa các agent

- **Envelope:** mỗi specialist là một hàm `async` nhận `CaseContext` (`case_id`, gateway, trace, tập ref đã nhận) và trả về một dict kết quả, gồm evidence gốc và trường đã tính (`finding`, `captured`, `late`, `seller_late`, `conflicts`...). Coordinator chỉ đọc dict này, không tự gọi tool.
- **Correlation:** mọi tool call và trace event đều dùng `case_id` của case đang xử lý. `CaseContext` được tạo mới cho mỗi case, nên evidence không thể lẫn sang case khác. CLI gọi `gateway.forget_case` sau mỗi case.
- **Điều kiện handoff:** agent emit `handoff` sau khi đã emit `tool_result_consumed` cho mọi evidence nó dùng. Coordinator chỉ giao refund-agent khi đơn canceled/unavailable hoặc khách nhắc refund, và chỉ giao shipment-agent khi các nhánh thanh toán/refund không khớp.
- **Timeout / vòng lặp:** luồng là DAG cố định: mỗi agent được giao tối đa một lần mỗi case, không có vòng lặp. Timeout của từng call là 60 s (`RetryPolicy.call_timeout`) ở gateway.
- **Trace:** chỉ ghi event quan sát được (`task_assigned`, `tool_result_consumed`, `handoff`, `policy_decided`, `verification_completed`) cùng decision code. Không ghi lời khách, prompt hay suy luận.

## 4. Evidence lifecycle

1. `CaseContext.fetch` gọi `gateway.call(tool, case_id, ...)`. `EvidenceGateway` đã kiểm response theo `mcp-evidence-response-v1` (sai contract thì raise `invalid_response`).
2. `evidence_ref` được thêm vào `received_refs` của case, và agent emit ngay `tool_result_consumed` với đúng ref đó.
3. `data.found=false` vẫn là evidence hợp lệ (bằng chứng vắng mặt): được trích dẫn khi kết luận `insufficient_evidence`.
4. Coordinator chỉ đưa vào `evidence_refs` của output những ref hỗ trợ kết luận (ví dụ case `duplicate_charge` trích order, items, payments, policy payments). Danh sách được khử trùng lặp.
5. Verifier từ chối mọi ref không nằm trong `received_refs` của case. Ref không bao giờ được tự tạo hay dùng lại giữa các case.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: mỗi request tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Hết lần thử thì `GatewayError(transient)`, case ra `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found | Không: cache âm theo idempotency key | `try_call` để agent hạ cấp kết luận, hoặc fallback của CLI | `FALLBACK_TOOL_NOT_FOUND` |
| Response sai evidence contract | Không | Fallback, không dùng dữ liệu đó | `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Không dùng LLM trong bài này (định tuyến bằng regex) | Không áp dụng | Không áp dụng |
| Source conflict (`order.delivered_at` ≠ `shipment.delivered_at`) | Không | Gọi `get_policy(data_sources)`, dùng nguồn policy chỉ định (shipment), ghi `data_conflicts`, giới hạn confidence ≤ 0,8 | `tool_result_consumed` (`get_policy`), field `data_conflicts` trong output |
| Invalid specialist result / output nháp vi phạm invariant | Không | Verifier hạ cấp: `needs_investigation`, confidence ≤ 0,4, bỏ refund, hành động `ESCALATE_TO_HUMAN_REVIEW` | `verification_completed` `DOWNGRADED_<lý do>` |

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`). Số đo thật: `fault=0.2` có 109 retry và 7/100 case fallback (báo cáo, mục 1).

## 6. Verification invariants

Verifier (`verifier()` trong `workflow.py`) kiểm trước khi chốt:

- **Money totals:** tổng `refund_lines[].amount_brl` = `recommended_refund_brl` (2 chữ số).
- **Evidence ownership:** mọi ref trong output nằm trong `received_refs` của chính case này; output phải có ít nhất một ref.
- **Status/action consistency:** `no_action` thì không có tiền hoàn; `action_required` thì phải có ít nhất một `resolution_action`.
- **Confidence bounds:** confidence trong [0, 1]; `insufficient_evidence` thì confidence ≤ 0,5 và không có tiền hoàn.
- **Entity scope:** `affected_entities` chỉ lấy id từ evidence (order, item, seller từ `get_order_items`; payment reference từ `get_payments`/`get_refunds`; shipment id từ `get_shipment`), không lấy id từ lời khách.
- **Schema:** CLI kiểm output theo `l3a-output-v2` sau khi `solve_case` trả về.

Vi phạm thì hạ cấp kết luận chứ không "sửa cho đẹp". Lần chạy `final`: 100/100 case `PASS`.

## 7. Reproducibility

- Python 3.15.2 (yêu cầu ≥ 3.11), `pip install -e ".[dev]"`; dependency có cận theo `pyproject.toml`.
- Không dùng LLM (`LLM_PROVIDER` để trống), nên kết quả tất định với cùng dữ liệu.
- Xử lý tuần tự từng case (CLI), không có concurrency trong `solve_case`. Không có random trong workflow; jitter retry nằm ở `RetryPolicy`.
- Dữ liệu: `day26-cases-v2.zip` (SHA-256 kiểm trong script) + Olist Kaggle, `day24 build-world` kiểm mã băm.
- Lệnh chạy: `day24 mock-server` (terminal riêng), `day24 run --note "final"`, `day24 validate`, `day24 package`, `day24 verify --mssv 2A202603790`.
- Thời gian: ~10 s cho 100 case ở `fault=0`; ~70 s ở `fault=0.2` (do backoff).
- `MCP_API_KEY` chỉ nằm trong `.env` (không commit).
