import { useEffect, useState, type FormEvent } from "react";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, Database, FileText, History, Newspaper, Server, ShieldCheck, LogOut, RefreshCw, LockKeyhole, ListChecks } from "lucide-react";
import { adminApi, AdminApiError, type AdminSession } from "../api/adminApi";
import { AccessibleDialog } from "../../../frontend/src/components/AccessibleDialog";
import { marketNumber, marketTime } from "../../../frontend/src/features/market/marketPresentation";
import { AdminSnapshotPanel } from "./AdminSnapshotPanel";
import { AdminSsiStatusPanel } from "./AdminSsiStatusPanel";
import { AdminFinancialPanel, AdminNewsEtlPanel, AdminNewsPanel, AdminServicesPanel } from "./AdminSourcesPanels";
import { AdminFinancialEtlPanel } from "./AdminEtlControls";

const tabs = [
  { id: "overview", label: "Tổng quan", icon: Activity },
  { id: "checkpoints", label: "Chất lượng & thử lại", icon: ListChecks },
  { id: "etl", label: "ETL dữ liệu", icon: Database },
  { id: "financial", label: "Kho BCTC", icon: FileText },
  { id: "news", label: "Nguồn Tin tức", icon: Newspaper },
  { id: "services", label: "Tình trạng dịch vụ", icon: Server },
  { id: "audit", label: "Nhật ký quản trị", icon: History },
];
const etlTabs = [
  { id: "market", label: "ETL thị trường" },
  { id: "news", label: "ETL tin tức" },
  { id: "financial", label: "ETL báo cáo tài chính" },
] as const;
type EtlTab = typeof etlTabs[number]["id"];
const phases:Record<string,string> = {ready:"Đã thu thập xong phạm vi",partial:"Còn mã cần thử lại",starting:"Đang khởi động",discovering:"Đang khám phá mã",backfilling:"Đang nạp lịch sử",checking:"Đang kiểm tra",retrying:"Đang chờ thử lại",waiting_configuration:"Cần cấu hình nguồn",stopped:"Đã dừng",not_started:"Chưa khởi động"};
const outcomes:Record<string,string> = {success:"Thành công",ok:"Hoàn tất",denied:"Từ chối",queued:"Đã xếp lượt",
  no_change:"Không thay đổi",already_active:"Đã có lượt đang xử lý",requested:"Đã ghi yêu cầu",
  already_queued:"Đã có lượt trong hàng chờ",applied:"Đã áp dụng",rejected:"Bị từ chối",
  unconfirmed:"Chưa xác nhận", completed:"Hoàn tất", complete:"Hoàn tất", interrupted:"Bị gián đoạn",
  running:"Đang chạy", failed:"Thất bại", partial:"Hoàn tất một phần"};
const actions:Record<string,string> = {login:"Đăng nhập",logout:"Đăng xuất",
  retry_failed_symbols:"Yêu cầu thử lại mã lỗi",refresh_rss:"Yêu cầu thu RSS",
  financial_etl_scan:"Yêu cầu quét nguồn BCTC",financial_etl_schedule:"Cập nhật lịch BCTC"};

