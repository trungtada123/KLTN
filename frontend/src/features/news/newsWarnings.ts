import type { QuerySection } from "../../types/api";

const labels: Record<string, string> = {
  claim_validation_failed: "Đã bỏ nhận định không vượt qua kiểm tra bằng chứng.",
  independent_sources_conflict_on_linked_event: "Các nguồn độc lập mâu thuẫn về cùng sự kiện; chưa xác định nguồn nào đúng.",
  publication_time_unknown_excluded: "Đã loại bài chưa xác minh được ngày công bố.",
  news_window_expanded_to_30_days: "Cửa sổ mặc định được mở rộng từ 7 lên 30 ngày vì ít tin phù hợp.",
  no_citable_news_evidence: "Chưa có tin phù hợp với nguồn và thời điểm để dẫn chứng.",
  news_snapshot_not_found: "Không tìm thấy bộ dữ liệu đã chốt được yêu cầu.",
  news_semantic_ranking_unavailable: "Tạm thời chưa xếp hạng được các bài theo câu hỏi.",
  news_semantic_candidate_limit: "Hệ thống đã xếp hạng trong giới hạn số bài của lượt tra cứu này.",
  conditional_impact_hypothesis_unverified: "Kênh ảnh hưởng là giả thuyết có điều kiện, chưa có bằng chứng xác nhận tác động thực tế.",
  news_semantic_model_unavailable_using_bm25: "Mô hình truy hồi nâng cao chưa sẵn sàng; đã dùng cách tìm theo từ khóa.",
  news_llm_ranking_unavailable_using_saved_evidence: "Mô hình sắp xếp tin chưa sẵn sàng; vẫn giữ bằng chứng đã lưu.",
  news_final_synthesis_unavailable: "Chưa tạo được phần tổng hợp cuối; nội dung dựa trên phần xử lý dự phòng và bằng chứng đã lưu.",
  news_final_synthesis_rejected: "Phần tổng hợp cuối chưa vượt qua kiểm tra; hãy đọc từng nhận định và bằng chứng nguồn.",
  market_snapshot_not_in_news_manifest: "Bộ dữ liệu tin tức chưa có giá thị trường được chốt cùng thời điểm.",
  multi_source: "Câu trả lời kết hợp nhiều nhánh phân tích.",
  market_and_news_have_separate_provenance: "Dữ liệu thị trường và tin tức có nguồn riêng.",
  trace_persistence_unavailable: "Chưa lưu được phiên bằng chứng để mở lại sau này.",
  event_cancellation_or_retraction_applied_as_of: "Đã xét thông báo hủy hoặc rút lại theo thời điểm phân tích.",
  ongoing_background_has_explicit_effectiveness: "Có bài cũ được giữ vì nguồn ghi rõ khoảng hiệu lực.",
  linked_event_followup_has_exact_status_quote: "Đã tìm được cập nhật trạng thái có đoạn nguồn cho sự kiện cũ.",
  news_source_conflict_detected: "Một số nguồn có thông tin mâu thuẫn; cần đối chiếu trước khi kết luận.",
  gemini_rate_limit: "Mô hình đang tạm hết lượt; câu trả lời dùng bằng chứng sẵn có.",
  ai_query_planner_fallback: "Hệ thống đã dùng cách xử lý dự phòng để tiếp tục trả lời.",
  ai_query_planner_partial_fallback: "Đã xử lý các phần hệ thống nhận diện được. Một số yêu cầu trong câu hỏi chưa được xử lý; bạn có thể hỏi lại từng phần đó.",
};

