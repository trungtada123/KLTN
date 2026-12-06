export function marketQuoteSource(channel: string | null | undefined) {
  if (channel === "ssi_v3_trade") return "Giao dịch realtime đã nhận";
  if (channel === "historical_close") return "Giá đóng cửa đã lưu";
  if (channel === "ssi_v3_minute_close") return "Giá đóng cửa nến 1 phút đã bù";
  return "Chưa có báo giá";
}

const number = new Intl.NumberFormat("vi-VN", {maximumFractionDigits:2});
export function marketNumber(value:number|null|undefined) { return value==null||!Number.isFinite(Number(value))?"—":number.format(Number(value)); }
export function marketPercent(value: number | null | undefined) {
  return value == null || !Number.isFinite(value) ? "—" : `${value > 0 ? "+" : ""}${marketNumber(value)}%`;
}
export function marketDate(value: string | null | undefined) {
  return value ? new Date(value).toLocaleDateString("vi-VN", {timeZone:"Asia/Ho_Chi_Minh"}) : "Chưa có";
}
export function marketTime(value:string|null|undefined) { return value?new Date(value).toLocaleString("vi-VN",{timeZone:"Asia/Ho_Chi_Minh"}):"Chưa có"; }