export function AdminPage() {
  const cache = useQueryClient();
  const access = useQuery({queryKey:["admin","access"],queryFn:adminApi.access,retry:false});
  const session = useQuery({queryKey:["admin","session"],queryFn:async()=>{try{return await adminApi.session();}catch(error){if(error instanceof AdminApiError && [401,503].includes(error.status))return null;throw error;}},retry:false,refetchInterval:30_000});
  const [username,setUsername] = useState("");
  const [password,setPassword] = useState("");
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  async function login(event:FormEvent) {
    event.preventDefault();setBusy(true);setError("");
    try {const current=await adminApi.login(username,password);cache.setQueryData(["admin","session"],current);}
    catch(cause){setError(cause instanceof Error?cause.message:"Chưa đăng nhập được.");}
    finally{setPassword("");setBusy(false);}
  }
  if(session.data) return <AdminWorkspace session={session.data}/>;
  return <main className="page-shell concept-page admin-page">
    <header className="concept-page-heading"><div><p className="concept-eyebrow">Khu vực riêng cho người vận hành</p><h1>Quản trị hệ thống</h1><p className="concept-page-subtitle">Theo dõi kho dữ liệu và tình trạng dịch vụ Astro Fi.</p></div><span className="concept-source-state"><ShieldCheck size={16}/> Xác thực độc lập</span></header>
    <div className="admin-access-layout"><section className="panel admin-login-panel"><LockKeyhole size={26}/><h2>Đăng nhập quản trị</h2>
      {access.isPending||session.isPending?<p role="status">Đang kiểm tra quyền truy cập…</p>:access.isError||session.isError?<div className="notice error" role="alert"><p>Chưa kiểm tra được khu quản trị.</p><button className="secondary-button" onClick={()=>{void access.refetch();void session.refetch();}}>Thử lại</button></div>:!access.data?.configured?<div className="notice warning"><h3>Chưa thiết lập quản trị</h3><p>Người sở hữu máy chủ cần chạy <code>Admin.ps1 -Local</code> để tự đặt mật khẩu, rồi khởi động lại ứng dụng.</p><p>Hệ thống không có mật khẩu mặc định và không dùng khóa SSI để đăng nhập.</p></div>:<form onSubmit={login}>
        <label htmlFor="admin-username">Tên đăng nhập<input id="admin-username" value={username} onChange={e=>setUsername(e.target.value)} autoComplete="username" maxLength={64} required disabled={busy}/></label>
        <label htmlFor="admin-password">Mật khẩu<input id="admin-password" type="password" value={password} onChange={e=>setPassword(e.target.value)} autoComplete="current-password" maxLength={256} required disabled={busy}/></label>
        {error&&<p className="notice error" role="alert">{error}</p>}
        <button className="primary-button" type="submit" disabled={busy}>{busy?"Đang xác minh…":"Đăng nhập"}</button>
        <p className="admin-fine-print">Phiên tự hết hạn khi không có thao tác. Không chia sẻ tài khoản quản trị.</p>
      </form>}
    </section><section className="admin-scope-note"><p className="concept-eyebrow">Phạm vi quyền hạn</p><h2>Vận hành dữ liệu, tách biệt thông tin riêng</h2><ul><li>Xem sức khỏe collector và độ đầy đủ dữ liệu cổ phiếu.</li><li>Đối chiếu snapshot, dữ liệu cách ly và các lượt ETL.</li><li>Xếp các mã đang lỗi đến lượt thử lại theo giới hạn sẵn có.</li><li>Tra cứu nhật ký thao tác quản trị.</li></ul><p>Khu này không cung cấp quyền xem khóa SSI, hội thoại, danh mục hoặc phiên giao dịch của người dùng.</p><span className="admin-fine-print">Website quản trị độc lập · Astro Fi Admin</span></section></div>
  </main>;
}

