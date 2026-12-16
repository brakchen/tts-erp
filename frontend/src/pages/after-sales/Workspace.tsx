import { ReadToast } from '../../shared/read-toast';
import { openDatePicker } from '../../shared/date-input';
import { Button, Input, Modal, Table, Select, ListBox } from "@heroui/react";
import { useRealtimeRead } from "../../shared/realtime/useRealtimeRead";
import { useRef, useState, useEffect } from "react";
import type { PageProps } from "../../shared/contracts";
import { requestJson, ApiError } from "../../shared/api/client";
import { Cases } from "./index";
import type {
  CohortPage,
  Coverage,
  Metric,
  Overview,
  GroupPage,
  EvidencePage,
} from "./contracts";
import "./analysis.css";
const missingWatermark = "同步水位不足，订单、物流或售后数据尚未同步完整。";
const tabs = ["异常监控", "签收批次", "售后明细", "监控规则"];
const reasons = {
  wrong: "拍错尺码",
  fit: "太大或太小",
  description: "描述不符",
  wrong_product: "发错商品",
  variation: "改颜色或尺寸",
  pickup_timeout: "超时未揽收",
};
const labels = { ...reasons, size: "尺码问题" };
const metrics = {
  size: "尺码问题",
  description: "描述不符",
  either: "两类去重",
};
const signal = {
  NO_DELIVERIES: "无签收",
  LOW_SAMPLE: "样本偏少",
  LOW_BASE: "基线不足",
  ZERO_BASE: "历史零问题",
  REVIEW: "建议复核",
  CHECK_PARTS: "分项核查",
  NORMAL: "常规观察",
};
const pct = (n: number | null) =>
  n == null ? "—" : (n * 100).toFixed(2) + "%";
const delta = (n: number | null) =>
  n == null ? "—" : (n > 0 ? "+" : "") + n.toFixed(2) + " pp";
const sources = {orders: "订单", after_sales: "售后", logistics: "物流"};
function CoverageNote({value, shops}: {value?: Coverage; shops: Record<string,string>}) {
  if (!value) return null;
  return <div className="cohort-coverage">
    <strong>{value.mode === "HISTORICAL" ? "仅供历史查看 · " : ""}
      签收统计参与 {value.includedCount}/{value.authorizedCount} 店
    </strong>
    {value.shops.map(shop => <details key={shop.shopPk} open={shop.state !== "READY"}>
      <summary>{shops[shop.shopPk] || "店铺 " + shop.shopPk}
        {shop.logistics.updating && " · 物流更新中"}
        {shop.missingSources.map(k => " · 缺少" + sources[k] + "完整记录")}
        {shop.staleSources.map(k => " · " + sources[k] + "同步滞后")}
        {shop.failedSources.map(k => " · " + sources[k] + "最近一轮未完成")}
        {shop.completeThrough && " · 完整截至 " + shop.completeThrough}
      </summary>
      {Object.entries(shop.sourceTimes).map(([k,t]) =>
        <div key={k}>{sources[k as keyof typeof sources]}上次成功 {t ?
          new Date(t).toLocaleString("zh-CN", {timeZone:"Asia/Ho_Chi_Minh"}) : "—"}</div>)}
      {shop.logistics.failedOrders != null && <div>物流失败 {shop.logistics.failedOrders} 单 · 未处理 {shop.logistics.unprocessedOrders ?? "—"} 单</div>}
    </details>)}
  </div>;
}

