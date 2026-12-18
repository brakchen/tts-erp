import { Button, Table } from "@heroui/react";
import type { CohortPage, Metric } from "./contracts";
import type { Detail } from "./workspaceShared";
import { metrics, signal, pct, delta } from "./workspaceShared";
import { VirtualizedTable } from "../../shared/table/VirtualizedTable";

export function CohortPanel({
  b,
  metric,
  change,
  shops,
  co,
  shop,
  showDetail,
}: {
  b: CohortPage;
  metric: Metric;
  change: (changes: Record<string, string | number>) => void;
  shops: Record<string, string>;
  co: URLSearchParams;
  shop: string;
  showDetail: (target: Element, detail: Detail) => void;
}) {
  return (
    <>
      <small>
        状态截至生成时间 {b.watermark.generatedAt} · 最近 14 天仍在观察
      </small>
      {b.warnings.map((w) => (
        <p key={w.code}>
          {(
            {
              STALE_SOURCE: "同步滞后",
              PARTIAL_COVERAGE: "未纳入签收统计的店铺数",
              INVALID_UNITS: "件数缺失",
              UNKNOWN_STATUS: "未知申请状态",
              UNMAPPED_SPU: "商品关联不全",
              MISSING_DELIVERY_TIME: "已签收但缺少时间（全量排查）",
            } as Record<string, string>
          )[w.code] || w.code}{" "}
          {w.count ?? ""}
        </p>
      ))}
      <p>
        签收 {b.window.signedFrom} – {b.window.signedTo}　前 28 天{" "}
        {b.window.baselineFrom} – {b.window.baselineTo}　每单观察 336 小时
      </p>
      <div className="band">
        <div>
          签收订单
          <strong>
            {b.summary.current.orders} 单 /{" "}
            {b.summary.current.units ?? "—"} 件
          </strong>
        </div>
        {(Object.keys(metrics) as Metric[]).map((k) => {
          const m = b.summary.metrics[k];
          return (
            <Button
              variant="ghost"
              key={k}
              aria-pressed={metric === k}
              onPress={() => change({ metric: k })}
            >
              {metrics[k]}发生率
              <strong>
                {pct(m.rate)} · {b.summary.current[k]}/
                {b.summary.current.orders} 单
              </strong>
              前期 {pct(m.baselineRate)} · {b.summary.baseline[k]}/
              {b.summary.baseline.orders}　{delta(m.deltaPp)}
            </Button>
          );
        })}
      </div>
      <p>
        拍错尺码 {b.summary.current.wrong} 单，太大或太小{" "}
        {b.summary.current.fit} 单。排除撤回、取消及观察窗外申请。
      </p>
      <VirtualizedTable variant="secondary" aria-label="签收批次" contentClassName="responsive" scrollContainerProps={{ className: "scroll" }}>
            <Table.Header>
              {[
                "店铺 / SPU",
                "签收单 / 件",
                "本期发生率",
                "历史基线",
                "变化 / 倍数",
                "问题 / 销量占比",
                "占比差",
                "判断",
                "核查",
              ].map((t) => (
                <Table.Column
                  isRowHeader={String(t) === "店铺 / SPU"}
                  minWidth={[252, 88, 112, 124, 136, 108, 60, 80, 140][["店铺 / SPU", "签收单 / 件", "本期发生率", "历史基线", "变化 / 倍数", "问题 / 销量占比", "占比差", "判断", "核查"].indexOf(String(t))]}
                  key={t}
                >
                  {t}
                </Table.Column>
              ))}
            </Table.Header>
            <Table.Body>
              {b.items.map((r) => {
                const m = r.metrics[metric],
                  s = m.shares;
                return (
                  <Table.Row
                    key={r.shopPk + "-" + r.spuPk}
                    id={r.shopPk + "-" + r.spuPk}
                  >
                    <Table.Cell data-heading="店铺 / SPU">
                      {shops[String(r.shopPk)]}{" "}
                      {r.spuId || (
                        <Button
                          variant="ghost"
                          onPress={() =>
                            change({ shopPk: r.shopPk!, scope: "spu" })
                          }
                        >
                          查 SPU
                        </Button>
                      )}
                    </Table.Cell>
                    <Table.Cell data-heading="签收单 / 件">
                      {r.current.orders} / {r.current.units ?? "—"}
                    </Table.Cell>
                    <Table.Cell data-heading="本期发生率">
                      {pct(m.rate)} · {r.current[metric]} 单
                    </Table.Cell>
                    <Table.Cell data-heading="历史基线">
                      {pct(m.baselineRate)} · {r.baseline[metric]}/
                      {r.baseline.orders}
                    </Table.Cell>
                    <Table.Cell data-heading="变化 / 倍数">
                      {delta(m.deltaPp)} / {m.multiple?.toFixed(2) ?? "—"}
                      ×
                    </Table.Cell>
                    <Table.Cell data-heading="问题 / 销量占比">
                      {s ? pct(s.problem) + " / " + pct(s.units) : "—"}
                    </Table.Cell>
                    <Table.Cell data-heading="占比差">
                      {delta(s?.problemMinusUnitsPp ?? null)}
                    </Table.Cell>
                    <Table.Cell data-heading="判断">
                      {signal[m.signal]}
                    </Table.Cell>
                    <Table.Cell data-heading="核查">
                      {["current", "baseline"].map((period, i) => (
                        <Button
                          variant="ghost"
                          key={period}
                          onPress={(e) => {
                            const q = new URLSearchParams(co);
                            q.delete("offset");
                            q.set("shopPk", String(r.shopPk));
                            if (!shop) q.set("allScope", "true");
                            if (r.spuPk) q.set("spuPk", String(r.spuPk));
                            q.set("period", period);
                            const s = i ? r.baselineShares : m.shares;
                            q.set("revision", b.watermark.revision);
                            q.set("signedTo", b.window.signedTo);
                            showDetail(e.target, {
                              title:
                                (r.spuId || shops[String(r.shopPk)]) +
                                " · " +
                                metrics[metric],
                              path: "cohorts/evidence?" + q,
                              body: (
                                <p>
                                  {i ? "历史" : "本期"}　
                                  {!i && signal[m.signal]}　
                                  {s && (
                                    <>
                                      问题 {pct(s.problem)} · 签收件数{" "}
                                      {pct(s.units)} · 签收订单{" "}
                                      {pct(s.orders)}
                                    </>
                                  )}
                                </p>
                              ),
                            });
                          }}
                        >
                          {i ? "历史" : "本期"}
                        </Button>
                      ))}
                    </Table.Cell>
                  </Table.Row>
                );
              })}
            </Table.Body>
      </VirtualizedTable>
    </>
  );
}
