import { apiBase } from "./apiBase";

type LinkStatus = { linked: boolean };
type LinkProof = { challenge: string; code: string };

async function request(method: "GET" | "POST" | "DELETE", signal: AbortSignal, accountId?: string, proof?: LinkProof): Promise<LinkStatus> {
  const headers = new Headers();
  if (accountId !== undefined) headers.set("X-AstroFi-Expected-Account", accountId);
  if (proof) headers.set("Content-Type", "application/json");
  const response = await fetch(`${apiBase}/account/telegram`, {
    method,
    credentials: "include",
    cache: "no-store",
    headers,
    signal: AbortSignal.any([signal, AbortSignal.timeout(20_000)]),
    ...(proof ? { body: JSON.stringify(proof) } : {}),
  }).catch(() => { throw new Error("Chưa kết nối được dịch vụ liên kết Telegram. Vui lòng thử lại."); });

  if (method === "DELETE" && response.status === 204) return { linked: false };
  if (response.status === 401) throw new Error("Phiên đăng nhập đã hết hiệu lực. Hãy đăng nhập lại Astro Fi.");
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    if (method === "POST" && [400, 404, 410, 422].includes(response.status)) {
      throw new Error("Mã liên kết sai hoặc đã hết hiệu lực. Kiểm tra mã trong chat riêng hoặc mở lời mời mới từ bot.");
    }
    if (response.status === 409) {
      throw new Error(typeof body?.detail === "string" && body.detail.trim()
        ? body.detail
        : "Liên kết hoặc phiên đăng nhập đã thay đổi. Tải lại trang trước khi thử lại.");
    }
    throw new Error("Chưa cập nhật được liên kết Telegram. Vui lòng thử lại.");
  }
  if (typeof body?.linked !== "boolean") throw new Error("Chưa xác nhận được trạng thái liên kết Telegram.");
  return { linked: body.linked };
}

export const telegramAccountApi = {
  status: (signal: AbortSignal) => request("GET", signal),
  link: (accountId: string, proof: LinkProof, signal: AbortSignal) => request("POST", signal, accountId, proof),
  unlink: (accountId: string, signal: AbortSignal) => request("DELETE", signal, accountId),
};
