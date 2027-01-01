import { ReadToast } from '../../shared/read-toast';
import { NoticeToast } from '../../shared/notice-toast';
import { openDatePicker } from '../../shared/date-input';
import { Button, Input, Table, Select, ListBox } from "@heroui/react";
import { useRef, useState, useEffect } from "react";
import type { PageProps } from "../../shared/contracts";
import { Cases } from "./index";
import type {
  CohortPage,
  Metric,
  Overview,
  GroupPage,
  EvidencePage,
} from "./contracts";
import {
  missingWatermark,
  tabs,
  reasons,
  labels,
  metrics,
  pct,
  delta,
  CoverageNote,
  type Detail,
} from "./workspaceShared";
import { useRead } from "./useWorkspaceRead";
import { CohortPanel } from "./CohortPanel";
import { EvidenceDrawer } from "./EvidenceDrawer";
import { VirtualizedTable } from "../../shared/table/VirtualizedTable";
import "./analysis.css";
export default function Workspace(props: PageProps) {
  const root = props.bootstrap.rootPath;
  const [filter, set] = useState(() => new URLSearchParams(location.search));
  const tab = Number(filter.get("afterTab") ?? 0) || 0; // 默认「异常监控」
  const get = (k: string, d = "") => filter.get(k) || d;
  const [dateDraft, setDateDraft] = useState({ from: get("from"), to: get("to"), signedTo: get("signedTo") });
  useEffect(() => {
    setDateDraft({ from: filter.get("from") || "", to: filter.get("to") || "", signedTo: filter.get("signedTo") || "" });
  }, [filter]);
  const trigger = useRef<HTMLElement | null>(null);
  function showDetail(target: Element, detail: Detail) {
    trigger.current = target instanceof HTMLElement ? target : null;
    msg("");
    open(detail);
  }
  function closeDetail() {
    open(null);
    const button = trigger.current;
    requestAnimationFrame(() =>
      requestAnimationFrame(() => {
        if (button?.isConnected) button.focus();
      }),
    );
  }
  const [resetId, resetCases] = useState(0);
  const [rev, reload] = useState(0),
    [drawer, open] = useState<Detail | null>(null),
    [message, msg] = useState("");
  function change(changes: Record<string, string | number>) {
    const q = new URLSearchParams(filter);
    q.set("afterTab", String(tab));
    q.delete("offset");
    for (const [k, v] of Object.entries(changes))
      if (v === "") q.delete(k);
      else q.set(k, String(v));
    history.replaceState(null, "", location.pathname + "?" + q);
    set(q);
    open(null);
    msg("");
  }
  const shop = get("shopPk"),
    scope = get("scope", tab === 1 ? "shop" : "spu"),
    metric = get("metric", "size") as Metric;
  const offset = +get("offset", "0");
  const options = useRead<{ shops: Record<string, string>; readyShopPks: number[] }>(
    root,
    "shops?includeCohortStatus=true",
    rev,
  );
  const data = options.data;
  const shops: Record<string, string> = data?.shops ?? {};
  const ready = data?.readyShopPks;
  const query = (fields: string[]) => {
    const q = new URLSearchParams();
    for (const f of fields) if (get(f)) q.set(f, get(f));
    return q;
  };
  const common = query(["shopPk", "offset", "scope", "spuIdSearch"]);
  const co = query(["signedTo", "days", "metric", "onlyProblems"]);
  common.forEach((v, k) => { co.set(k, v); });
  const req = query(["from", "to", "reason", "view", "freqSpu", "freqShop"]);
  common.forEach((v, k) => { req.set(k, v); });
  req.set("scope", scope);
  co.set("scope", scope);
  if (tab === 3) {
    for (const key of ["from", "to", "reason"]) req.delete(key);
  }
  if (tab !== 3) {
    req.delete("freqSpu");
    req.delete("freqShop");
  } else req.set("view", "all");
  if (scope === "shop") {
    req.delete("spuIdSearch");
    co.delete("spuIdSearch");
  }
  const [back, save] = useState("");
  const [scroll, remember] = useState(0);
  const [restoring, restore] = useState(false);
  const batch = useRead<CohortPage>(
    root,
    tab === 1 ? "cohorts?" + co : "",
    rev,
  );
  const overview = useRead<Overview>(
    root,
    tab === 0 || (tab === 1 && batch.error === missingWatermark) ? "monitor/overview?" + req : "",
    rev,
  );
  const list = useRead<GroupPage>(
    root,
    tab === 0 || tab === 3 ? "monitor/groups?" + req : "",
    rev,
  );
  const detail = useRead<EvidencePage>(root, drawer?.path || "", rev);
  const b = batch.data,
    o = overview.data,
    g = list.data;
  useEffect(() => {
    if (restoring && (b || g)) {
      window.scrollTo(0, scroll);
      restore(false);
    }
  }, [restoring, b, g, scroll]);
  const status = tab === 1 ? batch.error : overview.error || list.error;
  const count = b?.total ?? Math.max(g?.total ?? 0, g?.reviewTotal ?? 0);
  const extra = query([
    "shopPk",
    "spuIdSearch",
    "externalCaseId",
    "reasonGroup",
  ]);
  if (get("from")) extra.set("createdFrom", get("from") + "T00:00:00+07:00");
  if (get("to")) extra.set("createdTo", get("to") + "T23:59:59.999999+07:00");
  const select = (key: string, opts: Record<string, string>, def = "") => (
    <Select
      className="min-w-32 w-auto"
      aria-label={key}
      value={"k:" + get(key, def)}
      onChange={(v) => {
        if (typeof v === "string") change({ [key]: v.slice(2) });
      }}
    >
      <Select.Trigger>
        <Select.Value />
        <Select.Indicator />
      </Select.Trigger>
      <Select.Popover>
        <ListBox>
          {Object.entries(opts).map(([k, t]) => (
            <ListBox.Item key={k} id={"k:" + k} textValue={t}>
              {t}
            </ListBox.Item>
          ))}
        </ListBox>
      </Select.Popover>
    </Select>
  );
  const field = (k: string, name: string, type = "search") => (
    <label htmlFor={`after-field-${k}`}>
      {name}
      <Input
        id={`after-field-${k}`}
        type={type as "date" | "number" | "search"}
        max={
          k === "signedTo" && b?.watermark.completeThrough
            ? new Date(Date.parse(b.watermark.completeThrough) - 14 * 86400000)
                .toISOString()
                .slice(0, 10)
            : undefined
        }
        value={type === "date" ? dateDraft[k as keyof typeof dateDraft] : get(k)}
        onClick={type === "date" ? openDatePicker : undefined}
        onChange={(e) => {
          if (type === "date") setDateDraft((previous) => ({ ...previous, [k]: e.target.value }));
          else change({ [k]: e.target.value });
        }}
      />
    </label>
  );
  const evidence = (orderId: string) => {
    remember(window.scrollY);
    const source = new URLSearchParams(filter);
    source.set("afterTab", String(tab));
    save("?" + source);
    change({
      afterTab: 2,
      from: "",
      to: "",
      spuIdSearch: "",
      externalCaseId: "",
      reasonGroup: "",
      orderLookup: orderId,
    });
  };
  return (
    <div className="erp-page after-page">
      <div className="asv">
        <h2>售后管理</h2>
        {tab === 2 && back && (
          <Button
            variant="ghost"
            onPress={() => {
              history.replaceState(null, "", back);
              set(new URLSearchParams(back));
              restore(true);
              save("");
            }}
          >
            返回核查列表
          </Button>
        )}
        <nav>
          {tabs.map((t, i) => (
            <Button
              variant="ghost"
              key={t}
              aria-pressed={tab === i}
              onPress={() => {
                if (tab === i) return;
                save("");
                change({ afterTab: i, scope: "", orderLookup: "" });
              }}
            >
              {t}
            </Button>
          ))}
        </nav>
        <div className="bar">
          {select("shopPk", { "": "全部店铺", ...shops })}
          {tab !== 1 && tab !== 3 && (
            <>
              {field("from", "从", "date")}
              {field("to", "至", "date")}
            </>
          )}
          {tab === 1 && (
            <>
              {select(
                "days",
                { "7": "7 天", "14": "14 天", "28": "28 天" },
                "7",
              )}
              {field("signedTo", "签收截至", "date")}
              {select("metric", metrics, "size")}
              {select("onlyProblems", { "": "全部商品", true: "只看有问题" })}
            </>
          )}
          {tab !== 2 &&
            select("scope", { shop: "按店铺", spu: "按 SPU" }, scope)}
          {(scope === "spu" || tab === 2) && field("spuIdSearch", "SPU")}
          {tab === 2 && (
            <>
              {field("externalCaseId", "售后号")}
              {select("reasonGroup", { "": "全部原因", ...reasons })}
            </>
          )}
          {tab === 0 && (
            <>
              {select("reason", { "": "全部原因", ...reasons })}
              {select(
                "view",
                {
                  recent: "近期信号",
                  all: "全部",
                  history: "历史复盘",
                  followed: "已跟进",
                },
                "recent",
              )}
            </>
          )}
          {tab !== 3 && <Button onPress={() => {
            change(dateDraft);
            reload((value) => value + 1);
          }}>查询</Button>}
          <Button
            variant="ghost"
            onPress={() => {
              resetCases((id) => id + 1);
              change({
                ...Object.fromEntries(
                  Array.from(filter.keys(), (k) => [k, ""]),
                ),
                afterTab: tab,
              });
            }}
          >
            重置
          </Button>
          {tab !== 2 && <Button
            variant="ghost"
            isDisabled={
              (tab === 1 && batch.blocked) ||
              (tab === 0 && overview.blocked) ||
              ((tab === 0 || tab === 3) && list.blocked) ||
              (!!drawer?.path && detail.blocked)
            }
            onPress={() => reload(rev + 1)}
          >
            刷新
          </Button>}
        </div>
        <NoticeToast source="after-sales-watermark" title={tab !== 2 && (b || g)?.watermark ? ((b || g)?.watermark?.stale
          ? "同步滞后，暂停升级"
          : "完整数据截至 " + ((b || g)?.watermark?.completeThrough || "—")) : ""}
          tone={(b || g)?.watermark?.stale ? "warning" : "default"} timeout={0} />
        {tab !== 2 && <CoverageNote shops={shops} value={(tab === 1 ? b ?? o : g ?? o)?.watermark?.coverage} />}
        <ReadToast title="售后数据不可用" error={status} />
        {tab === 1 && batch.error === missingWatermark && ready && (
          <div className="bar">
            {ready.length ? "可单独查看的店铺" : "暂无数据完整的店铺，请稍后刷新。"}
            {ready.filter((id) => String(id) !== shop).map((id) => (
              <Button key={id} variant="ghost" onPress={() => change({
                shopPk: id, signedTo: "", spuIdSearch: "", scope: "shop",
              })}>
                {shops[id]}
              </Button>
            ))}
          </div>
        )}
        <ReadToast loading={overview.loading || list.loading || batch.loading} title="正在加载售后数据…" />
        {tab === 1 && b && (
          <CohortPanel
            b={b}
            metric={metric}
            change={change}
            shops={shops}
            co={co}
            shop={shop}
            showDetail={showDetail}
          />
        )}
        {tab === 0 && o && (
          <>
            <div className="band">
              {["申请", "撤回", "有效订单", "涉及订单", "退款完成订单"].map(
                (t, i) => (
                  <div key={t}>
                    {t}
                    <strong>
                      {
                        [
                          o.summary.cases,
                          o.summary.withdrawn,
                          o.summary.validOrders,
                          o.summary.monitoredOrders,
                          o.summary.completedOrders ?? "—",
                        ][i]
                      }
                    </strong>
                  </div>
                ),
              )}
            </div>
            <VirtualizedTable variant="secondary" aria-label="店铺原因矩阵" scrollContainerProps={{ className: "scroll" }}>
                  <Table.Header>
                    <Table.Column isRowHeader minWidth={172}>店铺</Table.Column>
                    {Object.values(reasons).map((t) => (
                      <Table.Column
                        isRowHeader={String(t) === "店铺 / SPU"}
                        key={t}
                      >
                        {t}
                      </Table.Column>
                    ))}
                    <Table.Column>去重</Table.Column>
                  </Table.Header>
                  <Table.Body>
                    {o.matrix.map((r) => (
                      <Table.Row key={r.shopPk} id={r.shopPk}>
                        <Table.Cell>{shops[r.shopPk]}</Table.Cell>
                        {(Object.keys(reasons) as (keyof typeof reasons)[]).map(
                          (k) => (
                            <Table.Cell key={k}>
                              <Button
                                variant="ghost"
                                style={{
                                  background:
                                    "rgba(32,148,98," +
                                    Math.min(
                                      0.48,
                                      Math.sqrt(r.byReason[k] || 0) / 10,
                                    ) +
                                    ")",
                                }}
                                onPress={() =>
                                  change({
                                    shopPk: r.shopPk,
                                    reason: k,
                                    view: "all",
                                  })
                                }
                              >
                                {r.byReason[k] || 0}
                              </Button>
                            </Table.Cell>
                          ),
                        )}
                        <Table.Cell>{r.uniqueOrders}</Table.Cell>
                      </Table.Row>
                    ))}
                  </Table.Body>
            </VirtualizedTable>
          </>
        )}
        {tab === 3 && (
          <>
            <h2>规则试算 · 不改变已发布配置</h2>
            {g?.settings && (
              <p>
                发送方 {g.settings.sender} · V2 配置{" "}
                {g.settings.version ?? "未启用"} · 当前试算阈值 SPU{" "}
                {g.settings.freqSpu} 单 / 店铺 {g.settings.freqShop} 单
              </p>
            )}
            <div className="bar">
              {field("freqSpu", "SPU 7 日单量（默认 3）", "number")}
              {field("freqShop", "店铺 7 日单量（默认 5）", "number")}
            </div>
            <p>
              两日集中 3 / 5 单。30 天反复要求跨周，商品至少 4 单 3 天，店铺至少
              8 单 5 天。单款集中要求至少 3 单且占同店同原因 40% 以上，店铺至少
              4 单。
            </p>
            <p>
              签收复核要求本期 ≥50 单、问题 ≥3 单、历史 ≥100
              单且问题非零，达到两倍并增加至少 1 个百分点。
            </p>
          </>
        )}
        {!!g?.reviews?.length && (
          <>
            <h2>成熟签收待复核 · 最近 7 天</h2>
            {g.reviews.map((r) => (
              <div key={r.groupKey} className="bar">
                <Button
                  variant="ghost"
                  onPress={() =>
                    change({
                      afterTab: 1,
                      scope: r.spuPk ? "spu" : "shop",
                      shopPk: r.shopPk,
                      spuIdSearch: r.spuId || "",
                      days: 7,
                      signedTo: r.signedTo,
                      metric: r.reason,
                    })
                  }
                >
                  {shops[r.shopPk]} {r.spuId} · {metrics[r.reason]}{" "}
                  {pct(r.comparison.rate)} · {delta(r.comparison.deltaPp)} ·
                  签收截至 {r.signedTo}
                </Button>
                {tab !== 3 &&
                  props.bootstrap.roleCapabilities?.readwrite &&
                  r.state !== "CLOSED" &&
                  r.eventId && (
                    <Button
                      variant="ghost"
                      onPress={(e) =>
                        showDetail(e.target, {
                          title: metrics[r.reason],
                          event: r.eventId,
                          state: r.state,
                          version: r.version,
                        })
                      }
                    >
                      跟进
                    </Button>
                  )}
              </div>
            ))}
          </>
        )}
        {g && (
          <>
            <h2>
              {tab === 3 ? "试算结果" : "核查清单"} · {g.total} 组
            </h2>
            <VirtualizedTable variant="secondary" aria-label="核查清单" contentClassName="responsive" scrollContainerProps={{ className: "scroll" }}>
                  <Table.Header>
                    {[
                      "店铺 / SPU",
                      "原因",
                      "信号",
                      "7 天",
                      "30 天",
                      "出现天数",
                      "趋势",
                      "最近",
                      "跟进",
                    ].map((t) => (
                      <Table.Column
                        isRowHeader={String(t) === "店铺 / SPU"}
                        minWidth={[336, 80, 120, 48, 52, 72, 48, 104, 84][["店铺 / SPU", "原因", "信号", "7 天", "30 天", "出现天数", "趋势", "最近", "跟进"].indexOf(String(t))]}
                        key={t}
                      >
                        {t}
                      </Table.Column>
                    ))}
                  </Table.Header>
                  <Table.Body>
                    {g.items.map((r) => (
                      <Table.Row key={r.groupKey} id={r.groupKey}>
                        <Table.Cell data-heading="店铺 / SPU">
                          {shops[r.shopPk]} {r.spuId}
                        </Table.Cell>
                        <Table.Cell data-heading="原因">
                          {labels[r.reason]}
                        </Table.Cell>
                        <Table.Cell data-heading="信号">
                          {r.rules
                            .map(
                              (k) =>
                                ({
                                  BURST: "两日集中",
                                  FREQUENT: "频繁",
                                  RECURRING: "反复",
                                  CONCENTRATED: "单款集中",
                                  RATE: "发生率",
                                  REOPENED: "复发",
                                })[k],
                            )
                            .join(" · ") || "观察"}
                        </Table.Cell>
                        <Table.Cell data-heading="7 天">{r.orders7}</Table.Cell>
                        <Table.Cell data-heading="30 天">
                          {r.orders30}
                        </Table.Cell>
                        <Table.Cell data-heading="出现天数">
                          {r.days}
                        </Table.Cell>
                        <Table.Cell data-heading="趋势">
                          {r.daily.map((d) => (
                            <i
                              key={d.day}
                              title={d.day + " " + d.orders}
                              style={{ height: Math.min(28, d.orders * 5 + 1) }}
                            />
                          ))}
                        </Table.Cell>
                        <Table.Cell data-heading="最近">
                          {r.latestAt.slice(0, 10)}
                        </Table.Cell>
                        <Table.Cell data-heading="跟进">
                          <Button
                            variant="ghost"
                            onPress={(e) =>
                              showDetail(e.target, {
                                event: r.eventId || undefined,
                                state: r.state || "",
                                version: r.version,
                                title:
                                  labels[r.reason] + " · " + r.orders + " 单",
                                path:
                                  "monitor/groups/" +
                                  r.groupKey +
                                  "/evidence?" +
                                  new URLSearchParams(
                                    [...req].filter(([k]) => k !== "offset"),
                                  ) +
                                  "&revision=" +
                                  g.watermark.revision,
                                body: (
                                  <>
                                    <p>
                                      双日峰值 {r.peak2in7} · 7 天同店{" "}
                                      {r.shopOrders7} 单 · 30 天同店{" "}
                                      {r.shopOrders30} 单
                                    </p>
                                    {["wrong", "fit", "description"].includes(
                                      r.reason,
                                    ) && (
                                      <Button
                                        variant="ghost"
                                        onPress={() =>
                                          change({
                                            afterTab: 1,
                                            shopPk: r.shopPk,
                                            scope: r.spuId ? "spu" : "shop",
                                            signedTo: "",
                                            days: 7,
                                            spuIdSearch: r.spuId || "",
                                            metric:
                                              r.reason === "description"
                                                ? "description"
                                                : "size",
                                          })
                                        }
                                      >
                                        签收批次校验
                                      </Button>
                                    )}
                                  </>
                                ),
                              })
                            }
                          >
                            {r.closeSuggested ? "建议关闭" : r.state || "查看"}{" "}
                            {r.owner} {r.reviewOn}
                          </Button>
                        </Table.Cell>
                      </Table.Row>
                    ))}
                  </Table.Body>
            </VirtualizedTable>
          </>
        )}
        {tab !== 2 && (b || g) && (
          <div className="bar">
            {count || "暂无匹配记录"}{" "}
            <Button
              variant="ghost"
              isDisabled={!offset}
              onPress={() => change({ offset: offset - 50 })}
            >
              上一页
            </Button>
            <Button
              variant="ghost"
              isDisabled={offset + 50 >= count}
              onPress={() => change({ offset: offset + 50 })}
            >
              下一页
            </Button>
          </div>
        )}
        {drawer && (
          <EvidenceDrawer
            drawer={drawer}
            detail={detail}
            tab={tab}
            props={props}
            root={root}
            rev={rev}
            message={message}
            closeDetail={closeDetail}
            reload={reload}
            msg={msg}
            open={open}
            evidence={evidence}
          />
        )}
      </div>
      {tab === 2 && (
        <Cases
          {...props}
          key={resetId}
          revision={rev}
          extra={extra.toString()}
        />
      )}
    </div>
  );
}
