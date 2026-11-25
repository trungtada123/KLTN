import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { AdminServiceStatus } from "../src/api/adminApi";
import type { FullMarketStatus } from "../../frontend/src/types/api";
import { AdminSsiStatusPanel } from "../src/features/AdminSsiStatusPanel";

const market: FullMarketStatus = {
  enabled: true,
  worker_running: true,
  leader_lock_held: true,
  phase: "partial",
  discovery_state: "limited",
  discovery_untyped_boards: ["HOSE", "UPCOM"],
  discovery_basis: "board_list",
  universe_published_at: "2026-11-22T01:00:00Z",
};

const ssi: AdminServiceStatus["ssi"] = {
  history: {
    status: "published",
    observed_at: "2026-11-24T01:01:00Z",
    as_of: "2026-11-24T01:00:00Z",
    snapshot_id: "market-full-v3-closed",
    closed_session: "2026-11-23",
  },
  realtime: {
    status: "receiving",
    stream_state: "streaming",
    last_trade_at: "2026-11-25T02:30:00Z",
    observed_at: "2026-11-25T02:30:01Z",
  },
};

describe("SSI operator status", () => {
  it("distinguishes the live stream from published history and limited classification", () => {
    const html = renderToStaticMarkup(<AdminSsiStatusPanel market={market} ssi={ssi} />);
    expect(html).toContain("Đang nhận giao dịch");
    expect(html).toContain("23/11/2026");
    expect(html).toContain("24/11/2026");
    expect(html).toContain("market-full-v3-closed");
    expect(html).toContain("HOSE, UPCOM");
    expect(html).toContain("Đối chiếu danh sách đã công bố với danh sách theo sàn");
    expect(html).toContain("22/11/2026");
    expect(html).toContain("Thống kê toàn thị trường dùng snapshot đã công bố");
  });

  it("shows the last observation without claiming an offline worker is receiving", () => {
    const html = renderToStaticMarkup(<AdminSsiStatusPanel
      market={{ ...market, worker_running: false, discovery_basis: undefined }}
      ssi={{ ...ssi, realtime: { ...ssi.realtime, status: "unknown" } }}
    />);
    expect(html).toContain("Lần ghi nhận gần nhất");
    expect(html).toContain("Đang chờ đối chiếu");
    expect(html).toContain("market-full-v3-closed");
    expect(html).not.toContain("Đang nhận giao dịch");
  });

  it("keeps prior observations when refreshing status fails", () => {
    const html = renderToStaticMarkup(<AdminSsiStatusPanel market={market} ssi={ssi} observationFailed />);
    expect(html).toContain("Lần ghi nhận gần nhất");
    expect(html).toContain("25/11/2026");
    expect(html).toContain("market-full-v3-closed");
    expect(html).not.toContain("Đang nhận giao dịch");
  });
});