const queryIssues = new Map([
  ["ai_query_planner_timeout", {
    title: "Hết thời gian phân tích",
    detail: "Đã hết thời gian xác định yêu cầu trước khi truy vấn dữ liệu. Bạn có thể thử lại.",
  }],
  ["ai_query_planner_unavailable", {
    title: "Dịch vụ AI gián đoạn",
    detail: "Dịch vụ AI chưa xử lý được yêu cầu ở bước chọn chức năng. Bạn có thể thử lại.",
  }],
  ["ai_query_planner_rate_limited", {
    title: "Tạm hết lượt phân tích",
    detail: "Dịch vụ AI đang giới hạn lượt gọi ở bước xác định yêu cầu. Bạn có thể thử lại sau.",
  }],
  ["ai_query_plan_invalid", {
    title: "Bước phân tích chưa hợp lệ",
    detail: "Hệ thống chưa kiểm tra thành công kế hoạch truy vấn. Bạn có thể thử lại.",
  }],
  ["query_section_deadline", {
    title: "Hết thời gian xử lý",
    detail: "Phần này đã được chọn nhưng chưa xử lý xong trong thời gian chờ.",
  }],
  ["query_section_unavailable", {
    title: "Dịch vụ tạm gián đoạn",
    detail: "Dịch vụ của phần này chưa xử lý được yêu cầu. Bạn có thể thử lại sau.",
  }],
  ["news_storage_unavailable", {
    title: "Chưa truy cập được kho tin",
    detail: "Kho bằng chứng tin tức đang gián đoạn. Bạn có thể thử lại sau.",
  }],
  ["news_snapshot_integrity_failed", {
    title: "Chưa kiểm chứng được bộ dữ liệu tin",
    detail: "Bộ dữ liệu không khớp phiên bản đã chốt nên chưa dùng để kết luận.",
  }],
  ["news_discovery_unavailable", {
    title: "Chưa cập nhật được tin mới",
    detail: "Chưa thể cập nhật tin từ web. Kết quả còn lại dựa trên bằng chứng đã lưu nếu có.",
  }],
  ["financial_worker_timeout", {
    title: "Hết thời gian xử lý báo cáo",
    detail: "Bộ xử lý báo cáo tài chính chưa trả kết quả trong thời gian chờ.",
  }],
  ["financial_worker_unavailable", {
    title: "Bộ xử lý báo cáo tạm gián đoạn",
    detail: "Chưa kết nối được với bộ xử lý báo cáo tài chính. Bạn có thể thử lại sau.",
  }],
  ["FINANCIAL_REPORT_WORKER_BUSY", {
    title: "Bộ xử lý báo cáo đang bận",
    detail: "Bộ xử lý báo cáo tài chính đang xử lý lượt khác. Bạn có thể thử lại sau.",
  }],
  ["FINANCIAL_REPORT_WORKER_WARMING", {
    title: "Bộ xử lý báo cáo đang khởi động",
    detail: "Bạn có thể thử lại khi bộ xử lý báo cáo tài chính sẵn sàng.",
  }],
  ["query_section_source_limited", {
    title: "Chưa đủ nguồn",
    detail: "Các nguồn đã kiểm chưa đủ bằng chứng để hoàn tất phần này.",
  }],
  ["news_answer_coverage_incomplete", {
    title: "Chưa đủ bằng chứng cho mọi ý",
    detail: "Câu trả lời ghi rõ từng ý đã có nguồn và từng ý chưa xác minh được.",
  }],
  ["query_section_dependency_incomplete", {
    title: "Thiếu kết quả từ bước trước",
    detail: "Phần này cần một kết quả từ bước khác chưa hoàn tất trong cùng lượt hỏi.",
  }],
  ["market_calculation_input_unavailable", {
    title: "Chưa đủ dữ liệu để tính",
    detail: "Thiếu dữ liệu nguồn đã kiểm cho một phần của phép tính nên chưa thể đưa ra kết quả.",
  }],
  ["financial_calculation_operands_or_units_unverified", {
    title: "Chưa xác minh được phép tính",
    detail: "Cần đối chiếu các ô số hoặc đơn vị dùng trong phép tính trên báo cáo.",
  }],
  ["financial_calculation_plan_incomplete", {
    title: "Bước lập phép tính chưa hoàn tất",
    detail: "Hệ thống chưa xác định được thứ tự các toán hạng trước khi tìm nguồn.",
  }],
  ["financial_calculation_comparison_unverified", {
    title: "Chưa xác minh được số để đối chiếu",
    detail: "Cần xác minh thêm số liệu hoặc nguồn dùng để đối chiếu với kết quả tính.",
  }],
]);

