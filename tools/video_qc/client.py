from __future__ import annotations

import os
import socket
import subprocess as sp
import sys
import time
import tkinter as tk
import uuid
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from agent import config, db, enqueue
from core import CODE, FAIL, FLAGS, HOME, PASS, REPAIR, dump, read
from transport import checked, dpapi

PY = Path(sys.executable).with_name("pythonw.exe")
RUNKEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def autostart(value=None):
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        RUNKEY,
        0,
        winreg.KEY_READ if value is None else (winreg.KEY_READ | winreg.KEY_SET_VALUE),
    ) as h:
        if value is True:
            winreg.SetValueEx(
                h,
                "TTSEdgeQC",
                0,
                winreg.REG_SZ,
                sp.list2cmdline([str(PY), str(CODE / "agent.py")]),
            )
        if value is False:
            try:
                winreg.DeleteValue(h, "TTSEdgeQC")
            except FileNotFoundError:
                pass
        try:
            return bool(winreg.QueryValueEx(h, "TTSEdgeQC")[0])
        except FileNotFoundError:
            return False


def launch():
    sp.Popen([str(PY), str(CODE / "agent.py")], cwd=HOME, creationflags=FLAGS)


def app():
    ui = tk.Tk()
    ui.title("TTS Edge  ·  本地视频质检")
    ui.geometry("1090x670")
    ui.minsize(870, 560)
    ui.configure(bg="#eff3f6")
    ui.option_add("*Font", "{Microsoft YaHei UI} 10")
    st = ttk.Style()
    st.theme_use("clam")
    st.configure(
        "Treeview",
        rowheight=30,
        background="white",
        fieldbackground="white",
        borderwidth=0,
        font=("Microsoft YaHei UI", 10),
    )
    st.configure(
        "Treeview.Heading",
        background="#e3ebef",
        padding=6,
        font=("Microsoft YaHei UI", 10, "bold"),
    )
    st.configure(
        "TButton",
        padding=(9, 6),
        background="white",
        borderwidth=1,
        font=("Microsoft YaHei UI", 10),
    )
    st.configure("TFrame", background="#eff3f6")
    c = db()
    cfg = config()
    header = tk.Frame(ui, bg="#173846", padx=22, pady=14)
    header.pack(fill="x")
    tk.Label(
        header,
        text="视频质检  /  本地节点",
        font=("Microsoft YaHei UI", 16, "bold"),
        bg="#173846",
        fg="white",
    ).pack(side="left")
    status = tk.StringVar()
    tk.Label(header, textvariable=status, bg="#173846", fg="#bef1db").pack(side="right")
    main = ttk.Frame(ui, padding=16)
    main.pack(fill="both", expand=True)

    def bar():
        f = ttk.Frame(main)
        f.pack(fill="x", pady=(0, 10))
        return f

    def btn(f, t, cb):
        ttk.Button(f, text=t, command=cb).pack(side="left", padx=(0, 7))

    def change(**kw):
        data = config()
        data.update(kw)
        dump(HOME / "config.json", data)

    def add():
        for f in filedialog.askopenfilenames(
            filetypes=[("视频", "*.mp4 *.mov *.mkv *.avi *.webm *.m4v")]
        ):
            enqueue(c, Path(f))

    def resume():
        change(paused=False)
        launch()

    line = bar()
    btn(line, "添加视频", add)
    btn(line, "启动 / 继续", resume)
    btn(line, "暂停并释放显存", lambda: change(paused=True))
    btn(line, "停止后台", lambda: (HOME / "stop").touch())
    if (HOME / "v2/comparison.html").exists():
        btn(line, "对比报告", lambda: os.startfile(HOME / "v2/comparison.html"))
    elif (HOME / "bench/report.html").exists():
        btn(line, "历史报告", lambda: os.startfile(HOME / "bench/report.html"))

    def connection():
        cfgfile = HOME / "erp.json"
        current = read(cfgfile) if cfgfile.exists() else {}
        box = tk.Toplevel(ui)
        box.title("连接 ERP")
        box.transient(ui)
        box.grab_set()
        inputs = {}
        for i, (k, title, default) in enumerate(
            [
                ("name", "本机名称", socket.gethostname()),
                ("url", "ERP 地址（含部署前缀）", ""),
                ("mediaHost", "媒体域名（不同域时填写）", ""),
                ("token", "API 密钥（已保存可留空）", ""),
            ]
        ):
            ttk.Label(box, text=title).grid(row=i, column=0, padx=10, pady=6)
            field = ttk.Entry(box, width=46, show="*" if k == "token" else "")
            field.insert(0, current.get(k, default))
            field.grid(row=i, column=1, padx=10, pady=6)
            inputs[k] = field
        opts = {}
        for i, (k, title, default) in enumerate(
            [
                ("enabled", "连接 ERP，发送节点状态", False),
                ("pull", "领取 ERP 分配的素材", True),
                ("push", "回传此后新增的本地任务、截图和通过成片", False),
            ]
        ):
            var = tk.BooleanVar(value=current.get(k, default))
            opts[k] = var
            ttk.Checkbutton(box, text=title, variable=var).grid(
                row=i + 4, column=0, columnspan=2, pady=6, sticky="w", padx=10
            )

        def save_connection():
            d = {k: v.get().strip() for k, v in inputs.items()}
            key = d.pop("token")
            d.update({k: v.get() for k, v in opts.items()})
            if not d["enabled"]:
                if current:
                    dump(cfgfile, current | {"enabled": False})
                box.destroy()
                return
            try:
                d["url"] = checked(d["url"].rstrip("/"))
                if "?" in d["url"] or not d["name"] or len(d["name"]) > 80:
                    raise ValueError()
                same = d["url"] == current.get("url")
                if not key and (not same or not current.get("protected")):
                    raise ValueError()
                d["protected"] = (
                    dpapi(key.encode()).hex() if key else current["protected"]
                )
                d["id"] = current["id"] if same and not key else uuid.uuid4().hex
                keep = (
                    same and current.get("push") and current.get("enabled") and not key
                )
                d["after"] = (
                    current["after"]
                    if keep
                    else c.execute("select coalesce(max(id),0) from jobs").fetchone()[0]
                )
                dump(cfgfile, d)
                box.destroy()
            except (ValueError, OSError):
                messagebox.showerror(
                    "检查设置", "请检查 HTTPS 地址、节点名和 API 密钥。", parent=box
                )

        ttk.Button(box, text="保存", command=save_connection).grid(
            row=7, column=0, columnspan=2, pady=12
        )

    btn(line, "连接 ERP", connection)
    start = tk.BooleanVar(value=autostart())
    ttk.Checkbutton(
        line,
        text="登录时启动后台",
        variable=start,
        command=lambda: autostart(start.get()),
    ).pack(side="right")
    line = bar()
    src = tk.StringVar(value=cfg["input"])
    mini = tk.StringVar(value=str(cfg["minimum"]))
    repair = tk.BooleanVar(value=cfg["auto_repair"])

    def choose():
        folder = filedialog.askdirectory()
        if folder:
            src.set(folder)

    def save():
        try:
            root = Path(src.get()).resolve()
            if (
                not root.is_dir()
                or HOME.is_relative_to(root)
                or not 1 <= float(mini.get()) <= 120
            ):
                raise ValueError()
            change(input=str(root), minimum=float(mini.get()), auto_repair=repair.get())
            messagebox.showinfo(
                "已保存",
                "下一项任务使用新设置。更换目录会将其中符合条件的视频加入队列。",
            )
        except ValueError:
            messagebox.showerror(
                "检查设置", "请选择有效目录和 1–120 秒之间的最低时长。"
            )

    btn(line, "监控目录", choose)
    ttk.Entry(line, textvariable=src).pack(side="left", fill="x", expand=True, padx=5)
    ttk.Label(line, text=" 最短秒数 ").pack(side="left")
    ttk.Entry(line, textvariable=mini, width=5).pack(side="left")
    ttk.Checkbutton(line, text="自动剪辑和复检", variable=repair).pack(
        side="left", padx=8
    )
    btn(line, "保存", save)
    summary = tk.StringVar()
    tk.Label(main, textvariable=summary, anchor="w", bg="#eff3f6", fg="#245269").pack(
        fill="x", pady=(0, 8)
    )
    holder = ttk.Frame(main)
    holder.pack(fill="both", expand=True)
    tree = ttk.Treeview(
        holder,
        columns=("id", "file", "state", "one", "two", "date"),
        show="headings",
        selectmode="browse",
    )
    for k, h, w in zip(
        tree["columns"],
        ["任务", "视频", "进度", "初判", "最终", "更新时间"],
        [56, 410, 110, 100, 100, 135],
    ):
        tree.heading(k, text=h)
        tree.column(k, width=w, minwidth=50, stretch=(k == "file"))
    for label, color in [(PASS, "#067351"), (FAIL, "#b43727"), (REPAIR, "#996000")]:
        tree.tag_configure(label, foreground=color)
    scrollbar = ttk.Scrollbar(holder, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side="right", fill="y")
    tree.pack(fill="both", expand=True)
    details = tk.StringVar(
        value="关闭窗口后后台继续运行。自动判定可能漏检，发布前请检查原片和剪辑点。"
    )
    tk.Label(
        main,
        textvariable=details,
        justify="left",
        anchor="w",
        wraplength=830,
        bg="#eff3f6",
        fg="#27404d",
        height=3,
    ).pack(fill="x", pady=4)

    def selected():
        if tree.selection():
            return c.execute(
                "select * from jobs where id=?", (int(tree.selection()[0]),)
            ).fetchone()

    def refresh(*_):
        r = selected()
        if r:
            transfer = c.execute(
                "select state,message from transfer where local_id=?", (r["id"],)
            ).fetchone()
            state = (
                (
                    {
                        "pending": "等待回传",
                        "stale": "租约已过期",
                        "sent": "已回传",
                        "error": "回传异常",
                    }.get(transfer[0], "")
                    + " "
                    + (transfer[1] or "")
                    + " · "
                )
                if transfer
                else ""
            )
            details.set(
                state + (r["error"] or r["reason"] or "等待处理") + "\n" + r["path"]
            )

    def action(what):
        r = selected()
        if not r:
            return
        if what == "retry":
            if r["state"] in ("error", "done"):
                enqueue(c, Path(r["path"]))
            return
        f = (
            Path(r["path"])
            if what == "original"
            else (Path(r["dir"]) / what if r["dir"] else None)
        )
        if f and f.exists():
            os.startfile(f)
        else:
            messagebox.showinfo("提示", "此任务没有对应文件。")

    tree.bind("<<TreeviewSelect>>", refresh)
    tree.bind("<Double-1>", lambda e: action("original"))
    line = bar()
    for txt, op in [
        ("原视频", "original"),
        ("窗口截图", "decision.jpg"),
        ("剪辑副本", "candidate.mp4"),
        ("结果目录", ""),
        ("重新入队", "retry"),
    ]:
        btn(line, txt, lambda op=op: action(op))
    states = {
        "queued": "排队中",
        "running": "检测中",
        "done": "完成",
        "error": "错误",
        "repairing": "剪辑中",
        "checking": "复检中",
    }

    def tick():
        try:
            x = read(HOME / "state.json")
            x.get("gpu")
            status.set(
                (x["message"] if time.time() - x["time"] < 100 else "无近期心跳")
                + ("   ·   模型已加载" if x["resident"] else "")
                + ("   ·   #" + str(x["job"]) if x["job"] else "")
            )
        except (OSError, ValueError, KeyError):
            status.set("等待后台启动")
        try:
            if read(HOME / "erp.json")["enabled"]:
                last = read(HOME / "connection.json")
                status.set(
                    status.get()
                    + " · "
                    + (
                        last["message"]
                        if time.time() - last["time"] < 100
                        else "等待 ERP 连接"
                    )
                )
        except (OSError, ValueError, KeyError):
            pass
        rows = c.execute("select * from jobs order by id desc limit 1000").fetchall()
        summary.set(
            "   ·   ".join(
                [
                    f"{label}  {sum(r['final'] == label for r in rows)}"
                    for label in (PASS, REPAIR, FAIL)
                ]
            )
            + "     |     处理中或排队  "
            + str(sum(r["state"] not in ("done", "error") for r in rows))
            + "    错误  "
            + str(sum(r["state"] == "error" for r in rows))
            + "    最近 "
            + str(len(rows))
            + " 项"
        )
        for r in reversed(rows):
            i = str(r["id"])
            values = (
                i,
                Path(r["path"]).name,
                states[r["state"]],
                r["verdict"] or "—",
                r["final"] or "—",
                time.strftime("%m-%d %H:%M:%S", time.localtime(r["updated"])),
            )
            if not tree.exists(i):
                tree.insert("", 0, iid=i)
            tree.item(i, values=values, tags=(r["final"] or "",))
        refresh()
        ui.after(1600, tick)

    if "--test" not in sys.argv:
        launch()
    else:
        ui.after(800, ui.destroy)
    tick()
    ui.mainloop()


if __name__ == "__main__":
    app()
