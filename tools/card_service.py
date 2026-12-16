#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""系统级选窗卡片服务 v6（常驻、右下角分组小卡）。

结构：主标题 → 若干「分组」→ 每组一个浅底大框，框里是若干卡片条（整条可点）。
分组是自创卡片才有的自由度（原来只能全堆一块）；只有一组也照常显示。
接口（只绑 127.0.0.1:8790）：
  GET  /api/pending
  POST /api/request  {title, subtitle, groups:[{title, options:[{label,description,id}]}], asker}
                     兼容旧格式：{title, options:[...]} 会包成一组
  POST /api/answer   {id, choice}   choice 是「按组展开后的全局序号」
  GET  /api/result?id=

依据：用户 2026-11-23「按分组来，一组一个框，框里卡片条」；实现 Tkinter＋Win32 圆角；配色自拟。
"""
from __future__ import annotations

import argparse
import ctypes
import html as _html
import json
import os
import queue
import re
import secrets
import socket
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import dsh_draft

CARD_DIR = Path(os.environ.get("CARD_DIR")
                or (Path(os.environ.get("LOCALAPPDATA") or Path.home()) / ".multi-ai-collab-kit" / "cards"))
IS_WINDOWS = os.name == "nt"
HOST = "127.0.0.1"  # 卡片服务没有鉴权，固定只听本机；端口可用 CARD_PORT 改
DEFAULT_PORT = 8790
_inbox: "queue.Queue[dict]" = queue.Queue()
_CARD_LOCK = threading.Lock()
_QID_RE = re.compile(r"^c[A-Za-z0-9_-]{3,48}$")
_TK_READY = False
_TK_HEARTBEAT = 0.0
_TK_ERROR = ""
_TK_HEARTBEAT_MAX_AGE = 10.0

BG = "#FAFBFD"
FG = "#1E293B"
SUB = "#64748B"
MUTED = "#64748B"
GROUP_BG = "#EEF3FC"
GROUP_TITLE = "#334155"
ROW = "#FFFFFF"
ROW_HOVER = "#EEF4FF"
BORDER = "#E4EAF2"
ACCENT = "#5C7CFA"
MAX_PER_GROUP = 12


def _is_action_option(option: dict) -> bool:
    act = str(option.get("action") or "").strip().lower()
    oid = str(option.get("id") or "").strip()
    return (
        act in ("new_window", "rescan", "cancel")
        or oid in ("__new__", "__rescan__", "__cancel__")
        or oid.startswith("__new__:")
    )


def _is_new_window_option(option: dict) -> bool:
    act = str(option.get("action") or "").strip().lower()
    oid = str(option.get("id") or "").strip()
    return act == "new_window" or oid == "__new__" or oid.startswith("__new__:")


def _dpi_aware() -> None:
    if not IS_WINDOWS:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _round_region(hwnd: int, w: int, h: int, r: int = 34) -> None:
    try:
        rgn = ctypes.windll.gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, r, r)
        ctypes.windll.user32.SetWindowRgn(hwnd, rgn, True)
    except Exception:
        pass


def _tag_colors(text: str) -> tuple[str, str]:
    """小标记的配色：按关键词给底色/字色（柔雾莫兰迪风）。"""
    t = text or ""
    if "最近活跃" in t:
        return "#FFF1E0", "#B95000"
    if any(k in t for k in ("归档", "旧", "已结束")):
        return "#EFF2F6", "#64748B"
    if any(k in t for k in ("云端", "cloud")):
        return "#F2EEFF", "#6741D9"
    if any(k in t for k in ("保护", "禁止")):
        return "#FFEBEB", "#C92A2A"
    if any(k in t for k in ("跑", "占用", "忙", "running", "冲突")):
        return "#FFF4DC", "#AD5A00"
    if any(k in t for k in ("新建", "new")):
        return "#E6FCF5", "#0B7285"
    if any(k in t for k in ("最近", "新鲜", "活跃", "idle", "空闲")):
        return "#E8F7EF", "#16794F"
    if any(k in t for k in ("项目", "proj")):
        return "#EAF0FF", "#3B5BDB"
    return "#F1F5F9", "#475569"


def _norm(data: dict) -> list[dict]:
    groups = data.get("groups")
    if not groups:
        groups = [{"title": data.get("group") or "选项", "options": data.get("options") or []}]
    out = []
    for g in groups:
        opts = [o for o in (g.get("options") or []) if isinstance(o, dict)]
        if opts:
            out.append({"title": g.get("title") or "", "kind": g.get("kind") or "", "q": g.get("q") or "", "options": opts})
    return out


def _flat(groups: list[dict]) -> list[dict]:
    return [o for g in groups for o in g["options"]]


def _new_shortcuts(groups: list[dict]) -> list[tuple[int, str]]:
    """单选卡的固定入口与正文共用原始下标。多题卡必须逐题提交。"""
    if len({g.get("q") or "" for g in groups}) != 1:
        return []
    entries = []
    idx = 0
    for group in groups:
        for option in group["options"]:
            if _is_new_window_option(option):
                name = option.get("project") or group.get("title") or ""
                label = option.get("label") or "新建窗口"
                cwd = option.get("cwd") or option.get("workspace_uri") or ""
                entries.append((idx, " · ".join(str(v) for v in (name, label, cwd) if v)))
            idx += 1
    return entries


def _visible_rows(indexed):
    if len(indexed) <= MAX_PER_GROUP:
        return indexed
    actions = [item for item in indexed if _is_new_window_option(item[1])]
    rest = [item for item in indexed if not _is_new_window_option(item[1])]
    return rest[:max(1, MAX_PER_GROUP - len(actions))] + actions


def _answer_on_desktop(rec: dict, idx: int) -> None:
    current = _read(rec["id"])
    if rec.get("status") != "pending" or not current or current.get("status") != "pending":
        return
    rec.update(status="answered", choice=idx, answered=time.strftime("%Y-%m-%d %H:%M:%S"))
    option = rec["flat"][idx]
    if option.get("action") == "new_window":
        app_kind = str(option.get("app") or "").strip().lower()
        if app_kind == "dsh":
            try:
                res = dsh_draft.request_new_session_from_channel(
                    cwd=str(option.get("cwd") or ""),
                    workspace_id=str(option.get("workspace_id") or ""),
                    agent_preset=str(option.get("agent_preset") or ""),
                )
            except (OSError, ValueError):
                rec["desktop_draft_requested"] = False
            else:
                if res.get("created") and res.get("sessionId"):
                    rec["desktop_draft_requested"] = True
                    rec["created_session_id"] = str(res["sessionId"])
                else:
                    rec["desktop_draft_requested"] = bool(res.get("opened"))
    _write(rec)


def _soft_shadow(hwnd: int) -> None:
    if not IS_WINDOWS:
        return
    """给无边框窗口加一层系统投影（CS_DROPSHADOW），看起来不那么硬。"""
    try:
        GCL_STYLE, CS_DROPSHADOW = -26, 0x00020000
        style = ctypes.windll.user32.GetClassLongPtrW(hwnd, GCL_STYLE)
        ctypes.windll.user32.SetClassLongPtrW(hwnd, GCL_STYLE, style | CS_DROPSHADOW)
    except Exception:
        pass


def _fade_close(win, stack: list, ms: int = 7) -> None:
    """收起时淡出＋下沉一点，不硬切。"""
    try:
        x, y = win.winfo_x(), win.winfo_y()
        w, h = win.winfo_width(), win.winfo_height()
    except Exception:
        try:
            win.destroy()
        except Exception:
            pass
        return

    def step(i: int):
        if i <= 0:
            try:
                win.destroy()
            except Exception:
                pass
            if win in stack:
                stack.remove(win)
            return
        try:
            win.attributes("-alpha", max(0.0, 0.95 * i / ms))
            win.geometry(f"{w}x{h}+{x}+{y + int(8 * (ms - i) / ms)}")
        except Exception:
            pass
        win.after(16, lambda: step(i - 1))

    step(ms)


def _valid_qid(qid: str) -> bool:
    return isinstance(qid, str) and bool(_QID_RE.match(qid))


def _write(rec: dict) -> None:
    qid = str(rec.get("id") or "")
    if not _valid_qid(qid):
        raise ValueError(f"非法卡片编号：{qid!r}")
    CARD_DIR.mkdir(parents=True, exist_ok=True)
    target = CARD_DIR / f"{qid}.json"
    payload = json.dumps(rec, ensure_ascii=False, indent=2)
    with _CARD_LOCK:
        fd, tmp_name = tempfile.mkstemp(prefix=f"{qid}.", suffix=".tmp", dir=str(CARD_DIR))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, target)
        except Exception:
            try:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
            except OSError:
                pass
            raise


def _read(qid: str) -> dict | None:
    if not _valid_qid(qid):
        return None
    p = CARD_DIR / f"{qid}.json"
    if not p.is_file():
        return None
    try:
        with _CARD_LOCK:
            return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _desktop_info() -> dict:
    """检查当前卡片服务进程是否跑在宿主机真实交互式桌面（WinSta0\\Default），防 AI 隔离环境假活。"""
    pid = os.getpid()
    if not IS_WINDOWS:
        return {"ok": True, "pid": pid, "session_id": -1, "winstation": "non-win", "desktop": "non-win", "desktop_ok": True}
    session_id = -1
    winsta = ""
    desk = ""
    try:
        sid = ctypes.c_ulong(0)
        if ctypes.windll.kernel32.ProcessIdToSessionId(pid, ctypes.byref(sid)):
            session_id = int(sid.value)
    except Exception:
        pass
    try:
        UOI_NAME = 2
        hwinsta = ctypes.windll.user32.GetProcessWindowStation()
        if hwinsta:
            buf = ctypes.create_unicode_buffer(128)
            needed = ctypes.c_ulong(0)
            if ctypes.windll.user32.GetUserObjectInformationW(hwinsta, UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
                winsta = buf.value
        hdesk = ctypes.windll.user32.GetThreadDesktop(ctypes.windll.kernel32.GetCurrentThreadId())
        if hdesk:
            buf2 = ctypes.create_unicode_buffer(128)
            needed2 = ctypes.c_ulong(0)
            if ctypes.windll.user32.GetUserObjectInformationW(hdesk, UOI_NAME, buf2, ctypes.sizeof(buf2), ctypes.byref(needed2)):
                desk = buf2.value
    except Exception:
        pass
    desktop_ok = (session_id > 0) and (winsta.lower() == "winsta0") and (desk.lower() == "default")
    hb_age = round(time.monotonic() - _TK_HEARTBEAT, 3) if _TK_HEARTBEAT > 0 else -1.0
    tk_alive = bool(_TK_READY and _TK_HEARTBEAT > 0 and hb_age <= _TK_HEARTBEAT_MAX_AGE)
    return {
        "service": "card_service",
        "version": 6,
        "codex_route": "host-only",
        "ok": bool(desktop_ok and tk_alive),
        "pid": pid,
        "session_id": session_id,
        "winstation": winsta,
        "desktop": desk,
        "desktop_ok": desktop_ok,
        "tk_ready": tk_alive,
        "tk_heartbeat_age_s": hb_age,
        "tk_error": _TK_ERROR,
    }


def _pending() -> list[dict]:
    if not CARD_DIR.is_dir():
        return []
    out = []
    for p in CARD_DIR.glob("*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if d.get("status") == "pending":
            out.append(d)
    return sorted(out, key=lambda d: d.get("created", ""))


class CardHTTPServer(ThreadingHTTPServer):
    """同一端口只能有一个接收者，避免开机时不同进程各自接单。"""
    allow_reuse_address = False
    allow_reuse_port = False

    def server_bind(self):
        if IS_WINDOWS:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code: int, body: bytes, ctype="application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/api/health"):
            return self._send(200, json.dumps(_desktop_info(), ensure_ascii=False).encode())
        if self.path.startswith("/api/pending"):
            return self._send(200, json.dumps(_pending(), ensure_ascii=False).encode())
        if self.path.startswith("/api/result"):
            qs = parse_qs(urlparse(self.path).query)
            qid = (qs.get("id") or [""])[0]
            rec = _read(qid)
            return self._send(200 if rec else 404, json.dumps(rec or {}, ensure_ascii=False).encode())
        if self.path in ("/", "/index.html"):
            parts = ["<!doctype html><meta charset=utf-8><title>选窗卡片</title>",
                     "<style>body{font-family:system-ui;max-width:680px;margin:30px auto}.g{border:1px solid #e4e7ec;"
                     "border-radius:12px;padding:10px;margin:10px 0;background:#f7f8fa}.gt{color:#475467;font-size:13px;"
                     "margin:4px 6px 8px}.o{display:block;width:100%;text-align:left;border:1px solid #e4e7ec;border-radius:8px;"
                     "background:#fff;padding:10px 12px;margin:6px 0;cursor:pointer}.m{color:#888;font-size:12px}</style>"]
            for it in _pending():
                groups = it.get("groups") or _norm(it)
                qid_esc = _html.escape(str(it.get("id") or ""), quote=True)
                title_esc = _html.escape(str(it.get("title") or ""))
                asker_esc = _html.escape(str(it.get("asker") or ""))
                html_parts = [f'<div class="c"><b>{title_esc}</b><div class="m">{asker_esc}</div>']
                shortcuts = _new_shortcuts(groups)
                if shortcuts:
                    html_parts.append(
                        f'<select style="position:sticky;top:0;max-width:100%;padding:8px" '
                        f'onchange="if(this.value)ans(\'{qid_esc}\',Number(this.value))">'
                        '<option value="">＋ 新建窗口</option>')
                    for i, label in shortcuts:
                        html_parts.append(f'<option value="{i}">{_html.escape(label)}</option>')
                    html_parts.append("</select>")
                idx = 0
                for g in groups:
                    g_title = _html.escape(str(g.get("title") or ""))
                    html_parts.append(f'<div class="g"><div class="gt">{g_title}</div>')
                    for o in g["options"]:
                        o_label = _html.escape(str(o.get("label") or ""))
                        o_desc = _html.escape(str(o.get("description") or ""))
                        html_parts.append(
                            f'<button class="o" onclick="ans(\'{qid_esc}\',{idx})">{o_label}'
                            f'<div class="m">{o_desc}</div></button>'
                        )
                        idx += 1
                    html_parts.append("</div>")
                html_parts.append("</div>")
                parts.append("".join(html_parts))
            parts.append("<script>async function ans(id,i){await fetch('/api/answer',{method:'POST',"
                         "headers:{'Content-Type':'application/json'},body:JSON.stringify({id,choice:i})});location.reload()}</script>")
            return self._send(200, "".join(parts).encode("utf-8"), "text/html; charset=utf-8")
        return self._send(404, b"{}")

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._send(400, b'{"error":"bad json"}')
        if self.path.startswith("/api/request"):
            health = _desktop_info()
            if not health.get("ok"):
                return self._send(503, json.dumps({
                    "error": "popup_loop_not_ready",
                    "desktop_ok": health.get("desktop_ok"),
                    "tk_ready": health.get("tk_ready"),
                    "tk_error": health.get("tk_error") or "",
                }, ensure_ascii=False).encode())
            qid = "c" + secrets.token_hex(12)
            groups = _norm(data)
            rec = {"id": qid, "title": data.get("title") or "选哪一个？",
                   "subtitle": data.get("subtitle") or data.get("question") or "",
                   "groups": groups, "flat": _flat(groups),
                   "asker": data.get("asker") or "", "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "status": "pending", "choice": None}
            _write(rec)
            _inbox.put(rec)
            return self._send(200, json.dumps({"id": qid}, ensure_ascii=False).encode())
        if self.path.startswith("/api/answer"):
            qid = str(data.get("id") or "")
            if not _valid_qid(qid):
                return self._send(400, b'{"error":"invalid id"}')
            rec = _read(qid)
            if not rec:
                return self._send(404, b'{"error":"missing"}')
            if "choices" in data:
                rec.update(status="answered", answered=time.strftime("%Y-%m-%d %H:%M:%S"), choices=data.get("choices"))
                _write(rec)
                return self._send(200, b'{"ok":true}')
            choice = data.get("choice")
            flat = rec.get("flat") or []
            if type(choice) is int and 0 <= choice < len(flat):
                _answer_on_desktop(rec, choice)
            else:
                rec.update(status="answered", answered=time.strftime("%Y-%m-%d %H:%M:%S"), choice=choice)
                _write(rec)
            return self._send(200, b'{"ok":true}')
        return self._send(404, b"{}")


def serve(port: int) -> None:
    CardHTTPServer((HOST, port), Handler).serve_forever()


def popups() -> int:
    import tkinter as tk
    import tkinter.font as tkfont

    _dpi_aware()
    root = tk.Tk()
    root.withdraw()
    root.tk.call("tk", "scaling", root.winfo_fpixels("1i") / 72.0)
    fam = "Microsoft YaHei UI"
    f_title = tkfont.Font(root=root, family=fam, size=14, weight="bold")
    f_sub = tkfont.Font(root=root, family=fam, size=10)
    f_group = tkfont.Font(root=root, family=fam, size=10, weight="bold")
    f_opt = tkfont.Font(root=root, family=fam, size=11, weight="bold")
    f_desc = tkfont.Font(root=root, family=fam, size=10)
    f_pill = tkfont.Font(root=root, family=fam, size=9)
    f_badge = tkfont.Font(root=root, family=fam, size=10, weight="bold")
    f_foot = tkfont.Font(root=root, family=fam, size=11, weight="bold")
    stack: list[tk.Toplevel] = []
    live: dict[str, tk.Toplevel] = {}

    def answer(rec: dict, idx: int, win: tk.Toplevel):
        _answer_on_desktop(rec, idx)
        _fade_close(win, stack)

    def build(rec: dict):
        win = tk.Toplevel(root)
        win.withdraw()
        win.overrideredirect(True)
        canvas = tk.Canvas(win, bg=BG, highlightthickness=0, bd=0)
        canvas.pack(fill="both", expand=True)

        W = 470
        pad = 20
        inner_w = W - 2 * pad
        y = 18

        def rr(x1, y1, x2, y2, r, fill, outline="", width=1):
            pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
                   x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
            return canvas.create_polygon(pts, smooth=True, splinesteps=24, fill=fill,
                                          outline=outline, width=width)

        def pill(x, y0, text, bg, fg, font=None):
            fnt = font or f_pill
            hgt = 22 if fnt is f_badge else 20
            w = fnt.measure(text) + 18
            rid = rr(x, y0, x + w, y0 + hgt, hgt // 2, bg)
            tid = canvas.create_text(x + w / 2, y0 + hgt / 2, text=text, fill=fg, font=fnt)
            return rid, tid, x + w + 6

        title = rec.get("title") or "选哪一个？"
        tid = canvas.create_text(pad, y, text=title, fill=FG, font=f_title, anchor="nw", width=inner_w)
        y = canvas.bbox(tid)[3] + 4
        sub = rec.get("subtitle") or rec.get("asker") or ""
        if sub:
            sid = canvas.create_text(pad, y, text=str(sub), fill=SUB, font=f_sub, anchor="nw", width=inner_w)
            y = canvas.bbox(sid)[3] + 10
        else:
            y += 4

        raw_groups = rec.get("groups") or []
        qs = []
        for g in raw_groups:
            q = g.get("q") or ""
            if q not in qs:
                qs.append(q)
        multi = len(qs) > 1
        sel = {}
        drawn = []
        flat_idx = 0
        for g in raw_groups:
            q = g.get("q") or ""
            g_title = str(g.get("title") or "")
            kind = g.get("kind") or ("session" if g_title.startswith("会话区") else "project")
            if kind == "project":
                accent, row_outline, row_shadow = "#6488EA", "#E1E9F7", "#DCE5F5"
                b_text, b_bg, b_fg = "项目", "#E2ECFF", "#3B5BDB"
                box_fill, box_outline = "#EEF3FC", "#DCE6F8"
            elif kind == "action":
                accent, row_outline, row_shadow = "#12B886", "#D3F0E6", "#CBEAD9"
                b_text, b_bg, b_fg = "快捷操作", "#E6FCF5", "#0B7285"
                box_fill, box_outline = "#EFFAF6", "#D3F0E6"
            else:
                accent, row_outline, row_shadow = "#B8A99A", "#EAE3D9", "#E6DDD0"
                b_text = "对话" if any(k in g_title for k in ("活跃", "刚开", "标签", "网页", "最近")) else "无分类对话"
                b_bg, b_fg = "#EFEAE2", "#64748B"
                box_fill, box_outline = "#F7F2EC", "#EBE2D6"

            raw_opts = g.get("options") or []
            indexed = [(flat_idx + i, o) for i, o in enumerate(raw_opts)]
            visible = _visible_rows(indexed)
            flat_idx += len(raw_opts)

            real_total = sum(1 for _, o in indexed if not _is_action_option(o))
            real_visible = sum(1 for _, o in visible if not _is_action_option(o))
            if kind == "action" or (real_total == 0 and all(_is_action_option(o) for _, o in indexed) and kind != "project"):
                count_text = f"{len(raw_opts)} 项"
            elif real_visible < real_total:
                count_text = f"显示 {real_visible}/{real_total} 条"
            else:
                count_text = f"{real_total} 条"

            group_top = y
            rr(pad, y + 2, pad + 4, y + 16, 2, accent)
            gx = pad + 11
            gt = canvas.create_text(gx, y + 9, text=g_title, fill=GROUP_TITLE, font=f_group, anchor="w")
            gx = canvas.bbox(gt)[2] + 8
            _, _, gx = pill(gx, y - 2, b_text, b_bg, b_fg, f_badge)
            canvas.create_text(W - pad, y + 9, text=count_text, fill=SUB, font=f_desc, anchor="e")
            y += 34

            for k, o in visible:
                row_top = y
                raw_lab = " ".join(str(o.get("label") or "").split())
                if len(raw_lab) > 64:
                    raw_lab = raw_lab[:63].rstrip() + "…"
                lab = canvas.create_text(pad + 14, row_top + 11, text=raw_lab, fill=FG,
                                         font=f_opt, anchor="nw", width=inner_w - 28)
                y = canvas.bbox(lab)[3] + 5
                tags = o.get("tags") or []
                if isinstance(tags, str):
                    tags = [tags]
                if tags:
                    tx = pad + 14
                    for t in tags[:4]:
                        tbg, tfg = _tag_colors(str(t))
                        _, _, tx = pill(tx, y, str(t), tbg, tfg)
                    y += 24
                desc = " ".join(str(o.get("description") or "").split())
                if len(desc) > 96:
                    desc = desc[:95].rstrip() + "…"
                if desc:
                    dt = canvas.create_text(pad + 14, y, text=desc, fill=SUB, font=f_desc,
                                            anchor="nw", width=inner_w - 28)
                    y = canvas.bbox(dt)[3] + 10
                else:
                    y += 6
                row_bottom = y
                rid = rr(pad, row_top, W - pad, row_bottom, 16, ROW, row_outline)
                canvas.tag_lower(rid)
                shadow = rr(pad, row_top + 2, W - pad, row_bottom + 2, 16, row_shadow, "")
                canvas.tag_lower(shadow, rid)
                tag = f"row{k}"
                canvas.addtag_withtag(tag, lab)
                canvas.addtag_withtag(tag, rid)
                for item in canvas.find_overlapping(pad, row_top, W - pad, row_bottom):
                    canvas.addtag_withtag(tag, item)
                if multi:
                    canvas.tag_bind(tag, "<Button-1>", lambda e, qq=q, i=k: pick(qq, i))
                else:
                    canvas.tag_bind(tag, "<Button-1>", lambda e, r=rec, i=k, w=win: answer(r, i, w))
                canvas.tag_bind(tag, "<Enter>", lambda e, iid=rid: (canvas.config(cursor="hand2"), canvas.itemconfig(iid, outline="#748FFC", width=2)))
                canvas.tag_bind(tag, "<Leave>", lambda e, qq=q, i=k, iid=rid, ro=row_outline: (canvas.config(cursor=""),
                                canvas.itemconfig(iid, **({"fill": ROW_HOVER, "outline": "#5C7CFA", "width": 2} if sel.get(qq) == i else {"fill": ROW, "outline": ro, "width": 1}))))
                drawn.append((q, k, rid, row_outline))
                y = row_bottom + 9

            box = rr(pad - 12, group_top - 10, W - pad + 12, y + 6, 24, box_fill, box_outline)
            canvas.tag_lower(box)
            y += 30

        def _paint():
            for q, fi, iid, ro in drawn:
                if sel.get(q) == fi:
                    canvas.itemconfig(iid, fill=ROW_HOVER, outline="#5C7CFA", width=2)
                else:
                    canvas.itemconfig(iid, fill=ROW, outline=ro, width=1)

        def pick(q: str, fi: int):
            sel[q] = fi
            _paint()

        def submit():
            if len(sel) < len(qs):
                if tip:
                    canvas.itemconfig(tip, text="上面还有没选的")
                return
            choices = [sel[q] for q in qs]
            rec.update(status="answered", choices=choices, choice=None,
                       answered=time.strftime("%Y-%m-%d %H:%M:%S"))
            _write(rec)
            _fade_close(win, stack)

        tip = None
        if multi:
            tip = canvas.create_text(pad, y, text="每组选一个，最后点确定", fill="#475569", font=f_foot, anchor="nw")
            ok = canvas.create_text(W - pad, y, text="确定", fill="#3B5BDB", font=f_foot, anchor="ne")
            canvas.tag_bind(ok, "<Button-1>", lambda e: submit())
            canvas.tag_bind(ok, "<Enter>", lambda e: (canvas.itemconfig(ok, fill="#2B4ACB"), canvas.config(cursor="hand2")))
            canvas.tag_bind(ok, "<Leave>", lambda e: (canvas.itemconfig(ok, fill="#3B5BDB"), canvas.config(cursor="")))
            close_id = canvas.create_text(W - pad - 78, y, text="稍后", fill="#64748B", font=f_foot, anchor="ne")
        else:
            canvas.create_text(pad, y, text="点一条即可继续", fill="#475569", font=f_foot, anchor="nw")
            close_id = canvas.create_text(W - pad, y, text="稍后", fill="#64748B", font=f_foot, anchor="ne")
        canvas.tag_bind(close_id, "<Button-1>", lambda e, w=win: _fade_close(w, stack))
        canvas.tag_bind(close_id, "<Enter>", lambda e: (canvas.itemconfig(close_id, fill=FG), canvas.config(cursor="hand2")))
        canvas.tag_bind(close_id, "<Leave>", lambda e: (canvas.itemconfig(close_id, fill="#64748B"), canvas.config(cursor="")))
        y += 38

        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        total_h = int(y)
        max_h = max(320, int(sh * 0.78))
        # 长卡片保留固定按钮。多项目须明确选择，禁止默认投第一个项目。
        bar_h = 0
        shortcuts = _new_shortcuts(raw_groups)
        if total_h > max_h and shortcuts:
            style = dict(bg="#E6FCF5", fg="#0B7285", font=f_group, relief="flat",
                         cursor="hand2", padx=12, pady=8, wraplength=W - 40)
            if len(shortcuts) == 1:
                idx, label = shortcuts[0]
                bar = tk.Button(win, text="＋ 新建窗口 · " + label[:50],
                                command=lambda i=idx: answer(rec, i, win), **style)
            else:
                style.pop("wraplength")
                bar = tk.Menubutton(win, text="＋ 新建窗口  ▾  选择项目", **style)
                menu = tk.Menu(bar, tearoff=False, font=f_desc)
                for idx, label in shortcuts:
                    menu.add_command(label=label, command=lambda i=idx: answer(rec, i, win))
                bar.configure(menu=menu)
            bar.pack(before=canvas, side="top", fill="x")
            bar_h = bar.winfo_reqheight()
        w, h = W, min(total_h + bar_h, max_h)
        canvas.config(width=w, height=h - bar_h)
        if total_h > max_h:
            canvas.config(scrollregion=(0, 0, w, total_h))
            win.bind("<MouseWheel>", lambda e: canvas.yview_scroll(int(-1 * (e.delta / 120)), "units"))
        yy = sh - h - 120 - sum(x.winfo_height() + 10 for x in stack)
        xx = sw - w - 24
        win.geometry(f"{w}x{h}+{max(0, xx)}+{max(0, yy) + 14}")
        try:
            win.attributes("-alpha", 0.0)
        except Exception:
            pass
        win.deiconify()
        win.update_idletasks()
        _round_region(win.winfo_id(), w, h)
        _soft_shadow(win.winfo_id())
        try:
            win.lift()
            win.attributes("-topmost", True)
            win.attributes("-alpha", 0.98)
            win.geometry(f"{w}x{h}+{max(0, xx)}+{max(0, yy)}")
            ctypes.windll.user32.SetWindowPos(win.winfo_id(), -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
        except Exception:
            pass
        print(f"POPUP_BUILT id={rec.get('id','')} geom={w}x{h}+{max(0,xx)}+{max(0,yy)} screen={sw}x{sh}", flush=True)
        stack.append(win)
        live[rec.get("id", "")] = win

    def poll():
        global _TK_HEARTBEAT
        _TK_HEARTBEAT = time.monotonic()
        try:
            while True:
                build(_inbox.get_nowait())
        except queue.Empty:
            pass
        except Exception:
            import traceback
            try:
                _logdir = CARD_DIR.parent / "logs"
                _logdir.mkdir(parents=True, exist_ok=True)
                (_logdir / "card_error.log").write_text(
                    time.strftime("%Y-%m-%d %H:%M:%S\n") + traceback.format_exc(), encoding="utf-8")
            except Exception:
                pass
        root.after(400, poll)

    def sweep():
        ttl = 600.0  # 10 分钟没人理就过期
        now = time.time()
        for cid, win in list(live.items()):
            rec = _read(cid)
            if not rec or rec.get("status") != "pending":
                live.pop(cid, None)
                continue
            try:
                age = now - time.mktime(time.strptime(rec.get("created", ""), "%Y-%m-%d %H:%M:%S"))
            except Exception:
                continue
            if age > ttl:
                rec["status"] = "expired"
                rec["answered"] = time.strftime("%Y-%m-%d %H:%M:%S")
                _write(rec)
                live.pop(cid, None)
                _fade_close(win, stack)
        root.after(60000, sweep)

    global _TK_READY, _TK_HEARTBEAT, _TK_ERROR
    _TK_ERROR = ""
    _TK_HEARTBEAT = time.monotonic()
    _TK_READY = True
    root.after(5000, sweep)
    root.after(300, poll)
    try:
        root.mainloop()
    finally:
        _TK_READY = False
    return 0


def main() -> int:
    global _TK_ERROR, _TK_READY
    import sys
    _here = str(Path(__file__).resolve().parent)
    if _here not in sys.path:
        sys.path.insert(0, _here)
    import paths  # noqa: E402

    ap = argparse.ArgumentParser(description="系统级选窗卡片服务")
    ap.add_argument("--port", type=int, default=paths.card_port(DEFAULT_PORT))
    ap.add_argument("--no-popup", action="store_true")
    a = ap.parse_args()
    if not 1 <= a.port <= 65535:
        ap.error("--port 或 CARD_PORT 必须在 1–65535 之间")
    CARD_DIR.mkdir(parents=True, exist_ok=True)
    try:
        server = CardHTTPServer((HOST, a.port), Handler)
    except OSError as exc:
        print(f"卡片服务绑定 {HOST}:{a.port} 失败，立即退出：{exc}", file=sys.stderr, flush=True)
        return 1
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"卡片服务 http://{HOST}:{a.port}/", flush=True)
    if a.no_popup:
        _TK_ERROR = "no_popup_mode"
        try:
            while True:
                time.sleep(3600)
        finally:
            server.shutdown()
            server.server_close()
    try:
        return popups()
    except Exception as exc:
        _TK_READY = False
        _TK_ERROR = f"tk_init_failed:{exc}"
        print(f"弹窗循环启动失败，立即退出：{exc}", file=sys.stderr, flush=True)
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