const legacyQueryIssueCodes = new Map([
  ["ai_query_unavailable_TimeoutError", "ai_query_planner_timeout"],
  ["ai_query_unavailable_GeminiUnavailable", "ai_query_planner_unavailable"],
  ["ai_query_unavailable_GeminiRateLimitError", "ai_query_planner_rate_limited"],
  ["ai_query_unavailable_ValidationError", "ai_query_plan_invalid"],
  ["request_deadline", "query_section_deadline"],
  ["market_task_deadline_exhausted", "query_section_deadline"],
  ["financial_deadline_exhausted", "financial_worker_timeout"],
  ["FINANCIAL_REPORT_WORKER_TIMEOUT", "financial_worker_timeout"],
  ["FINANCIAL_REPORT_WORKER_UNAVAILABLE", "financial_worker_unavailable"],
  ["FINANCIAL_REPORT_PLANNED_PROTOCOL_UNAVAILABLE", "financial_worker_unavailable"],
  ["FINANCIAL_REPORT_PLANNED_PROTOCOL_INVALID", "financial_worker_unavailable"],
  ["financial_source_or_worker_unavailable", "financial_worker_unavailable"],
  ["domain_execution_error", "query_section_unavailable"],
  ["service_not_enabled", "query_section_unavailable"],
  ["invalid_domain_response", "query_section_unavailable"],
  ["dependency_not_complete", "query_section_dependency_incomplete"],
]);

const operationalIssueCodes = new Set([
  "ai_query_planner_timeout", "ai_query_planner_unavailable", "ai_query_planner_rate_limited",
  "query_section_deadline", "news_storage_unavailable", "news_snapshot_integrity_failed", "news_discovery_unavailable",
  "financial_worker_timeout", "financial_worker_unavailable", "FINANCIAL_REPORT_WORKER_BUSY", "FINANCIAL_REPORT_WORKER_WARMING",
]);

function issueCode(code: string) {
  return legacyQueryIssueCodes.get(code) ?? code;
}

export function queryIssue(code: string) {
  return queryIssues.get(issueCode(code));
}

export function primaryQueryIssue(warnings: string[]) {
  const issue = warnings.find((warning) => operationalIssueCodes.has(issueCode(warning)))
    ?? warnings.find((warning) => issueCode(warning) === "query_section_unavailable");
  return issue ? queryIssue(issue) : warnings.map(queryIssue).find(Boolean);
}

export function sectionWarnings(section: QuerySection): string[] {
  const issues = section.reason && queryIssue(section.reason) ? [section.reason] : [];
  const warnings = [...issues, ...(section.warnings ?? [])];
  if (section.source_status === "not_queried" && section.reason === "planning_incomplete") return warnings;
  if (section.status === "unavailable") {
    const operational = warnings.filter((warning) => issueCode(warning) !== "query_section_source_limited");
    const hasOperationalIssue = operational.some((warning) => (
      operationalIssueCodes.has(issueCode(warning)) || issueCode(warning) === "query_section_unavailable"
    ));
    return hasOperationalIssue ? operational : ["query_section_unavailable", ...operational];
  }
  if (primaryQueryIssue(warnings)) return warnings;
  if (section.status === "source_limited") return ["query_section_source_limited", ...warnings];
  return warnings;
}

export function newsWarningLabel(warning: string): string {
  const issue = queryIssue(warning);
  if (issue) return issue.detail;
  if (labels[warning]) return labels[warning];
  const rss = warning.match(/^RSS discovery failed for (.+)\.$/);
  if (rss) return `Chưa đọc được nguồn cập nhật ${rss[1]}.`;
  const search = warning.match(/^SearxNG discovery failed for (.+)\.$/);
  if (search) return `Tìm kiếm tại ${search[1]} chưa trả kết quả dùng được.`;
  if (warning.startsWith("Article retrieval failed")) return "Một bài tìm được chưa đọc được nội dung gốc nên đã bỏ qua.";
  if (warning.startsWith("News collection reached")) return "Đã hết thời gian cập nhật; chỉ dùng các bài đã xử lý xong.";
  return "Một bước xử lý hoặc nguồn dữ liệu còn hạn chế; hãy kiểm tra bằng chứng trước khi kết luận.";
}
