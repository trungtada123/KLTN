import { marketNumber, marketTime } from "../../../frontend/src/features/market/marketPresentation";
import type { FullMarketStatus } from "../../../frontend/src/types/api";
import type { AdminServiceStatus } from "../api/adminApi";

const streamLabels: Record<string, string> = {
  receiving: "Đang nhận giao dịch",
  idle: "Đã kết nối, đang chờ giao dịch mới",
  connecting: "Đang kết nối",
  interrupted: "Đang thử kết nối lại hoặc thiếu quyền nguồn",
  stopped: "Đã dừng",
  unknown: "Chưa xác nhận",
};

const classificationSources: Record<string, string> = {
  daily_master: "Đối chiếu danh sách đã công bố với dữ liệu SSI của phiên đóng cửa",
  board_list: "Đối chiếu danh sách đã công bố với danh sách theo sàn",
};

export function AdminSsiStatusPanel({
  market,
  ssi,
  observationFailed = false,
}: {
  market?: FullMarketStatus;
  ssi?: AdminServiceStatus["ssi"];
  observationFailed?: boolean;
}) {
  const history = ssi?.history;
  const realtime = ssi?.realtime;
  const classification = market?.discovery_state;
  const limited = classification === "limited";
  const basis = market?.discovery_basis;
  const session = history?.closed_session?.split("-").reverse().join("/");
  const missingBoards = market?.discovery_untyped_boards?.join(", ");
  const realtimeStatus = observationFailed ? "unknown" : realtime?.status ?? "unknown";
  const workerConfirmed = !observationFailed && market?.worker_running;

  return <>
    <section className="panel">
      <h2>Giao dịch SSI realtime</h2>
      <dl className="admin-detail-list">
        <div><dt>Trạng thái</dt><dd>{streamLabels[realtimeStatus] ?? streamLabels.unknown}</dd></div>
        <div><dt>Giao dịch nhận gần nhất</dt><dd>{marketTime(realtime?.last_trade_at)}</dd></div>
        <div><dt>Tín hiệu bộ thu gần nhất</dt><dd>{marketTime(realtime?.observed_at)}</dd></div>
        <div><dt>Độ trễ ghi DB tối đa</dt><dd>{market?.quote_queue_to_db_max_ms == null ? "—" : `${marketNumber(market.quote_queue_to_db_max_ms)} ms`}</dd></div>
        <div><dt>Khoảng ngắt ghi nhận</dt><dd>{marketNumber(market?.stream_gaps)}</dd></div>
      </dl>
    </section>
    <section className="panel">
      <h2>Lịch sử SSI theo phiên</h2>
      <dl className="admin-detail-list">
        <div><dt>Kho lịch sử</dt><dd>{history?.status === "published" ? "Đã công bố" : "Chưa xác nhận"}</dd></div>
        <div><dt>Phiên chốt phạm vi</dt><dd>{session ?? "Chưa xác nhận"}</dd></div>
        <div><dt>Mốc công bố dữ liệu</dt><dd>{marketTime(history?.as_of)}</dd></div>
        {history?.snapshot_id && <div><dt>Phiên bản dữ liệu</dt><dd className="admin-snapshot-id">{history.snapshot_id}</dd></div>}
      </dl>
      {limited && <p>Thống kê toàn thị trường dùng snapshot đã công bố. Giá từng mã đã xác minh vẫn có thể được cập nhật.</p>}
    </section>
    <section className="panel">
      <h2>Phân loại mã cổ phiếu</h2>
      <dl className="admin-detail-list">
        <div><dt>{workerConfirmed ? "Trạng thái" : "Lần ghi nhận gần nhất"}</dt><dd>{
          limited ? "Giới hạn theo danh sách đã xác minh"
            : classification === "verified" ? "Đã xác minh" : "Chưa xác nhận"
        }</dd></div>
        {limited && <>
          <div><dt>Sàn thiếu phân loại</dt><dd>{missingBoards || "Chưa xác nhận"}</dd></div>
          <div><dt>Căn cứ đối chiếu</dt><dd>{basis ? classificationSources[basis] : "Đang chờ đối chiếu"}</dd></div>
          <div><dt>Danh sách công bố lúc</dt><dd>{marketTime(market?.universe_published_at)}</dd></div>
        </>}
      </dl>
    </section>
  </>;
}
