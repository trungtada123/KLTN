"use strict";

(function (root) {
  const UNKNOWN = "Chưa xác định từ nguồn";
  const TABLE_TAGS = new Set(["table", "thead", "tbody", "tfoot", "tr", "th", "td", "caption", "colgroup", "col"]);
  const STATUS = {
    ANSWER_DRAFT: "Bản nháp · cần rà soát", ABSTAIN: "Chưa đủ căn cứ", CITATION_INVALID_DRAFT: "Trích dẫn cần kiểm tra", NEEDS_REVIEW: "Nguồn mâu thuẫn · cần rà soát",
    PENDING_HUMAN_REVIEW: "Chờ rà soát độc lập", HUMAN_CONFIRMED_DRAFT: "Người rà soát đã xác nhận bản nháp",
    HUMAN_VERIFIED_DRAFT: "Người rà soát đã xác nhận bản nháp", HUMAN_AMENDED_DRAFT: "Người rà soát đã chỉnh sửa bản nháp", HUMAN_REJECTED_DRAFT: "Bản nháp bị từ chối",
    CHANGES_REQUESTED: "Cần chỉnh sửa", HUMAN_CHANGES_REQUESTED: "Cần chỉnh sửa"
  };
  const ERRORS = {
    AUTHENTICATION_REQUIRED: "Mã truy cập không hợp lệ hoặc phiên đã hết hạn.",
    REVIEW_ACCESS_DENIED: "Thao tác này cần người rà soát độc lập có quyền trên tài liệu.",
    REVIEW_CONFLICT: "Bản rà soát đã thay đổi. Hãy mở lại trước khi lưu.",
    REVIEW_REVISION_CONFLICT: "Bản rà soát đã thay đổi. Hãy mở lại trước khi lưu.",
    INVALID_REVIEW_ACTION: "Nội dung rà soát chưa hợp lệ. Hãy kiểm tra nhận xét và quyết định.",
    REVIEW_DRAFT_NOT_FOUND: "Không tìm thấy bản nháp này.",
    PDF_NOT_REGISTERED: "Tài liệu này chưa có PDF được đăng ký.",
    DOCUMENT_INTEGRITY_FAILURE: "Không thể mở PDF vì việc kiểm tra tài liệu chưa thành công.",
    RATE_LIMITED: "Đã đạt giới hạn yêu cầu. Hãy chờ một phút rồi thử lại.",
    CAPACITY_EXHAUSTED: "Chưa nhận thêm câu hỏi vì đang có yêu cầu tạo bản nháp. Bạn vẫn có thể xem nguồn và bản nháp đã lưu; câu hỏi này chưa được tự gửi lại.",
    MODEL_INITIALIZING: "Mô hình tìm kiếm đang được nạp lần đầu. Câu hỏi chưa được nhận; chờ trạng thái sẵn sàng rồi gửi một lần.",
    MODEL_UNAVAILABLE: "Chưa nạp được mô hình tìm kiếm. Bạn vẫn có thể đọc nguồn và bản nháp đã lưu; cần kiểm tra dịch vụ trước khi tạo câu trả lời mới.",
    ANSWER_TIMEOUT: "Quá thời gian chờ; yêu cầu có thể vẫn đang xử lý. Mở Các bản nháp để kiểm tra kết quả trước khi gửi lại.",
    AUDIT_UNAVAILABLE: "Chưa thể lưu lịch sử phiên. Yêu cầu đã được dừng.",
    SERVICE_UNAVAILABLE: "Dịch vụ chưa sẵn sàng. Chưa có bản nháp mới.",
    INVALID_REVIEW: "Nội dung rà soát chưa hợp lệ. Hãy kiểm tra nhận xét và quyết định.",
    DOCUMENT_ACCESS_DENIED: "Tài khoản này chưa được cấp quyền trên tài liệu.",
    REVIEW_NOT_FOUND: "Không tìm thấy bản nháp này.",
    QUERY_SESSION_NOT_FOUND: "Phiên làm rõ không còn tồn tại. Hãy gửi lại câu hỏi với chỉ tiêu và kỳ bạn muốn hỏi.",
    QUERY_SESSION_EXPIRED: "Phiên làm rõ đã hết hạn. Hãy gửi lại câu hỏi với chỉ tiêu và kỳ bạn muốn hỏi.",
    QUERY_SESSION_STALE: "Phiên làm rõ đã thay đổi. Hãy quay lại sửa và gửi lại câu hỏi.",
    QUERY_DOCUMENT_CHANGED_RESET_REQUIRED: "Tài liệu đã thay đổi. Hãy gửi lại câu hỏi trong tài liệu đang chọn.",
    CONFIRMED_QUERY_CONTEXT_REQUIRED: "Yêu cầu chưa được xác định đầy đủ. Hãy gửi lại câu hỏi để làm rõ.",
    QUERY_NOT_AWAITING_CLARIFICATION: "Phiên này không còn chờ làm rõ. Hãy gửi lại câu hỏi.",
    QUERY_OPTION_STALE_OR_UNKNOWN: "Gợi ý này không còn hiệu lực. Hãy gửi lại câu hỏi hoặc nhập ý khác.",
    CLARIFICATION_LIMIT_REACHED: "Đã đạt giới hạn lượt làm rõ. Hãy viết đầy đủ chỉ tiêu, kỳ và phạm vi trong câu hỏi rồi gửi lại.",
    QUESTION_INTERPRETATION_BUSY: "Dịch vụ làm rõ đang xử lý yêu cầu khác. Hãy chờ rồi gửi lại; chưa có yêu cầu tìm nguồn mới.",
    QUESTION_INTERPRETATION_TIMEOUT: "Đã hết thời gian chờ làm rõ. Chưa tạo đáp án; hãy thử lại hoặc viết câu hỏi rõ hơn.",
    QUESTION_INTERPRETATION_UNAVAILABLE: "Dịch vụ làm rõ chưa sẵn sàng. Chưa tạo đáp án; hãy thử lại sau.",
    QUESTION_INTERPRETATION_INVALID: "Chưa xác định được yêu cầu hợp lệ. Hãy sửa câu hỏi rồi gửi lại.",
    QUERY_ALREADY_SUBMITTED_OR_NOT_READY: "Yêu cầu này đã được gửi hoặc chưa sẵn sàng. Mở Các bản nháp để kiểm tra trước khi gửi lại.",
    ANSWER_FAILED_RECONCILE: "Lần tạo đáp án trước chưa có kết quả xác định. Mở Các bản nháp để kiểm tra trước khi gửi lại."
  };
  const RESET_QUERY_CODES = new Set(["QUERY_SESSION_NOT_FOUND", "QUERY_SESSION_EXPIRED", "QUERY_SESSION_STALE", "QUERY_DOCUMENT_CHANGED_RESET_REQUIRED", "CONFIRMED_QUERY_CONTEXT_REQUIRED", "QUERY_NOT_AWAITING_CLARIFICATION", "QUERY_OPTION_STALE_OR_UNKNOWN", "CLARIFICATION_LIMIT_REACHED", "QUERY_ALREADY_SUBMITTED_OR_NOT_READY", "ANSWER_FAILED_RECONCILE"]);
  function asText(value) { return value == null ? "" : typeof value === "object" ? JSON.stringify(value) : String(value); }
  function publicText(value) {
    return asText(value).replace(/\b[A-Za-z]:[\\/][^\s<>"']+/g, "[đường dẫn ẩn]").replace(/\\\\[^\s<>"']+/g, "[đường dẫn ẩn]");
  }
  function escapeHtml(value) { return asText(value).replace(/[&<>"']/g, c => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"})[c]); }
  function setLiteralText(target, value) { target.textContent = publicText(value); return target; }
  // Only table structure is interpreted. Source text, unknown tags and every
  // attribute except bounded spans remain literal text, including forged HTML.
  function sanitizeTableHtml(value) {
    return publicText(value).split(/(<[^>]*>)/g).map(token => {
      const match = token.match(/^<(\/?)\s*([a-z][a-z0-9]*)\b([^>]*)>$/i);
      if (!match || !TABLE_TAGS.has(match[2].toLowerCase())) return escapeHtml(token);
      const tag = match[2].toLowerCase();
      if (match[1]) return tag === "col" ? "" : "</" + tag + ">";
      let attributes = "";
      if (tag === "td" || tag === "th") {
        for (const key of ["rowspan", "colspan"]) {
          const span = match[3].match(new RegExp("(?:^|\\s)" + key + "\\s*=\\s*(?:\"([0-9]{1,3})\"|'([0-9]{1,3})'|([0-9]{1,3})(?=\\s|/|$))", "i"));
          const number = span && Number(span[1] || span[2] || span[3]);
          if (number >= 1 && number <= 100) attributes += " " + key + '="' + number + '"';
        }
      }
      return "<" + tag + attributes + ">";
    }).join("");
  }
  function safePage(value) { const page = Number(value); return Number.isInteger(page) && page >= 1 && page <= 10000 ? page : null; }
  function registeredPdfPath(documentId, documents) {
    const document = documents.find(item => item.document_id === documentId);
    if (!document || document.pdf_available !== true) return null;
    return "/v1/documents/" + encodeURIComponent(document.document_id) + "/pdf";
  }
  function pageImagePath(documentId, page, documents) {
    return registeredPdfPath(documentId, documents) && safePage(page) ? "/v1/documents/" + encodeURIComponent(documentId) + "/pages/" + safePage(page) + "/image" : null;
  }
  function checkedGeometry(value, page) {
    if (!value || value.page !== page || value.coordinate_system !== "NORMALIZED_TOP_LEFT" ||
        !Number.isInteger(value.page_count) || value.page_count < page || value.page_count > 10000 ||
        ![0, 90, 180, 270].includes(value.rotation) ||
        ![value.width, value.height].every(n => typeof n === "number" && Number.isFinite(n) && n > 0 && n <= 20000)) throw new Error("Thông tin hình học của trang PDF chưa hợp lệ.");
    return value;
  }
  function checkedHighlight(value, sourceId, documentId, sourceDocumentId) {
    const grades = ["block", "table", "cell", "unknown"];
    if (!value || value.document_id !== documentId || value.source_id !== sourceId || value.source_document_id !== sourceDocumentId ||
        !safePage(value.pdf_page) || !["LOCATED", "PAGE_ONLY"].includes(value.status) || !grades.includes(value.granularity) ||
        !Array.isArray(value.boxes) || value.boxes.length > 256 || (value.status === "LOCATED") !== (value.boxes.length > 0)) throw new Error("Chưa xác minh được vùng nguồn trên PDF.");
    for (const box of value.boxes) rectangleStyle(box);
    const layered = ["context_regions", "evidence_regions", "related_pages"].some(key => Object.prototype.hasOwnProperty.call(value, key));
    if (layered) {
      if (value.default_view !== "CONTEXT" || !Array.isArray(value.context_regions) || !Array.isArray(value.evidence_regions) || !Array.isArray(value.related_pages) || [value.context_regions, value.evidence_regions, value.related_pages].some(items => items.length > 32)) throw new Error("Các lớp vùng nguồn chưa hợp lệ.");
      const checkedRegion = (region, context) => {
        if (!region || typeof region.source_id !== "string" || !region.source_id || region.source_id.length > 256 || region.source_document_id !== sourceDocumentId || region.pdf_page !== value.pdf_page || !grades.includes(region.granularity) || !Array.isArray(region.boxes) || !region.boxes.length || region.boxes.length > 256) throw new Error("Vùng nguồn không cùng tài liệu hoặc trang.");
        region.boxes.forEach(rectangleStyle);
        if (context && (!["EXPLICIT_TABLE_PARENT", "SOURCE_TABLE", "SOURCE_BLOCK", "EXPLICIT_CHUNK_PARENT"].includes(region.relationship) || !["table", "block"].includes(region.granularity) || typeof region.outside_input !== "boolean")) throw new Error("Chưa xác minh được quan hệ vùng ngữ cảnh.");
        if (!context && (!/^[A-Z]{1,2}$/.test(region.label) || typeof region.selected !== "boolean")) throw new Error("Nhãn bằng chứng chưa hợp lệ.");
        if (region.is_answer_citation !== undefined && typeof region.is_answer_citation !== "boolean") throw new Error("Trạng thái trích nguồn chưa hợp lệ.");
      };
      value.context_regions.forEach(region => checkedRegion(region, true));
      value.evidence_regions.forEach(region => checkedRegion(region, false));
      if ([...value.context_regions, ...value.evidence_regions].reduce((count, region) => count + region.boxes.length, 0) > 256) throw new Error("Số vùng nguồn vượt giới hạn hiển thị.");
      if (value.evidence_regions.some(region => region.selected && region.source_id !== sourceId)) throw new Error("Vùng đang chọn không khớp Source ID.");
      if (value.selected_is_answer_citation !== undefined && typeof value.selected_is_answer_citation !== "boolean") throw new Error("Trạng thái nguồn đang xem chưa hợp lệ.");
      for (const related of value.related_pages) {
        if (!related || !safePage(related.pdf_page) || related.pdf_page === value.pdf_page || !Array.isArray(related.source_ids) || !related.source_ids.length || related.source_ids.length > 32 || !Array.isArray(related.labels) || related.labels.length !== related.source_ids.length || related.source_ids.some(id => typeof id !== "string" || !id || id.length > 256) || related.labels.some(label => !/^[A-Z]{1,2}$/.test(label))) throw new Error("Trang bằng chứng liên quan chưa hợp lệ.");
      }
      if (value.focus_boxes !== undefined) {
        if (!Array.isArray(value.focus_boxes) || value.focus_boxes.length > 256) throw new Error("Vùng nhìn nguồn chưa hợp lệ.");
        value.focus_boxes.forEach(rectangleStyle);
      }
    }
    return value;
  }
  function highlightLayers(selection) {
    if (!selection) return {context:[], evidence:[], related:[]};
    if (Array.isArray(selection.context_regions)) return {context:selection.context_regions, evidence:selection.evidence_regions, related:selection.related_pages};
    return {context:[], evidence:selection.boxes?.length ? [{source_id:selection.source_id, boxes:selection.boxes, granularity:selection.granularity, label:"A", selected:true}] : [], related:[]};
  }
  function focusRegion(selection, mode) {
    const layers = highlightLayers(selection);
    const evidence = layers.evidence.find(region => region.selected) || layers.evidence[0];
    return mode === "DETAIL" ? evidence : layers.context[0] || evidence;
  }
  function viewForRegion(region, mode, viewportWidth, viewportHeight, pageWidth, pageHeight) {
    const box = region?.boxes?.[0];
    if (!box || ![viewportWidth, viewportHeight, pageWidth, pageHeight].every(value => typeof value === "number" && Number.isFinite(value) && value > 0)) return {zoom:100, top:0, left:0};
    rectangleStyle(box);
    const width = box.right - box.left, height = box.bottom - box.top;
    const fit = Math.min(viewportWidth / (pageWidth * width * 1.12), viewportHeight / (pageHeight * height * 1.18));
    const zoom = Math.min(200, Math.max(mode === "DETAIL" ? 100 : 50, Math.floor(fit * 100)));
    const scale = zoom / 100;
    return {zoom, top:Math.max(0, box.top * pageHeight * scale - viewportHeight * .08), left:Math.max(0, box.left * pageWidth * scale - viewportWidth * .06)};
  }
  function rectangleStyle(box) {
    if (!box || ![box.left, box.top, box.right, box.bottom].every(n => typeof n === "number" && Number.isFinite(n) && n >= 0 && n <= 1) || box.right <= box.left || box.bottom <= box.top) throw new Error("Tọa độ vùng nguồn chưa hợp lệ.");
    return {left:(box.left * 100) + "%", top:(box.top * 100) + "%", width:((box.right - box.left) * 100) + "%", height:((box.bottom - box.top) * 100) + "%"};
  }
  function createRequestGate() {
    let sequence = 0;
    return {next() { return ++sequence; }, current(ticket) { return ticket === sequence; }, invalidate() { ++sequence; }};
  }
  function sourceById(result, id) {
    const catalog = result?.source_catalog;
    return catalog && typeof catalog === "object" && Object.prototype.hasOwnProperty.call(catalog, id) && catalog[id] && typeof catalog[id] === "object" ? catalog[id] : null;
  }
  function sourceMetadata(source) {
    const period = source?.period || source?.period_label || (source?.period_start && source?.period_end ? source.period_start + " – " + source.period_end : source?.period_end);
    return {period: publicText(period) || UNKNOWN, unit: publicText(source?.unit || source?.currency) || UNKNOWN};
  }
  function presentableClaims(value) {
    if (!Array.isArray(value)) return [];
    return value.map(claim => {
      const record = claim !== null && typeof claim === "object" && !Array.isArray(claim);
      const ids = record && Array.isArray(claim.source_ids) ? claim.source_ids.filter(id => typeof id === "string" && id.length > 0) : [];
      const validShape = record && typeof claim.text === "string" && Array.isArray(claim.source_ids) && ids.length === claim.source_ids.length;
      return {text:record && typeof claim.text === "string" ? claim.text : asText(claim) || String(claim), source_ids:ids, malformed:!validShape};
    });
  }
  function reviewPermissions(session, review, busy = false) {
    const snapshot = review?.snapshot || {};
    const reviewer = !!session?.roles?.includes("reviewer");
    const own = !!session && snapshot.created_by === session.principal_id;
    const pending = ["PENDING_HUMAN_REVIEW", "CHANGES_REQUESTED", "HUMAN_CHANGES_REQUESTED"].includes(review?.human_review_status);
    const canDecide = reviewer && !!snapshot.created_by && !own && pending && !busy;
    const canConfirm = canDecide && snapshot.result?.status === "ANSWER_DRAFT" && snapshot.result?.citation_validation?.valid === true;
    return {reviewer, own, pending, canComment: reviewer && !busy && !!review, canDecide, canConfirm};
  }
  function createMemoryCredentials() {
    let token = "";
    return {set(value) { token = String(value || "").trim(); }, read() { return token; }, clear() { token = ""; }};
  }
  function checkedQueryDecision(value) {
    const text = item => typeof item === "string" && item.trim().length > 0;
    if (!value || !["SEARCH", "CLARIFY", "NEEDS_REVIEW", "NEEDS_SOURCE"].includes(value.action) || !text(value.session_id) || !Number.isInteger(value.revision) || value.revision < 1 || !text(value.original_question)) throw new Error("Phản hồi làm rõ câu hỏi chưa hợp lệ. Chưa gửi yêu cầu tìm nguồn.");
    if (value.action === "SEARCH") {
      if (!text(value.resolved_question)) throw new Error("Yêu cầu tìm nguồn chưa được xác định. Hãy thử lại hoặc sửa câu hỏi.");
    } else if (value.action === "CLARIFY") {
      if (!text(value.prompt) || !Array.isArray(value.options) || value.options.length > 3) throw new Error("Gợi ý làm rõ chưa hợp lệ. Bạn có thể sửa câu hỏi rồi thử lại.");
      const ids = new Set();
      for (const option of value.options) {
        if (!option || !text(option.id) || !text(option.label) || ids.has(option.id)) throw new Error("Gợi ý làm rõ chưa hợp lệ. Bạn có thể sửa câu hỏi rồi thử lại.");
        ids.add(option.id);
      }
    } else if (!text(value.message || value.prompt) || (value.options && (!Array.isArray(value.options) || value.options.length))) {
      throw new Error("Thông báo dừng làm rõ chưa hợp lệ. Chưa gửi yêu cầu tìm nguồn.");
    }
    return value;
  }
  function queryInterpreterLabel(value) {
    // An interpreter label identifies the request-understanding model. It never
    // certifies a financial answer, and no untrusted model name becomes markup.
    const model = value?.interpreter_model || value?.ai_model;
    return typeof model === "string" && /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$/.test(model) ? "AI làm rõ yêu cầu · " + model : "AI làm rõ yêu cầu";
  }
  // A server-bound session keeps the original request and confirmed choices.
  // Aborting only cancels local waiting; the ticket also rejects late replies.
  function createQuestionFlow(request) {
    let documentId = "", active = null, abort = null, ticket = 0;
    const contexts = new Map();
    function cancel() { ticket += 1; abort?.abort(); abort = null; active = null; }
    async function run(path, body, previous = null) {
      abort?.abort(); const signal = new AbortController(); abort = signal;
      const mine = ++ticket, expectedDocument = documentId;
      try {
        const payload = await request(path, {method:"POST", body, signal:signal.signal});
        if (mine !== ticket || expectedDocument !== documentId) return null;
        const value = checkedQueryDecision(payload);
        if (previous && (value.session_id !== previous.session_id || value.original_question !== previous.original_question)) throw new Error("Phiên làm rõ đã thay đổi. Hãy quay lại câu hỏi gốc.");
        active = value;
        if (value.action === "SEARCH") contexts.set(documentId, value.session_id);
        if (["NEEDS_REVIEW", "NEEDS_SOURCE"].includes(value.action)) contexts.delete(documentId);
        return value;
      } catch (error) {
        if (mine === ticket && expectedDocument === documentId && RESET_QUERY_CODES.has(error.code)) { contexts.delete(documentId); active = null; }
        throw error;
      } finally { if (mine === ticket) abort = null; }
    }
    return {
      get active() { return active; },
      setDocument(value) { cancel(); documentId = value; },
      cancel,
      forgetContext() { contexts.delete(documentId); cancel(); },
      clear() { cancel(); contexts.clear(); documentId = ""; },
      interpret(question) {
        if (!documentId || typeof question !== "string" || !question.trim()) return Promise.reject(new Error("Hãy nhập câu hỏi và chọn tài liệu."));
        active = null;
        const context = contexts.get(documentId);
        return run("/v1/query/interpret", {document_id:documentId, question, ...(context ? {context_session_id:context} : {})});
      },
      resolve({selected_option_id, free_text} = {}) {
        const previous = active;
        if (!previous || previous.action !== "CLARIFY") return Promise.reject(new Error("Không còn câu hỏi cần làm rõ. Hãy gửi lại câu hỏi."));
        const selected = typeof selected_option_id === "string" && selected_option_id.length > 0;
        const typed = typeof free_text === "string" && free_text.trim().length > 0;
        if (selected === typed || (selected && !previous.options.some(item => item.id === selected_option_id))) return Promise.reject(new Error("Chọn một gợi ý hoặc nhập ý làm rõ của bạn."));
        return run("/v1/query/resolve", {document_id:documentId, session_id:previous.session_id, expected_revision:previous.revision, ...(selected ? {selected_option_id} : {free_text})}, previous);
      },
      answerBody() {
        if (!active || active.action !== "SEARCH") throw new Error("Câu hỏi còn cần làm rõ; chưa thể tìm nguồn.");
        return {document_id:documentId, session_id:active.session_id, expected_revision:active.revision};
      }
    };
  }
  function runtimePresentation(value, ownRequest = false) {
    const valid = value && ["LOADING", "READY", "FAILED"].includes(value.model_state) && typeof value.generation_busy === "boolean" && value.requires_human_review === true && value.production_verified === false;
    if (!valid) return {allowed:false, title:"Chưa xác định được trạng thái mô hình", description:"Bấm Kiểm tra trạng thái trước khi gửi câu hỏi. Nguồn và bản nháp đã lưu vẫn có thể mở."};
    if (value.model_state === "FAILED") return {allowed:false, title:"Mô hình tìm kiếm chưa sẵn sàng", description:"Chưa nạp được mô hình. Bạn vẫn có thể xem nguồn và bản nháp đã lưu; cần kiểm tra dịch vụ."};
    if (value.model_state === "LOADING") return {allowed:false, title:"Đang nạp mô hình tìm kiếm lần đầu…", description:"Lần nạp đầu có thể chậm hơn. Câu hỏi chưa được gửi; bạn vẫn có thể xem nguồn và các bản nháp đã lưu."};
    if (ownRequest || value.generation_busy) return {allowed:false, title:"Đang tạo bản nháp…", description:ownRequest ? "Câu hỏi đã được gửi. Nguồn và bản nháp đã lưu vẫn xem được; không cần gửi lại." : "Đang có một yêu cầu tạo bản nháp. Nguồn và bản nháp đã lưu vẫn xem được; câu hỏi mới chưa được gửi."};
    return {allowed:true, title:"Sẵn sàng nhận câu hỏi", description:"Mô hình tìm kiếm đã nạp. Mỗi lần gửi tạo một bản nháp mới để người dùng rà soát."};
  }
  function createApi(credentials, fetcher) {
    return async function request(path, {method = "GET", body, signal, pdf = false, image = false} = {}) {
      if (!/^\/v1\/(?:session|documents|answer|search|drafts|source-highlight|runtime|query)(?:\/|$)/.test(path) || /[\\?#\r\n]/.test(path)) throw new Error("Địa chỉ yêu cầu không hợp lệ.");
      const token = credentials.read();
      if (!token) throw new Error("Hãy kết nối bằng mã truy cập của bạn.");
      const headers = {Authorization: "Bearer " + token};
      if (body !== undefined) headers["Content-Type"] = "application/json";
      let response;
      try { response = await fetcher(path, {method, headers, body: body === undefined ? undefined : JSON.stringify(body), signal, credentials:"omit", cache:"no-store", referrerPolicy:"no-referrer", redirect:"error"}); }
      catch (error) { if (error.name === "AbortError") throw error; throw new Error("Chưa kết nối được dịch vụ. Hãy thử lại."); }
      if (!response.ok) {
        let detail = "";
        try { const payload = await response.json(); detail = typeof payload.detail === "string" ? payload.detail : typeof payload.detail?.code === "string" ? payload.detail.code : ""; } catch (_) {}
        const error = new Error(ERRORS[detail] || (response.status === 401 ? ERRORS.AUTHENTICATION_REQUIRED : response.status === 403 ? "Bạn chưa có quyền thực hiện thao tác này." : response.status === 409 ? ERRORS.REVIEW_CONFLICT : "Yêu cầu chưa thành công (HTTP " + response.status + ")."));
        error.status = response.status; error.code = detail; throw error;
      }
      if (pdf) {
        if (!response.headers.get("content-type")?.toLowerCase().startsWith("application/pdf")) throw new Error("Dịch vụ chưa trả về PDF hợp lệ.");
        const blob = await response.blob();
        if (!blob.size || blob.size > 134217728 || await blob.slice(0, 5).text() !== "%PDF-") throw new Error("Nội dung nhận được không phải PDF hợp lệ.");
        return {blob, hash:response.headers.get("x-document-sha256")};
      }
      if (image) {
        if (!response.headers.get("content-type")?.toLowerCase().startsWith("image/png")) throw new Error("Dịch vụ chưa trả về ảnh trang PDF hợp lệ.");
        const blob = await response.blob();
        const signature = Array.from(new Uint8Array(await blob.slice(0, 8).arrayBuffer()));
        if (!blob.size || blob.size > 33554432 || signature.join(",") !== "137,80,78,71,13,10,26,10") throw new Error("Ảnh trang PDF không hợp lệ.");
        return {blob};
      }
      return response.json();
    };
  }

  const exports = {asText, publicText, escapeHtml, setLiteralText, sanitizeTableHtml, safePage, registeredPdfPath, pageImagePath, checkedGeometry, checkedHighlight, highlightLayers, focusRegion, viewForRegion, rectangleStyle, createRequestGate, sourceById, sourceMetadata, presentableClaims, reviewPermissions, createMemoryCredentials, checkedQueryDecision, queryInterpreterLabel, createQuestionFlow, runtimePresentation, createApi};
  if (typeof module === "object" && module.exports) module.exports = exports;
  if (!root.document) return;

  const $ = id => document.getElementById(id);
  const analystCredentials = createMemoryCredentials();
  const reviewerCredentials = createMemoryCredentials();
  const api = createApi(analystCredentials, (...args) => fetch(...args));
  const reviewerApi = createApi(reviewerCredentials, (...args) => fetch(...args));
  const questionFlow = createQuestionFlow(api);
  const state = {session:null, reviewer:null, documents:[], documentId:"", result:null, question:"", review:null, busy:false, interpreting:false, queryTicket:0, queryHistory:[], queryOriginal:"", queryInput:"", queryHadClarification:false, generating:false, generationGate:createRequestGate(), viewVersion:0, composerByDocument:new Map(), completedAnswer:null, runtime:null, runtimeAt:0, runtimeTimer:null, runtimeAbort:null, runtimeGate:createRequestGate(), runtimePolls:0, runtimeFailures:0, epoch:0, pdfBlob:null, pdfDocument:"", pdfUrl:"", pdfUrls:new Set(), pdfAbort:null, pdfPromise:null, pageAbort:null, pageUrl:"", page:1, pageCount:0, pageSelection:null, pageGate:createRequestGate(), pageMode:"CONTEXT", pageBaseWidth:0, pageBaseHeight:0};
  const el = (tag, className, text) => { const value = document.createElement(tag); if (className) value.className = className; if (text !== undefined) setLiteralText(value, text); return value; };
  const icon = name => { const value = el("i"); value.dataset.lucide = name; value.setAttribute("aria-hidden", "true"); return value; };
  function icons() { if (root.lucide) root.lucide.createIcons(); }
  function notice(text) { $("notice").textContent = publicText(text); $("notice").hidden = !text; }
  function labelStatus(value) { return STATUS[value] || "Bản nháp · cần rà soát"; }
  function reviewClient() { return state.reviewer ? reviewerApi : api; }
  function reviewIdentity() { return state.reviewer || state.session; }
  function documentTitle(id) { const doc = state.documents.find(item => item.document_id === id); return publicText(doc?.title || id); }
  function button(text, className, onClick, iconName) { const value = el("button", className, text); value.type = "button"; if (iconName) value.prepend(icon(iconName)); value.addEventListener("click", onClick); return value; }
  function updateComposer() {
    const clarifying = questionFlow.active?.action === "CLARIFY";
    $("question").readOnly = state.interpreting;
    $("query-cancel").hidden = !state.interpreting;
    $("question-label").textContent = clarifying ? "Nhập ý làm rõ khác" : "Câu hỏi về tài liệu";
    $("question").placeholder = clarifying ? "Nhập ý khác hoặc bổ sung điều bạn muốn hỏi…" : "Bạn muốn tìm hiểu điều gì trong báo cáo này?";
    $("question").setAttribute("aria-describedby", clarifying ? "clarification-prompt" : "document-caption");
    $("answer-button").replaceChildren(document.createTextNode(clarifying ? "Gửi ý làm rõ" : "Tạo bản nháp"), icon("arrow-up-right"));
    $("question-count").textContent = $("question").value.length + " / 4000 ký tự";
    $("clarification-options").children && Array.from($("clarification-options").children).forEach(option => { option.disabled = state.busy; });
    icons();
  }
  function clearQuestionFlow(restoreOriginal = false) {
    const original = state.queryOriginal;
    questionFlow.cancel(); state.queryTicket += 1; state.interpreting = false;
    state.queryHistory = []; state.queryOriginal = ""; state.queryInput = ""; state.queryHadClarification = false;
    $("query-history").hidden = true; $("clarification-panel").hidden = true; $("query-status").hidden = true;
    $("confirmed-summary").textContent = ""; $("confirmed-summary").hidden = true;
    $("clarification-history").replaceChildren(); $("clarification-options").replaceChildren(); $("resolved-query").hidden = true;
    $("query-ai-label").textContent = queryInterpreterLabel(null);
    if (restoreOriginal && original) { $("question").value = original; state.composerByDocument.set(state.documentId, original); }
    updateComposer();
  }
  function renderQueryDecision(value) {
    $("query-ai-label").textContent = queryInterpreterLabel(value);
    state.queryOriginal = value.original_question;
    $("query-original").textContent = value.original_question;
    $("clarification-history").replaceChildren();
    state.queryHistory.forEach(turn => {
      const item = el("li", "clarification-turn");
      item.append(el("p", "clarification-turn-prompt", turn.prompt), el("p", "clarification-turn-reply", turn.reply));
      $("clarification-history").append(item);
    });
    const clarifying = value.action === "CLARIFY";
    const terminal = ["NEEDS_REVIEW", "NEEDS_SOURCE"].includes(value.action);
    $("clarification-panel").hidden = !clarifying;
    $("resolved-query").hidden = clarifying || terminal;
    $("query-history").hidden = !(clarifying || terminal || state.queryHadClarification || value.resolved_question !== value.original_question);
    const slotNames = {metric:"Chỉ tiêu",primary_period:"Mốc cần xem",comparison_period:"Mốc đối chiếu",comparison_relation:"Cách đối chiếu",scope:"Phạm vi"};
    const slots = value.confirmed_slots && typeof value.confirmed_slots === "object" ? value.confirmed_slots : {};
    const summary = Object.entries(slotNames).flatMap(([key,label]) => {
      const item = slots[key]; const text = typeof item === "string" ? item : item?.label || item?.value;
      return typeof text === "string" && text.trim() ? [label + ": " + text] : [];
    });
    $("confirmed-summary").textContent = summary.length ? "Đã xác nhận — " + summary.join("; ") : "";
    $("confirmed-summary").hidden = !summary.length;
    $("clarification-options").replaceChildren();
    if (clarifying) {
      state.queryHadClarification = true;
      $("clarification-prompt").textContent = value.prompt;
      value.options.forEach(option => {
        const choice = button(option.label, "clarification-choice", () => submitQuestionChoice({selected_option_id:option.id}, option.label));
        choice.disabled = state.busy;
        $("clarification-options").append(choice);
      });
      $("question").value = "";
    } else if (terminal) {
      $("query-status").textContent = value.message || value.prompt;
      $("query-status").hidden = false;
      $("question").value = value.original_question;
      state.composerByDocument.set(state.documentId, value.original_question);
    } else {
      $("resolved-question").textContent = value.resolved_question;
      $("question").value = value.original_question;
      state.composerByDocument.set(state.documentId, value.original_question);
    }
    updateComposer();
  }
  function setBusy(value) {
    state.busy = value;
    ["login-button", "review-login-button"].forEach(id => $(id).disabled = value);
    $("document-select").disabled = value && !state.interpreting;
    $("drafts-button").disabled = value && !state.generating;
    $("open-review-button").disabled = !state.review?.draft_id || (value && !state.generating);
    updateRuntimePanel();
    updateReviewPermissions();
    updateComposer();
  }
  function updateRuntimePanel() {
    $("runtime-panel").hidden = !state.session;
    const presentation = runtimePresentation(state.runtime, state.generating);
    $("runtime-title").textContent = presentation.title;
    $("runtime-description").textContent = presentation.description;
    if (state.interpreting) {
      $("runtime-title").textContent = "AI đang phân tích câu hỏi…";
      $("runtime-description").textContent = "Đang làm rõ ý định, chưa tìm nguồn hay tạo đáp án tài chính. Bạn có thể hủy để sửa câu hỏi hoặc đổi tài liệu.";
    }
    $("answer-button").disabled = !state.session?.roles?.includes("analyst") || state.busy || (questionFlow.active?.action !== "CLARIFY" && !presentation.allowed);
    $("pending-answer-button").hidden = !state.completedAnswer;
  }
  function stopRuntimePolling() {
    clearTimeout(state.runtimeTimer); state.runtimeTimer = null;
    state.runtimeAbort?.abort(); state.runtimeAbort = null; state.runtimeGate.invalidate();
  }
  function scheduleRuntimePoll() {
    clearTimeout(state.runtimeTimer); state.runtimeTimer = null;
    if (!state.session || document.hidden || state.runtimePolls >= 120 || state.runtimeFailures >= 5) return;
    if (state.runtime?.model_state === "FAILED" || (state.runtime?.model_state === "READY" && !state.runtime.generation_busy && !state.generating)) return;
    const delay = Math.min(30000, 5000 * Math.max(1, state.runtimeFailures));
    state.runtimeTimer = setTimeout(() => { state.runtimeTimer = null; void refreshRuntime(); }, delay);
    state.runtimeTimer?.unref?.();
  }
  async function refreshRuntime() {
    if (!state.session || document.hidden) return false;
    const ticket = state.runtimeGate.next(); state.runtimeAbort?.abort(); state.runtimeAbort = new AbortController();
    $("runtime-refresh").disabled = true;
    try {
      const value = await api("/v1/runtime/status", {signal:state.runtimeAbort.signal});
      if (!state.runtimeGate.current(ticket) || !state.session) return false;
      const presentation = runtimePresentation(value, state.generating);
      if (!value || !["LOADING", "READY", "FAILED"].includes(value.model_state) || typeof value.generation_busy !== "boolean" || value.requires_human_review !== true || value.production_verified !== false) throw new Error("Trạng thái mô hình chưa hợp lệ.");
      state.runtime = value; state.runtimeAt = Date.now(); state.runtimeFailures = 0; state.runtimePolls += 1;
      return presentation.allowed;
    } catch (error) {
      if (state.runtimeGate.current(ticket) && error.name !== "AbortError") {
        state.runtime = null; state.runtimeAt = 0; state.runtimeFailures += 1;
        if (error.status === 401) state.runtimeFailures = 5;
      }
      return false;
    } finally {
      if (state.runtimeGate.current(ticket)) { state.runtimeAbort = null; $("runtime-refresh").disabled = false; updateRuntimePanel(); scheduleRuntimePoll(); }
    }
  }
  $("runtime-refresh").addEventListener("click", () => { state.runtimePolls = 0; state.runtimeFailures = 0; void refreshRuntime(); });
  $("pending-answer-button").addEventListener("click", () => {
    if (!state.completedAnswer || state.generating) return;
    const pending = state.completedAnswer; state.completedAnswer = null;
    if (pending.documentId !== state.documentId) { $("document-select").value = pending.documentId; changeDocument(); }
    renderAnswer(pending.payload, pending.question); updateRuntimePanel();
  });
  document.addEventListener?.("visibilitychange", () => { if (document.hidden) stopRuntimePolling(); else if (state.session) void refreshRuntime(); });
  function updateReviewPermissions() {
    const permissions = reviewPermissions(reviewIdentity(), state.review, state.busy);
    $("comment-button").disabled = !permissions.canComment;
    ["changes-button", "reject-button"].forEach(id => $(id).disabled = !permissions.canDecide);
    $("confirm-button").disabled = !permissions.canConfirm;
    $("corrected-text").disabled = !permissions.canComment; $("review-comment").disabled = !permissions.canComment;
    $("review-restriction").textContent = permissions.own ? "Bạn là người tạo bản nháp này. Xác nhận hoặc từ chối cần một người rà soát khác." : !permissions.reviewer ? "Kết nối bằng mã của người rà soát độc lập để lưu nhận xét hoặc quyết định." : !permissions.pending ? "Bản nháp đã có quyết định. Bạn có thể bổ sung ghi chú; câu trả lời gốc vẫn được giữ nguyên." : !permissions.canConfirm && !state.busy ? "Bản nháp chưa có câu trả lời với trích dẫn hợp lệ để xác nhận. Bạn có thể ghi chú, từ chối hoặc yêu cầu chỉnh sửa." : "Đối chiếu nhận định và trích dẫn trước khi xác nhận bản nháp.";
    $("review-login-form").hidden = !!state.reviewer || !!state.session?.roles?.includes("reviewer");
    $("reviewer-identity").hidden = !permissions.reviewer;
    $("reviewer-name").textContent = publicText(reviewIdentity()?.principal_id || "");
    $("reviewer-logout").hidden = !state.reviewer;
  }
  function switchSourceTab(name) {
    const pdf = name === "pdf";
    $("sources-view").hidden = pdf; $("pdf-view").hidden = !pdf;
    for (const id of ["sources", "pdf"]) { $(id + "-tab").classList.toggle("active", (id === "pdf") === pdf); $(id + "-tab").setAttribute("aria-selected", String((id === "pdf") === pdf)); }
  }
  function resetPdf() {
    state.pdfAbort?.abort(); state.pdfAbort = null; state.pdfPromise = null;
    state.pageAbort?.abort(); state.pageAbort = null; state.pageGate.invalidate();
    $("pdf-image").removeAttribute("src"); $("pdf-overlays").replaceChildren(); $("pdf-viewport").hidden = true; $("pdf-empty").hidden = false;
    $("pdf-open").disabled = true; $("pdf-status").textContent = ""; $("pdf-page").value = "1";
    $("pdf-locator").hidden = true; $("pdf-locator").textContent = "";
    $("pdf-selected-source").hidden = true; $("pdf-selected-quote").textContent = "";
    $("pdf-layer-controls").hidden = true; $("pdf-evidence-list").replaceChildren(); $("pdf-evidence-list").hidden = true; $("pdf-related-pages").replaceChildren(); $("pdf-related-pages").hidden = true;
    $("pdf-prev").disabled = true; $("pdf-next").disabled = true; $("pdf-page-count").textContent = "";
    $("pdf-page-surface").style.width = "100%"; $("pdf-zoom").value = "100";
    state.pdfUrls.forEach(url => URL.revokeObjectURL(url)); state.pdfUrls.clear();
    state.pdfBlob = null; state.pdfDocument = ""; state.pdfUrl = ""; state.pageUrl = ""; state.pageSelection = null; state.pageCount = 0; state.page = 1; state.pageMode = "CONTEXT"; state.pageBaseWidth = 0; state.pageBaseHeight = 0;
  }
  function resetAnswer() {
    state.result = null; state.review = null; state.question = "";
    ["answer-section", "review-section", "drafts-section", "source-focus", "answer-loading"].forEach(id => $(id).hidden = true);
    $("answer-empty").hidden = false; $("sources-empty").hidden = false;
    ["top5-list", "source-focus", "claims", "answer-text", "review-events", "draft-list"].forEach(id => $(id).replaceChildren());
    $("top5-count").textContent = "0"; $("corrected-text").value = ""; $("review-comment").value = "";
  }
  function changeDocument() {
    if (state.documentId) state.composerByDocument.set(state.documentId, questionFlow.active?.action === "CLARIFY" ? state.queryOriginal : $("question").value);
    const wasInterpreting = state.interpreting; clearQuestionFlow();
    state.epoch += 1; state.documentId = $("document-select").value; resetPdf(); resetAnswer(); notice(""); switchSourceTab("sources");
    questionFlow.setDocument(state.documentId);
    state.viewVersion += 1; $("question").value = state.composerByDocument.get(state.documentId) || "";
    $("question-count").textContent = $("question").value.length + " / 4000 ký tự";
    $("document-caption").textContent = documentTitle(state.documentId); $("pdf-document-name").textContent = documentTitle(state.documentId);
    $("pdf-load").disabled = !registeredPdfPath(state.documentId, state.documents);
    $("open-pdf-empty").disabled = !registeredPdfPath(state.documentId, state.documents);
    if (wasInterpreting) setBusy(false);
  }
  function logout() {
    clearQuestionFlow(); questionFlow.clear();
    stopRuntimePolling(); state.runtime = null; state.runtimeAt = 0; state.runtimePolls = 0; state.runtimeFailures = 0;
    state.generationGate.invalidate(); state.generating = false; state.completedAnswer = null; state.composerByDocument.clear();
    state.epoch += 1; analystCredentials.clear(); reviewerCredentials.clear(); state.session = null; state.reviewer = null; state.documents = []; state.documentId = ""; resetPdf(); resetAnswer();
    $("access-token").value = ""; $("review-token").value = ""; $("question").value = ""; $("question-count").textContent = "0 / 4000 ký tự"; $("document-select").replaceChildren(); $("session-label").textContent = "";
    $("login-view").hidden = false; $("workbench").hidden = true; $("logout-button").hidden = true; notice(""); setBusy(false);
  }
  $("login-form").addEventListener("submit", async event => {
    event.preventDefault(); if (state.busy) return;
    analystCredentials.set($("access-token").value); $("access-token").value = ""; $("login-error").hidden = true; setBusy(true);
    try {
      const session = await api("/v1/session"); const payload = await api("/v1/documents");
      if (!session.principal_id || !Array.isArray(session.roles) || !Array.isArray(payload.documents) || !payload.documents.length) throw new Error("Phiên chưa được cấp tài liệu.");
      state.session = session; state.documents = payload.documents;
      $("document-select").replaceChildren(); state.documents.forEach(doc => $("document-select").append(new Option(publicText(doc.title || doc.document_id), doc.document_id)));
      $("session-label").textContent = publicText(session.principal_id) + (session.roles.includes("reviewer") ? " · Người rà soát" : " · Chuyên viên phân tích");
      $("login-view").hidden = true; $("workbench").hidden = false; $("logout-button").hidden = false; changeDocument();
      state.runtimePolls = 0; state.runtimeFailures = 0; await refreshRuntime();
    } catch (error) { analystCredentials.clear(); state.session = null; $("login-error").textContent = error.message; $("login-error").hidden = false; }
    finally { setBusy(false); icons(); }
  });
  $("logout-button").addEventListener("click", logout);
  $("document-select").addEventListener("change", changeDocument);
  $("question").addEventListener("input", () => { $("question-count").textContent = $("question").value.length + " / 4000 ký tự"; if (state.documentId && questionFlow.active?.action !== "CLARIFY") state.composerByDocument.set(state.documentId, $("question").value); });
  document.querySelectorAll("[data-question]").forEach(value => value.addEventListener("click", () => { if (state.busy) return; clearQuestionFlow(); $("question").value = value.dataset.question; $("question").dispatchEvent(new Event("input")); $("question").focus(); }));
  function cancelQuestionEdit() { if (state.generating) return; clearQuestionFlow(true); setBusy(false); notice(""); $("question").focus(); }
  $("clarification-cancel").addEventListener("click", cancelQuestionEdit);
  $("query-cancel").addEventListener("click", cancelQuestionEdit);
  $("sources-tab").addEventListener("click", () => switchSourceTab("sources"));
  $("pdf-tab").addEventListener("click", () => switchSourceTab("pdf"));

  async function ensureOriginalPdf(documentId, epoch) {
    if (state.pdfBlob && state.pdfDocument === documentId) return;
    const path = registeredPdfPath(documentId, state.documents); if (!path) return;
    if (!state.pdfPromise) { state.pdfAbort = new AbortController(); state.pdfPromise = api(path, {pdf:true, signal:state.pdfAbort.signal}); }
    try {
      const payload = await state.pdfPromise;
      if (epoch !== state.epoch || documentId !== state.documentId) return;
      state.pdfBlob = payload.blob; state.pdfDocument = documentId; state.pdfUrl = URL.createObjectURL(payload.blob); state.pdfUrls.add(state.pdfUrl); $("pdf-open").disabled = false;
    } catch (error) { if (epoch === state.epoch && error.name !== "AbortError") $("pdf-open").title = "Chưa tải được PDF gốc; có thể thử mở trang lại."; }
    finally { if (epoch === state.epoch) { state.pdfPromise = null; state.pdfAbort = null; } }
  }
  function showPageSelection(selection, source) {
    const located = selection?.status === "LOCATED";
    $("pdf-locator").hidden = !selection;
    $("pdf-selected-source").hidden = !source;
    $("pdf-selected-quote").textContent = publicText(source?.quote || source?.text || "");
    $("pdf-selected-label").textContent = selection ? publicText(selection.source_id) + " · Trích dẫn đầy đủ" : "Trích dẫn đang chọn";
    const grade = {cell:"ô dữ liệu", table:"bảng", block:"khối nội dung", unknown:"vùng nguồn"}[selection?.granularity] || "vùng nguồn";
    const layers = highlightLayers(selection);
    $("pdf-locator").textContent = selection ? publicText(selection.source_id) + " · Trang " + selection.pdf_page + (located ? " · Nguồn theo " + grade + " từ tài liệu" : " · Chỉ xác định được trang; chưa có vùng nguồn chính xác") + (layers.context.length ? " · Khung xanh là ngữ cảnh nguồn" : " · Chưa có vùng ngữ cảnh cha được xác định") + (selection.selected_is_answer_citation === false ? " · Nguồn đang xem, chưa được đáp án trích" : "") : "";
    $("pdf-layer-controls").hidden = !selection || !(layers.context.length || layers.evidence.length);
    $("pdf-context-focus").disabled = !layers.context.length;
    $("pdf-detail-focus").disabled = !layers.evidence.length;
    $("pdf-overlays").replaceChildren();
    const addRegions = (regions, context) => {
      for (const region of regions) for (const [index, box] of region.boxes.entries()) {
        const mark = el("div", context ? "pdf-context-highlight" : "pdf-highlight" + (region.selected ? " pdf-highlight-selected" : " pdf-highlight-related"));
        Object.assign(mark.style, rectangleStyle(box));
        mark.dataset.sourceId = region.source_id;
        mark.setAttribute("role", "img");
        const description = context ? "Ngữ cảnh nguồn · " + (region.granularity === "table" ? "Bảng" : "Khối văn bản") : "Nguồn " + region.label;
        mark.setAttribute("aria-label", description + " · " + publicText(region.source_id) + " · Vùng " + (index + 1));
        $("pdf-overlays").append(mark);
      }
    };
    addRegions(layers.context, true); addRegions(layers.evidence, false);
    $("pdf-evidence-list").replaceChildren(); $("pdf-evidence-list").hidden = !layers.evidence.length;
    for (const region of layers.evidence) {
      const target = button("Nguồn " + region.label + " · " + region.source_id, "text-button evidence-chip" + (region.selected ? " selected" : ""), () => openPdf(selection.pdf_page, region.source_id));
      target.disabled = !sourceById(state.result, region.source_id);
      target.title = region.is_answer_citation === false ? "Nguồn đang xem, chưa được đáp án trích" : "Nguồn được trích trong câu trả lời; nhãn không xác minh vai trò toán hạng";
      $("pdf-evidence-list").append(target);
    }
    $("pdf-related-pages").replaceChildren(); $("pdf-related-pages").hidden = !layers.related.length;
    if (layers.related.length) {
      $("pdf-related-pages").append(el("span", "pdf-related-caption", "Bằng chứng ở trang khác:"));
      for (const related of layers.related) {
        const id = related.source_ids[0];
        const target = button("Trang " + related.pdf_page + " · Nguồn " + related.labels.join(" / "), "text-button", () => openPdf(related.pdf_page, id), "file-text");
        target.disabled = !sourceById(state.result, id); $("pdf-related-pages").append(target);
      }
    }
  }
  function focusPage(mode) {
    state.pageMode = mode;
    const region = focusRegion(state.pageSelection, mode), view = $("pdf-viewport"), surface = $("pdf-page-surface");
    const fit = viewForRegion(region, mode, view.clientWidth, view.clientHeight, state.pageBaseWidth, state.pageBaseHeight);
    surface.style.width = fit.zoom + "%"; surface.style.minWidth = "0";
    $("pdf-zoom-auto").textContent = (mode === "DETAIL" ? "Chi tiết" : "Toàn cảnh") + " · " + fit.zoom + "%";
    $("pdf-zoom").value = "auto";
    $("pdf-context-focus").setAttribute("aria-pressed", String(mode === "CONTEXT"));
    $("pdf-detail-focus").setAttribute("aria-pressed", String(mode === "DETAIL"));
    view.scrollTop = fit.top; view.scrollLeft = fit.left;
  }
  async function openPdf(page = 1, sourceId = null) {
    page = safePage(page); if (!page) { notice("Số trang PDF chưa hợp lệ."); return; }
    if (!registeredPdfPath(state.documentId, state.documents)) { notice(ERRORS.PDF_NOT_REGISTERED); return; }
    const epoch = state.epoch, documentId = state.documentId;
    state.pageAbort?.abort(); state.pageAbort = new AbortController(); const signal = state.pageAbort.signal;
    const ticket = state.pageGate.next(), current = () => epoch === state.epoch && documentId === state.documentId && state.pageGate.current(ticket);
    state.pageSelection = null; switchSourceTab("pdf"); showPageSelection(null, null); $("pdf-viewport").hidden = true; $("pdf-empty").hidden = true;
    $("pdf-status").textContent = "Đang mở trang PDF và đối chiếu vị trí nguồn…";
    try {
      let selection = null, source = null;
      if (typeof sourceId === "string") {
        source = sourceById(state.result, sourceId);
        if (!source || !state.review?.draft_id) throw new Error("Cần mở bản nháp đã lưu để kiểm vị trí nguồn.");
        const document = state.documents.find(item => item.document_id === documentId);
        const located = await api("/v1/source-highlight", {method:"POST", body:{document_id:documentId, draft_id:state.review.draft_id, source_id:sourceId}, signal});
        if (!current()) return;
        selection = checkedHighlight(located, sourceId, documentId, document.source_document_id); page = selection.pdf_page;
      }
      const imagePath = pageImagePath(documentId, page, state.documents);
      const geometry = checkedGeometry(selection?.page_geometry || await api(imagePath.replace(/\/image$/, "/geometry"), {signal}), page);
      if (!current()) return;
      const payload = await api(imagePath, {image:true, signal});
      if (!current()) return;
      const previousUrl = state.pageUrl, imageUrl = URL.createObjectURL(payload.blob); state.pdfUrls.add(imageUrl); state.pageUrl = imageUrl;
      state.page = page; state.pageCount = geometry.page_count; state.pageSelection = selection;
      $("pdf-page").value = page; $("pdf-page").max = geometry.page_count; $("pdf-page-count").textContent = "/ " + geometry.page_count;
      $("pdf-prev").disabled = page <= 1; $("pdf-next").disabled = page >= geometry.page_count;
      const image = $("pdf-image"); image.width = geometry.width; image.height = geometry.height; image.alt = documentTitle(documentId) + " · Trang " + page;
      image.onload = () => {
        if (!current() || state.pageUrl !== imageUrl) return;
        $("pdf-viewport").hidden = false; $("pdf-empty").hidden = true;
        $("pdf-status").textContent = selection?.status === "LOCATED" ? (selection.selected_is_answer_citation === false ? "Nguồn đang xem, chưa được đáp án trích. " : "") + "Vùng tô màu chỉ vị trí nguồn, không xác nhận đáp án tài chính đã đúng." : "Trang PDF nguồn. Chọn Source ID có vị trí để xem vùng tô màu.";
        if (previousUrl && previousUrl !== imageUrl) { URL.revokeObjectURL(previousUrl); state.pdfUrls.delete(previousUrl); }
        $("pdf-page-surface").style.width = "100%"; $("pdf-page-surface").style.minWidth = "0";
        state.pageBaseWidth = image.clientWidth; state.pageBaseHeight = image.clientHeight;
        focusPage("CONTEXT");
      };
      image.onerror = () => { if (current()) { $("pdf-status").textContent = "Chưa hiển thị được ảnh trang PDF; có thể mở PDF gốc trong tab mới."; $("pdf-empty").hidden = false; } };
      showPageSelection(selection, source); image.src = imageUrl;
      void ensureOriginalPdf(documentId, epoch);
    } catch (error) {
      if (current() && error.name !== "AbortError") { notice(error.message); $("pdf-status").textContent = "Chưa mở được trang hoặc vùng nguồn; chưa hiển thị vùng suy đoán."; $("pdf-empty").hidden = false; }
    }
  }
  $("pdf-go").addEventListener("click", () => openPdf($("pdf-page").value));
  $("pdf-page").addEventListener("keydown", event => { if (event.key === "Enter") openPdf($("pdf-page").value); });
  $("pdf-load").addEventListener("click", () => openPdf($("pdf-page").value));
  $("open-pdf-empty").addEventListener("click", () => openPdf(1));
  $("pdf-prev").addEventListener("click", () => state.page > 1 ? openPdf(state.page - 1) : undefined);
  $("pdf-next").addEventListener("click", () => state.pageCount && state.page < state.pageCount ? openPdf(state.page + 1) : undefined);
  $("pdf-context-focus").addEventListener("click", () => focusPage("CONTEXT"));
  $("pdf-detail-focus").addEventListener("click", () => focusPage("DETAIL"));
  $("pdf-zoom").addEventListener("change", () => { if ($("pdf-zoom").value === "auto") return focusPage(state.pageMode); const zoom = Number($("pdf-zoom").value); if ([50,75,100,125,150,200].includes(zoom)) $("pdf-page-surface").style.width = zoom + "%"; });
  $("pdf-open").addEventListener("click", () => { if (state.pdfUrl) root.open(state.pdfUrl + "#page=" + (safePage($("pdf-page").value) || 1), "_blank", "noopener,noreferrer"); });

  function sourceLink(id) {
    const source = sourceById(state.result, id);
    const value = button(id, "source-link", () => showSource(id, true), "quote");
    value.disabled = !source; value.title = source ? "Đọc trích dẫn và xem vùng nguồn trên PDF" : "Source ID chưa có trong danh mục bằng chứng";
    return value;
  }
  function metadataPair(parent, label, value) {
    const pair = el("div"); pair.append(el("dt", "", label), el("dd", !value || value === UNKNOWN ? "unknown" : "", value || UNKNOWN)); parent.append(pair);
  }
  function appendSafeTable(parent, value) {
    if (!/<table\b/i.test(asText(value))) return;
    const wrap = el("div", "table-wrap"); wrap.innerHTML = sanitizeTableHtml(value); parent.append(wrap);
  }
  function showSource(id, highlight = false) {
    const source = sourceById(state.result, id); if (!source) { notice("Source ID chưa có trong danh mục bằng chứng."); return; }
    const target = $("source-focus"); target.replaceChildren(); target.hidden = false; switchSourceTab("sources");
    const header = el("div", "source-focus-header"); header.append(el("strong", "", id), button("", "icon-button", () => { target.hidden = true; }, "x")); header.lastChild.setAttribute("aria-label", "Đóng trích dẫn");
    const body = el("div", "source-focus-body"); const metadata = el("dl", "source-meta"); const values = sourceMetadata(source);
    metadataPair(metadata, "Trang PDF", safePage(source.pdf_page || source.page)); metadataPair(metadata, "Bảng / vị trí", source.table_id || source.block_id || source.cell_id);
    metadataPair(metadata, "Kỳ theo nguồn", values.period); metadataPair(metadata, "Đơn vị theo nguồn", values.unit);
    if (source.row != null || source.col != null) metadataPair(metadata, "Hàng / cột", (source.row != null ? "Hàng " + source.row : "Hàng chưa rõ") + " · " + (source.col != null ? "Cột " + source.col : "Cột chưa rõ"));
    if (source.cell_id || source.block_id) metadataPair(metadata, "Ô / khối nguồn", source.cell_id || source.block_id);
    if (source.locator_precision) metadataPair(metadata, "Độ chi tiết vị trí", ({cell:"Ô dữ liệu",exact_cell:"Ô dữ liệu",block:"Khối nội dung",table:"Bảng",page:"Trang"})[source.locator_precision] || source.locator_precision);
    body.append(metadata);
    const quote = source.quote || source.text || "Chưa có trích dẫn đầy đủ trong nguồn.";
    appendSafeTable(body, source.table_html || quote);
    body.append(el("blockquote", "source-quote", quote));
    const page = safePage(source.pdf_page || source.page);
    const open = button(page ? "Xem vùng nguồn · trang " + page : "Chưa xác định trang PDF", "secondary-button source-open", () => openPdf(page, id), "scan-text");
    open.disabled = !page || !registeredPdfPath(state.documentId, state.documents); body.append(open);
    target.append(header, body); icons();
    if (root.innerWidth <= 820) target.scrollIntoView({behavior:"smooth", block:"start"});
    if (highlight && page) return openPdf(page, id);
  }
  function evidenceSourceIds(item, index, result) {
    const evidence = result.context?.evidence_top5?.[index];
    const ids = [...(item.source_ids || []), ...(evidence?.source_context?.items || []).map(source => source.source_unit_id || source.source_id)].filter(id => typeof id === "string");
    return [...new Set(ids)].filter(id => sourceById(result, id));
  }
  function renderTop5(result) {
    $("top5-list").replaceChildren(); $("source-focus").hidden = true;
    const top5 = Array.isArray(result.top5) ? result.top5.slice(0, 5) : [];
    $("top5-count").textContent = top5.length; $("sources-empty").hidden = !!top5.length;
    top5.forEach((item, index) => {
      const card = el("article", "context-card"); const head = el("div", "context-head");
      const page = safePage(item.pdf_page || item.page);
      head.append(el("span", "rank", index + 1), el("strong", "context-title", item.table_id || item.chunk_id || "Ngữ cảnh " + (index + 1)));
      const pageButton = button(page ? "Trang " + page : "Chưa rõ trang", "text-button context-page", () => openPdf(page, item)); pageButton.disabled = !page || !registeredPdfPath(state.documentId, state.documents); head.append(pageButton);
      const content = asText(item.content || item.text || result.context?.evidence_top5?.[index]?.text);
      const snippet = content.length > 800 ? content.slice(0, 800) + "…" : content;
      card.append(head, el("div", "context-content", snippet));
      const detail = el("details"); detail.append(el("summary", "", "Đọc toàn bộ ngữ cảnh")); const full = el("div", "context-content");
      if (/<table\b/i.test(content)) appendSafeTable(full, content);
      full.append(el("div", "", content)); detail.append(full); card.append(detail);
      const ids = evidenceSourceIds(item, index, result);
      if (ids.length) { const links = el("div", "source-links"); ids.forEach(id => links.append(sourceLink(id))); card.append(links); }
      $("top5-list").append(card);
    });
    icons();
  }
  function renderAnswer(payload, question) {
    state.pageAbort?.abort(); state.pageGate.invalidate(); state.pageSelection = null; showPageSelection(null, null); switchSourceTab("sources");
    $("pdf-status").textContent = "Chọn Source ID của bản nháp hiện tại để xem vùng nguồn.";
    const result = payload.result || {}; state.result = result; state.question = question;
    $("answer-section").hidden = false; $("answer-empty").hidden = true;
    setLiteralText($("answer-text"), result.answer_text || "Chưa có câu trả lời đủ căn cứ. Hãy đọc nguồn hoặc làm rõ câu hỏi.");
    setLiteralText($("answered-question"), question); $("answer-status").textContent = labelStatus(result.status);
    $("answer-status").className = "status-pill" + (result.status === "CITATION_INVALID_DRAFT" ? " rejected" : "");
    $("model-status").replaceChildren(el("span", "model-tag", "Candidate A"), el("span", "", result.model || "Mô hình chưa được xác định"), el("span", "", "· Bản nháp cần rà soát"));
    $("answer-warning").hidden = !["CITATION_INVALID_DRAFT", "ABSTAIN", "NEEDS_REVIEW"].includes(result.status);
    $("answer-warning").textContent = result.status === "NEEDS_REVIEW" ? "Nguồn được trích có phạm vi khác yêu cầu. Hãy đối chiếu bảng hoặc trang PDF trước khi sử dụng số liệu." : result.status === "CITATION_INVALID_DRAFT" ? "Trích dẫn chưa đáp ứng kiểm tra. Bản nháp cần được đối chiếu lại với nguồn." : "Chưa đủ căn cứ để trả lời. Ngữ cảnh bên cạnh giúp bạn tiếp tục kiểm tra.";
    $("claims").replaceChildren();
    const claims = presentableClaims(result.claims);
    claims.forEach((claim, index) => {
      const card = el("article", "claim"); const content = el("div", "claim-content"); content.append(el("div", "", claim.text));
      const links = el("div", "source-links"); (claim.source_ids || []).forEach(id => links.append(sourceLink(id))); content.append(links);
      if (claim.malformed) content.append(el("p", "muted small", "Nhận định chưa đúng định dạng; cần người rà soát kiểm tra."));
      card.append(el("span", "claim-number", String(index + 1).padStart(2, "0")), content); $("claims").append(card);
    });
    if (!claims.length && Array.isArray(result.citations) && result.citations.length) { const links = el("div", "source-links"); [...new Set(result.citations.map(citation => citation.source_id).filter(Boolean))].forEach(id => links.append(sourceLink(id))); $("claims").append(links); }
    state.review = payload.review || null; $("open-review-button").disabled = !state.review?.draft_id || (state.busy && !state.generating);
    $("review-state-label").textContent = labelStatus(state.review?.human_review_status || "PENDING_HUMAN_REVIEW");
    renderTop5(result); updateReviewPermissions(); icons();
  }
  async function generateResolvedQuestion(decision) {
    const preflightSession = state.session, preflightEpoch = state.epoch;
    setBusy(true);
    await refreshRuntime();
    if (state.session !== preflightSession || state.epoch !== preflightEpoch) return;
    if (!state.session || !runtimePresentation(state.runtime).allowed) { setBusy(false); updateRuntimePanel(); return; }
    const question = decision.resolved_question, epoch = state.epoch, documentId = state.documentId;
    const body = questionFlow.answerBody();
    const generation = state.generationGate.next(), viewVersion = state.viewVersion;
    state.completedAnswer = null; state.generating = true; notice(""); setBusy(true); scheduleRuntimePoll(); $("answer-loading").hidden = false; $("answer-empty").hidden = true;
    try {
      const payload = await api("/v1/query/answer", {method:"POST", body});
      if (state.generationGate.current(generation) && epoch === state.epoch && documentId === state.documentId) {
        if (state.viewVersion === viewVersion) { $("review-section").hidden = true; renderAnswer(payload, question); }
        else { state.completedAnswer = {payload, question, documentId}; notice("Bản nháp mới đã được lưu. Chọn Xem bản nháp mới khi bạn đọc xong nguồn hiện tại."); }
      }
    } catch (error) {
      if (state.generationGate.current(generation) && epoch === state.epoch) {
        if (RESET_QUERY_CODES.has(error.code)) { questionFlow.forgetContext(); clearQuestionFlow(true); }
        notice(error.message); $("answer-empty").hidden = !!state.result;
        if (["CAPACITY_EXHAUSTED", "MODEL_INITIALIZING", "MODEL_UNAVAILABLE"].includes(error.code)) await refreshRuntime();
      }
    } finally {
      if (state.generationGate.current(generation)) {
        state.generating = false; $("answer-loading").hidden = true; setBusy(false); $("open-review-button").disabled = !state.review?.draft_id;
        void refreshRuntime();
      }
    }
  }
  async function submitQuestionChoice(choice = null, reply = "") {
    if (state.busy || !state.session?.roles?.includes("analyst")) return;
    const original = $("question").value.trim();
    const previous = questionFlow.active?.action === "CLARIFY" ? questionFlow.active : null;
    if (!previous && !original) return;
    if (!previous) { clearQuestionFlow(); state.queryOriginal = original; }
    const ticket = ++state.queryTicket, epoch = state.epoch, documentId = state.documentId;
    state.interpreting = true; notice(""); setBusy(true);
    $("query-status").textContent = previous ? "AI đang đọc ý làm rõ của bạn…" : "AI đang phân tích chỉ tiêu, kỳ và phạm vi bạn muốn hỏi…";
    $("query-status").hidden = false;
    try {
      const value = previous ? await questionFlow.resolve(choice || {free_text:original}) : await questionFlow.interpret(original);
      if (!value || ticket !== state.queryTicket || epoch !== state.epoch || documentId !== state.documentId) return;
      if (previous) state.queryHistory.push({prompt:previous.prompt, reply:reply || original});
      state.interpreting = false; $("query-status").hidden = true; setBusy(false);
      renderQueryDecision(value);
      if (value.action === "SEARCH") await generateResolvedQuestion(value);
      else $("question").focus();
    } catch (error) {
      if (ticket === state.queryTicket && epoch === state.epoch && error.name !== "AbortError") {
        if (RESET_QUERY_CODES.has(error.code)) { questionFlow.forgetContext(); clearQuestionFlow(true); setBusy(false); }
        notice(error.message + " Chưa tự gửi câu hỏi phỏng đoán để tạo đáp án.");
      }
    } finally {
      if (ticket === state.queryTicket && epoch === state.epoch) { state.interpreting = false; $("query-status").hidden = !["NEEDS_REVIEW", "NEEDS_SOURCE"].includes(questionFlow.active?.action); if (!state.generating) setBusy(false); }
    }
  }
  $("question-form").addEventListener("submit", event => {
    event.preventDefault();
    if (!$("question").value.trim()) return;
    return submitQuestionChoice();
  });

  function renderReview(review) {
    state.review = review;
    $("review-section").hidden = false; $("review-state").textContent = labelStatus(review.human_review_status) + " · Bản gốc và lịch sử chỉnh sửa được lưu riêng.";
    $("review-state-label").textContent = labelStatus(review.human_review_status);
    $("review-events").replaceChildren();
    const events = Array.isArray(review.events) ? review.events : [];
    if (!events.length) $("review-events").append(el("p", "muted small", "Chưa có nhận xét hoặc quyết định."));
    events.forEach(item => {
      const card = el("article", "review-event");
      card.append(el("strong", "", ({confirm:"Xác nhận bản nháp", reject:"Từ chối bản nháp", request_changes:"Yêu cầu chỉnh sửa", comment:"Ghi chú"})[item.action] || "Ghi nhận rà soát"));
      const date = new Date(item.timestamp || item.created_at);
      card.append(el("div", "event-meta", (item.reviewer_id || item.principal_id || "Người rà soát") + (Number.isNaN(date.valueOf()) ? "" : " · " + date.toLocaleString("vi-VN"))), el("p", "", item.comment));
      if (item.corrected_text) { const correction = el("div", "review-correction"); correction.append(el("span", "", "ĐỀ XUẤT CHỈNH SỬA CỦA NGƯỜI RÀ SOÁT"), document.createTextNode(publicText(item.corrected_text))); card.append(correction); }
      $("review-events").append(card);
    });
    updateReviewPermissions(); icons();
  }
  async function loadReview(id, showAnswer = false) {
    const epoch = state.epoch;
    try {
      const review = await reviewClient()("/v1/drafts/" + encodeURIComponent(id)); if (epoch !== state.epoch) return;
      if (showAnswer) {
        const snapshot = review.snapshot || {};
        if (!state.documents.some(doc => doc.document_id === snapshot.document_id)) throw new Error("Bản nháp này không thuộc danh mục tài liệu được cấp.");
        if (state.generating && snapshot.document_id !== state.documentId) { notice("Đang tạo bản nháp cho tài liệu hiện tại. Bạn có thể mở bản nháp cùng tài liệu; chờ xử lý xong trước khi chuyển tài liệu."); return; }
        if (snapshot.document_id !== state.documentId && state.documents.some(doc => doc.document_id === snapshot.document_id)) { $("document-select").value = snapshot.document_id; changeDocument(); }
        state.viewVersion += 1;
        renderAnswer({result:snapshot.result, review}, snapshot.question || "");
      }
      renderReview(review);
    } catch (error) { if (epoch === state.epoch) notice(error.message); }
  }
  $("open-review-button").addEventListener("click", async () => { if (state.review?.draft_id) { await loadReview(state.review.draft_id); $("review-section").scrollIntoView({behavior:"smooth", block:"start"}); } });
  $("close-review-button").addEventListener("click", () => $("review-section").hidden = true);
  $("review-login-form").addEventListener("submit", async event => {
    event.preventDefault(); if (state.busy) return;
    reviewerCredentials.set($("review-token").value); $("review-token").value = ""; setBusy(true); notice("");
    try { const session = await reviewerApi("/v1/session"); if (!session.roles?.includes("reviewer")) throw new Error("Mã này chưa được cấp quyền rà soát."); state.reviewer = session; if (state.review?.draft_id) await loadReview(state.review.draft_id); }
    catch (error) { reviewerCredentials.clear(); state.reviewer = null; notice(error.message); }
    finally { setBusy(false); }
  });
  $("reviewer-logout").addEventListener("click", () => { reviewerCredentials.clear(); state.reviewer = null; $("review-token").value = ""; updateReviewPermissions(); });
  async function reviewAction(action) {
    const permissions = reviewPermissions(reviewIdentity(), state.review, state.busy);
    if (action === "comment" ? !permissions.canComment : action === "confirm" ? !permissions.canConfirm : !permissions.canDecide) return;
    const comment = $("review-comment").value.trim(), corrected = $("corrected-text").value.trim();
    if (action !== "confirm" && !comment) { notice("Hãy ghi nhận xét trước khi lưu thao tác này."); $("review-comment").focus(); return; }
    const id = state.review.draft_id, epoch = state.epoch; notice(""); setBusy(true);
    try {
      await reviewClient()("/v1/drafts/" + encodeURIComponent(id) + "/events", {method:"POST", body:{expected_revision:state.review.revision, action, comment, ...(corrected ? {corrected_text:corrected} : {})}});
      if (epoch === state.epoch) { $("review-comment").value = ""; $("corrected-text").value = ""; await loadReview(id); notice("Đã lưu rà soát. Câu trả lời gốc của Candidate A được giữ nguyên."); }
    } catch (error) { if (epoch === state.epoch) notice(error.message); }
    finally { if (epoch === state.epoch) setBusy(false); }
  }
  $("review-form").addEventListener("submit", event => { event.preventDefault(); reviewAction("confirm"); });
  $("comment-button").addEventListener("click", () => reviewAction("comment"));
  $("changes-button").addEventListener("click", () => reviewAction("request_changes"));
  $("reject-button").addEventListener("click", () => reviewAction("reject"));
  $("drafts-button").addEventListener("click", async () => {
    const epoch = state.epoch; notice("");
    try {
      const payload = await reviewClient()("/v1/drafts"); if (epoch !== state.epoch) return;
      $("draft-list").replaceChildren(); const drafts = payload.drafts || [];
      if (!drafts.length) $("draft-list").append(el("p", "muted small", "Chưa có bản nháp được lưu trong phiên pilot."));
      drafts.forEach(item => { const value = button("", "draft-item", () => loadReview(item.draft_id, true)); value.append(el("strong", "", item.question || documentTitle(item.document_id)), el("span", "", labelStatus(item.human_review_status))); $("draft-list").append(value); });
      $("drafts-section").hidden = false; $("drafts-section").scrollIntoView({behavior:"smooth", block:"start"});
    } catch (error) { if (epoch === state.epoch) notice(error.message); }
  });
  $("close-drafts").addEventListener("click", () => $("drafts-section").hidden = true);
  root.addEventListener("beforeunload", () => { questionFlow.clear(); stopRuntimePolling(); state.generationGate.invalidate(); analystCredentials.clear(); reviewerCredentials.clear(); state.pdfAbort?.abort(); state.pageAbort?.abort(); state.pageGate.invalidate(); state.pdfUrls.forEach(url => URL.revokeObjectURL(url)); state.pdfUrls.clear(); state.pdfBlob = null; $("access-token").value = ""; $("review-token").value = ""; });
  icons();
})(typeof window === "object" ? window : globalThis);
