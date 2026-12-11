# -*- coding: utf-8 -*-
r"""mar_core —— multi-ai-rules 的全部逻辑（只用标准库）。

一个对象 Mar(root) 管一套框架目录：
    core/CORE.md          核心（≤1000 字，模板变量 {{X}} 由本机配置填）
    packs/*.md            场景包（用到再读，经 mar read 自动填变量）
    roles/                角色卡说明与模板（卡片正本留在各家原处，由配置登记）
    index/index.json      总索引（版本号、包、目录扫描规则、改写规则）
    index/changelog.json  每个版本改了什么（新增/作废/替换＋顶替关系）
    index/releases/vN/    每个版本的切片快照（算差异用）
    local/                本机专属（gitignore）：hosts.json、python.txt、state/、catalog/
"""
from __future__ import annotations

import ast
import contextlib
import difflib
import hashlib
import io
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

_PROC_LOCKS_GUARD = threading.Lock()
_PROC_LOCKS: dict[str, threading.RLock] = {}


def _get_proc_lock(key: str) -> threading.RLock:
    with _PROC_LOCKS_GUARD:
        lk = _PROC_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _PROC_LOCKS[key] = lk
        return lk

BEGIN_RE = re.compile(r"<!-- MAR-CORE:BEGIN[^>]*-->")
END = "<!-- MAR-CORE:END -->"
CARD_BEGIN_RE = re.compile(r"<!-- MAR-CARD:BEGIN[^>]*-->")
CARD_END = "<!-- MAR-CARD:END -->"
PROT_BEGIN_RE = re.compile(r"<!-- PROTECTED:BEGIN[^>]*-->")
PROT_END = "<!-- PROTECTED:END -->"
SECTION_RE = re.compile(r"^【([^】]+)】", re.M)
HEADING_RE = re.compile(r"^##\s+(.+)$", re.M)
VAR_RE = re.compile(r"\{\{([A-Z_]+)\}\}")
CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")

EXIT_OK, EXIT_ARGS, EXIT_FUTURE, EXIT_STALE, EXIT_REFUSED = 0, 2, 3, 10, 20


class MarError(Exception):
    """可预期的拒绝（带退出码），不是程序崩。"""

    def __init__(self, msg, code=EXIT_REFUSED):
        super().__init__(msg)
        self.code = code


def now():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def read_text(p) -> str:
    with io.open(p, encoding="utf-8-sig") as f:
        return f.read()


def _realpath_safe(p: Path) -> str:
    resolved = os.path.abspath(str(p))
    if os.path.exists(resolved):
        return os.path.realpath(resolved)
    missing: list[str] = []
    cur = resolved
    while True:
        parent = os.path.dirname(cur)
        missing.insert(0, os.path.basename(cur))
        if parent == cur:
            return resolved
        if os.path.exists(parent):
            return os.path.join(os.path.realpath(parent), *missing)
        cur = parent


def _norm_cmp_path(p: str) -> str:
    s = os.path.normpath(p)
    return s.lower() if os.name == "nt" else s


def _is_inside_root(real_root: str, real_target: str) -> bool:
    a = _norm_cmp_path(real_root)
    b = _norm_cmp_path(real_target)
    try:
        rel = os.path.relpath(b, a)
    except ValueError:
        return False
    return rel == "." or (not rel.startswith("..") and not os.path.isabs(rel))


def _is_symlink_or_reparse_point(cur: Path) -> bool:
    """用 lstat 同时检测符号链接与 Windows 重解析点/目录联接（Python 3.10+ 通用）。"""
    if cur.parent == cur:
        return False
    try:
        st = os.lstat(cur)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(getattr(st, "st_file_attributes", 0) & reparse_flag)


def _assert_no_symlink_in_path(p: Path) -> None:
    """拒绝目标本身或其任意已存在祖先为符号链接/Windows 目录联接（重解析点），确保校验与落盘操作同一目录项。"""
    abs_p = Path(os.path.abspath(str(p)))
    cur = abs_p
    while True:
        if _is_symlink_or_reparse_point(cur):
            raise MarError("MCP 写权限护栏拒绝操作符号链接或重解析点路径：%s" % cur)
        parent = cur.parent
        if parent == cur:
            break
        cur = parent


def _assert_write_authorized(p: Path, *, is_delete: bool = False, is_snapshot: bool = False) -> Path:
    """当由 MCP 注入 MAR_WRITE_GUARD_JSON 时，按固定授权值在底层写/删/建锁前强制校验真实目录项并返回同一落点。"""
    target_path = Path(p)
    raw = os.environ.get("MAR_WRITE_GUARD_JSON")
    if raw is None or not raw.strip():
        return target_path
    try:
        guard = json.loads(raw)
    except Exception as exc:
        raise MarError("MAR 写权限护栏配置损坏，拒绝执行：%s" % exc)
    if not isinstance(guard, dict):
        raise MarError("MAR 写权限护栏配置格式非法，拒绝执行")

    _assert_no_symlink_in_path(target_path)
    real_target = _realpath_safe(target_path)
    cmp_target = _norm_cmp_path(real_target)
    op = "删除" if is_delete else "写入"

    # 1. 固定 Node 预检传入的 roots 策略（绝不再对授权值做文件系统重解析）
    roots = guard.get("roots") or []
    allow_all = bool(guard.get("allow_all_local_drives"))
    norm_roots = []
    for r in roots:
        if isinstance(r, dict) and r.get("real"):
            rr = os.path.normpath(str(r["real"]))
            norm_roots.append({"real": rr, "mode": "ro" if r.get("mode") == "ro" else "rw"})
    norm_roots.sort(key=lambda item: len(_norm_cmp_path(item["real"])), reverse=True)
    matched = next((r for r in norm_roots if _is_inside_root(r["real"], real_target)), None)
    if matched is not None:
        if matched["mode"] != "rw":
            raise MarError("MCP 写权限护栏拒绝%s只读受控路径：%s" % (op, real_target))
    elif not allow_all:
        raise MarError("MCP 写权限护栏拒绝%s未授权路径：%s" % (op, real_target))

    # 2. 固定预检批准清单：删除与普通写仅认 approved_files；approved_dirs 仅限快照创建（直接子文件）
    approved_files = {_norm_cmp_path(os.path.normpath(str(f))) for f in (guard.get("approved_files") or []) if f}
    if cmp_target in approved_files:
        return Path(real_target)
    if is_snapshot and not is_delete:
        approved_dirs = {_norm_cmp_path(os.path.normpath(str(d))) for d in (guard.get("approved_dirs") or []) if d}
        parent_cmp = _norm_cmp_path(os.path.dirname(real_target))
        if parent_cmp in approved_dirs:
            return Path(real_target)
    raise MarError("MCP 写/删计划已漂移（目标未在预检批准清单内），拒绝%s：%s" % (op, real_target))


_WRITE_GUARD_TLS = threading.local()


@contextlib.contextmanager
def _snapshot_write_scope():
    prev = getattr(_WRITE_GUARD_TLS, "is_snapshot", False)
    _WRITE_GUARD_TLS.is_snapshot = True
    try:
        yield
    finally:
        _WRITE_GUARD_TLS.is_snapshot = prev


