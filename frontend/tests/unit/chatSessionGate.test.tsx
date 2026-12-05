import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

const session = vi.hoisted(() => ({
  enabled: null as boolean | null,
  pending: true,
  error: null as string | null,
  user: null as { id: string } | null,
  refresh: vi.fn(),
}));
const draft = vi.hoisted(() => vi.fn(() => ""));

vi.mock("../../src/features/auth/AuthSession", () => ({ useAuth: () => session }));
vi.mock("../../src/api/conversationApi", async importOriginal => ({
  ...await importOriginal<typeof import("../../src/api/conversationApi")>(),
  readChatDraft: draft,
}));

import { ChatConversationPage } from "../../src/features/chat/ChatConversationPage";

function render() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  try {
    return renderToStaticMarkup(<QueryClientProvider client={client}>
      <MemoryRouter><ChatConversationPage /></MemoryRouter>
    </QueryClientProvider>);
  } finally { client.clear(); }
}

afterEach(() => {
  session.enabled = null;
  session.pending = true;
  session.error = null;
  session.user = null;
  draft.mockClear();
});

describe("chat session ownership gate", () => {
  it("does not mount history or read a draft before session lookup resolves", () => {
    const markup = render();
    expect(draft).not.toHaveBeenCalled();
    expect(markup).toContain("Đang mở phiên hỏi đáp");
    expect(markup).not.toContain("Câu hỏi của bạn");
    expect(markup).not.toContain("Lịch sử");
    expect(markup).toContain("Báo cáo đang có");
    expect(markup).toContain('href="/market"');
    expect(markup).toContain('href="/news"');
  });

  it("keeps private chat unmounted after session error and offers retry", () => {
    session.pending = false;
    session.error = "Temporary account lookup failure";
    const markup = render();
    expect(draft).not.toHaveBeenCalled();
    expect(markup).toContain("Kiểm tra lại phiên");
    expect(markup).not.toContain("Câu hỏi của bạn");
    expect(markup).not.toContain("Lịch sử");
  });

  it("opens the regular workspace for a confirmed guest", () => {
    session.enabled = true;
    session.pending = false;
    const markup = render();
    expect(draft).toHaveBeenCalledOnce();
    expect(markup).toContain("Câu hỏi của bạn");
    expect(markup).toContain("Lịch sử");
    expect(markup).not.toContain("Chưa kiểm tra được phiên hỏi đáp");
  });

  it("preserves the regular workspace when account mode is disabled", () => {
    session.enabled = false;
    session.pending = false;
    expect(render()).toContain("Câu hỏi của bạn");
    expect(draft).toHaveBeenCalledOnce();
  });

  it("shows the signed-in portfolio button beside the report catalog", () => {
    session.enabled = true;
    session.pending = false;
    session.user = { id: "owner" };
    const markup = render();
    expect(markup).toContain("Dùng danh mục của tôi");
    expect(markup).toContain("Báo cáo đang có");
    expect(markup).not.toContain("Thời điểm và nguồn tin");
    expect(markup).not.toContain("Tùy chọn tổng hợp cuối khả dụng");
  });
});