function AdminWorkspace({session}:{session:AdminSession}) {
  const cache = useQueryClient();
  const [tab,setTab] = useState("overview");
  const [etlTab, setEtlTab] = useState<EtlTab>("market");
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const status = useQuery({queryKey:["admin","status"],queryFn:adminApi.status,refetchInterval:5000,retry:false});
  useEffect(()=>{if(status.error instanceof AdminApiError && [401,503].includes(status.error.status))void cache.invalidateQueries({queryKey:["admin","session"]});},[status.error,cache]);
  async function logout(){setBusy(true);setError("");try{await adminApi.logout(session.csrf_token);cache.setQueryData(["admin","session"],null);cache.removeQueries({predicate:q=>q.queryKey[0]==="admin"&&q.queryKey[1]!=="session"});}catch(cause){setError(cause instanceof Error?cause.message:"Chưa đăng xuất được.");}finally{setBusy(false);}}
  const state=status.data?.market;
  const workerConfirmed = !status.isError && state?.worker_running;
  function openEtl(next: EtlTab) {
    setEtlTab(next);
    setTab("etl");
  }
  const phaseLabel = status.isError ? "Chưa xác nhận tình trạng bộ thu"
    : state?.phase === "partial" && state.discovery_state === "limited" ? "Phạm vi thu đang bị giới hạn"
    : phases[state?.phase ?? ""] ?? "Đang kiểm tra";
  return <main className="page-shell concept-page admin-page">
    <header className="concept-page-heading"><div><p className="concept-eyebrow">Bảng điều khiển vận hành</p><h1>Quản trị hệ thống</h1><p className="concept-page-subtitle">Dữ liệu thị trường, báo cáo tài chính và tin tức</p></div><div className="admin-header-actions"><span className="admin-principal"><ShieldCheck size={15}/>{session.username}</span><button className="secondary-button" onClick={logout} disabled={busy}><LogOut size={16}/>{busy?"Đang đăng xuất…":"Đăng xuất"}</button></div></header>
    <div className="admin-session-note"><LockKeyhole size={15}/><span>Phiên tối đa đến {marketTime(session.expires_at)}; tự khóa sau {session.idle_minutes} phút không có thao tác thay đổi. Polling không kéo dài phiên.</span></div>
    <nav className="admin-section-nav" aria-label="Các phần quản trị">{tabs.map(({id,label,icon:Icon})=><button key={id} aria-pressed={tab===id} onClick={()=>setTab(id)}><Icon size={17}/>{label}</button>)}</nav>
    {error&&<p className="notice error" role="alert">{error}</p>}
    {status.isError&&<div className="notice error" role="alert"><p>Không đọc được trạng thái quản trị. Phiên có thể đã hết hạn hoặc nguồn tạm thời không khả dụng.</p><button className="secondary-button" onClick={()=>void status.refetch()}>Thử lại</button></div>}
    {tab==="overview"&&<>
      <section className="admin-status-banner"><div><span className={`market-connection-dot${workerConfirmed?" receiving":""}`}/><strong>{phaseLabel}</strong><p>{workerConfirmed?"Bộ thu có tín hiệu và đang giữ quyền thu thập.":"Chưa xác nhận bộ thu đang hoạt động. Dữ liệu đã lưu vẫn được giữ."}</p></div><button className="secondary-button" onClick={()=>void cache.invalidateQueries({queryKey:["admin"]})}><RefreshCw size={16}/> Làm mới</button></section>
      <dl className="market-metrics admin-metrics"><div><dt>Mã trong phạm vi</dt><dd>{marketNumber(state?.expected_count)}</dd><span>{Object.entries(state?.boards??{}).map(([b,n])=>`${b}: ${n}`).join(" · ")}</span></div><div><dt>Có lịch sử</dt><dd>{marketNumber(state?.ready_count)}</dd><span>{marketNumber(state?.history_rows)} dòng hợp lệ</span></div><div><dt>Nguồn chưa có phiên</dt><dd>{marketNumber(state?.no_data_count)}</dd><span>Trong phạm vi ngày thu thập</span></div><div><dt>Chờ nạp / đang lỗi</dt><dd>{marketNumber(state?.pending_count)} / {marketNumber(state?.failed_count)}</dd><span>Giữ checkpoint để tiếp tục</span></div></dl>
      <div className="admin-overview-grid">
        <AdminSsiStatusPanel market={state} ssi={status.data?.ssi} observationFailed={status.isError} />
        <section className="panel"><h2>Chính sách đang áp dụng</h2><dl className="admin-detail-list"><div><dt>Ngày bắt đầu thu lịch sử</dt><dd>{status.data?.policy.history_start.split("-").reverse().join("/") ?? "—"}</dd></div><div><dt>Giới hạn REST</dt><dd>{status.data?.policy.requests_per_second??"—"} yêu cầu/giây</dd></div><div><dt>Đồng thời</dt><dd>{status.data?.policy.concurrency??"—"}</dd></div><div><dt>Lưu báo giá SSI</dt><dd>{status.data?.policy.quote_retention_days??"—"} ngày</dd></div></dl><p>Thiết lập nguồn và giới hạn do người vận hành quản lý trên máy chủ. Trang này không hiển thị khóa, biến môi trường hoặc chuỗi kết nối.</p></section>
      </div>
      <section className="admin-scope-footer"><ShieldCheck size={18}/><p>Không có công cụ SQL tự do, đọc file, xem log thô, xóa snapshot hoặc truy cập dữ liệu cá nhân trong khu quản trị này.</p></section>
    </>}
    {tab==="checkpoints"&&<Checkpoints session={session}/>}
    {tab === "etl" && <>
      <nav className="admin-section-nav admin-etl-nav" aria-label="Các luồng ETL">
        {etlTabs.map(item => <button type="button" key={item.id} aria-pressed={etlTab === item.id}
          onClick={() => setEtlTab(item.id)}>{item.label}</button>)}
      </nav>
      {etlTab === "market" && <div className="market-research-section admin-snapshots">
        <AdminSnapshotPanel market={state} servingId={status.data?.ssi?.history.snapshot_id}
          closedSession={status.data?.ssi?.history.closed_session} />
      </div>}
      {etlTab === "news" && <AdminNewsEtlPanel csrf={session.csrf_token} />}
      {etlTab === "financial" && <AdminFinancialEtlPanel csrf={session.csrf_token} />}
    </>}
    {tab==="financial"&&<AdminFinancialPanel openEtl={() => openEtl("financial")} />}
    {tab==="news"&&<AdminNewsPanel openEtl={() => openEtl("news")} />}
    {tab==="services"&&<AdminServicesPanel/>}
    {tab==="audit"&&<AuditLog/>}
  </main>;
}

