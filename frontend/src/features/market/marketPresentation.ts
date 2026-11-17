const number = new Intl.NumberFormat("vi-VN", {maximumFractionDigits:2});
export function marketNumber(value:number|null|undefined) { return value==null||!Number.isFinite(Number(value))?"—":number.format(Number(value)); }
export function marketTime(value:string|null|undefined) { return value?new Date(value).toLocaleString("vi-VN",{timeZone:"Asia/Ho_Chi_Minh"}):"Chưa có"; }
