import { useState, useEffect } from "react";
import type { PageProps } from "../../shared/contracts";
import { requestJson, ApiError } from "../../shared/api/client";
import { Cases } from "./index";
import type {
  CohortPage,
  Metric,
  Overview,
  GroupPage,
  EvidencePage,
} from "./contracts";
import "./analysis.css";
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
function useRead<T>(root: string, path: string, rev: number) {
  const [state, set] = useState<{ path: string; data?: T; error?: string }>({
    path: "",
  });
  useEffect(() => {
    if (!path) return;
    const ctl = new AbortController();
    set({ path });
    requestJson<T>(root, "/v2/after-sales/" + path, { signal: ctl.signal })
      .then(({ data }) => {
        if (
          !data ||
          typeof data !== "object" ||
          (path !== "shops" &&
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
          throw Error("INVALID_RESPONSE");
        if (!ctl.signal.aborted) set({ path, data });
      })
      .catch((e: unknown) => {
        if (!ctl.signal.aborted)
          set({
            path,
            error:
              e instanceof ApiError
                ? (
                    {
                      403: "无访问权限",
                      409: "数据已更新，请关闭详情并刷新",
                      422: "日期或筛选条件无效",
                      503: "同步水位不足，暂不能计算",
                    } as Record<number, string>
                  )[e.status] || "加载失败"
                : "网络异常",
          });
      });
    return () => ctl.abort();
  }, [root, path, rev]);
  return state.path === path ? state : { path };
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
  const shops = useRead<Record<string, string>>(root, "shops", rev).data || {};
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
  useEffect(() => {
    if (!drawer) return;
    const last = document.activeElement as HTMLElement;
    const dialog =
      document.querySelector<HTMLDialogElement>(".asv dialog.veil");
    dialog?.showModal();
    return () => {
      dialog?.close();
      last?.focus();
    };
  }, [drawer]);
  const batch = useRead<CohortPage>(
    root,
    tab === 1 ? "cohorts?" + co : "",
    rev,
  );
  const overview = useRead<Overview>(
    root,
    tab === 0 ? "monitor/overview?" + req : "",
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
    <select
      aria-label={key}
      value={get(key, def)}
      onChange={(e) => change({ [key]: e.target.value })}
    >
      {Object.entries(opts).map(([k, t]) => (
        <option key={k} value={k}>
          {t}
        </option>
      ))}
    </select>
  );
  const field = (k: string, name: string, type = "search") => (
    <label>
      {name}
      <input
        type={type}
        max={
          k === "signedTo" && b?.watermark.completeThrough
            ? new Date(Date.parse(b.watermark.completeThrough) - 14 * 86400000)
                .toISOString()
                .slice(0, 10)
            : undefined
        }
        value={get(k)}
        onChange={(e) => change({ [k]: e.target.value })}
      />
    </label>
  );
  const evidence = (orderId: string) => {
    remember(window.scrollY);
    save(location.search || "?afterTab=0");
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
          <button
            onClick={() => {
              history.replaceState(null, "", back);
              set(new URLSearchParams(back));
              restore(true);
              save("");
            }}
          >
            返回核查列表
          </button>
        )}
        <nav>
          {tabs.map((t, i) => (
            <button
              key={t}
              aria-pressed={tab === i}
              onClick={() =>
                change({ afterTab: i, scope: "", orderLookup: "" })
              }
            >
              {t}
            </button>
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
          <button
            onClick={() =>
              change({
                ...Object.fromEntries(
                  Array.from(filter.keys(), (k) => [k, ""]),
                ),
                afterTab: tab,
              })
            }
          >
            重置
          </button>
          <button onClick={() => reload(rev + 1)}>刷新</button>
        </div>
        {tab !== 2 && (
          <small>
            越南时间 UTC+7 ·{" "}
            {(b || g)?.watermark?.stale
              ? "同步滞后，暂停升级"
              : "完整数据截至 " + ((b || g)?.watermark?.completeThrough || "—")}
          </small>
        )}
        {status && <p role="alert">{status}</p>}
        {!status && tab !== 2 && !g && !b && <p>加载中…</p>}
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
                  <button
                    key={k}
                    aria-pressed={metric === k}
                    onClick={() => change({ metric: k })}
                  >
                    {metrics[k]}发生率
                    <strong>
                      {pct(m.rate)} · {b.summary.current[k]}/
                      {b.summary.current.orders} 单
                    </strong>
                    前期 {pct(m.baselineRate)} · {b.summary.baseline[k]}/
                    {b.summary.baseline.orders}　{delta(m.deltaPp)}
                  </button>
                );
              })}
            </div>
            <p>
              拍错尺码 {b.summary.current.wrong} 单，太大或太小{" "}
              {b.summary.current.fit} 单。排除撤回、取消及观察窗外申请。
            </p>
            <div className="scroll">
              <table className="responsive">
                <thead>
                  <tr>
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
                      <th key={t}>{t}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {b.items.map((r) => {
                    const m = r.metrics[metric],
                      s = m.shares;
                    return (
                      <tr key={r.shopPk + "-" + r.spuPk}>
                        <td data-heading="店铺 / SPU">
                          {shops[String(r.shopPk)]}{" "}
                          {r.spuId || (
                            <button
                              onClick={() =>
                                change({ shopPk: r.shopPk!, scope: "spu" })
                              }
                            >
                              查 SPU
                            </button>
                          )}
                        </td>
                        <td data-heading="签收单 / 件">
                          {r.current.orders} / {r.current.units ?? "—"}
                        </td>
                        <td data-heading="本期发生率">
                          {pct(m.rate)} · {r.current[metric]} 单
                        </td>
                        <td data-heading="历史基线">
                          {pct(m.baselineRate)} · {r.baseline[metric]}/
                          {r.baseline.orders}
                        </td>
                        <td data-heading="变化 / 倍数">
                          {delta(m.deltaPp)} / {m.multiple?.toFixed(2) ?? "—"}×
                        </td>
                        <td data-heading="问题 / 销量占比">
                          {s ? pct(s.problem) + " / " + pct(s.units) : "—"}
                        </td>
                        <td data-heading="占比差">
                          {delta(s?.problemMinusUnitsPp ?? null)}
                        </td>
                        <td data-heading="判断">{signal[m.signal]}</td>
                        <td data-heading="核查">
                          {["current", "baseline"].map((period, i) => (
                            <button
                              key={period}
                              onClick={() => {
                                const q = new URLSearchParams(co);
                                q.delete("offset");
                                q.set("shopPk", String(r.shopPk));
                                if (!shop) q.set("allScope", "true");
                                if (r.spuPk) q.set("spuPk", String(r.spuPk));
                                q.set("period", period);
                                q.set("revision", b.watermark.revision);
                                q.set("signedTo", b.window.signedTo);
                                open({
                                  title:
                                    (r.spuId || shops[String(r.shopPk)]) +
                                    " · " +
                                    metrics[metric],
                                  path: "cohorts/evidence?" + q,
                                  body: (
                                    <p>
                                      {i ? "历史" : "本期"}　{signal[m.signal]}
                                      　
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
                            </button>
                          ))}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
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
            <div className="scroll">
              <table>
                <thead>
                  <tr>
                    <th>店铺</th>
                    {Object.values(reasons).map((t) => (
                      <th key={t}>{t}</th>
                    ))}
                    <th>去重</th>
                  </tr>
                </thead>
                <tbody>
                  {o.matrix.map((r) => (
                    <tr key={r.shopPk}>
                      <td>{shops[r.shopPk]}</td>
                      {(Object.keys(reasons) as (keyof typeof reasons)[]).map(
                        (k) => (
                          <td key={k}>
                            <button
                              style={{
                                background:
                                  "rgba(32,148,98," +
                                  Math.min(
                                    0.48,
                                    Math.sqrt(r.byReason[k] || 0) / 10,
                                  ) +
                                  ")",
                              }}
                              onClick={() =>
                                change({
                                  shopPk: r.shopPk,
                                  reason: k,
                                  view: "all",
                                })
                              }
                            >
                              {r.byReason[k] || 0}
                            </button>
                          </td>
                        ),
                      )}
                      <td>{r.uniqueOrders}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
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
                <button
                  onClick={() =>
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
                </button>
                {tab !== 3 &&
                  props.bootstrap.roleCapabilities?.readwrite &&
                  r.eventId && (
                    <button
                      onClick={() =>
                        open({
                          title: metrics[r.reason],
                          event: r.eventId,
                          state: r.state,
                          version: r.version,
                        })
                      }
                    >
                      跟进
                    </button>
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
            <div className="scroll">
              <table className="responsive">
                <thead>
                  <tr>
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
                      <th key={t}>{t}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {g.items.map((r) => (
                    <tr key={r.groupKey}>
                      <td data-heading="店铺 / SPU">
                        {shops[r.shopPk]} {r.spuId}
                      </td>
                      <td data-heading="原因">{labels[r.reason]}</td>
                      <td data-heading="信号">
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
                      </td>
                      <td data-heading="7 天">{r.orders7}</td>
                      <td data-heading="30 天">{r.orders30}</td>
                      <td data-heading="出现天数">{r.days}</td>
                      <td data-heading="趋势">
                        {r.daily.map((d) => (
                          <i
                            key={d.day}
                            title={d.day + " " + d.orders}
                            style={{ height: Math.min(28, d.orders * 5 + 1) }}
                          />
                        ))}
                      </td>
                      <td data-heading="最近">{r.latestAt.slice(0, 10)}</td>
                      <td data-heading="跟进">
                        <button
                          onClick={() =>
                            open({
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
                                    <button
                                      onClick={() =>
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
                                    </button>
                                  )}
                                </>
                              ),
                            })
                          }
                        >
                          {r.closeSuggested ? "建议关闭" : r.state || "查看"}{" "}
                          {r.owner} {r.reviewOn}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
        {tab !== 2 && (b || g) && (
          <div className="bar">
            {count || "暂无匹配记录"}{" "}
            <button
              disabled={!offset}
              onClick={() => change({ offset: offset - 50 })}
            >
              上一页
            </button>
            <button
              disabled={offset + 50 >= count}
              onClick={() => change({ offset: offset + 50 })}
            >
              下一页
            </button>
          </div>
        )}
        {drawer && (
          <dialog
            aria-label="核查证据"
            onCancel={() => open(null)}
            className="veil"
            onClick={() => open(null)}
          >
            <aside
              role="document"
              aria-label="核查证据"
              onClick={(e) => e.stopPropagation()}
            >
              <button onClick={() => open(null)}>关闭</button>
              <h2>{drawer.title}</h2>
              {drawer.body}
              {tab !== 3 &&
                props.bootstrap.roleCapabilities?.readwrite &&
                drawer.event && (
                  <form
                    onSubmit={async (e) => {
                      e.preventDefault();
                      try {
                        await requestJson(
                          root,
                          "/v2/after-sales/events/" + drawer.event + "/follow",
                          {
                            method: "POST",
                            body: JSON.stringify({
                              ...Object.fromEntries(
                                new FormData(e.currentTarget),
                              ),
                              reviewOn:
                                new FormData(e.currentTarget).get("reviewOn") ||
                                null,
                              expectedVersion: drawer.version,
                            }),
                          },
                        );
                        open(null);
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
                    <input name="owner" placeholder="负责人" />
                    <input name="subtype" placeholder="复核子原因" />
                    <input name="note" placeholder="证据和备注" />
                    <input name="reviewOn" type="date" />
                    <button>记录</button>
                    {message}
                  </form>
                )}{" "}
              {detail.data &&
                [-50, 50].map((d) => (
                  <button
                    key={d}
                    disabled={
                      detail.data!.offset + d < 0 ||
                      detail.data!.offset + d >= detail.data!.total
                    }
                    onClick={() =>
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
                  </button>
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
              {drawer.path && !detail.data && !detail.error && "正在加载证据…"}
              {detail.error ||
                detail.data?.items.map((x) => (
                  <p key={x.orderPk}>
                    <button onClick={() => evidence(x.orderId)}>
                      {x.orderId}
                    </button>{" "}
                    {x.signedAt?.slice(0, 10)} · {x.cases.length} 条申请{" "}
                    {x.cases.map((c) => (
                      <small key={c.casePk}>
                        {labels[c.reason]} {c.createdAt.slice(0, 10)}{" "}
                        {c.handledAt ? "已标记" : ""} {c.reasonCode}{" "}
                      </small>
                    ))}
                  </p>
                ))}
            </aside>
          </dialog>
        )}
      </div>
      {tab === 2 && (
        <Cases
          {...props}
          key={extra.toString() + rev + get("orderLookup")}
          extra={extra.toString()}
        />
      )}
    </div>
  );
}
