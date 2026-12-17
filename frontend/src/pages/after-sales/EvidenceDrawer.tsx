import { Button, Input, Modal } from "@heroui/react";
import type { Dispatch, SetStateAction } from "react";
import { ReadToast } from '../../shared/read-toast';
import { openDatePicker } from '../../shared/date-input';
import { requestJson } from "../../shared/api/client";
import type { PageProps } from "../../shared/contracts";
import type { RealtimeReadResult } from "../../shared/realtime/useRealtimeRead";
import type { EvidencePage } from "./contracts";
import { labels } from "./workspaceShared";
import type { Detail } from "./workspaceShared";

export function EvidenceDrawer({
  drawer,
  detail,
  tab,
  props,
  root,
  rev,
  message,
  closeDetail,
  reload,
  msg,
  open,
  evidence,
}: {
  drawer: Detail;
  detail: RealtimeReadResult<EvidencePage>;
  tab: number;
  props: PageProps;
  root: string;
  rev: number;
  message: string;
  closeDetail: () => void;
  reload: Dispatch<SetStateAction<number>>;
  msg: Dispatch<SetStateAction<string>>;
  open: Dispatch<SetStateAction<Detail | null>>;
  evidence: (orderId: string) => void;
}) {
  return (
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
  );
}
