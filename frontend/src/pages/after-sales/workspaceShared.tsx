import { NoticeToast } from "../../shared/notice-toast";
import type { Coverage } from "./contracts";

export const missingWatermark = "同步水位不足，订单、物流或售后数据尚未同步完整。";
export const tabs = ["异常监控", "签收批次", "售后明细", "监控规则"];
export const reasons = {
  wrong: "拍错尺码",
  fit: "太大或太小",
  description: "描述不符",
  wrong_product: "发错商品",
  variation: "改颜色或尺寸",
  pickup_timeout: "超时未揽收",
};
export const labels = { ...reasons, size: "尺码问题" };
export const metrics = {
  size: "尺码问题",
  description: "描述不符",
  either: "两类去重",
};
export const signal = {
  NO_DELIVERIES: "无签收",
  LOW_SAMPLE: "样本偏少",
  LOW_BASE: "基线不足",
  ZERO_BASE: "历史零问题",
  REVIEW: "建议复核",
  CHECK_PARTS: "分项核查",
  NORMAL: "常规观察",
};
export const pct = (n: number | null) =>
  n == null ? "—" : (n * 100).toFixed(2) + "%";
export const delta = (n: number | null) =>
  n == null ? "—" : (n > 0 ? "+" : "") + n.toFixed(2) + " pp";
export const sources = {orders: "订单", after_sales: "售后", logistics: "物流"};
export function CoverageNote({value, shops}: {value?: Coverage; shops: Record<string,string>}) {
  const details = value?.shops.map(shop => {
    const facts = [
      shop.logistics.updating && "物流更新中",
      ...shop.missingSources.map(k => "缺少" + sources[k] + "完整记录"),
      ...shop.staleSources.map(k => sources[k] + "同步滞后"),
      ...shop.failedSources.map(k => sources[k] + "最近一轮未完成"),
      shop.completeThrough && "完整截至 " + shop.completeThrough,
      ...Object.entries(shop.sourceTimes).map(([k,t]) => `${sources[k as keyof typeof sources]}上次成功 ${t ? new Date(t).toLocaleString("zh-CN", {timeZone:"Asia/Ho_Chi_Minh"}) : "—"}`),
      shop.logistics.failedOrders != null && `物流失败 ${shop.logistics.failedOrders} 单 · 未处理 ${shop.logistics.unprocessedOrders ?? "—"} 单`,
    ].filter(Boolean).join(" · ");
    return `${shops[shop.shopPk] || "店铺 " + shop.shopPk}：${facts}`;
  }).join("；") ?? "";
  const title = value ? `${value.mode === "HISTORICAL" ? "仅供历史查看 · " : ""}签收统计参与 ${value.includedCount}/${value.authorizedCount} 店` : "";
  const warning = value?.shops.some(shop => shop.state !== "READY") ?? false;
  return <NoticeToast source="after-sales-coverage" title={title} description={details} tone={warning ? "warning" : "default"} timeout={0} />;
}


export type Detail = {
  title: string;
  body?: React.ReactNode;
  path?: string;
  event?: string;
  version?: number;
  state?: string;
};
