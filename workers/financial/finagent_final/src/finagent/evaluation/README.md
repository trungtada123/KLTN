# Evaluation Sau Prediction Lock

Mọi hàm pure trong module nhận dữ liệu đã được caller cho phép. File-based entrypoint duy nhất là `evaluate_heldout`, dùng `finagent.io.artifacts.verify_prediction_lock` trước mọi Gold content read. Nó kiểm đủ hash/size của manifest, đủ 50 unique prediction IDs và cùng tập IDs ở raw/atomic/trace/plan/candidates trước `allow_heldout_evaluation`. Không có code inference hoặc gọi model trong evaluator mặc định.

Các metric được tách theo historical layer:

- Raw: exact Phase6 evaluator và Phase5 Gold target builder; C1 whole-table page/table matching. MRR chỉ xét persisted raw Top5.
- Atomic: exact Phase9.2b cell6 evaluator, original atomic IDs; MRR xét toàn bộ pool, không chỉ Top5. Gold-row metrics giữ original `table_cell-` predicate.
- Calculation: exact Phase9.4/9.4e operation/formula/operand/role predicates và numeric tolerance. `CalculationAccuracy` đo numeric result, không tự chứng minh operands đúng hoặc executor sai. Role/arithmetic null bị loại khỏi mẫu số; báo riêng Top20 conditional metrics.
- Integrated: exact cell17 Phase9.5 predicates, route-specific window, selection set metrics, metadata-field grounding proxy và failure precedence. Proxy không được gọi là PDF bbox-verified grounding.
- Final answer: exact cell20 numeric atom-presence và token-F1 diagnostic, không phải strict sentence correctness. Không trộn numeric parser này với production cell18 guard.

Gold schema mapping là evaluation-only: canonical `id` của Gold trở thành lookup key `qa_id`; không sửa Gold. Registry có table locator nested trong `table`, được đọc trực tiếp và verify theo source. DEV có thể truyền canonical IDs/Gold calculation spec từ accepted evaluation evidence; các accuracy flags saved không được copy làm prediction.

Trong kiểm thử DEV, toàn bộ 50 per-question layered metrics reproduce đúng historical dicts; raw macro evidence recall .89, atomic .82, calculation 7/12, grounded plan complete 27/50. Đây là kiểm chứng evaluator từ frozen inputs, không thay thế fresh final inference regression do root chạy.

Semantic answer-support manual audit và same-model semantic judge không được giả tự động PASS. Các layer chưa chạy được ghi rõ `MANUAL_EVALUATION_NOT_RUN` hoặc `NOT_RUN_NO_FABRICATED_LABELS`. Oracle-route ablation không chạy thêm inference có Gold route trong benchmark mặc định.

Không sửa pipeline dựa trên held-out metrics. Sai factual Gold chỉ được xử lý bằng erratum/version riêng, không overwrite split đã frozen.