function Checkpoints({session}:{session:AdminSession}) {
  const cache=useQueryClient();
  const [status,setStatus]=useState("retry");
  const [offset,setOffset]=useState(0);
  const [selected,setSelected]=useState<string[]>([]);
  const [confirm,setConfirm]=useState(false);
  const [busy,setBusy]=useState(false);
  const [message,setMessage]=useState("");
  const [error,setError]=useState("");
  const query=useQuery({queryKey:["admin","checkpoints",status,offset],queryFn:()=>adminApi.checkpoints(status,offset),placeholderData:keepPreviousData,retry:false});
  async function retry(){setBusy(true);setError("");try{const result=await adminApi.retry(selected,session.csrf_token);setMessage(`${result.message} Đã xếp ${result.queued.length} mã; bỏ qua ${result.skipped.length} mã không còn ở trạng thái lỗi.`);setSelected([]);setConfirm(false);await cache.invalidateQueries({queryKey:["admin"]});}catch(cause){setError(cause instanceof Error?cause.message:"Chưa xếp được lượt thử lại.");}finally{setBusy(false);}}
  return <section className="panel admin-checkpoint-panel"><div className="panel-heading"><div><h2>Checkpoint và chất lượng theo mã</h2><p>Chỉ những mã đang lỗi mới được yêu cầu thử lại. Không sửa lịch sử hay thay snapshot đã công bố.</p></div></div><div className="admin-checkpoint-toolbar"><label>Trạng thái<select value={status} onChange={e=>{setStatus(e.target.value);setOffset(0);setSelected([]);setMessage("");}}><option value="retry">Đang lỗi / chờ thử lại</option><option value="pending">Chờ nạp</option><option value="no_data">Nguồn chưa có phiên</option><option value="ready">Có lịch sử</option></select></label><button className="primary-button" disabled={!selected.length||busy||query.isPlaceholderData} onClick={()=>setConfirm(true)}>Thử lại {selected.length?`${selected.length} mã`:"mã đã chọn"}</button></div>
    {message&&<p className="notice success" role="status">{message}</p>}{query.isError&&<p className="notice error" role="alert">Không tải được checkpoint. Kiểm tra phiên đăng nhập rồi thử lại.</p>}
    {query.isPending?<p role="status">Đang đọc checkpoint…</p>:query.data?.total===0?<div className="market-empty-state"><ListChecks size={28}/><h3>Không có mã ở trạng thái này</h3><p>Không cần yêu cầu thử lại khi hệ thống không ghi nhận lỗi.</p></div>:<div className="table-wrap" tabIndex={0} role="region" aria-label="Checkpoint cổ phiếu"><table><thead><tr><th scope="col">Chọn</th><th scope="col">Mã / sàn</th><th scope="col">Số phiên</th><th scope="col">Thành công gần nhất</th><th scope="col">Thử lại từ</th><th scope="col">Chất lượng</th></tr></thead><tbody>{query.data?.items.map(item=><tr key={item.ticker}><td><input type="checkbox" aria-label={`Chọn ${item.ticker}`} disabled={status!=="retry"||busy||query.isPlaceholderData} checked={selected.includes(item.ticker)} onChange={e=>setSelected(e.target.checked?[...selected,item.ticker]:selected.filter(t=>t!==item.ticker))}/></td><td><strong>{item.ticker}</strong><small>{item.exchange}</small></td><td>{marketNumber(item.rows)}</td><td>{marketTime(item.last_success_at)}</td><td>{marketTime(item.next_retry_at)}</td><td>{item.error_code??"Không có mã lỗi"}<small>{item.rejected_count} dòng cách ly</small></td></tr>)}</tbody></table></div>}
    <div className="market-pagination"><button disabled={!offset||query.isPlaceholderData} onClick={()=>{setOffset(Math.max(0,offset-50));setSelected([]);}}>Trước</button><span>{query.data?.total??0} mã · trang {Math.floor(offset/50)+1}</span><button disabled={offset+50>=(query.data?.total??0)||query.isPlaceholderData} onClick={()=>{setOffset(offset+50);setSelected([]);}}>Sau</button></div>
    <AccessibleDialog open={confirm} onClose={()=>{if(!busy)setConfirm(false);}} dismissible={!busy} title="Xếp lượt thử lại mã lỗi" description="Giữ nguyên dữ liệu đã lưu; collector tiếp tục xử lý theo checkpoint và giới hạn tốc độ."><p className="admin-retry-symbols">{selected.join(", ")}</p>{error&&<p role="alert" className="notice error">{error}</p>}<div className="admin-dialog-actions"><button className="secondary-button" disabled={busy} onClick={()=>setConfirm(false)}>Hủy</button><button className="primary-button" disabled={busy} onClick={retry}>{busy?"Đang xếp lượt…":"Xác nhận thử lại"}</button></div></AccessibleDialog>
  </section>;
}

