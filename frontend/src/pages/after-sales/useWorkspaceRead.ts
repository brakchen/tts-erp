import { useRealtimeRead } from "../../shared/realtime/useRealtimeRead";
import { ApiError } from "../../shared/api/client";
import type { Coverage } from "./contracts";
import { missingWatermark, sources } from "./workspaceShared";

export function useRead<T>(root: string, path: string, revision: number) {
  return useRealtimeRead<T>({
    root,
    path: path ? "/v2/after-sales/" + path : null,
    revision,
    decode(data) {
      if (
        !data ||
        typeof data !== "object" ||
        (!path.startsWith("shops?") &&
          (!("watermark" in data) ||
            (path.startsWith("monitor/overview")
              ? !(
                  "matrix" in data &&
                  Array.isArray(data.matrix) &&
                  "summary" in data
                )
              : !(
                  "items" in data &&
                  Array.isArray(data.items) &&
                  "total" in data
                ))))
      )
        throw Error("响应格式错误");
      const coverage = (data as {watermark?: {coverage?: Coverage}}).watermark?.coverage;
      if (coverage !== undefined && (!coverage || !Array.isArray(coverage.shops) ||
        !Number.isInteger(coverage.includedCount) || !Number.isInteger(coverage.authorizedCount) ||
        !Array.isArray(coverage.includedShopPks) || coverage.shops.some(s => !s ||
          !Number.isInteger(s.shopPk) || !s.logistics || !s.sourceTimes ||
          ![s.missingSources,s.staleSources,s.failedSources].every(a =>
            Array.isArray(a) && a.every(k => Object.hasOwn(sources,k))) ||
          ![s.logistics.failedOrders,s.logistics.unprocessedOrders].every(
            n => n === null || (Number.isInteger(n) && n >= 0)))))
        throw Error("响应格式错误");
      return data as T;
    },
    message(e) {
      if (!(e instanceof ApiError) || e.retryAfter) return undefined;
      return (
        (
          {
            403: "无访问权限",
            409: "数据已更新，请关闭详情并刷新",
            422: "日期或筛选条件无效",
            503: e.detail === "MISSING_SOURCE_WATERMARK"
              ? missingWatermark
              : "服务暂不可用，请稍后刷新。",
          } as Record<number, string>
        )[e.status] || "加载失败"
      );
    },
  });
}