function useRead<T>(root: string, path: string, revision: number) {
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
type Detail = {
  title: string;
  body?: React.ReactNode;
  path?: string;
  event?: string;
  version?: number;
  state?: string;
};
export default function Workspace(props: PageProps) {
  const root = props.bootstrap.rootPath;
  const [filter, set] = useState(() => new URLSearchParams(location.search));
  const tab =
    Number(filter.get("afterTab") ?? (location.hash === "#cohort" ? 1 : 0)) ||
    0;
  const get = (k: string, d = "") => filter.get(k) || d;
  const [dateDraft, setDateDraft] = useState({ from: get("from"), to: get("to"), signedTo: get("signedTo") });
  useEffect(() => {
    setDateDraft({ from: get("from"), to: get("to"), signedTo: get("signedTo") });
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
  const options = useRead<
    { shops: Record<string, string>; readyShopPks: number[] } | Record<string, string>
  >(root, "shops?includeCohortStatus=true", rev);
  const data = options.data;
  // Older API builds return the name map directly.
  const shops: Record<string, string> =
    data && typeof data.shops === "object" ? data.shops : (data as Record<string, string>) || {};
  const ready = Array.isArray(data?.readyShopPks) ? data.readyShopPks : undefined;
  const query = (fields: string[]) => {
    const q = new URLSearchParams();
    for (const f of fields) if (get(f)) q.set(f, get(f));
    return q;
  };
  const common = query(["shopPk", "offset", "scope", "spuIdSearch"]);
  const co = query(["signedTo", "days", "metric", "onlyProblems"]);
  common.forEach((v, k) => co.set(k, v));
  const req = query(["from", "to", "reason", "view", "freqSpu", "freqShop"]);
  common.forEach((v, k) => req.set(k, v));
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
    <label>
      {name}
      <Input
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
        {tab !== 2 && (
          <small>
            越南时间 UTC+7 ·{" "}
            {(b || g)?.watermark?.stale
              ? "同步滞后，暂停升级"
              : "完整数据截至 " + ((b || g)?.watermark?.completeThrough || "—")}
          </small>
        )}
        {tab !== 2 && <CoverageNote shops={shops} value={(tab === 1 ? b ?? o : g ?? o)?.watermark?.coverage} />}
        {status && <p role="alert">{status}</p>}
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
            <Table variant="secondary">
              <Table.ScrollContainer className="scroll">
                <Table.Content aria-label="签收批次" className="responsive">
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
                </Table.Content>
              </Table.ScrollContainer>
            </Table>
          </>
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
            <Table variant="secondary">
              <Table.ScrollContainer className="scroll">
                <Table.Content aria-label="店铺原因矩阵">
                  <Table.Header>
                    <Table.Column isRowHeader>店铺</Table.Column>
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
                </Table.Content>
              </Table.ScrollContainer>
            </Table>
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
            <Table variant="secondary">
              <Table.ScrollContainer className="scroll">
                <Table.Content aria-label="核查清单" className="responsive">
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
                </Table.Content>
              </Table.ScrollContainer>
            </Table>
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
          <Modal.Backdrop
            isOpen
            onOpenChange={(v) => {
              if (!v) closeDetail();
            }}
          >
            <Modal.Container size="lg">
              <Modal.Dialog aria-label="核查证据">
                <Modal.CloseTrigger aria-label="关闭" />
                <Modal.Header>
                  <Modal.Heading>{drawer.title}</Modal.Heading>
                </Modal.Header>
                <Modal.Body>
                  <div className="asv">
                    {drawer.body}
                    {tab !== 3 &&
                      props.bootstrap.roleCapabilities?.readwrite &&
                      drawer.state !== "CLOSED" &&
                      drawer.event && (
                        <form
                          onSubmit={async (e) => {
                            e.preventDefault();
                            try {
                              await requestJson(
                                root,
                                "/v2/after-sales/events/" +
                                  drawer.event +
                                  "/follow",
                                {
                                  method: "POST",
                                  body: JSON.stringify({
                                    ...Object.fromEntries(
                                      new FormData(e.currentTarget),
                                    ),
                                    reviewOn:
                                      new FormData(e.currentTarget).get(
                                        "reviewOn",
                                      ) || null,
                                    expectedVersion: drawer.version,
                                  }),
                                },
                              );
                              closeDetail();
                              reload(rev + 1);
                            } catch {
                              msg("更新失败，请确认权限并刷新");
                            }
                          }}
                        >
                          <select name="state">
                            {drawer.state === "OPEN" ? (
                              <option value="IN_PROGRESS">跟进中</option>
                            ) : drawer.state === "IN_PROGRESS" ? (
                              <option value="OBSERVING">观察中</option>
                            ) : (
                              <option value="CLOSED">关闭</option>
                            )}
                          </select>
                          <Input name="owner" placeholder="负责人" />
                          <Input name="subtype" placeholder="复核子原因" />
                          <Input name="note" placeholder="证据和备注" />
                          <Input name="reviewOn" type="date" onClick={openDatePicker} />
                          <Button variant="ghost" type="submit">
                            记录
                          </Button>
                          {message}
                        </form>
                      )}{" "}
                    {detail.data && (
                      <p>
                        本次订单 {detail.data.total} · 归档证据{" "}
                        {detail.data.archiveTotal ?? 0}
                      </p>
                    )}
                    {detail.data &&
                      [-50, 50].map((d) => (
                        <Button
                          variant="ghost"
                          key={d}
                          isDisabled={
                            detail.data!.offset + d < 0 ||
                            detail.data!.offset + d >=
                              Math.max(
                                detail.data!.total,
                                detail.data!.archiveTotal ?? 0,
                              )
                          }
                          onPress={() =>
                            open({
                              ...drawer,
                              path:
                                drawer.path!.replace(/&offset=\d+/g, "") +
                                "&offset=" +
                                (detail.data!.offset + d),
                            })
                          }
                        >
                          {d < 0 ? "上一页" : "下一页"}
                        </Button>
                      ))}
                    {detail.data?.archive?.map((x) => (
                      <p key={x.cycle + "-" + x.casePk}>
                        归档 · 第 {x.cycle} 期 ·{" "}
                        <Button
                          variant="ghost"
                          onPress={() => evidence(x.orderId)}
                        >
                          {x.orderId}
                        </Button>{" "}
                        {x.reasonCode} {x.rules.join(" / ")}
                      </p>
                    ))}
                    {detail.data?.changes?.map((c) => (
                      <p key={c.created_at}>
                        {c.actor} · {c.payload.state} {c.payload.subtype}{" "}
                        {c.payload.note} {c.created_at.slice(0, 10)}
                      </p>
                    ))}
                    {detail.data?.contributors?.map((c) => (
                      <p key={c.spuId}>
                        {c.spuId} · {c.orders} 单
                      </p>
                    ))}
                    <ReadToast loading={detail.loading} title="正在加载证据…" />
                    {detail.error ||
                      detail.data?.items.map((x) => (
                        <p key={x.orderPk}>
                          <Button
                            variant="ghost"
                            onPress={() => evidence(x.orderId)}
                          >
                            {x.orderId}
                          </Button>{" "}
                          {x.signedAt?.slice(0, 10)} · {x.cases.length} 条申请{" "}
                          {x.cases.map((c) => (
                            <small key={c.casePk}>
                              {labels[c.reason]} {c.createdAt.slice(0, 10)}{" "}
                              {c.handledAt ? "已标记" : ""} {c.reasonCode}{" "}
                            </small>
                          ))}
                        </p>
                      ))}
                  </div>
                </Modal.Body>
              </Modal.Dialog>
            </Modal.Container>
          </Modal.Backdrop>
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