function AuditLog() {
  const audit = useQuery({ queryKey: ["admin", "audit"], queryFn: adminApi.audit, retry: false });
  return <section className="panel">
    <div className="panel-heading">
      <div><h2>Nhật ký quản trị</h2><p>50 thao tác gần nhất. Kết quả thu RSS được cập nhật theo biên nhận của worker.</p></div>
      <button className="secondary-button" onClick={() => void audit.refetch()}><RefreshCw size={16} /> Làm mới</button>
    </div>
    {audit.isError && <p role="alert">Không đọc được nhật ký. Hãy kiểm tra phiên quản trị.</p>}
    {audit.isPending && <p role="status">Đang đọc nhật ký…</p>}
    <div className="table-wrap" tabIndex={0} role="region" aria-label="Nhật ký quản trị">
      <table><thead><tr><th scope="col">Thời điểm</th><th scope="col">Người vận hành</th>
        <th scope="col">Thao tác</th><th scope="col">Ghi nhận thao tác</th>
        <th scope="col">Kết quả thu RSS</th><th scope="col">Đối tượng</th></tr></thead>
        <tbody>{audit.data?.events.map(event => <tr key={event.id}>
          <td>{marketTime(event.created_at)}</td><td>{event.actor ?? "Chưa xác thực"}</td>
          <td>{actions[event.action] ?? event.action}</td><td>{outcomes[event.outcome] ?? event.outcome}</td>
          <td>{event.execution ? <>
            {outcomes[event.execution.outcome ?? event.execution.status] ?? "Chưa xác nhận"}
            {event.execution.completed_at && <small>{marketTime(event.execution.completed_at)}</small>}
          </> : event.action === "refresh_rss" && event.targets.length ? "Không có biên nhận tương ứng" : "—"}</td>
          <td>{event.targets.join(", ") || "—"}</td>
        </tr>)}</tbody>
      </table>
    </div>
    {audit.data?.events.length === 0 && <p>Chưa có sự kiện quản trị.</p>}
  </section>;
}