def write_text(p, text: str):
    """UTF-8 无 BOM + LF；唯一临时文件 + fsync + 原子替换；写完自读比对。"""
    p = _assert_write_authorized(Path(p), is_snapshot=bool(getattr(_WRITE_GUARD_TLS, "is_snapshot", False)))
    bad = [i for i, ch in enumerate(text) if (ord(ch) < 32 and ch not in "\t\n\r") or ch == "\ufffd"]
    if bad:
        raise MarError("拒写：含控制字符或替换符（第 %d 个字符起）" % bad[0])
    text = text.replace("\r\n", "\n")
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=p.name + ".", suffix=".mar-tmp", dir=str(p.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise
    if read_text(p) != text:
        raise MarError("写后自读不一致：%s" % p)


def load_json(p, default=None):
    p = Path(p)
    if not p.exists():
        return default
    return json.loads(read_text(p))


def dump_json(p, data):
    write_text(p, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def split_sections(text: str, mode: str) -> dict:
    """把一份文本切成 {键: 内容}。core 按【标题】切，pack 按 ## 标题切。"""
    rx = SECTION_RE if mode == "core" else HEADING_RE
    hits = list(rx.finditer(text))
    out = {}
    if not hits:
        if text.strip():
            out["(全文)"] = text.strip()
        return out
    head = text[:hits[0].start()].strip()
    if head:
        out["(开头)"] = head
    for i, m in enumerate(hits):
        end = hits[i + 1].start() if i + 1 < len(hits) else len(text)
        out[m.group(1).strip()] = text[m.start():end].strip()
    return out


def check_marker_pairs(text: str, begin_re: re.Pattern, end_str: str, label: str) -> list[tuple[int, int]]:
    """严格检查成对标记：不允许嵌套、不允许先 END 后 BEGIN、不允许未闭合。"""
    tokens = []
    for m in begin_re.finditer(text):
        tokens.append((m.start(), m.end(), "B"))
    pos = 0
    while True:
        j = text.find(end_str, pos)
        if j == -1:
            break
        tokens.append((j, j + len(end_str), "E"))
        pos = j + len(end_str)
    tokens.sort(key=lambda t: t[0])
    pairs = []
    open_start = None
    for s, e, kind in tokens:
        if kind == "B":
            if open_start is not None:
                raise MarError("%s 标记发生嵌套（第 %d 字符处）" % (label, s))
            open_start = s
        else:
            if open_start is None:
                raise MarError("%s 标记错配：出现多余的结束标记（第 %d 字符处）" % (label, s))
            pairs.append((open_start, e))
            open_start = None
    if open_start is not None:
        raise MarError("%s 标记未闭合（第 %d 字符处）" % (label, open_start))
    return pairs


def protected_blocks(text: str) -> list[str]:
    pairs = check_marker_pairs(text, PROT_BEGIN_RE, PROT_END, "PROTECTED")
    return [text[s:e] for s, e in pairs]


def has_symlink_in_path(path: Path) -> bool:
    """检查路径本身或已存在的祖先目录是否包含符号链接或 Windows 目录联接（Reparse Point）。"""
    cur = Path(os.path.abspath(str(path)))
    checked = set()
    while str(cur) not in checked:
        checked.add(str(cur))
        if _is_symlink_or_reparse_point(cur):
            return True
        if cur.parent == cur:
            break
        cur = cur.parent
    return False


def _acquire_file_lock(fd: int) -> bool:
    """跨进程非阻塞内核文件锁（Windows msvcrt / POSIX fcntl）。进程崩溃由内核自动释放，无删锁竞态。"""
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    else:
        import fcntl
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False


def _release_file_lock(fd: int):
    if os.name == "nt":
        import msvcrt
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    else:
        import fcntl
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass


def _split_rule_tokens(s: str) -> list[str]:
    """严格按 Windows CommandLineToArgvW / subprocess.list2cmdline 规则分词：
    - 仅双引号 `"` 为定界符，单引号 `'` 一律按普通字符处理（如 O'Brien）；
    - 仅 ASCII 空格 `' '` 与制表符 `'\\t'` 为参数分隔符（不拆不换行空格 \\u00a0 等非 ASCII 空白）；
    - 仅在 `"` 前按 2n / 2n+1 解析反斜杠转义，普通路径反斜杠 100% 原样保留。
    """
    tokens, buf, in_dquote, has_tok = [], [], False, False
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if ch == "\\":
            bs = 0
            while i < n and s[i] == "\\":
                bs += 1
                i += 1
            if i < n and s[i] == '"':
                buf.append("\\" * (bs // 2))
                if bs % 2 == 1:
                    buf.append('"')
                else:
                    in_dquote = not in_dquote
                has_tok = True
                i += 1
            else:
                buf.append("\\" * bs)
                has_tok = True
            continue
        if ch == '"':
            in_dquote = not in_dquote
            has_tok = True
            i += 1
            continue
        if ch in (" ", "\t") and not in_dquote:
            if has_tok:
                tokens.append("".join(buf))
                buf, has_tok = [], False
            i += 1
            continue
        buf.append(ch)
        has_tok = True
        i += 1
    if has_tok:
        tokens.append("".join(buf))
    return tokens


def _format_cmd_tokens(tokens: list[str]) -> str:
    """用标准库 subprocess.list2cmdline 格式化命令串，与 Windows argv 100% 往返一致。"""
    return subprocess.list2cmdline(tokens)


def replace_args_boundary(args: list[str], src: str, dst: str) -> tuple[list[str], bool]:
    """在参数列表层面做精确替换：支持多 token 序列、一对多参数展开（--legacy → --mode compat）与路径前缀。"""
    if not src:
        return list(args), False
    src_toks = _split_rule_tokens(src)
    dst_toks = _split_rule_tokens(dst)
    if not src_toks:
        return list(args), False
    # 情况 1：多 token 序列（如 '--label "two words"'）
    if len(src_toks) > 1:
        out, changed, i, n = [], False, 0, len(src_toks)
        while i < len(args):
            if args[i:i + n] == src_toks:
                out.extend(dst_toks)
                changed = True
                i += n
            else:
                out.append(args[i])
                i += 1
        return out, changed
    # 单 token 规则
    st = src_toks[0]
    out, changed = [], False
    # 情况 2：路径前缀（以 \ 或 / 结尾），匹配参数开头或 --flag= 前缀（目标必须是单路径前缀）
    if st.endswith(("\\", "/")):
        if len(dst_toks) != 1:
            raise MarError("路径前缀改写规则目标必须是单个路径：%s → %s" % (src, dst), EXIT_ARGS)
        dt = dst_toks[0]
        for a in args:
            if a.startswith(st):
                out.append(dt + a[len(st):])
                changed = True
            elif "=" in a:
                k, v = a.split("=", 1)
                if v.startswith(st):
                    out.append(k + "=" + dt + v[len(st):])
                    changed = True
                else:
                    out.append(a)
            else:
                out.append(a)
        return out, changed
    # 情况 3：单个独立参数 token（精确相等时支持一对多展开 dst_toks；--flag=st 时需单值目标）
    for a in args:
        if a == st:
            out.extend(dst_toks)
            changed = True
        elif "=" in a and "=" not in st:
            k, v = a.split("=", 1)
            if v == st:
                if len(dst_toks) != 1:
                    raise MarError("参数值改写规则目标必须是单个值：%s → %s" % (src, dst), EXIT_ARGS)
                out.append(k + "=" + dst_toks[0])
                changed = True
            else:
                out.append(a)
        else:
            out.append(a)
    return out, changed


def replace_token_boundary(call: str, src: str, dst: str) -> tuple[str, bool]:
    """按参数/路径边界替换：只替换独立参数或参数开头的路径前缀，不误伤长字符串中间。"""
    if not src or src not in call:
        return call, False
    # 情况 1：src 本身包含空格（例如 "old_cmd --legacy"），要求前后是空白或引号或行首尾
    if " " in src:
        pat = re.compile(r'(^|[\s"\'])' + re.escape(src) + r'(?=$|[\s"\'])')
        new_call, n = pat.subn(lambda m: m.group(1) + dst, call)
        return new_call, n > 0
    # 情况 2：路径前缀（以 \ 或 / 结尾），要求前面是行首/空白/引号/=
    if src.endswith(("\\", "/")):
        pat = re.compile(r'(^|[\s"\'=])' + re.escape(src))
        new_call, n = pat.subn(lambda m: m.group(1) + dst, call)
        return new_call, n > 0
    # 情况 3：单个命令/参数 token，要求前后都是边界
    pat = re.compile(r'(^|[\s"\'=])' + re.escape(src) + r'(?=$|[\s"\'=])')
    new_call, n = pat.subn(lambda m: m.group(1) + dst, call)
    return new_call, n > 0


def query_terms(query: str) -> tuple[list[str], list[str]]:
    """拆出显式关键词 + 长中文问句的 2 字滑窗词（用于自然语言提问命中）。"""
    raw = [w for w in re.split(r"[\s,，、。？！?!:：;；/]+", query.strip()) if w]
    bigrams = []
    for w in raw:
        for run in CJK_RUN_RE.findall(w):
            if len(run) >= 3:
                for i in range(len(run) - 1):
                    bg = run[i:i + 2]
                    if bg not in bigrams and bg not in raw:
                        bigrams.append(bg)
    return raw, bigrams


class Mar:
    def __init__(self, root, hosts=None):
        self.root = Path(root).resolve()
        self.index_path = self.root / "index" / "index.json"
        self.index = load_json(self.index_path)
        if self.index is None:
            raise MarError("找不到总索引：%s" % self.index_path, EXIT_ARGS)
        hp = Path(hosts) if hosts else self._default_hosts()
        self.hosts_path = hp
        self.hosts = load_json(hp)
        if self.hosts is None:
            raise MarError("找不到本机配置：%s（可运行 tools/init_demo.py 生成演示配置）" % hp, EXIT_ARGS)
        self.state_dir = self.p(self.hosts.get("state_dir", "local/state"))
        self.snap_dir = self.state_dir / "snapshots"
        self.journal_path = self.state_dir / "journal.jsonl"
        self.agents_state_path = self.state_dir / "agents.json"
        self.lock_path = self.state_dir / ".mar.lock"

    def _reload_index(self):
        idx = load_json(self.index_path)
        if idx is not None:
            self.index = idx

    # ---------- 跨进程排他锁（内核字节范围锁，无需锁前写文件＋PermissionError 纳入重试＋入锁重载 index） ----------
    @contextlib.contextmanager
    def _lock(self, timeout=10.0):
        verified_lock = _assert_write_authorized(self.lock_path)
        verified_lock.parent.mkdir(parents=True, exist_ok=True)
        plock = _get_proc_lock(str(verified_lock.resolve()))
        deadline = time.monotonic() + timeout
        if not plock.acquire(timeout=timeout):
            raise MarError("等待进程内写锁超时（%s）" % verified_lock)
        fd = None
        locked = False
        try:
            while True:
                try:
                    if fd is None:
                        fd = os.open(str(verified_lock), os.O_CREAT | os.O_RDWR)
                    if _acquire_file_lock(fd):
                        locked = True
                        break
                except PermissionError:
                    pass
                if time.monotonic() >= deadline:
                    raise MarError("等待跨进程写锁超时（%s），请稍后重试" % self.lock_path)
                time.sleep(0.05)
            self._reload_index()
            yield
        finally:
            if fd is not None:
                if locked:
                    _release_file_lock(fd)
                try:
                    os.close(fd)
                except OSError:
                    pass
            plock.release()

    # ---------- 基础 ----------
    def _default_hosts(self):
        env = os.environ.get("MAR_HOSTS")
        if env:
            return Path(env)
        local = self.root / "local" / "hosts.json"
        return local if local.exists() else self.root / "config" / "hosts.example.json"

    def p(self, rel) -> Path:
        """配置里的路径：绝对就用绝对，相对就相对框架根。先填变量。"""
        rel = self.fill(str(rel))
        q = Path(rel)
        return q if q.is_absolute() else (self.root / q)

    @property
    def version(self) -> int:
        return int(self.index["version"])

    def vars(self) -> dict:
        launcher = "python" if os.name == "nt" else "python3"
        v = {"RUN": f"{launcher} tools/mar.py", "MAR_HOME": str(self.root)}
        v.update(self.hosts.get("vars", {}))
        return v

    def fill(self, text: str) -> str:
        v = self.vars()
        return VAR_RE.sub(lambda m: v.get(m.group(1), m.group(0)), text)

    def agents(self) -> dict:
        return self.hosts.get("agents", {})

    def agent(self, name) -> dict:
        a = self.agents().get(name)
        if a is None:
            raise MarError("不认识这个 AI：%s（已登记：%s）" % (name, "、".join(self.agents()) or "无"), EXIT_ARGS)
        return a

    # ---------- 渲染与读包 ----------
    def core_text(self) -> str:
        return read_text(self.root / self.index["core"]).strip()

    def pack_files(self) -> dict:
        return {pk["id"]: self.root / pk["file"] for pk in self.index.get("packs", [])}

    def read_pack(self, pack_key: str) -> str:
        """按 id 或中文名读场景包，并把 {{RUN}} 等模板变量全部替换成当前本机值。"""
        for pk in self.index.get("packs", []):
            if pack_key in (pk["id"], pk["title"], Path(pk["file"]).stem):
                fp = self.root / pk["file"]
                if not fp.exists():
                    raise MarError("场景包文件缺失：%s" % fp)
                return self.fill(read_text(fp))
        avail = "、".join("%s(%s)" % (pk["id"], pk["title"]) for pk in self.index.get("packs", []))
        raise MarError("找不到场景包：%s（可选：%s）" % (pack_key, avail), EXIT_ARGS)

    def render(self, agent_name) -> str:
        a = self.agent(agent_name)
        parts = ["【核心规矩 v%d｜每轮都用的只有这些，其余用到再读】" % self.version]
        card = a.get("card")
        if card and a.get("include_card", False):
            cp = self.p(card)
            if not cp.exists():
                raise MarError("%s 的角色卡不在：%s" % (agent_name, cp))
            parts.append(read_text(cp).strip())
        parts.append(self.fill(self.core_text()))
        rendered = "\n\n".join(parts)
        unfilled = sorted(set(VAR_RE.findall(rendered)))
        if unfilled:
            raise MarError("本机配置缺变量：%s" % "、".join(unfilled), EXIT_ARGS)
        return rendered

    def block(self, agent_name) -> str:
        a = self.agent(agent_name)
        body = self.render(agent_name)
        tag = ("v=%d agent=%s" % (self.version, agent_name)) if a.get("include_card") else ("v=%d" % self.version)
        return "<!-- MAR-CORE:BEGIN %s -->\n%s\n%s" % (tag, body, END)

    # ---------- 快照与日志（回滚的底子，需在 _lock 内调用写操作） ----------
    def snapshot_text(self, text: str) -> str:
        h = sha1(text)
        dst = self.snap_dir / h
        if not dst.exists():
            with _snapshot_write_scope():
                write_text(dst, text)
        return h

    def snapshot(self, path: Path) -> str | None:
        if not path.exists():
            return None
        return self.snapshot_text(read_text(path))

    def _next_journal_id(self) -> str:
        rows = self.journal_rows()
        max_n = 0
        for r in rows:
            m = re.match(r"^J(\d+)$", str(r.get("id", "")))
            if m:
                max_n = max(max_n, int(m.group(1)))
        return "J%04d" % (max_n + 1)

    def _append_journal(self, entry: dict) -> dict:
        verified_journal = _assert_write_authorized(self.journal_path)
        verified_journal.parent.mkdir(parents=True, exist_ok=True)
        entry = dict(entry)
        entry.setdefault("id", self._next_journal_id())
        entry.setdefault("ts", now())
        with io.open(verified_journal, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return entry

    def journal(self, entry: dict) -> dict:
        with self._lock():
            return self._append_journal(entry)

    def journal_rows(self) -> list:
        if not self.journal_path.exists():
            return []
        return [json.loads(l) for l in read_text(self.journal_path).splitlines() if l.strip()]

    def _assert_no_symlink(self, path: Path):
        if has_symlink_in_path(path):
            raise MarError("拒写：路径或其父目录含符号链接，防止越界写入：%s" % path)

    def _reconcile_pending_unlocked(self, path: Path, author="mar"):
        """在持锁的前提下终结同一目标上所有未终结的写记录（含新版 prepared 与旧版无 status 遗留记录）。
        只有最新一条且其后无任何更新写/提交记录、且磁盘真实摘要等于 after 时才补记 committed；其余一律记 aborted。
        """
        WRITE_ACTIONS = ("patch", "sync", "sync-create", "rollback")
        target_str = str(path.resolve())
        rows = self.journal_rows()
        done_refs = {r.get("ref") for r in rows if r.get("action") in ("committed", "aborted") and r.get("ref")}
        same_target = []
        for idx, r in enumerate(rows):
            rt = r.get("target")
            if not rt or rt == "-":
                continue
            try:
                if str(Path(rt).resolve()) == target_str:
                    same_target.append((idx, r))
            except OSError:
                continue
        cur_sha = sha1(read_text(path)) if path.exists() else None
        for pos, (idx, r) in enumerate(same_target):
            if r.get("action") not in WRITE_ACTIONS or r.get("id") in done_refs:
                continue
            has_later_write_or_commit = any(
                lr.get("action") in WRITE_ACTIONS or lr.get("action") == "committed"
                for _, lr in same_target[pos + 1:]
            )
            if (not has_later_write_or_commit) and cur_sha is not None and cur_sha == r.get("after"):
                self._append_journal({
                    "action": "committed", "author": author, "target": str(path),
                    "ref": r["id"], "reason": "锁内恢复：最新记录且磁盘真实摘要与 after 一致，补记确认",
                })
            else:
                self._append_journal({
                    "action": "aborted", "author": author, "target": str(path),
                    "ref": r["id"], "reason": "锁内恢复：未获提交确认的遗留记录（含旧格式），标记中止",
                })
            done_refs.add(r["id"])

    def _write_tracked_unlocked(
        self,
        path: Path,
        new: str,
        author: str,
        action: str,
        reason: str,
        expected_before: str | None = None,
    ) -> dict:
        """两阶段提交 WAL：先终结同目标遗留 prepared → 落快照 → 记 prepared → 原子替换 → 按真实落盘结果记 committed/aborted。"""
        self._assert_no_symlink(path)
        self._reconcile_pending_unlocked(path, author=author)
        before_text = read_text(path) if path.exists() else None
        before = sha1(before_text) if before_text is not None else None
        if expected_before is not None and before != expected_before:
            raise MarError("并发冲突：目标文件在写入前已被别人改过，请重新读取后再操作（%s）" % path)
        if before_text is not None:
            self.snapshot_text(before_text)
        new_norm = new.replace("\r\n", "\n")
        after = self.snapshot_text(new_norm)
        entry = self._append_journal({
            "action": action,
            "status": "prepared",
            "author": author,
            "target": str(path),
            "before": before,
            "after": after,
            "reason": reason,
        })
        try:
            write_text(path, new_norm)
        except BaseException as exc:
            # 替换后若被中断，先核对真实磁盘状态：已落盘则记 committed，未落盘才记 aborted
            try:
                cur_sha = sha1(read_text(path)) if path.exists() else None
                if cur_sha == after:
                    self._append_journal({
                        "action": "committed", "author": author, "target": str(path),
                        "ref": entry["id"], "reason": "替换后收到中断，核对磁盘已生效，补记确认：%s" % exc,
                    })
                else:
                    self._append_journal({
                        "action": "aborted", "author": author, "target": str(path),
                        "ref": entry["id"], "reason": "替换目标未完成：%s" % exc,
                    })
            except Exception:
                pass
            raise
        self._append_journal({
            "action": "committed",
            "author": author,
            "target": str(path),
            "ref": entry["id"],
            "reason": "目标替换已确认生效",
        })
        return entry

    def card_block(self, agent_name) -> str | None:
        a = self.agent(agent_name)
        card = a.get("card")
        if not card:
            return None
        cp = self.p(card)
        if not cp.exists():
            raise MarError("%s 的角色卡不在：%s" % (agent_name, cp))
        body = self.fill(read_text(cp).strip())
        return "<!-- MAR-CARD:BEGIN agent=%s -->\n%s\n%s" % (agent_name, body, CARD_END)

    def _sync_block_to_file_unlocked(self, tp: Path, blk: str, begin_re, end_str: str, label: str,
                                     agent_name: str, write: bool, author: str) -> dict:
        if not tp.exists():
            if not write:
                return {"agent": agent_name, "target": str(tp), "status": "drift", "block": label}
            self._write_tracked_unlocked(
                tp, "# 注入文件（框架管理的块在下面，块内勿手改）\n\n" + blk + "\n",
                author, "sync-create", "首次生成 %s" % label,
            )
            return {"agent": agent_name, "target": str(tp), "status": "fixed", "block": label}
        txt = read_text(tp)
        pairs = check_marker_pairs(txt, begin_re, end_str, label)
        if len(pairs) > 1:
            raise MarError("注入文件里出现多个 %s 块，请人工清理：%s" % (label, tp))
        if len(pairs) == 1:
            s, e = pairs[0]
            if txt[s:e] == blk:
                return {"agent": agent_name, "target": str(tp), "status": "ok", "block": label}
            new = txt[:s] + blk + txt[e:]
        else:
            new = txt.rstrip("\n") + "\n\n" + blk + "\n"
        if write:
            self._write_tracked_unlocked(
                tp, new, author, "sync", "%s 对齐到 v%d" % (label, self.version),
                expected_before=sha1(txt),
            )
            return {"agent": agent_name, "target": str(tp), "status": "fixed", "block": label}
        return {"agent": agent_name, "target": str(tp), "status": "drift", "block": label}

    # ---------- 同步 ----------
    def _sync_one_unlocked(self, agent_name, write: bool, author="mar") -> list:
        a = self.agent(agent_name)
        blk = self.block(agent_name)
        out = []
        for t in a.get("targets", []):
            out.append(self._sync_block_to_file_unlocked(
                self.p(t), blk, BEGIN_RE, END, "MAR-CORE", agent_name, write, author,
            ))
        # 独立的 card_target 可将角色卡同步到单独的 MAR-CARD 块。
        ct = a.get("card_target")
        if ct:
            cblk = self.card_block(agent_name)
            if cblk:
                out.append(self._sync_block_to_file_unlocked(
                    self.p(ct), cblk, CARD_BEGIN_RE, CARD_END, "MAR-CARD", agent_name, write, author,
                ))
        return out

    def sync_one(self, agent_name, write: bool, author="mar") -> list:
        if not write:
            return self._sync_one_unlocked(agent_name, False, author)
        with self._lock():
            return self._sync_one_unlocked(agent_name, True, author)

    def sync(self, write=False, only=None) -> list:
        if not write:
            res = []
            for name in self.agents():
                if only and name != only:
                    continue
                res.extend(self._sync_one_unlocked(name, False))
            return res
        with self._lock():
            res = []
            for name in self.agents():
                if only and name != only:
                    continue
                res.extend(self._sync_one_unlocked(name, True))
            return res

    # ---------- 版本：切片、差异、发版 ----------
    def slices(self) -> dict:
        out = {}
        for k, v in split_sections(self.core_text(), "core").items():
            out["core/" + k] = v
        for pid, fp in self.pack_files().items():
            if fp.exists():
                for k, v in split_sections(read_text(fp), "pack").items():
                    out["pack:%s/%s" % (pid, k)] = v
        return out

    def release_dir(self, v) -> Path:
        return self.root / "index" / "releases" / ("v%d" % v)

    def release_slices(self, v) -> dict | None:
        p = self.release_dir(v) / "slices.json"
        if not p.exists():
            return None
        try:
            data = json.loads(read_text(p))
        except Exception as exc:
            raise MarError("发布快照 JSON 损坏（%s）：%s" % (p, exc))
        if not isinstance(data, dict):
            raise MarError("发布快照格式损坏（应为 JSON 对象）：%s" % p)
        return data

    def changelog(self) -> list:
        return load_json(self.root / "index" / "changelog.json", []) or []

    def diff_slices(self, old: dict, new: dict, old_v: int) -> list:
        changes = []
        for k in new:
            if k not in old:
                changes.append({"op": "add", "key": k, "new": new[k], "auto_ok": False})
            elif old[k] != new[k]:
                changes.append({"op": "replace", "key": k, "old": old[k], "new": new[k],
                                "supersedes": "%s@v%d" % (k, old_v), "auto_ok": False})
        for k in old:
            if k not in new:
                changes.append({"op": "remove", "key": k, "old": old[k],
                                "supersedes": "%s@v%d" % (k, old_v), "auto_ok": False})
        return changes

    def bump(self, author: str, note: str, push=True) -> dict:
        with self._lock():
            cur = self.version
            old = self.release_slices(cur)
            new = self.slices()
            changes = self.diff_slices(old or {}, new, cur)
            nv = cur + 1 if old is not None else cur
            rewrites = [r for r in self.index.get("rewrites", []) if int(r.get("since", 0)) == nv]
            if not changes and not rewrites and old is not None:
                return {"bumped": False, "version": cur, "changes": []}
            entry = {"version": nv, "ts": now(), "author": author, "note": note,
                     "changes": changes, "rewrites": rewrites}
            # 入锁选版后先全量核验最终落盘计划，任一未获批准/只读则整笔零写入中止
            target_slices = self.release_dir(nv) / "slices.json"
            target_changelog = self.root / "index" / "changelog.json"
            for planned in (target_slices, target_changelog, self.index_path):
                _assert_write_authorized(planned)
            dump_json(target_slices, new)
            log = [e for e in self.changelog() if e["version"] != nv]
            log.append(entry)
            dump_json(target_changelog, log)
            self.index["version"] = nv
            dump_json(self.index_path, self.index)
            result = {"bumped": nv != cur, "version": nv, "changes": changes}
            if push:
                sync_res = []
                for name in self.agents():
                    sync_res.extend(self._sync_one_unlocked(name, True))
                result["sync"] = sync_res
                result["pushed"] = self._push_unlocked(cur, nv)
            return result

    def delta(self, seen: int, upto: int | None = None) -> dict:
        """按已发布快照直接算净差（改后改回自动抵消），并严格校验 seen..upto 版本连续无缺口。"""
        upto = self.version if upto is None else upto
        if seen == upto:
            return {"from": seen, "to": upto, "notes": [], "changes": [], "rewrites": []}
        if seen > upto:
            raise MarError("seen(v%d) 大于 upto(v%d)" % (seen, upto), EXIT_FUTURE)
        old_s = self.release_slices(seen)
        new_s = self.release_slices(upto)
        if old_s is None or new_s is None:
            raise MarError("缺少发布快照（v%d 或 v%d），拒绝按残缺历史放行" % (seen, upto))
        by_v = {int(e["version"]): e for e in self.changelog()}
        notes, rewrites = [], []
        for v in range(seen + 1, upto + 1):
            if v not in by_v:
                raise MarError("版本记录断档：缺少 v%d 的变更记录，拒绝静默放行" % v)
            e = by_v[v]
            notes.append("v%d：%s" % (v, e.get("note", "")))
            rewrites.extend(e.get("rewrites", []))
        changes = self.diff_slices(old_s, new_s, seen)
        return {"from": seen, "to": upto, "notes": notes, "changes": changes, "rewrites": rewrites}

    def delta_text(self, d: dict) -> str:
        lines = ["规矩从 v%d 更新到 v%d，下面是你需要换掉的部分：" % (d["from"], d["to"])]
        name = {"add": "新增", "remove": "作废", "replace": "替换"}
        for c in d["changes"]:
            lines.append("")
            tag = name[c["op"]]
            sup = "（顶替 %s）" % c["supersedes"] if c.get("supersedes") else ""
            lines.append("■ %s %s%s" % (tag, c["key"], sup))
            if c["op"] == "remove":
                lines.append("  旧的这条不再有效，忘掉它。")
            else:
                lines.append(self.fill(c["new"]))
        for r in d["rewrites"]:
            lines.append("")
            lines.append("■ 改写 %s → %s（工具会自动替你改调用）" % (self.fill(r["from"]), self.fill(r["to"])))
        return "\n".join(lines)

    def _push_unlocked(self, old_v: int, new_v: int) -> list:
        if old_v == new_v:
            return []
        out = []
        st = self.agents_state()
        for name, a in self.agents().items():
            seen = st.get(name, {}).get("seen", old_v)
            if seen is None:
                seen = old_v
            if seen >= new_v or not a.get("inbox"):
                continue
            ib = self.p(a["inbox"])
            txt = read_text(ib) if ib.exists() else ""
            note = "\n## %s 规矩更新 v%d→v%d\n\n%s\n" % (now(), seen, new_v, self.delta_text(self.delta(seen, new_v)))
            write_text(ib, txt + note)
            out.append({"agent": name, "inbox": str(ib)})
        return out

    # ---------- 握手与修正 ----------
    def agents_state(self) -> dict:
        return load_json(self.agents_state_path, {}) or {}

    def save_agents_state(self, st):
        dump_json(self.agents_state_path, st)

    def correct_call(self, call: str, seen: int) -> tuple[str, list]:
        """文字调用预览：与真实参数改写共用同一套分词与边界匹配逻辑，限定 seen < since <= current。"""
        toks = _split_rule_tokens(call)
        fixed_toks, applied = self.correct_args(toks, seen)
        if not applied:
            return call, []
        return _format_cmd_tokens(fixed_toks), applied

    def check(
        self,
        agent_name: str,
        seen: int,
        call: str | None = None,
        call_args: list[str] | None = None,
        fix_source=True,
    ) -> dict:
        self.agent(agent_name)
        with self._lock():
            cur = self.version
            st = self.agents_state()
            rec = st.setdefault(agent_name, {"seen": None, "stale_streak": 0})
            res = {"agent": agent_name, "seen": seen, "current": cur}
            if seen > cur:
                res.update(status="future", exit=EXIT_FUTURE,
                           message="你报的 v%d 比现行 v%d 还新，可能读的是别处的副本。请重读注入文件顶上的版本号。" % (seen, cur))
                return res
            if seen == cur:
                rec.update(seen=cur, stale_streak=0, last_check=now())
                if call_args is not None:
                    fixed_args, applied = self.correct_args(call_args, seen)
                    res["args"] = fixed_args
                    if applied:
                        res["args_original"], res["call_rewrites"] = list(call_args), applied
                if call is not None:
                    fixed, applied = self.correct_call(call, seen)
                    res["call"] = fixed
                    if applied and "call_rewrites" not in res:
                        res["call_original"], res["call_rewrites"] = call, applied
                elif call_args is None:
                    res["call"] = None
                self.save_agents_state(st)
                res.update(status="ok", exit=EXIT_OK)
                return res
            # 旧了：校验连续快照并计算净差（断档会直接抛 MarError 拒绝放行）
            d = self.delta(seen, cur)
            res["delta"] = d
            res["delta_text"] = self.delta_text(d)
            res["source_fix"] = self._sync_one_unlocked(agent_name, write=True) if fix_source else []
            if call_args is not None:
                fixed_args, applied = self.correct_args(call_args, seen)
                res["args"], res["args_original"], res["call_rewrites"] = fixed_args, list(call_args), applied
            if call is not None:
                fixed, applied = self.correct_call(call, seen)
                res["call"], res["call_original"] = fixed, call
                if "call_rewrites" not in res:
                    res["call_rewrites"] = applied
            rule_changes = [c for c in d["changes"] if not c.get("auto_ok")]
            rec["stale_streak"] = int(rec.get("stale_streak", 0)) + 1
            rec["last_check"] = now()
            if rec["stale_streak"] >= 3:
                res["root_cause_hint"] = ("%s 已连续 %d 次带旧版本来，注入文件可能没被平台读到："
                                          "检查 hosts.json 里它的 targets 是否就是平台真正读取的文件。"
                                          % (agent_name, rec["stale_streak"]))
            if not rule_changes:
                rec.update(seen=cur, stale_streak=0)
                res.update(status="corrected", exit=EXIT_OK,
                           message="版本旧了，但只涉及路径/参数改名（或改动已撤回），已自动对齐并登记到 v%d。" % cur)
            else:
                res.update(status="stale", exit=EXIT_STALE,
                           message="版本旧了（v%d→v%d），有 %d 条规则变化需要你读一遍。注入文件已更新；读完差异后跑 ack 再重试。"
                                   % (seen, cur, len(rule_changes)))
                a = self.agent(agent_name)
                if a.get("inbox"):
                    ib = self.p(a["inbox"])
                    txt = read_text(ib) if ib.exists() else ""
                    write_text(ib, txt + "\n## %s 握手发现旧版 v%d\n\n%s\n" % (now(), seen, res["delta_text"]))
            self.save_agents_state(st)
            self._append_journal({"action": "check", "author": agent_name, "target": "-", "seen": seen,
                                  "current": cur, "status": res["status"]})
            return res

    def ack(self, agent_name: str, version: int) -> dict:
        self.agent(agent_name)
        with self._lock():
            if version != self.version:
                raise MarError("只能登记现行版本 v%d（你给的是 v%d）" % (self.version, version), EXIT_ARGS)
            st = self.agents_state()
            rec = st.setdefault(agent_name, {})
            rec.update(seen=version, stale_streak=0, acked=now())
            self.save_agents_state(st)
            return {"agent": agent_name, "seen": version}

    # ---------- 互相改进（可回滚、不可损毁） ----------
    def managed_files(self) -> dict:
        """允许走 patch 改的文件 → 所属者。注入文件不在内：它们是生成物，要改就改源头。"""
        out = {(self.root / self.index["core"]).resolve(): "shared"}
        for fp in self.pack_files().values():
            out[fp.resolve()] = "shared"
        for name, a in self.agents().items():
            if a.get("card"):
                out[self.p(a["card"]).resolve()] = name
        for extra in self.hosts.get("patchable", []):
            out[self.p(extra["path"]).resolve()] = extra.get("owner", "shared")
        return out

    def target_files(self) -> set:
        out = set()
        for a in self.agents().values():
            for t in a.get("targets", []):
                out.add(self.p(t).resolve())
            if a.get("card_target"):
                out.add(self.p(a["card_target"]).resolve())
        return out

    def allowed_write_files(self) -> set:
        return set(self.managed_files().keys()) | self.target_files()

    def damage_check(self, old: str, new: str) -> list:
        problems = []
        # 1. 严格检查 PROTECTED 与 MAR-CORE 标记配对（防错配、嵌套、未闭合）
        try:
            old_prot = protected_blocks(old)
        except MarError as e:
            problems.append("原文件标记异常：" + str(e))
            old_prot = None
        try:
            new_prot = protected_blocks(new)
        except MarError as e:
            problems.append("新文件标记异常：" + str(e))
            new_prot = None
        if old_prot is not None and new_prot is not None and old_prot != new_prot:
            problems.append("动了受保护段（身份/人格）——这类改动只能由本人或项目负责人手改，不走工具")

        try:
            old_core_pairs = check_marker_pairs(old, BEGIN_RE, END, "MAR-CORE")
            new_core_pairs = check_marker_pairs(new, BEGIN_RE, END, "MAR-CORE")
            if len(old_core_pairs) != len(new_core_pairs):
                problems.append("MAR-CORE 标记块数量变了（%d→%d）" % (len(old_core_pairs), len(new_core_pairs)))
        except MarError as e:
            problems.append(str(e))

        if not new.strip():
            problems.append("新内容是空的")
            return problems

        # 2. 长度比例 + 原文内容保留度（防止删光原文再塞废话凑字数）
        min_ratio = float(self.index.get("guards", {}).get("min_keep_ratio", 0.5))
        min_sim = float(self.index.get("guards", {}).get("min_similarity", 0.35))
        if old.strip() and len(new.strip()) < len(old.strip()) * min_ratio:
            problems.append("新内容不到原来的 %d%%，像是误删；真要大删请项目负责人当轮确认后手改" % int(min_ratio * 100))
        else:
            old_ed, new_ed = old, new
            for b in (old_prot or []):
                old_ed = old_ed.replace(b, "")
                new_ed = new_ed.replace(b, "")
            if old_ed.strip():
                if len(new_ed.strip()) < len(old_ed.strip()) * min_ratio:
                    problems.append("可编辑部分不到原来的 %d%%，像是误删；真要大删请项目负责人当轮确认后手改" % int(min_ratio * 100))
                else:
                    sim = difflib.SequenceMatcher(None, old_ed.strip(), new_ed.strip()).ratio()
                    if sim < min_sim:
                        problems.append("可编辑部分与原文差异过大（相似度 %d%% < %d%%），疑似整篇覆盖；请分步改或项目负责人确认"
                                        % (int(sim * 100), int(min_sim * 100)))
        return problems

    def patch(self, author: str, target: str, new_text: str, reason: str, dry_run=False) -> dict:
        if not reason.strip():
            raise MarError("改别人的东西要写理由（--reason）", EXIT_ARGS)
        raw_tp = self.p(target)
        self._assert_no_symlink(raw_tp)
        tp = raw_tp.resolve()
        if tp in self.target_files():
            raise MarError("这是注入文件（生成物），改了会被同步覆盖。请改源头：core/CORE.md、packs/ 或角色卡")
        owners = self.managed_files()
        if tp not in owners:
            raise MarError("这个文件没登记为可改进对象：%s（登记在 hosts.json 的 patchable）" % tp)
        if not tp.exists():
            raise MarError("文件不存在：%s（patch 只改不建，也不删）" % tp)
        with self._lock():
            old = read_text(tp)
            new = new_text.replace("\r\n", "\n")
            problems = self.damage_check(old, new)
            diff = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                                "改前", "改后", n=1))
            res = {"target": str(tp), "owner": owners[tp], "author": author, "problems": problems,
                   "diff": diff}
            if problems:
                res["status"] = "refused"
                return res
            if old == new:
                res["status"] = "nochange"
                return res
            if dry_run:
                res["status"] = "dry-run"
                return res
            entry = self._write_tracked_unlocked(
                tp, new, author, "patch", reason, expected_before=sha1(old)
            )
            res.update(status="applied", id=entry["id"])
            owner = owners[tp]
            notify = list(self.agents()) if owner == "shared" else [owner]
            for name in notify:
                if name == author:
                    continue
                ib = self.agents()[name].get("inbox")
                if ib:
                    ibp = self.p(ib)
                    t = read_text(ibp) if ibp.exists() else ""
                    write_text(ibp, t + "\n## %s %s 改了 %s（编号 %s，可回滚）\n\n理由：%s\n"
                               % (now(), author, tp.name, entry["id"], reason))
            return res

    def rollback(self, jid: str, author: str, force=False) -> dict:
        with self._lock():
            all_rows = self.journal_rows()
            rows = {r["id"]: r for r in all_rows}
            r = rows.get(jid)
            if r is None or r.get("action") not in ("patch", "sync", "sync-create", "rollback"):
                raise MarError("没有这笔可回滚的记录：%s" % jid, EXIT_ARGS)
            raw_tp = Path(r["target"])
            self._assert_no_symlink(raw_tp)
            tp = raw_tp.resolve()
            if tp not in self.allowed_write_files():
                raise MarError("拒绝回滚：目标已不在当前托管或同步范围内（%s）" % tp)
            # 先在锁内终结该目标所有未终结的 prepared 记录，再读取最终状态
            self._reconcile_pending_unlocked(tp, author=author)
            all_rows = self.journal_rows()
            aborted_refs = {row.get("ref") for row in all_rows if row.get("action") == "aborted" and row.get("ref")}
            committed_refs = {row.get("ref") for row in all_rows if row.get("action") == "committed" and row.get("ref")}
            if jid in aborted_refs:
                raise MarError("拒绝回滚：%s 当时已中止未生效，不可回滚（即使加 --force 也不允许）" % jid)
            if jid not in committed_refs:
                raise MarError("拒绝回滚：%s 未获得提交确认，不可回滚（即使加 --force 也不允许）" % jid)
            cur = read_text(tp) if tp.exists() else None
            if cur is not None and sha1(cur) != r["after"] and not force:
                raise MarError("这份文件在 %s 之后又被改过了，直接回滚会冲掉后来的改动。"
                               "先回滚更晚的那笔，或加 --force（当前内容也会先存快照）" % jid)
            if r["before"] is None:
                raise MarError("%s 是新建文件，回滚＝删除；框架不删文件，请手动处理" % jid)
            snap_file = self.snap_dir / r["before"]
            if not snap_file.exists():
                raise MarError("找不到改前快照（%s），无法回滚" % r["before"])
            old = read_text(snap_file)
            entry = self._write_tracked_unlocked(
                tp, old, author, "rollback", "回滚 %s" % jid,
                expected_before=sha1(cur) if cur is not None else None,
            )
            return {"status": "rolled-back", "id": entry["id"], "target": str(tp), "undid": jid}

    # ---------- 目录扫描（只读；稳定编号；清理过期缓存） ----------
    def scan(self) -> dict:
        tags = load_json(self.root / "index" / "tags.json", {}) or {}
        catalogs, report = {}, {"missing_summary": [], "untagged": [], "sources_missing": []}
        valid_ids = set()
        for cat in self.index.get("catalogs", []):
            base = self.p(cat["root"])
            if not base.exists():
                report["sources_missing"].append({"catalog": cat["id"], "root": str(base)})
                continue
            valid_ids.add(cat["id"])
            entries = []
            files = sorted(base.rglob(cat["glob"]) if cat.get("recursive") else base.glob(cat["glob"]))
            skip = re.compile(cat.get("skip", r"\.bak|\.mar-tmp|__pycache__"))
            for f in files:
                if not f.is_file() or skip.search(str(f)):
                    continue
                summary = self._summary(f, cat.get("summary", "heading"))
                excerpt = self._excerpt(f) if cat["id"] in ("rules", "frameworks", "onepagers", "adr") else ""
                rel_no_ext = f.relative_to(base).with_suffix("").as_posix()
                eid = "%s:%s" % (cat["id"], rel_no_ext)
                t = tags.get(eid, {})
                e = {"id": eid, "kind": cat["id"], "title": f.stem, "summary": summary,
                     "excerpt": excerpt, "path": str(f), "pack": t.get("pack"),
                     "scenes": t.get("scenes", []), "status": t.get("status", "现行")}
                entries.append(e)
                if not summary and cat.get("summary") != "name":
                    report["missing_summary"].append(eid)
                if cat.get("needs_tag") and not t:
                    report["untagged"].append(eid)
            catalogs[cat["id"]] = entries
        out_dir = self.p(self.hosts.get("catalog_dir", "local/catalog"))
        out_dir.mkdir(parents=True, exist_ok=True)
        # 仅清理上次由 mar scan 自己生成但本次已失效的缓存文件，绝不碰外部 JSON；异常结构直接拒收
        report_path = out_dir / "_report.json"
        prev_gen: set[str] = set()
        if report_path.exists():
            try:
                prev_report = json.loads(read_text(report_path))
            except Exception as exc:
                raise MarError("旧扫描报告 _report.json 损坏，拒绝执行清理：%s（%s）" % (report_path, exc))
            if not isinstance(prev_report, dict):
                raise MarError("旧扫描报告 _report.json 格式损坏（应为 JSON 对象）：%s" % report_path)
            raw_gen = prev_report.get("generated_files", [])
            if not isinstance(raw_gen, list):
                raise MarError("旧扫描报告 generated_files 格式损坏（应为 JSON 数组）：%s" % report_path)
            for item in raw_gen:
                if (
                    not isinstance(item, str)
                    or not item.strip()
                    or item != item.strip()
                    or "/" in item
                    or "\\" in item
                    or ".." in item
                    or Path(item).name != item
                ):
                    raise MarError("旧扫描报告 generated_files 含非法文件名条目：%r" % (item,))
                prev_gen.add(item)
        cur_gen = {"%s.json" % cid for cid in valid_ids}
        stale_names = sorted(prev_gen - cur_gen)
        # 在执行任何删除/写入之前，全量核验本次清理与落盘计划，并直接操作经校验的同一真实目录项
        verified_stales = [_assert_write_authorized(out_dir / stale_name, is_delete=True) for stale_name in stale_names]
        for cid in catalogs:
            _assert_write_authorized(out_dir / ("%s.json" % cid))
        _assert_write_authorized(out_dir / "_report.json")
        for stale_path in verified_stales:
            stale_path.unlink(missing_ok=True)
        for cid, entries in catalogs.items():
            dump_json(out_dir / ("%s.json" % cid), entries)
        report["counts"] = {k: len(v) for k, v in catalogs.items()}
        report["generated_files"] = sorted(cur_gen)
        dump_json(out_dir / "_report.json", report)
        return report

    @staticmethod
    def _excerpt(f: Path, limit: int = 400) -> str:
        """提取规则/框架正文前若干字（去标记符号）用于口语词检索。"""
        try:
            with io.open(f, encoding="utf-8-sig", errors="replace") as fh:
                raw = fh.read(1200)
            cleaned = re.sub(r"[#>*`|_\-\r\n]+", " ", raw)
            cleaned = re.sub(r"\s+", " ", cleaned).strip()
            return cleaned[:limit]
        except OSError:
            return ""

    @staticmethod
    def _summary(f: Path, how: str) -> str:
        try:
            if how == "name":
                return ""
            if how == "docstring" and f.suffix == ".py":
                doc = ast.get_docstring(ast.parse(read_text(f))) or ""
                for line in doc.splitlines():
                    if line.strip():
                        return line.strip()[:120]
                return ""
            with io.open(f, encoding="utf-8-sig", errors="replace") as fh:
                head = fh.read(4000)
            m = re.search(r"结论一句话[】:：\s]*\n?\s*(.+)", head)
            if m:
                return m.group(1).strip()[:120]
            for line in head.splitlines():
                s = line.strip().lstrip("#>").strip()
                if s and not s.startswith(("---", "<!--", "|", "```")):
                    return s[:120]
        except (SyntaxError, ValueError, OSError):
            return ""
        return ""

    def catalog_entries(self) -> list:
        """只读 _report.json 登记的本工具生成缓存，绝不把目录里的用户自定义 JSON 当索引读。"""
        d = self.p(self.hosts.get("catalog_dir", "local/catalog"))
        rep = load_json(d / "_report.json", None)
        if not isinstance(rep, dict):
            return []
        gen = rep.get("generated_files")
        if not isinstance(gen, list):
            return []
        out = []
        for name in sorted(gen):
            fp = d / name
            if not fp.is_file():
                continue
            data = load_json(fp, [])
            if isinstance(data, list):
                out.extend(e for e in data if isinstance(e, dict) and "title" in e and "path" in e)
        return out

    # ---------- 查找与提示（支持中文完整问句＋正文片段＋语序倒置口语词，如"把账记到哪"命中"记账"） ----------
    def find(self, query: str, limit=10) -> list:
        words, bigrams = query_terms(query)
        if not words and not bigrams:
            return []
        q_cjk = set(re.findall(r"[\u4e00-\u9fff]", query))
        hits = []
        for pk in self.index.get("packs", []):
            when_list = pk.get("when", [])
            hay = " ".join([pk["title"]] + when_list)
            score = sum(4 for w in words if w in hay)
            score += sum(2 for w in words for kw in when_list if kw in w and kw != w)
            score += sum(2 for bg in bigrams if bg in hay)
            # 口语词倒序/拆字补分：例如"把账记到哪"含"账"+"记"，命中关键词"记账"
            for kw in when_list:
                kw_chars = set(re.findall(r"[\u4e00-\u9fff]", kw))
                if len(kw_chars) >= 2 and kw_chars.issubset(q_cjk) and kw not in query:
                    score += 3
            if score:
                hits.append({"score": score + 5, "kind": "包", "id": pk["id"], "title": pk["title"],
                             "path": str(self.root / pk["file"]),
                             "read_cmd": "mar read %s" % pk["id"]})
        for e in self.catalog_entries():
            title = e["title"]
            scenes_list = e.get("scenes", [])
            scenes = " ".join(scenes_list)
            summary = e.get("summary", "")
            excerpt = e.get("excerpt", "")
            score = 0
            for w in words:
                if w in title or w in scenes:
                    score += 4
                elif w in summary:
                    score += 2
                elif excerpt and w in excerpt:
                    score += 2
            for bg in bigrams:
                if bg in title or bg in scenes:
                    score += 3
                elif bg in summary or (excerpt and bg in excerpt):
                    score += 1
            for kw in scenes_list:
                kw_chars = set(re.findall(r"[\u4e00-\u9fff]", kw))
                if len(kw_chars) >= 2 and kw_chars.issubset(q_cjk) and kw not in query:
                    score += 2
            if e.get("status") in ("作废", "封存"):
                score -= 2
            if score > 0:
                hits.append({"score": score, "kind": e["kind"], "id": e["id"], "title": title,
                             "summary": summary, "path": e["path"], "status": e.get("status")})
        hits.sort(key=lambda h: (-h["score"], h["title"]))
        return hits[:limit]

    def hint(self, tool: str) -> str:
        t = Path(tool).stem
        for pk in self.index.get("packs", []):
            if t in pk.get("tools", []):
                return "用 %s 之前先读%s：mar read %s" % (t, pk["title"], pk["id"])
        return ""

    # ---------- 只读体检：旧系统现状 ----------
    def audit(self) -> list:
        out = []
        for item in self.hosts.get("live_targets", []):
            p = Path(item["path"])
            row = {"name": item.get("name", p.name), "path": str(p), "exists": p.exists()}
            if p.exists():
                t = read_text(p)
                row["chars"] = len(t)
                b, e = t.find("<!-- RULES-CORE:BEGIN -->"), t.find("<!-- RULES-CORE:END -->")
                row["old_core_chars"] = (e - b) if b != -1 and e > b else 0
                row["has_mar_block"] = bool(BEGIN_RE.search(t))
            out.append(row)
        return out

    # ---------- 外部工具转发（接版本握手与自动改写） ----------
    def resolve_tool(self, name: str) -> Path:
        for d in self.hosts.get("tool_dirs", []):
            cand = self.p(d) / (name if name.endswith(".py") else name + ".py")
            if cand.exists():
                return cand
        local = self.root / "tools" / (name if name.endswith(".py") else name + ".py")
        if local.exists():
            return local
        raise MarError("找不到工具：%s（在 tool_dirs 里搜过）。不确定名字就 find 一下" % name, EXIT_ARGS)

    def correct_args(self, args: list[str], seen: int) -> tuple[list[str], list]:
        """对参数列表做改写：所有规则（含 always）都必须已发布（since <= current）；普通规则还须 seen < since。"""
        applied = []
        out = list(args)
        cur = self.version
        for r in self.index.get("rewrites", []):
            since = int(r.get("since", 0))
            if since > cur:
                continue
            if not r.get("always", False) and seen >= since:
                continue
            src, dst = self.fill(r["from"]), self.fill(r["to"])
            new_out, changed = replace_args_boundary(out, src, dst)
            if changed:
                out = new_out
                applied.append({"from": src, "to": dst, "why": r.get("why", "")})
        return out, applied

    def run_tool(
        self,
        name: str,
        args: list,
        agent_name: str | None = None,
        seen: int | None = None,
        allow_unverified: bool = False,
    ) -> int:
        tool = self.resolve_tool(name)
        run_args = list(args)
        if not allow_unverified:
            if not agent_name:
                raise MarError(
                    "必须带 --agent（或环境变量 MAR_AGENT）才能通过 mar run 调用工具；"
                    "仅本机调试时可显式加 --unsafe-skip-handshake",
                    EXIT_ARGS,
                )
            # --seen 省略时使用该角色已登记的版本。
            if seen is None:
                rec = self.agents_state().get(agent_name, {})
                if rec.get("seen") is None:
                    raise MarError(
                        "%s 尚未登记已读版本：请传 --seen <版本号> 或先跑 mar check / mar ack" % agent_name,
                        EXIT_ARGS,
                    )
                seen = int(rec["seen"])
            # 把参数列表直接交给 check()，在锁内重载最新 index 后统一改写，避免旧缓存与空格参数错配
            chk = self.check(agent_name, seen, call_args=[name] + run_args)
            if chk["exit"] != EXIT_OK:
                h = self.hint(name)
                msg = chk.get("message", "版本握手未通过")
                if h:
                    msg += "\n" + h
                if chk.get("delta_text"):
                    msg += "\n\n" + chk["delta_text"]
                raise MarError(msg, chk["exit"])
            rewritten_tokens = chk.get("args", [name] + run_args)
            if rewritten_tokens:
                if rewritten_tokens[0] != name:
                    tool = self.resolve_tool(rewritten_tokens[0])
                run_args = rewritten_tokens[1:]
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        return subprocess.call([sys.executable, str(tool)] + run_args, env=env)
