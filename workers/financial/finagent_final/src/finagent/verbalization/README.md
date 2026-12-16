# Contract Verbalization

`plans.py`, `prompts.py`, `production.py` và `diagnostics.py` dùng exact implementation của `phase_9.ipynb`, cell 18. Thay đổi packaging chỉ là chuẩn hóa định dạng Python và biến notebook globals thành input maps/instance bindings rõ ràng. Đây là contract forward đã được human freeze tại 9.9B, không phải bằng chứng historical producer 9.5 đã được tìm lại.

`build_structured_plans(traces, candidate_sets, e1_plans)` giữ thứ tự QA/evidence, chọn `rounded_result` trước `result`, bảo toàn formula/operands và tạo exact fingerprint. Kiểm thử đối chiếu đủ 50 DEV plans và toàn bộ rendered user prompts với frozen outputs/hashes.

`ProductionVerbalizer.prepare()` giữ ListModels `pageSize=1000`, timeout 120 và exact preferred-model order. Discovery thất bại mới dùng toàn bộ preferred list; discovery thành công nhưng không có preferred model thì không generation. Không có secret trả `WAITING_FOR_GEMINI_SECRET`, không fake answer hay tự tạo abstention khi `LLM_READY=false`.

Generation giữ temperature 0, max tokens 500, JSON MIME, ba attempts tối đa/model và sleep 2/4 giây cho exact retry statuses. Lỗi parsing của textual API response không tạo retry/repair. Schema runtime là historical prompt-only, không thêm validator mới.

Sau khi root orchestration đã persist final answers, gọi `diagnose_answers`. Guard chỉ `DIAGNOSTIC_ONLY`: không gate, retry, repair hoặc mutation. Citation regexp giữ nguyên, kể cả limitation với `[E1, E2]` thay vì `[E1] [E2]`.

`ablation.py` là implementation riêng của cell 20 (Phase9.6b forward freeze). S1 dùng historical structure-aware atomic Top5, không dùng C2/E1 và không giả gọi đây là production prompt. Nó giữ answer-only JSON schema và bốn attempts, kể cả retry parsing khác production. Không import/merge production guard. API ablation là tùy chọn; import package không gọi Gemini.

`source_lineage.json` pin original function/prompt hashes và vị trí source. Kiểm thử dùng fake transport, không gọi API thật hoặc mở ACB Gold.
