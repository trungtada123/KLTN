"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const state = {token: "", session: null, documents: [], documentId: "", pdfUrl: "", pdfBlob: null, pdfUrls: new Set(), pdfDocument: "", pdfAbort: null, pdfPromise: null, busy: false, createdReview: null, review: null, generation: 0};
  const roles = {value: "Giá trị", current: "Kỳ hiện tại", previous: "Kỳ trước", a: "A", b: "B", numerator: "Tử số", denominator: "Mẫu số", part: "Thành phần", total: "Tổng", profit: "Lợi nhuận", revenue: "Doanh thu"};
  const statusNames = {VERIFIED_DRAFT: "Đã xác minh dữ kiện", NEEDS_REVIEW: "Cần rà soát nguồn", NEEDS_CLARIFICATION: "Cần làm rõ câu hỏi", PENDING_HUMAN_REVIEW: "Chờ rà soát", HUMAN_VERIFIED_DRAFT: "Đã được chấp nhận", HUMAN_REJECTED_DRAFT: "Đã bị từ chối"};
  const reasons = {unknown_period: "Chưa xác định được kỳ", unknown_period_kind: "Chưa xác định loại kỳ", unknown_period_start: "Thiếu ngày bắt đầu kỳ", unknown_unit: "Chưa xác định đơn vị", unknown_scope: "Chưa xác định phạm vi báo cáo", missing_grounding: "Thiếu vị trí bằng chứng", no_verified_matching_fact: "Chưa có dữ kiện khớp đầy đủ", ambiguous_binding: "Có nhiều dữ kiện cạnh tranh", query_metadata_incomplete: "Câu hỏi chưa đủ thông tin về kỳ", invalid_or_incomplete_operand_roles: "Vai trò các thành phần chưa đầy đủ", narrative_generation_not_enabled_in_shadow_v11: "Tác vụ diễn giải chưa được mở trong phiên này", cross_scope_operands: "Các thành phần khác phạm vi báo cáo", incompatible_units: "Đơn vị không tương thích", cross_period_operands: "Các thành phần khác kỳ", different_metrics_for_period_change: "Hai kỳ đang dùng chỉ tiêu khác nhau", reversed_or_equal_period_roles: "Thứ tự các kỳ không hợp lệ"};
  const errorNames = {AUTHENTICATION_REQUIRED: "Mã truy cập không hợp lệ hoặc phiên đã hết hạn.", DOCUMENT_ACCESS_DENIED: "Bạn không có quyền truy cập tài liệu này.", RATE_LIMITED: "Đã đạt giới hạn yêu cầu. Vui lòng chờ một phút.", CAPACITY_EXHAUSTED: "Hệ thống đang xử lý yêu cầu khác. Vui lòng thử lại.", INVALID_QUERY_SPEC: "Kế hoạch chưa hợp lệ. Hãy kiểm tra chỉ tiêu, vai trò và kỳ.", TRUSTED_QUERY_SPEC_REQUIRED: "Tài khoản này không được gửi kế hoạch thủ công.", PDF_NOT_REGISTERED: "Chưa đăng ký PDF cho tài liệu này.", DOCUMENT_INTEGRITY_FAILURE: "PDF không khớp bản đã đăng ký. Tài liệu bị khóa.", AUDIT_UNAVAILABLE: "Không lưu được audit. Yêu cầu đã bị chặn.", REVIEW_CONFLICT: "Bản rà soát đã thay đổi. Hãy tải lại trước khi quyết định.", REVIEW_ACCESS_DENIED: "Quyết định này cần người rà soát độc lập.", REVIEW_NOT_FOUND: "Không tìm thấy bản rà soát.", INVALID_REVIEW: "Nhận xét hoặc quyết định rà soát chưa hợp lệ.", REVIEW_NOT_ENABLED: "Phiên này chưa có kho rà soát.", ANSWER_TIMEOUT: "Yêu cầu trả lời đã hết thời gian.", SEARCH_TIMEOUT: "Yêu cầu tra cứu đã hết thời gian.", SERVICE_UNAVAILABLE: "Dịch vụ chưa sẵn sàng. Không có kết quả được xác nhận."};
  function icons() { if (window.lucide) window.lucide.createIcons(); }
  function node(tag, className, text) { const value = document.createElement(tag); if (className) value.className = className; if (text !== undefined) value.textContent = String(text); return value; }
  function icon(name) { const el = node("i"); el.dataset.lucide = name; el.setAttribute("aria-hidden", "true"); return el; }
  function formatPeriod(value) { if (!value) return "Chưa xác định"; return /^\d{4}-\d{2}-\d{2}$/.test(value) ? value.split("-").reverse().join("/") : value; }
  function period(fact) { return fact.period_start ? formatPeriod(fact.period_start) + " – " + formatPeriod(fact.period_end) : formatPeriod(fact.period_end); }
  function message(text) { $("notice").textContent = text; $("notice").hidden = !text; }
  function status(el, value) { el.textContent = statusNames[value] || value || ""; el.className = "status-tag" + (value === "HUMAN_REJECTED_DRAFT" ? " rejected" : value !== "VERIFIED_DRAFT" && value !== "HUMAN_VERIFIED_DRAFT" ? " warning" : ""); }
  function localizedReason(value) { const parts = String(value).split(":"); return (parts.length > 1 ? (roles[parts[0]] || parts[0]) + ": " : "") + (reasons[parts.at(-1)] || parts.at(-1).replace(/_/g, " ")); }
  function showReasons(el, values) { el.replaceChildren(); if (!values?.length) return; const list = node("ul", "reason-list"); values.forEach(value => list.append(node("li", "", localizedReason(value)))); el.append(list); }
  function hasRole(role) { return state.session?.roles?.includes(role); }
  function setBusy(value, button) { state.busy = value; ["search-button", "answer-button", "login-button", "accept-button", "reject-button", "comment-button"].forEach(id => $(id).disabled = value); if (!value && state.review) { const own = state.review.snapshot.created_by === state.session?.principal_id; const pending = state.review.human_review_status === "PENDING_HUMAN_REVIEW"; $("accept-button").disabled = !pending || own || state.review.snapshot.result.status !== "VERIFIED_DRAFT"; $("reject-button").disabled = !pending || own; } if (button) button.classList.toggle("busy", value); }

  async function api(path, {method = "GET", body, signal, pdf = false} = {}) {
    const headers = {Authorization: "Bearer " + state.token};
    if (body !== undefined) headers["Content-Type"] = "application/json";
    let response;
    try { response = await fetch(path, {method, headers, body: body === undefined ? undefined : JSON.stringify(body), credentials: "omit", cache: "no-store", referrerPolicy: "no-referrer", signal}); }
    catch (error) { if (error.name === "AbortError") throw error; throw new Error("Không kết nối được dịch vụ."); }
    if (!response.ok) {
      let detail = "";
      try { const json = await response.json(); detail = typeof json.detail === "string" ? json.detail : ""; } catch (_) {}
      if (response.status === 401 && state.session) logout();
      const error = new Error(errorNames[detail] || (response.status === 409 ? "Bản rà soát đã thay đổi. Hãy tải lại." : response.status === 403 ? "Không có quyền thực hiện thao tác này." : "Yêu cầu bị chặn (HTTP " + response.status + ")."));
      error.status = response.status; throw error;
    }
    if (pdf) {
      if (!response.headers.get("content-type")?.toLowerCase().startsWith("application/pdf")) throw new Error("Dịch vụ không trả về PDF hợp lệ.");
      const blob = await response.blob();
      if (!blob.size || blob.size > 134217728) throw new Error("PDF vượt giới hạn kích thước.");
      const head = await blob.slice(0, 5).text(); if (head !== "%PDF-") throw new Error("Nội dung nhận được không phải PDF.");
      return {blob, hash: response.headers.get("x-document-sha256")};
    }
    return response.json();
  }

  function resetPdf() {
    state.pdfAbort?.abort(); state.pdfAbort = null; state.pdfPromise = null;
    $("pdf-frame").removeAttribute("src"); $("pdf-frame").hidden = true; $("pdf-empty").hidden = false;
    $("pdf-open").disabled = true; $("pdf-status").textContent = "";
    state.pdfUrls.forEach(url => URL.revokeObjectURL(url)); state.pdfUrls.clear();
    state.pdfUrl = ""; state.pdfBlob = null; state.pdfDocument = ""; $("pdf-page").value = "1";
  }
  function logout() {
    state.token = ""; state.session = null; state.generation += 1; state.documents = []; state.documentId = ""; state.createdReview = null; state.review = null;
    resetPdf(); $("login-view").hidden = false; $("workbench").hidden = true; $("logout-button").hidden = true;
    $("access-token").value = ""; $("access-token").type = "password"; $("connection-status").textContent = "Chưa kết nối";
    $("question").value = ""; $("question-count").textContent = "0 / 4000"; $("manual-plan").checked = false; $("plan-editor").hidden = true; $("review-comment").value = "";
    ["operand-editor", "facts-body", "fact-detail", "review-list", "review-trace", "answer-text", "answer-reasons", "bindings-body", "citations", "review-answer", "review-reasons", "review-citations", "review-events", "review-meta", "review-question", "principal-name", "principal-role", "document-select", "document-meta"].forEach(id => $(id).replaceChildren());
    $("answer-section").hidden = true; $("review-content").hidden = true; $("facts-table-wrap").hidden = true; $("facts-empty").hidden = false;
    $("login-error").hidden = true; message(""); setBusy(false);
  }
  $("logout-button").addEventListener("click", logout);
  $("toggle-token").addEventListener("click", () => { const show = $("access-token").type === "password"; $("access-token").type = show ? "text" : "password"; $("toggle-token").setAttribute("aria-label", show ? "Ẩn mã truy cập" : "Hiện mã truy cập"); $("toggle-token").title = show ? "Ẩn mã truy cập" : "Hiện mã truy cập"; });
  $("login-form").addEventListener("submit", async event => {
    event.preventDefault(); if (state.busy) return; state.token = $("access-token").value.trim(); $("access-token").value = ""; $("login-error").hidden = true; setBusy(true, $("login-button"));
    try {
      const session = await api("/v1/session"); const docs = await api("/v1/documents");
      if (!Array.isArray(session.roles) || !Array.isArray(docs.documents) || !docs.documents.length) throw new Error("Phiên chưa được cấp tài liệu.");
      state.session = session; state.documents = docs.documents; state.generation += 1;
      $("document-select").replaceChildren(); docs.documents.forEach(doc => $("document-select").append(new Option(doc.document_id, doc.document_id)));
      $("principal-name").textContent = session.principal_id; $("principal-role").textContent = session.roles.includes("reviewer") ? "Người rà soát" : session.roles.includes("query_spec_operator") ? "Chuyên viên kế hoạch" : "Chuyên viên phân tích";
      $("manual-plan-control").hidden = !hasRole("query_spec_operator"); $("manual-plan").checked = false; $("plan-editor").hidden = true;
      $("login-view").hidden = true; $("workbench").hidden = false; $("logout-button").hidden = false; $("connection-status").textContent = session.tenant_id;
      changeDocument(); setView("analysis"); buildOperands();
    } catch (error) { state.token = ""; state.session = null; $("login-error").textContent = error.message; $("login-error").hidden = false; }
    finally { setBusy(false, $("login-button")); }
  });

  function changeDocument() {
    state.generation += 1; state.documentId = $("document-select").value; state.createdReview = null; resetPdf(); message("");
    const selected = state.documents.find(doc => doc.document_id === state.documentId);
    $("document-meta").textContent = selected ? Number(selected.fact_count).toLocaleString("vi-VN") + " dữ kiện" : "";
    $("answer-section").hidden = true; $("facts-table-wrap").hidden = true; $("fact-detail").hidden = true; $("facts-body").replaceChildren(); $("facts-empty").hidden = false; $("search-count").textContent = "";
  }
  $("document-select").addEventListener("change", changeDocument);
  $("question").addEventListener("input", () => $("question-count").textContent = $("question").value.length + " / 4000");

  async function openPdf(page = 1) {
    if (!state.documentId || !state.token) return;
    const requestedDoc = state.documentId; const generation = state.generation;
    page = Number(page); if (!Number.isInteger(page) || page < 1 || page > 10000) { message("Số trang không hợp lệ."); return; }
    $("pdf-page").value = page;
    if (!state.pdfBlob || state.pdfDocument !== requestedDoc) {
      if (!state.pdfPromise) {
        const controller = new AbortController(); state.pdfAbort = controller; $("pdf-status").textContent = "Đang xác minh và tải PDF...";
        state.pdfPromise = api("/v1/documents/" + encodeURIComponent(requestedDoc) + "/pdf", {pdf: true, signal: controller.signal});
      }
      try {
        const result = await state.pdfPromise;
        if (generation !== state.generation || requestedDoc !== state.documentId) return;
        state.pdfBlob = result.blob;
        state.pdfDocument = requestedDoc; $("pdf-status").textContent = "PDF đã xác minh" + (result.hash ? " · " + result.hash.slice(0, 12) : "");
      } catch (error) { if (generation === state.generation && error.name !== "AbortError") { message(error.message); $("pdf-status").textContent = "Không mở được tài liệu nguồn"; } return; }
      finally { if (generation === state.generation) { state.pdfPromise = null; state.pdfAbort = null; } }
    }
    // Native PDF viewers may ignore fragment-only navigation on an existing blob URL.
    const previousUrl = state.pdfUrl; state.pdfUrl = URL.createObjectURL(state.pdfBlob); state.pdfUrls.add(state.pdfUrl);
    const retirePrevious = () => { if (previousUrl && previousUrl !== state.pdfUrl && state.pdfUrls.has(previousUrl)) { URL.revokeObjectURL(previousUrl); state.pdfUrls.delete(previousUrl); } };
    if (previousUrl) { $("pdf-frame").addEventListener("load", retirePrevious, {once:true}); setTimeout(retirePrevious, 10000); }
    $("pdf-frame").src = state.pdfUrl + "#page=" + page + "&zoom=page-width"; $("pdf-frame").hidden = false; $("pdf-empty").hidden = true; $("pdf-open").disabled = false;
  }
  $("pdf-load").addEventListener("click", () => openPdf(Number($("pdf-page").value)));
  $("pdf-load-empty").addEventListener("click", () => openPdf(1)); $("pdf-go").addEventListener("click", () => openPdf(Number($("pdf-page").value)));
  $("pdf-page").addEventListener("keydown", event => { if (event.key === "Enter") openPdf(Number($("pdf-page").value)); });
  $("pdf-open").addEventListener("click", () => { if (state.pdfUrl) window.open(state.pdfUrl + "#page=" + Number($("pdf-page").value), "_blank", "noopener,noreferrer"); });

  function pageButton(page) { const button = node("button", "icon-button"); button.type = "button"; button.title = "Mở nguồn: trang " + page; button.setAttribute("aria-label", button.title); button.append(icon("file-search")); button.addEventListener("click", event => { event.stopPropagation(); openPdf(Number(page)); }); return button; }
  function appendCitations(target, citations) { target.replaceChildren(); (citations || []).forEach(c => { const line = node("div", "citation-line"); const text = node("div"); text.append(node("strong", "", c.metric || c.source_unit_id), node("span", "muted small", "Trang " + c.page + " · " + c.table_id + " · Hàng " + c.row + ", cột " + c.col)); line.append(icon("quote"), text, pageButton(c.page)); target.append(line); }); icons(); }
  function addMeta(list, label, value) { list.append(node("dt", "", label), node("dd", "", value === null || value === undefined || value === "" ? "Chưa xác định" : value)); }
  function selectFact(candidate, row) {
    document.querySelectorAll("#facts-body tr").forEach(item => item.classList.toggle("selected", item === row));
    const f = candidate.fact; const detail = $("fact-detail"); detail.replaceChildren(); detail.hidden = false;
    const line = node("div", "section-line"); line.append(node("h3", "", f.metric), pageButton(f.page)); detail.append(line);
    const list = node("dl", "metadata-grid"); addMeta(list, "Giá trị gốc", f.raw_value); addMeta(list, "Đơn vị", f.unit); addMeta(list, "Kỳ", period(f)); addMeta(list, "Phạm vi", ({separate:"Riêng",consolidated:"Hợp nhất",unknown:"Chưa xác định"})[f.scope] || f.scope); addMeta(list, "Cơ sở", f.basis); addMeta(list, "Bảng", f.table_title || f.table_id); addMeta(list, "Vị trí", "Trang " + f.page + " · Hàng " + f.row + ", cột " + f.col); addMeta(list, "Source ID", f.source_unit_id); addMeta(list, "Ngữ cảnh", (f.metric_path || []).join(" / ")); detail.append(list, node("blockquote", "source-quote", f.source_quote || f.raw_value)); showReasons(detail.appendChild(node("div")), f.risk_flags); icons();
  }
  function renderFacts(data) {
    const values = data.result?.candidates || []; $("facts-body").replaceChildren(); $("fact-detail").hidden = true; $("facts-table-wrap").hidden = !values.length; $("facts-empty").hidden = !!values.length; $("search-count").textContent = values.length + " dữ kiện";
    if (!values.length) $("facts-empty").querySelector("p").textContent = "Không tìm thấy dữ kiện phù hợp";
    values.forEach(item => { const f = item.fact; const row = node("tr"); row.tabIndex = 0; row.setAttribute("aria-label", f.metric + ", trang " + f.page); row.append(node("td", "muted", item.rank)); const metric = node("td", "metric-cell"); metric.append(node("strong", "", f.metric), node("span", "", f.table_title || f.table_id)); row.append(metric, node("td", "", period(f)), node("td", "numeric", f.raw_value || f.value), node("td", "", f.unit || "-")); const page = node("td"); const button = node("button", "text-button", f.page); button.title = "Mở trang " + f.page; button.addEventListener("click", event => { event.stopPropagation(); openPdf(f.page); }); page.append(button); row.append(page); row.addEventListener("click", () => selectFact(item, row)); row.addEventListener("keydown", event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); selectFact(item, row); }}); $("facts-body").append(row); });
  }
  $("search-button").addEventListener("click", async () => {
    const question = $("question").value; if (!question.trim()) { $("question").reportValidity(); return; } if (state.busy) return;
    const generation = state.generation; message(""); setBusy(true, $("search-button"));
    try { const data = await api("/v1/search", {method:"POST", body:{document_id:state.documentId, query:question, max_results:Number($("max-results").value)}}); if (generation === state.generation) renderFacts(data); }
    catch (error) { if (generation === state.generation) message(error.message); } finally { setBusy(false, $("search-button")); }
  });

  function operandRoles() {
    const task = $("plan-task").value, op = $("plan-operation").value;
    if (task === "lookup") return ["value"];
    if (task === "comparison" || op === "growth_rate") return ["current", "previous"];
    if (["sum", "average"].includes(op)) return ["term_1", "term_2"];
    return ({difference:["a","b"], ratio:["numerator","denominator"], ratio_percentage:["numerator","denominator"], share_percentage:["part","total"], margin:["profit","revenue"]})[op] || [];
  }
  function buildOperand(role, previous = {}) {
    const fragment = $("operand-template").content.cloneNode(true); const row = fragment.querySelector("fieldset"); row.querySelector("legend").textContent = roles[role] || "Thành phần " + role.replace("term_", "");
    const roleSelect = row.querySelector('[data-field="role"]'); const choices = $("plan-operation").value === "difference" && $("plan-task").value === "calculation" ? ["a", "b", "current", "previous"] : [role]; choices.forEach(value => roleSelect.append(new Option(roles[value] || value, value))); roleSelect.value = role;
    row.querySelectorAll("[data-field]").forEach(input => { if (input.dataset.field !== "role" && previous[input.dataset.field] !== undefined && previous[input.dataset.field] !== null) input.value = previous[input.dataset.field]; if (["metric", "period_end"].includes(input.dataset.field)) input.required = $("manual-plan").checked; });
    if (/^term_[3-8]$/.test(role)) { const remove = node("button", "icon-button operand-remove"); remove.type = "button"; remove.title = "Xóa thành phần"; remove.setAttribute("aria-label", remove.title); remove.append(icon("trash-2")); remove.addEventListener("click", () => { const values = operandValues(); values.splice([...$("operand-editor").children].indexOf(row), 1); $("operand-editor").replaceChildren(); values.forEach((value, index) => buildOperand("term_" + (index + 1), value)); $("add-operand").disabled = false; icons(); }); row.insertBefore(remove, row.querySelector(".operand-fields")); }
    $("operand-editor").append(fragment);
  }
  function operandValues() { return [...$("operand-editor").querySelectorAll("fieldset")].map(row => { const item = {}; row.querySelectorAll("[data-field]").forEach(el => item[el.dataset.field] = el.value); return item; }); }
  function buildOperands() { const previous = operandValues(); $("operand-editor").replaceChildren(); operandRoles().forEach((role, index) => buildOperand(role, previous[index] || {})); $("operation-control").hidden = $("plan-task").value !== "calculation"; $("add-operand").hidden = $("plan-task").value !== "calculation" || !["sum", "average"].includes($("plan-operation").value); $("add-operand").disabled = false; }
  $("plan-task").addEventListener("change", buildOperands); $("plan-operation").addEventListener("change", buildOperands);
  $("manual-plan").addEventListener("change", () => { $("plan-editor").hidden = !$("manual-plan").checked; $("operand-editor").querySelectorAll("input[data-field=metric],input[data-field=period_end]").forEach(input => input.required = $("manual-plan").checked); });
  $("add-operand").addEventListener("click", () => { const count = $("operand-editor").children.length; if (count < 8) buildOperand("term_" + (count + 1)); $("add-operand").disabled = $("operand-editor").children.length >= 8; icons(); });
  function makeSpec(question) { return {task:$("plan-task").value, operation:$("plan-task").value === "calculation" ? $("plan-operation").value : null, question, parser:"human_reviewed_operator_v11", operands:operandValues().map(item => ({...item, period_end:item.period_end || null, period_start:item.period_start || null, unit:item.unit || null})), output_unit:null, clarification_reasons:[]}; }
  function renderAnswer(data) {
    const result = data.result; $("answer-section").hidden = false; status($("answer-status"), result.status); $("answer-text").textContent = result.answer_text || "Chưa có đáp án đã xác minh."; showReasons($("answer-reasons"), result.reasons);
    const calculation = result.calculation; $("calculation-line").hidden = !calculation; if (calculation) $("calculation-line").textContent = calculation.formula + " = " + calculation.exact_result + " " + calculation.unit;
    const bindings = Object.entries(result.bindings || {}); $("bindings-wrap").hidden = !bindings.length; $("bindings-body").replaceChildren(); bindings.forEach(([role, value]) => { const row = node("tr"); row.append(node("td", "", roles[role] || role), node("td", "", value.metric), node("td", "", formatPeriod(value.period_end)), node("td", "numeric", value.value), node("td", "", value.unit)); $("bindings-body").append(row); }); appendCitations($("citations"), result.citations);
    state.createdReview = data.review || null; $("draft-review-line").hidden = !data.review; if (data.review) $("draft-review-line").querySelector("span").textContent = statusNames[data.review.human_review_status] || "Chờ rà soát";
  }
  $("question-form").addEventListener("submit", async event => {
    event.preventDefault(); if (state.busy) return; const question = $("question").value; if (!question.trim()) return; const generation = state.generation; const body = {document_id:state.documentId, question};
    if (hasRole("query_spec_operator") && $("manual-plan").checked) body.query_spec = makeSpec(question);
    message(""); setBusy(true, $("answer-button"));
    try { const result = await api("/v1/answer", {method:"POST", body}); if (generation === state.generation) renderAnswer(result); }
    catch (error) { if (generation === state.generation) message(error.message); } finally { setBusy(false, $("answer-button")); }
  });

  function setView(view) { const isReview = view === "review"; $("analysis-view").hidden = isReview; $("review-view").hidden = !isReview; $("review-list-section").hidden = !isReview; $("analysis-tab").classList.toggle("active", !isReview); $("reviews-tab").classList.toggle("active", isReview); message(""); }
  $("analysis-tab").addEventListener("click", () => setView("analysis")); $("reviews-tab").addEventListener("click", async () => { setView("review"); await loadReviews(); });
  async function loadReviews() {
    const generation = state.generation;
    try { const data = await api("/v1/reviews"); if (generation !== state.generation) return; $("review-list").replaceChildren(); const values = data.drafts || []; $("review-count").textContent = values.length || "";
      if (!values.length) $("review-list").append(node("p", "muted small", "Chưa có bản nháp"));
      values.forEach(draft => { const button = node("button", "review-item"); button.type = "button"; button.dataset.draft = draft.draft_id; button.append(node("strong", "", draft.document_id), node("span", "", statusNames[draft.human_review_status] || draft.human_review_status), node("span", "", new Date(draft.created_at).toLocaleString("vi-VN"))); button.addEventListener("click", () => loadReview(draft.draft_id)); $("review-list").append(button); }); }
    catch (error) { if (generation === state.generation) message(error.message); }
  }
  $("refresh-reviews").addEventListener("click", loadReviews); $("open-created-review").addEventListener("click", async () => { if (!state.createdReview) return; setView("review"); await loadReviews(); await loadReview(state.createdReview.draft_id); });
  async function loadReview(id) {
    const generation = state.generation; message("");
    try { const data = await api("/v1/reviews/" + encodeURIComponent(id)); if (generation !== state.generation) return;
      state.review = data; const snapshot = data.snapshot; const result = snapshot.result; $("review-empty").hidden = true; $("review-content").hidden = false; status($("review-status"), data.human_review_status); $("review-meta").textContent = snapshot.document_id + " · " + snapshot.created_by + " · " + new Date(snapshot.created_at).toLocaleString("vi-VN") + "\nSnapshot " + data.snapshot_sha256;
      $("review-question").textContent = snapshot.question; $("review-answer").textContent = result.answer_text || "Chưa có đáp án đã xác minh."; showReasons($("review-reasons"), result.reasons); appendCitations($("review-citations"), result.citations); $("review-trace").textContent = JSON.stringify({query_spec:result.query_spec, bindings:result.bindings, calculation:result.calculation, reasons:result.reasons}, null, 2);
      const own = snapshot.created_by === state.session.principal_id; const pending = data.human_review_status === "PENDING_HUMAN_REVIEW"; const reviewer = hasRole("reviewer"); $("review-form").hidden = !reviewer; $("accept-button").disabled = !pending || own || result.status !== "VERIFIED_DRAFT"; $("reject-button").disabled = !pending || own; $("review-comment").value = "";
      $("review-restriction").textContent = own ? "Quyết định cuối cần người rà soát độc lập." : !reviewer ? "Tài khoản này chưa được cấp quyền quyết định rà soát." : !pending ? "Quyết định đã khóa. Có thể bổ sung nhận xét." : "";
      $("review-events").replaceChildren(); if (!data.events.length) $("review-events").append(node("p", "muted small", "Chưa có quyết định"));
      data.events.forEach(item => { const el = node("div", "review-event"); el.append(node("strong", "", ({accept:"Chấp nhận bản nháp",reject:"Từ chối bản nháp",comment:"Nhận xét"})[item.action]), node("div", "muted small", item.reviewer_id + " · " + new Date(item.timestamp).toLocaleString("vi-VN")), node("p", "", item.comment)); $("review-events").append(el); });
      document.querySelectorAll(".review-item").forEach(button => button.classList.toggle("active", button.dataset.draft === id));
      if (state.documents.some(doc => doc.document_id === snapshot.document_id) && snapshot.document_id !== state.documentId) { $("document-select").value = snapshot.document_id; changeDocument(); }
      icons();
    } catch (error) { if (generation === state.generation) message(error.message); }
  }
  async function reviewAction(action) {
    if (!state.review || state.busy || !hasRole("reviewer")) return; const id = state.review.draft_id; const generation = state.generation; const comment = $("review-comment").value;
    if (action !== "accept" && !comment.trim()) { message("Vui lòng ghi rõ nhận xét."); $("review-comment").focus(); return; }
    message(""); setBusy(true);
    try { await api("/v1/reviews/" + encodeURIComponent(id) + "/events", {method:"POST", body:{expected_revision:state.review.revision, action, comment}}); if (generation === state.generation) { await loadReview(id); await loadReviews(); } }
    catch (error) { if (generation === state.generation) message(error.message); }
    finally { setBusy(false); if (state.review) { const own = state.review.snapshot.created_by === state.session?.principal_id; const pending = state.review.human_review_status === "PENDING_HUMAN_REVIEW"; $("accept-button").disabled = !pending || own || state.review.snapshot.result.status !== "VERIFIED_DRAFT"; $("reject-button").disabled = !pending || own; } }
  }
  $("review-form").addEventListener("submit", event => { event.preventDefault(); reviewAction("accept"); }); $("reject-button").addEventListener("click", () => reviewAction("reject")); $("comment-button").addEventListener("click", () => reviewAction("comment"));
  window.addEventListener("beforeunload", () => { state.token = ""; state.pdfUrls.forEach(url => URL.revokeObjectURL(url)); state.pdfUrls.clear(); state.pdfBlob = null; });
  icons();
})();
