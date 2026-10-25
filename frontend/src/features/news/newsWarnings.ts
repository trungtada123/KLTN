const labels: Record<string, string> = {
  claim_validation_failed: "Đã bỏ nhận định không vượt qua kiểm tra bằng chứng.",
  independent_sources_conflict_on_linked_event: "Các nguồn độc lập mâu thuẫn về cùng sự kiện; chưa xác định nguồn nào đúng.",
  publication_time_unknown_excluded: "Đã loại bài chưa xác minh được ngày công bố.",
  news_window_expanded_to_30_days: "Cửa sổ mặc định được mở rộng từ 7 lên 30 ngày vì ít tin phù hợp.",
  no_citable_news_evidence: "Chưa có tin phù hợp với nguồn và thời điểm để dẫn chứng.",
  news_snapshot_not_found: "Không tìm thấy bộ dữ liệu đã chốt được yêu cầu.",
  news_snapshot_integrity_failed: "Bộ dữ liệu không khớp phiên bản đã chốt; chưa dùng để kết luận.",
  news_storage_unavailable: "Kho bằng chứng chưa truy cập được.",
  news_discovery_unavailable: "Tạm chưa cập nhật được tin mới; chỉ dùng bằng chứng đã lưu.",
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
};

export function newsWarningLabel(warning: string): string {
  if (labels[warning]) return labels[warning];
  const rss = warning.match(/^RSS discovery failed for (.+)\.$/);
  if (rss) return `Chưa đọc được nguồn cập nhật ${rss[1]}.`;
  const search = warning.match(/^SearxNG discovery failed for (.+)\.$/);
  if (search) return `Tìm kiếm tại ${search[1]} chưa trả kết quả dùng được.`;
  if (warning.startsWith("Article retrieval failed")) return "Một bài tìm được chưa đọc được nội dung gốc nên đã bỏ qua.";
  if (warning.startsWith("News collection reached")) return "Đã hết thời gian cập nhật; chỉ dùng các bài đã xử lý xong.";
  return "Một bước xử lý hoặc nguồn dữ liệu còn hạn chế; hãy kiểm tra bằng chứng trước khi kết luận.";
}
