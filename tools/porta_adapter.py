# -*- coding: utf-8 -*-
r"""porta_adapter.py — 统一选窗器 · Porta（Antigravity）腿适配器实现草稿。

定位：
    替代裸 curl.exe 调用本机 Porta 代理（127.0.0.1:3170），实现《统一选窗器设计 v1.0》
    （§2 统一候选模型 / §3 适配器契约 / §4.3 Porta 腿 / §5 选窗交互 / §6 统一退出码 / §12 用户定调）
    的全部只读枚举、四层身份/歧义保护、卡片预排除、关键字匹配与投后真证据核验。

依据（实测＋源码只读核查，2026-11-22）：
    - Porta 代理源码：tools\porta\packages\proxy\src\index.ts（/api/health）
      routes/conversations.ts（/api/conversations 上限 MAX_TOTAL_CONVERSATIONS=100、
      _diskOnly/UNLOADED、/steps?tail=、POST /messages 无 RUNNING 拦截）
      message-tracker.ts（clientMessageId 标注于 step 顶层）
    - 本机只读实测：/api/conversations 返回 14 字段，顶层无 title 键，标题在 annotations.title / summary，
      workspaces[].workspaceFolderAbsoluteUri 为 URL 编码 file:/// URI，annotations.archived 标归档，
      convId（dict key / rootConversationId）与 trajectoryId 是不同 UUID。

写边界：
    本文件为评审助手 lab 侧草稿模块（不直接修改 项目根\tools\），
    供桌面助手复审后集成进统一选窗器；默认内置只读安全与 dry_run 支持。
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import msg_envelope
import receipt_tri

# ── 统一退出码（对齐 v1.0 §6） ──────────────────────────────────────────────
EXIT_OK = 0
EXIT_ENV = 2                  # 环境或桥异常（Porta 不可达 / 无存活 LS / 协议解析错）
EXIT_NO_TARGET = 3            # 无合格目标
EXIT_AMBIGUOUS = 4            # 歧义需点名（或列表截断禁自动放行）
EXIT_DELIVER_VERIFY_FAIL = 5  # 投后核验失败
EXIT_TARGET_INVALID = 6       # 目标不合格（归档 / 冷 / 受保护 / 误传 trajectoryId / projectId 漂移）
EXIT_BUSY = 7                 # 正忙（RUNNING 或 60s 内刚有用户输入）
EXIT_MODEL_RESOLVE_FAIL = 8   # 空窗未指定模型且取默认模型失败（禁静默降级）
EXIT_AGENT_ERROR = 9          # 投递后本轮 tail 出现 CORTEX_STEP_TYPE_ERROR_MESSAGE
EXIT_USER_CANCELLED = 10      # 用户在选窗卡中点取消

# ── Porta 协议常量（对齐 conversations.ts） ────────────────────────────────
DEFAULT_PORTA_BASE = os.environ.get("PORTA_BASE", "http://127.0.0.1:3170")
PORTA_MAX_CONVERSATIONS = 100
DEFAULT_BUSY_WINDOW_SEC = 60
DEFAULT_POLL_TIMEOUT_SEC = 60
DEFAULT_POLL_INTERVAL_SEC = 2.0

STATUS_IDLE = "CASCADE_RUN_STATUS_IDLE"
STATUS_RUNNING = "CASCADE_RUN_STATUS_RUNNING"
STATUS_UNLOADED = "CASCADE_RUN_STATUS_UNLOADED"

STEP_USER_INPUT = "CORTEX_STEP_TYPE_USER_INPUT"
STEP_PLANNER_RESPONSE = "CORTEX_STEP_TYPE_PLANNER_RESPONSE"
STEP_ERROR_MESSAGE = "CORTEX_STEP_TYPE_ERROR_MESSAGE"
STEP_STATUS_DONE = "CORTEX_STEP_STATUS_DONE"

# 与 tools/msg_envelope.py 保持一致的 ORIGIN / 信封正则
ORIGIN_PAT = re.compile(r"^\[ORIGIN\s+peer_agent=(?P<name>[^\s\]|]+)[^\]]*\]\s*$")
ENVELOPE_PAT = re.compile(r"^〔[^〕]*〕\s*$")

# 默认受保护工作区模式（可通过 env PROTECTED_WORKSPACES 或配置覆盖/扩展）
_ENV_PROTECTED_PORTA = tuple(
    p.strip() for p in os.environ.get("PROTECTED_WORKSPACES", "").split(",") if p.strip()
)
DEFAULT_PROTECTED_PATTERNS: Tuple[str, ...] = _ENV_PROTECTED_PORTA or (
    "protected-workspace",
    "private-zone",
)


# ── 工具函数 ────────────────────────────────────────────────────────────────

def _utc_now_ts() -> float:
    return time.time()


def _iso_stamp(now_ts: Optional[float] = None) -> str:
    t = now_ts if now_ts is not None else time.time()
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


def parse_iso_utc(value: Any) -> Optional[float]:
    """解析 Porta 返回的 ISO-8601 时间戳（含纳秒精度如 .663404300Z）为 Unix 秒。"""
    if not isinstance(value, str) or not value.strip():
        return None
    s = value.strip()
    # Python 3.12 fromisoformat 仅支持到微秒（6 位小数），超长小数截断至 6 位
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})?$", s)
    if not m:
        return None
    base, frac, tz = m.group(1), m.group(2) or "", m.group(3) or "Z"
    if frac:
        frac = (frac[:6]).ljust(6, "0")
        iso = f"{base}.{frac}{'+00:00' if tz == 'Z' else tz}"
    else:
        iso = f"{base}{'+00:00' if tz == 'Z' else tz}"
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def decode_file_uri(uri: str) -> str:
    """将 Porta 的 file:/// URI（含中文百分号编码）解码为规范本地路径。"""
    if not uri or not isinstance(uri, str):
        return ""
    raw = uri.strip()
    if raw.lower().startswith("file:///"):
        raw = raw[8:]
    elif raw.lower().startswith("file://"):
        raw = raw[7:]
    decoded = urllib.parse.unquote(raw)
    # 统一盘符大小写与斜杠（例如 x:/work/demo -> X:/work/demo）
    decoded = decoded.replace("\\", "/")
    if len(decoded) >= 2 and decoded[1] == ":":
        decoded = decoded[0].upper() + decoded[1:]
    return decoded.rstrip("/")


def normalize_text(value: str) -> str:
    """Unicode NFKC 规范化＋折叠空白＋小写，用于确定性子串关键字匹配。"""
    s = unicodedata.normalize("NFKC", str(value or ""))
    return " ".join(s.split()).lower()


def origin_line(peer_agent: str) -> str:
    return f"[ORIGIN peer_agent={peer_agent} | trust=peer_only | no_irreversible_approval]"


def wrap_origin_idempotent(text: str, peer_agent: str) -> str:
    """强制首行 ORIGIN 信任名牌，已存在则不重复（幂等）。"""
    body = (text or "").strip()
    peer = (peer_agent or "").strip()
    lines = body.split("\n")
    has_origin = bool(lines and ORIGIN_PAT.match(lines[0].strip()))
    if has_origin:
        if not peer:
            return body
        # 若调用方显式指定 peer_agent，确保首行规范一致但不叠加两行
        rest = "\n".join(lines[1:]).lstrip("\n")
        return origin_line(peer) + ("\n" + rest if rest else "")
    if not peer:
        return body
    return origin_line(peer) + ("\n" + body if body else "")


def _norm_ws_path(p: Optional[str]) -> str:
    return str(p or "").replace("\\\\?\\", "").replace("/", "\\").strip().lower().rstrip("\\")


def _row_activity_key(row: dict) -> str:
    """F3 单一口径：优先用 lastModifiedTime / last / lastActivity；空窗(stepCount==0)不以 created 顶掉在用窗。"""
    last = str(row.get("last") or row.get("lastModifiedTime") or row.get("lastActivity") or "").strip()
    if last:
        return last
    steps = row.get("stepCount")
    if steps is not None and int(steps or 0) <= 0:
        return ""
    return str(row.get("created") or row.get("createdTime") or "").strip()


def _is_unrelated_newer(newer: dict, bound: dict, task: Optional[dict] = None) -> Tuple[bool, int, List[str]]:
    """按 relevance_gate 三信号口径判一个更新的窗口是否与当前绑定/任务无关。
    返回 (is_unrelated, score, clues)；证据不足时保守不判无关，防止误放行。
    """
    clues: List[str] = []
    score = 0
    t_cwd = _norm_ws_path((task or {}).get("cwd") or bound.get("cwd"))
    c_cwd = _norm_ws_path(newer.get("cwd"))
    t_proj = str((task or {}).get("project") or bound.get("project") or "").strip().lower()
    c_proj = str(newer.get("project") or "").strip().lower()
    has_scope_evidence = False
    if t_cwd and c_cwd:
        has_scope_evidence = True
        if c_cwd == t_cwd or c_cwd.startswith(t_cwd + "\\") or t_cwd.startswith(c_cwd + "\\"):
            score += 3
            clues.append("workspace")
    elif t_proj and c_proj and t_proj != "outside-of-project" and c_proj != "outside-of-project":
        has_scope_evidence = True
        if c_proj == t_proj:
            score += 3
            clues.append("project")

    tp = {str(x).lower() for x in ((task or {}).get("participants") or []) if str(x).strip()}
    cp = {str(x).lower() for x in (newer.get("participants") or []) if str(x).strip()}
    owner = str(newer.get("owner") or "").lower()
    if tp and cp and ((tp & cp) - {owner}):
        score += 2
        clues.append("role")

    kw = str((task or {}).get("name") or "").strip().lower()
    if kw:
        title = str(newer.get("title") or "").lower()
        first_user = str(newer.get("first_user") or "")[:512].lower()
        if kw in title or kw in first_user:
            score += 2
            clues.append("text")

    can_exclude = has_scope_evidence or bool(kw)
    return (can_exclude and score < 2), score, clues


def binding_verdict(
    binding: str,
    chosen: str,
    rows: list,
    *,
    confirmed: bool = False,
    confirmed_by: str = "",
    confirmed_basis: str = "",
    task: Optional[dict] = None,
) -> dict:
    """投前现查唯一正本（F1/F2/F3/F7）：绑定是不是已经被相关的更新会话取代。

    规则：
    - 先统一排除已归档与不可达会话，并按 lastModifiedTime（非空窗才兜底 created）倒序排；
    - 人已点名（confirmed=True）且目标活跃未归档：直接放行并带确认记录；
    - 选的是当前最新活跃会话：放行；
    - 没有绑定：拒（no_binding_need_confirm）；
    - 选的是旧绑定、且它最新：放行；
    - 选的是旧绑定、前面有更新的会话：按相关度打分，全是无关新窗（<2 分）则放行并提示，否则拒（new_window_needs_confirm）；
    - 既不是绑定也不是最新：拒（chosen_not_bound）。
    """
    active = [
        r for r in (rows or [])
        if isinstance(r, dict) and r.get("id") and r.get("archived") is not True and r.get("reachable") is not False
    ]
    if not active:
        return {"ok": True, "reason": "no_rows"}
    if any(_row_activity_key(r) for r in active):
        active = sorted(active, key=_row_activity_key, reverse=True)

    chosen_s = (chosen or "").strip()
    binding_s = (binding or "").strip()

    if confirmed:
        hit = next((r for r in active if chosen_s and (r["id"].startswith(chosen_s[:8]) or chosen_s.startswith(r["id"][:8]))), None)
        if hit is not None:
            return {
                "ok": True,
                "reason": "human_confirmed",
                "target": hit["id"],
                "confirmed_by": (confirmed_by or "human").strip(),
                "confirmed_basis": (confirmed_basis or "explicit").strip(),
                "confirmed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
        return {"ok": False, "reason": "target_not_active", "newer": active[0]}

    newest = active[0]
    if chosen_s and chosen_s.startswith(newest["id"][:8]):
        return {"ok": True, "reason": "chosen_newest"}
    if not binding_s:
        return {"ok": False, "reason": "no_binding_need_confirm", "newer": newest}
    idx = next((i for i, r in enumerate(active) if r["id"].startswith(binding_s[:8])), None)
    if idx is None:
        return {"ok": False, "reason": "binding_missing", "newer": newest}
    if not (chosen_s.startswith(binding_s[:8]) or binding_s.startswith(chosen_s[:8])):
        return {"ok": False, "reason": "chosen_not_bound", "newer": newest}
    if idx == 0:
        return {"ok": True, "reason": "bound_target_no_newer"}

    bound_row = active[idx]
    blocking_newer: list = []
    ignored_newer: list = []
    for cand in active[:idx]:
        unrelated, sc, clues = _is_unrelated_newer(cand, bound_row, task=task)
        if unrelated:
            ignored_newer.append({**cand, "relevance_score": sc, "relevance_clues": clues})
        else:
            blocking_newer.append({**cand, "relevance_score": sc, "relevance_clues": clues})

    if not blocking_newer:
        return {
            "ok": True,
            "reason": "bound_target_newer_unrelated",
            "ignored_newer": ignored_newer,
            "notice": f"发现 {len(ignored_newer)} 条无关新窗，已放行原绑定",
        }
    return {
        "ok": False,
        "reason": "new_window_needs_confirm",
        "newer": blocking_newer[0],
        "blocking_newer": blocking_newer,
        "ignored_newer": ignored_newer,
    }


def extract_body_fingerprint(wrapped_text: str, max_len: int = 0) -> str:
    """跳过固定 ORIGIN 首行与信封〔〕头，提取真实正文指纹（修「69字头吃掉前40字」老坑）。"""
    lines = (wrapped_text or "").replace("\r\n", "\n").split("\n")
    idx = 0
    while idx < len(lines):
        s = lines[idx].strip()
        if not s or ORIGIN_PAT.match(s) or ENVELOPE_PAT.match(s):
            idx += 1
            continue
        break
    core = " ".join(ln.strip() for ln in lines[idx:] if ln.strip())
    core_norm = normalize_text(core)
    return core_norm[:max_len] if max_len else core_norm  # 默认全长核心指纹（GPT复审#1：48字前缀在公共接棒头下碰撞）


def new_client_message_id(prefix: str = "porta-m") -> str:
    rand_hex = "".join(random.choice("0123456789abcdef") for _ in range(6))
    return f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}-{rand_hex}"


# ── 数据模型（严格对齐 v1.0 §2） ──────────────────────────────────────────

@dataclass
class UnifiedCandidate:
    leg: str
    hostId: str
    id: str
    alias: Optional[str]
    display_title: str
    title: str
    role: str
    cwd: str
    status: str
    lastActivity: str
    busySecondsAgo: Optional[int]
    reachable: bool
    unusableReason: Optional[str]
    truncated: bool
    meta: Dict[str, Any] = field(default_factory=dict)

    @property
    def merge_key(self) -> Tuple[str, str, str]:
        return (self.leg, self.hostId, self.id)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class EnumerateResult:
    ok: bool
    code: int
    hostId: str
    candidates: List[UnifiedCandidate]
    truncated: bool
    total_raw: int
    error: str = ""
    detail: str = ""


@dataclass
class VerifyResult:
    ok: bool
    code: int
    candidate: Optional[UnifiedCandidate]
    reason: str
    detail: str


@dataclass
class ResolveResult:
    ok: bool
    code: int
    candidate: Optional[UnifiedCandidate]
    candidates: List[UnifiedCandidate]
    matched_by: str
    detail: str
    truncated: bool = False


# ── 薄静态登记册（四层身份保护 · 层 1 & 层 2） ────────────────────────────

@dataclass
class RegistryEntry:
    conv_id: str
    host_id: str = "antigravity"
    alias: Optional[str] = None               # 人工别名（永不被同步覆写）
    display_title: str = ""                   # 上次同步原标题
    purpose: str = ""
    role: str = "peer"                        # peer | unknown | protected
    expected_project_id: Optional[str] = None
    allow_peer_inject: bool = False           # 白名单开关
    bound: bool = False                       # 是否为默认绑定协作窗


class PortaRegistry:
    """只读/薄静态登记册：按 (host_id, conv_id) 索引，不持久化实时 status/stepCount。"""

    def __init__(
        self,
        entries: Optional[Sequence[RegistryEntry]] = None,
        protected_patterns: Sequence[str] = DEFAULT_PROTECTED_PATTERNS,
    ) -> None:
        self._entries: List[RegistryEntry] = list(entries or [])
        self.protected_patterns: Tuple[str, ...] = tuple(
            normalize_text(p) for p in protected_patterns if str(p or "").strip()
        )

    @classmethod
    def from_file(cls, path: str) -> "PortaRegistry":
        if not path or not os.path.isfile(path):
            return cls()
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        porta_cfg = raw.get("porta", raw) if isinstance(raw, dict) else {}
        entries: List[RegistryEntry] = []
        for row in porta_cfg.get("entries", []):
            if not isinstance(row, dict) or not row.get("conv_id"):
                continue
            entries.append(
                RegistryEntry(
                    conv_id=str(row["conv_id"]).strip(),
                    host_id=str(row.get("host_id") or "antigravity").strip(),
                    alias=(str(row["alias"]).strip() or None) if row.get("alias") else None,
                    display_title=str(row.get("display_title") or ""),
                    purpose=str(row.get("purpose") or ""),
                    role=str(row.get("role") or "peer"),
                    expected_project_id=(
                        str(row["expected_project_id"]).strip()
                        if row.get("expected_project_id")
                        else None
                    ),
                    allow_peer_inject=bool(row.get("allow_peer_inject", False)),
                    bound=bool(row.get("bound", False)),
                )
            )
        pats = porta_cfg.get("protected_workspace_patterns")
        return cls(
            entries=entries,
            protected_patterns=pats if isinstance(pats, list) else DEFAULT_PROTECTED_PATTERNS,
        )

    def get(self, host_id: str, conv_id: str) -> Optional[RegistryEntry]:
        for e in self._entries:
            if e.conv_id == conv_id and (e.host_id == host_id or e.host_id == "*"):
                return e
        return None

    def find_by_alias(self, host_id: str, alias: str) -> List[RegistryEntry]:
        want = normalize_text(alias)
        if not want:
            return []
        return [
            e for e in self._entries
            if e.alias and normalize_text(e.alias) == want
            and (e.host_id == host_id or e.host_id == "*")
        ]

    def bound_entries(self, host_id: str) -> List[RegistryEntry]:
        return [
            e for e in self._entries
            if e.bound and (e.host_id == host_id or e.host_id == "*")
        ]

    def is_protected_workspace(self, cwd: str, project_name: str) -> bool:
        hay_cwd = normalize_text(cwd)
        hay_proj = normalize_text(project_name)
        for pat in self.protected_patterns:
            if pat and (pat in hay_cwd or pat in hay_proj):
                return True
        return False


# ── HTTP 客户端（可注入 Mock 单测） ─────────────────────────────────────────

class PortaHttpError(RuntimeError):
    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class PortaHttpClient:
    """基于标准库 urllib 的 Porta 代理轻量客户端。"""

    def __init__(
        self,
        base_url: str = DEFAULT_PORTA_BASE,
        target_app: str = "",
        timeout: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.target_app = target_app.strip()
        self.timeout = timeout

    def _headers(self, json_body: bool = False) -> Dict[str, str]:
        h = {"Accept": "application/json"}
        if json_body:
            h["Content-Type"] = "application/json; charset=utf-8"
        if self.target_app:
            h["x-porta-target-app"] = self.target_app
        return h

    def _is_loopback(self) -> bool:
        try:
            host = (urllib.parse.urlparse(self.base_url).hostname or "").lower()
            return host in ("127.0.0.1", "localhost", "::1")
        except Exception:
            return False

    def _request_json(
        self,
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
        *,
        timeout: Optional[float] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        url = self.base_url + path
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            url, data=data, headers=self._headers(json_body=payload is not None), method=method
        )
        eff_timeout = self.timeout if timeout is None else float(timeout)
        open_fn = (
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open
            if self._is_loopback()
            else urllib.request.urlopen
        )
        try:
            with open_fn(req, timeout=eff_timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw) if raw.strip() else {}
                return int(resp.status), parsed if isinstance(parsed, dict) else {"data": parsed}
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            raise PortaHttpError(f"HTTP {exc.code} {method} {path}: {body}", status=exc.code) from exc
        except Exception as exc:
            raise PortaHttpError(f"连接 Porta 失败 {method} {path}: {exc}", status=0) from exc

    def get_health(self) -> Dict[str, Any]:
        _, data = self._request_json("GET", "/api/health")
        return data

    def get_conversations(self) -> Dict[str, Any]:
        _, data = self._request_json("GET", "/api/conversations")
        return data

    def get_conversation(self, conv_id: str) -> Optional[Dict[str, Any]]:
        safe_id = urllib.parse.quote(conv_id, safe="")
        try:
            _, data = self._request_json("GET", f"/api/conversations/{safe_id}")
        except PortaHttpError as exc:
            if exc.status in (400, 404):
                return None
            raise
        if not isinstance(data, dict):
            return None
        traj = data.get("trajectory") if isinstance(data.get("trajectory"), dict) else {}
        tmeta = dict(traj.get("metadata") or {}) if isinstance(traj.get("metadata"), dict) else {}
        if not traj and not data.get("status"):
            return None
        return {
            "trajectoryId": str(traj.get("trajectoryId") or ""),
            "status": str(data.get("status") or ""),
            "stepCount": int(data.get("numTotalSteps") or 0),
            "createdTime": str(tmeta.get("createdAt") or ""),
            "workspaces": tmeta.get("workspaces") if isinstance(tmeta.get("workspaces"), list) else [],
            "annotations": {},
            "trajectoryMetadata": tmeta,
        }

    def create_conversation(
        self,
        workspace_uri: str = "",
        *,
        project_id: str = "",
        title: str = "",
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {}
        if (workspace_uri or "").strip():
            payload["workspaceFolderAbsoluteUri"] = workspace_uri.strip()
        if (project_id or "").strip():
            payload["projectId"] = project_id.strip()
        if (title or "").strip():
            payload["title"] = title.strip()
        _, data = self._request_json("POST", "/api/conversations", payload=payload)
        return data

    def get_models(self, timeout: float = 30.0) -> Dict[str, Any]:
        _, data = self._request_json("GET", "/api/models", timeout=max(float(timeout), float(self.timeout)))
        return data

    def get_steps_tail(self, conv_id: str, tail: int = 12) -> Dict[str, Any]:
        safe_id = urllib.parse.quote(conv_id, safe="")
        _, data = self._request_json("GET", f"/api/conversations/{safe_id}/steps?tail={int(tail)}")
        return data

    def post_message(
        self,
        conv_id: str,
        text: str,
        client_message_id: str,
        model: Optional[str] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        safe_id = urllib.parse.quote(conv_id, safe="")
        payload: Dict[str, Any] = {
            "items": [{"text": text}],
            "clientMessageId": client_message_id,
        }
        if model:
            payload["model"] = model
        return self._request_json("POST", f"/api/conversations/{safe_id}/messages", payload=payload)


DEFAULT_PORTA_TRANSPORT = (
    os.environ.get("PORTA_TRANSPORT")
    or os.environ.get("ANTIGRAVITY_TRANSPORT")
    or "direct"
).strip().lower()


class FallbackAntigravityClient:
    """双后端传输包装器：优先 direct（直连 Antigravity LS），不可用时回退 porta。

    幂等安全：
      - 只读方法（get_health / get_conversations / get_models / get_steps_tail）：
        primary 不可用或抛 PortaHttpError 时自动回退到 fallback。
      - 写方法（post_message）：
        仅在 primary 连接建立前失败（status == 0，未发出请求）时回退，HTTP 4xx/5xx 不盲目重发。
    """

    def __init__(
        self,
        primary: Any,
        fallback: Any,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self.active_transport: str = "direct"

    @staticmethod
    def _health_ok(health: Any) -> bool:
        if not isinstance(health, dict) or health.get("status") != "ok":
            return False
        servers = health.get("languageServers")
        return isinstance(servers, list) and len(servers) > 0

    def get_health(self) -> Dict[str, Any]:
        try:
            res = self.primary.get_health()
            if self._health_ok(res):
                self.active_transport = "direct"
                return res
        except PortaHttpError:
            pass
        res = self.fallback.get_health()
        self.active_transport = "porta"
        return res

    def _call_readonly(self, method_name: str, *args: Any, **kwargs: Any) -> Any:
        first, second = (
            (self.primary, self.fallback)
            if self.active_transport == "direct"
            else (self.fallback, self.primary)
        )
        first_label = "direct" if first is self.primary else "porta"
        second_label = "porta" if first is self.primary else "direct"
        try:
            res = getattr(first, method_name)(*args, **kwargs)
            self.active_transport = first_label
            return res
        except PortaHttpError:
            res = getattr(second, method_name)(*args, **kwargs)
            self.active_transport = second_label
            return res

    def get_conversations(self) -> Dict[str, Any]:
        return self._call_readonly("get_conversations")

    def get_conversation(self, conv_id: str) -> Optional[Dict[str, Any]]:
        return self._call_readonly("get_conversation", conv_id)

    def create_conversation(
        self,
        workspace_uri: str = "",
        *,
        project_id: str = "",
        title: str = "",
    ) -> Dict[str, Any]:
        if self.active_transport == "porta":
            return self.fallback.create_conversation(workspace_uri, project_id=project_id, title=title)
        try:
            return self.primary.create_conversation(workspace_uri, project_id=project_id, title=title)
        except PortaHttpError as exc:
            if exc.status != 0:
                raise
            self.active_transport = "porta"
            return self.fallback.create_conversation(workspace_uri, project_id=project_id, title=title)

    def get_models(self, timeout: float = 30.0) -> Dict[str, Any]:
        return self._call_readonly("get_models", timeout=timeout)

    def get_steps_tail(self, conv_id: str, tail: int = 12) -> Dict[str, Any]:
        return self._call_readonly("get_steps_tail", conv_id, tail=tail)

    def post_message(
        self,
        conv_id: str,
        text: str,
        client_message_id: str,
        model: Optional[str] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        if self.active_transport == "porta":
            return self.fallback.post_message(conv_id, text, client_message_id, model=model)
        try:
            return self.primary.post_message(conv_id, text, client_message_id, model=model)
        except PortaHttpError as exc:
            if exc.status != 0:
                raise
            self.active_transport = "porta"
            return self.fallback.post_message(conv_id, text, client_message_id, model=model)


def build_transport_client(
    backend: Optional[str] = None,
    *,
    fallback_to_porta: bool = True,
    base_url: str = DEFAULT_PORTA_BASE,
    target_app: str = "",
    timeout: float = 30.0,
) -> Any:
    """按配置构造传输客户端：默认 direct（带 porta 自动回退），可选 porta / direct-only。"""
    mode = (
        backend
        if backend is not None
        else (os.environ.get("PORTA_TRANSPORT") or os.environ.get("ANTIGRAVITY_TRANSPORT") or "direct")
    ).strip().lower()

    if mode == "porta":
        return PortaHttpClient(base_url=base_url, target_app=target_app, timeout=timeout)

    try:
        from antigravity_direct import AntigravityDirectClient  # noqa: WPS433
    except Exception:
        if fallback_to_porta and mode != "direct-only":
            return PortaHttpClient(base_url=base_url, target_app=target_app, timeout=timeout)
        raise

    direct_client = AntigravityDirectClient(target_app=target_app, timeout=timeout)
    if mode == "direct-only" or not fallback_to_porta:
        return direct_client
    porta_client = PortaHttpClient(base_url=base_url, target_app=target_app, timeout=timeout)
    return FallbackAntigravityClient(primary=direct_client, fallback=porta_client)


# ── Porta 腿适配器主体 ──────────────────────────────────────────────────────

class PortaAdapter:
    """统一选窗器 · Antigravity 腿适配器（默认直连，支持 Porta 回退）。"""

    LEG = "porta"

    def __init__(
        self,
        client: Optional[Any] = None,
        registry: Optional[PortaRegistry] = None,
        busy_window_sec: int = DEFAULT_BUSY_WINDOW_SEC,
        require_whitelist: bool = False,
        now_fn: Callable[[], float] = _utc_now_ts,
        sleep_fn: Callable[[float], None] = time.sleep,
        backend: Optional[str] = None,
        fallback_to_porta: bool = True,
    ) -> None:
        self.client = client if client is not None else build_transport_client(
            backend=backend,
            fallback_to_porta=fallback_to_porta,
        )
        self.registry = registry or PortaRegistry()
        self.busy_window_sec = int(busy_window_sec)
        self.require_whitelist = bool(require_whitelist)
        self._now = now_fn
        self._sleep = sleep_fn

    # ── 1. 桥存活闸 ────────────────────────────────────────────────────────

    def check_health(self) -> Tuple[bool, str, str]:
        """返回 (ok, host_id, detail)。必须 status=='ok' 且至少 1 个存活 LS。"""
        try:
            health = self.client.get_health()
        except PortaHttpError as exc:
            return False, "antigravity", str(exc)

        if health.get("status") != "ok":
            return False, "antigravity", f"Porta health 状态异常: {health.get('status')!r}"

        servers = health.get("languageServers")
        if not isinstance(servers, list) or len(servers) == 0:
            return False, "antigravity", "Porta 已启动但无存活 Antigravity Language Server 实例"

        app_dirs = sorted({str(s.get("appDataDir") or "antigravity") for s in servers if isinstance(s, dict)})
        host_id = "+".join(app_dirs) if app_dirs else "antigravity"
        return True, host_id, f"ok (languageServers={len(servers)})"

    # ── 2. 枚举与归一 ──────────────────────────────────────────────────────

    def _normalize_entry(
        self,
        conv_id: str,
        raw: Dict[str, Any],
        host_id: str,
        truncated: bool,
        now_ts: float,
    ) -> UnifiedCandidate:
        ann = raw.get("annotations") if isinstance(raw.get("annotations"), dict) else {}
        meta_obj = raw.get("trajectoryMetadata") if isinstance(raw.get("trajectoryMetadata"), dict) else {}

        # 标题读 annotations.title，备 summary（实测顶层无 title 键）
        display_title = str(ann.get("title") or raw.get("summary") or "").strip()

        # 工作区 URI：workspaces[0].workspaceFolderAbsoluteUri 或 trajectoryMetadata.workspaceUris[0]
        raw_uri = ""
        ws_list = raw.get("workspaces")
        if isinstance(ws_list, list) and ws_list:
            first_ws = ws_list[0]
            if isinstance(first_ws, dict) and first_ws.get("workspaceFolderAbsoluteUri"):
                raw_uri = str(first_ws["workspaceFolderAbsoluteUri"])
        if not raw_uri:
            ws_uris = meta_obj.get("workspaceUris")
            if isinstance(ws_uris, list) and ws_uris:
                raw_uri = str(ws_uris[0])
        cwd = decode_file_uri(raw_uri)

        project_name = str(raw.get("projectName") or "").strip()
        project_id = str(meta_obj.get("projectId") or "").strip()
        raw_status = str(raw.get("status") or "").strip()
        archived = bool(ann.get("archived", False))
        disk_only = bool(raw.get("_diskOnly", False)) or raw_status == STATUS_UNLOADED
        protected = self.registry.is_protected_workspace(cwd, project_name)

        # 计算 busySecondsAgo（基于 lastUserInputTime）
        last_input_ts = parse_iso_utc(raw.get("lastUserInputTime"))
        busy_sec: Optional[int] = None
        if last_input_ts is not None:
            busy_sec = max(0, int(now_ts - last_input_ts))

        # 登记册映射（只读合并稳定字段：alias / role / allow_peer_inject / expected_project_id）
        reg = self.registry.get(host_id, conv_id)
        alias = reg.alias if reg else None
        title = alias or display_title or conv_id[:8]

        # 判活与可达性状态机
        reachable = True
        unusable_reason: Optional[str] = None
        if archived:
            status = "archived"
            reachable = False
            unusable_reason = "archived"
        elif disk_only:
            status = "unloaded"
            reachable = False
            unusable_reason = "unloaded_disk_only"
        elif protected:
            status = "idle" if raw_status == STATUS_IDLE else ("running" if raw_status == STATUS_RUNNING else "unknown")
            reachable = False
            unusable_reason = "workspace_protected"
        elif raw_status == STATUS_IDLE:
            if busy_sec is not None and busy_sec < self.busy_window_sec:
                status = "busy_recent"
            else:
                status = "idle"
        elif raw_status == STATUS_RUNNING:
            status = "running"
        else:
            status = "unknown"
            reachable = False
            unusable_reason = f"unknown_status:{raw_status or 'empty'}"

        # 角色类别只对合格未标注行推导（GPT复审#2：默认peer是类别不是许可）；
        # 登记册显式类目始终优先；不合格行（保护/归档/未知态）＝unknown，资格闸另行拒绝。
        role = reg.role if reg else ("peer" if unusable_reason is None else "unknown")

        last_activity = str(raw.get("lastModifiedTime") or raw.get("createdTime") or "")
        return UnifiedCandidate(
            leg=self.LEG,
            hostId=host_id,
            id=conv_id,
            alias=alias,
            display_title=display_title,
            title=title,
            role=role,
            cwd=cwd,
            status=status,
            lastActivity=last_activity,
            busySecondsAgo=busy_sec,
            reachable=reachable,
            unusableReason=unusable_reason,
            truncated=truncated,
            meta={
                "stepCount": int(raw.get("stepCount") or 0),
                "lastModifiedTime": str(raw.get("lastModifiedTime") or ""),
                "createdTime": str(raw.get("createdTime") or ""),
                "projectName": project_name,
                "projectId": project_id,
                "trajectoryId": str(raw.get("trajectoryId") or ""),
                "rootConversationId": str(meta_obj.get("rootConversationId") or conv_id),
                "rawStatus": raw_status,
                "lastUserInputTime": str(raw.get("lastUserInputTime") or ""),
                "archived": archived,
                "diskOnly": disk_only,
                "protectedWorkspace": protected,
                "allowPeerInject": bool(reg.allow_peer_inject) if reg else False,
                "expectedProjectId": reg.expected_project_id if reg else None,
                "registered": reg is not None,
                "lastActivitySource": "porta.lastModifiedTime(UTC)",
            },
        )

    def enumerate(self) -> EnumerateResult:
        """枚举 Porta 全部候选（保留不可投原因供 verify_target / 诊断使用）。"""
        ok, host_id, detail = self.check_health()
        if not ok:
            return EnumerateResult(
                ok=False, code=EXIT_ENV, hostId=host_id, candidates=[],
                truncated=False, total_raw=0, error="porta_unhealthy", detail=detail,
            )

        try:
            resp = self.client.get_conversations()
        except PortaHttpError as exc:
            return EnumerateResult(
                ok=False, code=EXIT_ENV, hostId=host_id, candidates=[],
                truncated=False, total_raw=0, error="conversations_fetch_failed", detail=str(exc),
            )

        summaries = resp.get("trajectorySummaries")
        if not isinstance(summaries, dict):
            return EnumerateResult(
                ok=False, code=EXIT_ENV, hostId=host_id, candidates=[],
                truncated=False, total_raw=0, error="invalid_payload",
                detail="Porta /api/conversations 缺少 trajectorySummaries 字典",
            )

        total_raw = len(summaries)
        truncated = total_raw >= PORTA_MAX_CONVERSATIONS
        now_ts = self._now()

        cands: List[UnifiedCandidate] = []
        for conv_id, obj in summaries.items():
            if not isinstance(obj, dict):
                continue
            cands.append(self._normalize_entry(str(conv_id), obj, host_id, truncated, now_ts))

        # 按 lastActivity 降序（仅作展示排序，绝不用于自动挑选！）
        cands.sort(key=lambda c: (parse_iso_utc(c.lastActivity) or 0.0, c.id), reverse=True)
        return EnumerateResult(
            ok=True, code=EXIT_OK, hostId=host_id, candidates=cands,
            truncated=truncated, total_raw=total_raw,
        )

    def _hydrate_missing_candidate(self, conv_id: str, er: EnumerateResult) -> Optional[UnifiedCandidate]:
        """摘要列表漏项（如刚建的 0 步新窗或超 100 条窗口）时，按单窗详情补齐候选再过同一投递闸。"""
        want = (conv_id or "").strip()
        if not want or not er.ok:
            return None
        if any(c.id == want for c in er.candidates):
            return None
        getter = getattr(self.client, "get_conversation", None)
        if not callable(getter):
            return None
        try:
            raw = getter(want)
        except PortaHttpError:
            return None
        if not isinstance(raw, dict):
            return None
        cand = self._normalize_entry(want, raw, er.hostId, er.truncated, self._now())
        er.candidates.append(cand)
        return cand

    # ── 3. 用户 §12 卡片预排除＋重名副标生成 ──────────────────────────────

    @staticmethod
    def filter_for_card(
        candidates: Sequence[UnifiedCandidate],
        show_archived: bool = False,
    ) -> List[UnifiedCandidate]:
        """用户 v1.0 §12 定调：组卡前脚本预排除归档/冷/受保护等不可投项，活跃集镜像侧边栏。"""
        out: List[UnifiedCandidate] = []
        for c in candidates:
            if c.reachable:
                out.append(c)
            elif show_archived and c.unusableReason == "archived":
                out.append(c)
        return out

    @staticmethod
    def build_card_options(
        candidates: Sequence[UnifiedCandidate],
        show_archived: bool = False,
    ) -> List[Dict[str, Any]]:
        """生成面向用户的卡片选项列表：标题大字优先，仅同标题重名行自动补消歧副标。"""
        active = PortaAdapter.filter_for_card(candidates, show_archived=show_archived)
        title_counts: Dict[str, int] = {}
        for c in active:
            key = normalize_text(c.title)
            title_counts[key] = title_counts.get(key, 0) + 1

        status_cn = {
            "idle": "空闲",
            "running": "思考中",
            "busy_recent": "刚有输入",
            "archived": "已归档",
        }

        options: List[Dict[str, Any]] = []
        for c in active:
            badge = status_cn.get(c.status, c.status)
            dup = title_counts.get(normalize_text(c.title), 0) > 1
            if dup:
                ws_short = os.path.basename(c.cwd) if c.cwd else (c.meta.get("projectName") or "无工作区")
                short_time = c.lastActivity[5:16].replace("T", " ") if len(c.lastActivity) >= 16 else c.lastActivity
                subtitle = f"{badge} · {short_time} · {ws_short} · #{c.id[:4]}"
            else:
                subtitle = badge
            options.append({
                "label": c.title,
                "subtitle": subtitle,
                "mergeKey": list(c.merge_key),
                "id": c.id,
                "leg": c.leg,
                "status": c.status,
                "duplicatedTitle": dup,
            })
        return options

    # ── 4. 统一投前校验 verify_target（四层保护核心闸） ────────────────────

    def verify_target(
        self,
        conv_id: str,
        enum_result: Optional[EnumerateResult] = None,
        *,
        allow_protected: bool = False,
        allow_running: bool = False,
        force_busy: bool = False,
        require_whitelist: Optional[bool] = None,
    ) -> VerifyResult:
        """所有入口（显式 ID/别名/关键字/卡片选中）必须复用的同一投前校验。"""
        er = enum_result if enum_result is not None else self.enumerate()
        if not er.ok:
            return VerifyResult(False, er.code, None, er.error or "porta_unhealthy", er.detail)

        want = (conv_id or "").strip()
        if not want:
            return VerifyResult(False, EXIT_TARGET_INVALID, None, "empty_id", "convId 为空")

        # 拦截误传 trajectoryId（验收场景 #9）
        for c in er.candidates:
            traj_id = c.meta.get("trajectoryId")
            if traj_id and traj_id == want and c.id != want:
                return VerifyResult(
                    False, EXIT_TARGET_INVALID, None, "trajectory_id_not_conv_id",
                    f"传入的是 trajectoryId（{want[:8]}…），不是可投递的 convId（正确 convId={c.id[:8]}…）",
                )

        hit = next((c for c in er.candidates if c.id == want), None)
        if hit is None:
            hit = self._hydrate_missing_candidate(want, er)
        if hit is None:
            return VerifyResult(
                False, EXIT_TARGET_INVALID, None, "not_found",
                f"Porta 会话列表中找不到 convId={want}（可能已关闭、或超出 100 条窗口）",
            )

        # 排除：归档 / _diskOnly(UNLOADED) / 未知状态
        if hit.meta.get("archived"):
            return VerifyResult(False, EXIT_TARGET_INVALID, hit, "archived", f"会话已归档，禁止投递：{hit.title}")
        if hit.meta.get("diskOnly"):
            return VerifyResult(
                False, EXIT_TARGET_INVALID, hit, "unloaded_disk_only",
                f"会话仅在磁盘未载入内存（UNLOADED/_diskOnly），严禁直投：{hit.id[:8]}",
            )

        # 层 2：受保护工作区硬隔离（保护闸红线）
        if hit.meta.get("protectedWorkspace") and not allow_protected:
            return VerifyResult(
                False, EXIT_TARGET_INVALID, hit, "workspace_protected",
                f"命中受保护工作区（project={hit.meta.get('projectName') or hit.cwd}），未显式授权拒绝投递",
            )

        if hit.status == "unknown":
            return VerifyResult(
                False, EXIT_TARGET_INVALID, hit, hit.unusableReason or "unknown_status",
                f"会话状态未知（{hit.meta.get('rawStatus')}），拒投",
            )

        # 层 3：projectId 一致性校验（防抄错/漂移）
        expected_pid = hit.meta.get("expectedProjectId")
        actual_pid = hit.meta.get("projectId")
        if expected_pid and actual_pid and expected_pid != actual_pid:
            return VerifyResult(
                False, EXIT_TARGET_INVALID, hit, "project_id_mismatch",
                f"登记 expected_project_id={expected_pid} 与当前 projectId={actual_pid} 不符，拒投",
            )

        # 层 1：白名单检查（按配置开启）
        need_wl = self.require_whitelist if require_whitelist is None else require_whitelist
        if need_wl and not hit.meta.get("allowPeerInject"):
            return VerifyResult(
                False, EXIT_TARGET_INVALID, hit, "not_whitelisted",
                f"会话「{hit.title}」未加入 allow_peer_inject 白名单，需经用户选窗卡确认后再登记",
            )

        # 判活与忙窗检查（验收场景 #8；Porta 服务端本身不拦 RUNNING！）
        if hit.status == "running" and not allow_running:
            return VerifyResult(
                False, EXIT_BUSY, hit, "target_running",
                f"目标会话「{hit.title}」正在运行（RUNNING），Porta 服务端不拦并发，已拒绝注入",
            )
        if hit.status == "busy_recent" and not force_busy:
            return VerifyResult(
                False, EXIT_BUSY, hit, "busy_recent_input",
                f"目标会话「{hit.title}」{hit.busySecondsAgo}s 前刚有用户输入（<{self.busy_window_sec}s 忙窗），未加 --force 拒投",
            )

        return VerifyResult(True, EXIT_OK, hit, "verified", "ok")

    # ── 5. 关键字确定性子串匹配＋寻址解析 ─────────────────────────────────

    def match_keyword(
        self,
        keyword: str,
        candidates: Sequence[UnifiedCandidate],
        *,
        include_protected: bool = False,
    ) -> List[UnifiedCandidate]:
        """确定性子串匹配（大小写不敏感、Unicode 规范化、URI 已解码）；禁编辑距离/拼音直投。"""
        kw = normalize_text(keyword)
        if not kw:
            return []
        pool = [
            c for c in candidates
            if not c.meta.get("archived")
            and not c.meta.get("diskOnly")
            and (include_protected or not c.meta.get("protectedWorkspace"))
        ]
        seen = set()
        hits: List[UnifiedCandidate] = []
        for c in pool:
            if c.merge_key in seen:
                continue
            fields = (
                c.alias or "",
                c.display_title,
                c.cwd,
                str(c.meta.get("projectName") or ""),
            )
            matched = any(kw in normalize_text(f) for f in fields if f)
            if not matched and len(kw) >= 4 and c.id.lower().startswith(kw):
                matched = True
            if matched:
                seen.add(c.merge_key)
                hits.append(c)
        return hits

    def resolve(
        self,
        *,
        explicit_id: str = "",
        alias_or_name: str = "",
        keyword: str = "",
        allow_protected: bool = False,
        allow_running: bool = False,
        force_busy: bool = False,
    ) -> ResolveResult:
        """统一寻址入口：显式 ID > 精确别名 > 关键字 > 绑定窗 > 唯一活跃候选；守「绝不猜」。"""
        er = self.enumerate()
        if not er.ok:
            return ResolveResult(False, er.code, None, [], "health", er.detail, truncated=False)

        cands = er.candidates
        active = self.filter_for_card(cands, show_archived=False)

        # 入口 A：显式 convId（无论 truncated 与否，精确 ID 仍过同一 verify_target）
        if explicit_id.strip():
            vr = self.verify_target(
                explicit_id.strip(), er,
                allow_protected=allow_protected,
                allow_running=allow_running,
                force_busy=force_busy,
            )
            if vr.ok:
                return ResolveResult(True, EXIT_OK, vr.candidate, [vr.candidate], "explicit_id", "点名命中（convId）", er.truncated)
            return ResolveResult(False, vr.code, vr.candidate, active, "explicit_id", vr.detail, er.truncated)

        # 入口 B：精确别名（重复别名绝不取首条，返完整歧义且顺序无关！）
        if alias_or_name.strip():
            want = alias_or_name.strip()
            reg_hits = self.registry.find_by_alias(er.hostId, want)
            if len(reg_hits) > 1:
                ids = sorted({e.conv_id for e in reg_hits})
                dup_cands = [c for c in cands if c.id in ids]
                dup_cands.sort(key=lambda c: c.id)
                return ResolveResult(
                    False, EXIT_AMBIGUOUS, None, dup_cands, "alias_duplicate",
                    f"登记册存在 {len(ids)} 条重复别名「{want}」，拒绝顺序猜测", er.truncated,
                )
            if len(reg_hits) == 1:
                # 还要检查是否与另一条活跃会话的 display_title 碰撞（v1.0 §8 场景 #1）
                target_id = reg_hits[0].conv_id
                title_collisions = [
                    c for c in active
                    if c.id != target_id and normalize_text(c.display_title) == normalize_text(want)
                ]
                if title_collisions:
                    both = sorted(
                        [c for c in cands if c.id == target_id] + title_collisions,
                        key=lambda c: c.id,
                    )
                    return ResolveResult(
                        False, EXIT_AMBIGUOUS, None, both, "alias_title_collision",
                        f"别名「{want}」与另一条活跃会话标题同名，需用户确认", er.truncated,
                    )
                vr = self.verify_target(
                    target_id, er,
                    allow_protected=allow_protected,
                    allow_running=allow_running,
                    force_busy=force_busy,
                )
                if vr.ok:
                    return ResolveResult(True, EXIT_OK, vr.candidate, [vr.candidate], "alias", f"别名命中「{want}」", er.truncated)
                return ResolveResult(False, vr.code, vr.candidate, active, "alias", vr.detail, er.truncated)

            # 登记册无精确别名，退化为按标题精确匹配（非截断且唯一才放行）
            exact_title = [c for c in active if normalize_text(c.display_title) == normalize_text(want)]
            if len(exact_title) == 1:
                if er.truncated:
                    return ResolveResult(
                        False, EXIT_AMBIGUOUS, None, exact_title, "truncated_block",
                        "Porta 会话列表已达 100 条截断上限，禁止非 ID 唯一自动放行，请确认", True,
                    )
                vr = self.verify_target(
                    exact_title[0].id, er,
                    allow_protected=allow_protected,
                    allow_running=allow_running,
                    force_busy=force_busy,
                )
                if vr.ok:
                    return ResolveResult(True, EXIT_OK, vr.candidate, [vr.candidate], "exact_title", f"精确标题命中「{want}」", False)
                return ResolveResult(False, vr.code, vr.candidate, active, "exact_title", vr.detail, False)
            if len(exact_title) > 1:
                return ResolveResult(
                    False, EXIT_AMBIGUOUS, None, exact_title, "title_duplicate",
                    f"存在 {len(exact_title)} 条同名活跃对话「{want}」，需卡片点选", er.truncated,
                )
            return ResolveResult(False, EXIT_NO_TARGET, None, active, "alias_not_found", f"未找到别名或标题「{want}」", er.truncated)

        # 入口 C：关键字确定性子串匹配（v1.0 §5.2）
        if keyword.strip():
            # 先查受保护工作区是否命中（若是且未授权，给明确拦截提示而不是沉默 0 命中）
            all_hits = self.match_keyword(keyword, cands, include_protected=True)
            safe_hits = [c for c in all_hits if not c.meta.get("protectedWorkspace")]
            prot_hits = [c for c in all_hits if c.meta.get("protectedWorkspace")]

            if not safe_hits and prot_hits and not allow_protected:
                return ResolveResult(
                    False, EXIT_TARGET_INVALID, prot_hits[0], [], "keyword_protected_blocked",
                    f"关键字「{keyword}」仅命中受保护工作区（{prot_hits[0].meta.get('projectName') or prot_hits[0].cwd}），已拦截，派发 0 次",
                    er.truncated,
                )
            hits = all_hits if allow_protected else safe_hits
            if len(hits) == 0:
                return ResolveResult(False, EXIT_NO_TARGET, None, active, "keyword_no_match", f"关键字「{keyword}」无匹配活跃对话", er.truncated)
            if len(hits) > 1:
                return ResolveResult(
                    False, EXIT_AMBIGUOUS, None, hits, "keyword_ambiguous",
                    f"关键字「{keyword}」命中 {len(hits)} 条对话，请从命中子集卡片点选", er.truncated,
                )
            if er.truncated:
                return ResolveResult(
                    False, EXIT_AMBIGUOUS, None, hits, "truncated_block",
                    f"Porta 列表已达 {PORTA_MAX_CONVERSATIONS} 条截断上限，禁止关键字自动放行，请卡片确认", True,
                )
            vr = self.verify_target(
                hits[0].id, er,
                allow_protected=allow_protected,
                allow_running=allow_running,
                force_busy=force_busy,
            )
            if vr.ok:
                return ResolveResult(True, EXIT_OK, vr.candidate, [vr.candidate], "keyword_unique", f"关键字「{keyword}」唯一命中", False)
            return ResolveResult(False, vr.code, vr.candidate, hits, "keyword_unique", vr.detail, False)

        # 入口 D：未点名 → 优先检查唯一 bound 窗，否则检查唯一活跃候选
        bounds = self.registry.bound_entries(er.hostId)
        if len(bounds) == 1:
            vr = self.verify_target(
                bounds[0].conv_id, er,
                allow_protected=allow_protected,
                allow_running=allow_running,
                force_busy=force_busy,
            )
            if vr.ok:
                return ResolveResult(True, EXIT_OK, vr.candidate, [vr.candidate], "bound", "命中唯一绑定协作窗", er.truncated)
            return ResolveResult(False, vr.code, vr.candidate, active, "bound", f"绑定窗失效：{vr.detail}", er.truncated)

        if er.truncated:
            return ResolveResult(
                False, EXIT_AMBIGUOUS, None, active, "truncated_block",
                f"Porta 列表已达 {PORTA_MAX_CONVERSATIONS} 条截断上限，禁止无点名自动放行", True,
            )

        pool = [c for c in active if (not self.require_whitelist or c.meta.get("allowPeerInject"))]
        if len(pool) == 0:
            return ResolveResult(False, EXIT_NO_TARGET, None, [], "no_active", "没有可投递的活跃 Porta 对话", False)
        if len(pool) > 1:
            return ResolveResult(
                False, EXIT_AMBIGUOUS, None, pool, "multiple_active",
                f"存在 {len(pool)} 条可投活跃对话，绝不按最近活动猜，请点名或选卡", False,
            )
        vr = self.verify_target(
            pool[0].id, er,
            allow_protected=allow_protected,
            allow_running=allow_running,
            force_busy=force_busy,
        )
        if vr.ok:
            return ResolveResult(True, EXIT_OK, vr.candidate, [vr.candidate], "unique_active", "唯一活跃候选", False)
        return ResolveResult(False, vr.code, vr.candidate, pool, "unique_active", vr.detail, False)

    # ── 6. 投递＋投后 /steps?tail= 真证据核验 ──────────────────────────────

    @staticmethod
    def _extract_user_step_text(step: Dict[str, Any]) -> str:
        ui = step.get("userInput")
        if not isinstance(ui, dict):
            return ""
        parts: List[str] = []
        items = ui.get("items")
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and it.get("text"):
                    parts.append(str(it["text"]))
        if not parts and ui.get("userResponse"):
            parts.append(str(ui["userResponse"]))
        return "\n".join(parts)

    @staticmethod
    def _extract_reply_text(step: Dict[str, Any]) -> str:
        pr = step.get("plannerResponse")
        if not isinstance(pr, dict):
            return ""
        return str(pr.get("response") or pr.get("modifiedResponse") or "").strip()

    @staticmethod
    def _extract_error_message(step: Dict[str, Any]) -> str:
        """提取 CORTEX_STEP_TYPE_ERROR_MESSAGE 中的原始 shortError（尽量保真不改写）。"""
        em = step.get("errorMessage")
        if isinstance(em, dict):
            err = em.get("error")
            if isinstance(err, dict):
                for key in ("shortError", "modelErrorMessage", "userErrorMessage", "message", "fullError"):
                    val = err.get(key)
                    if isinstance(val, str) and val.strip():
                        return val.strip()
            for key in ("shortError", "message", "text"):
                val = em.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
        elif isinstance(em, str) and em.strip():
            return em.strip()
        return STEP_ERROR_MESSAGE

    def _resolve_default_model(self) -> Tuple[Optional[str], str]:
        """为空窗向 Porta /api/models 解析默认模型；失败必须明确返回错误，严禁静默降级。"""
        if not hasattr(self.client, "get_models"):
            return None, "client_missing_get_models"
        try:
            data = self.client.get_models()
        except Exception as exc:  # noqa: BLE001
            return None, f"get_models_failed: {exc}"
        if not isinstance(data, dict):
            return None, "invalid_models_payload"

        default_cfg = data.get("defaultOverrideModelConfig")
        if isinstance(default_cfg, dict):
            moa = default_cfg.get("modelOrAlias")
            if isinstance(moa, dict):
                m = str(moa.get("model") or "").strip()
                if m:
                    return m, "defaultOverrideModelConfig"

        configs = data.get("clientModelConfigs")
        if isinstance(configs, list):
            recommended = [c for c in configs if isinstance(c, dict) and c.get("isRecommended") is True]
            for pool in (recommended, configs):
                for item in pool:
                    if not isinstance(item, dict):
                        continue
                    moa = item.get("modelOrAlias")
                    if isinstance(moa, dict):
                        m = str(moa.get("model") or "").strip()
                        if m:
                            return m, "clientModelConfigs"

        return None, "default_model_empty_in_response"

    def _inspect_delivery_steps(
        self,
        conv_id: str,
        pre_step: int,
        body_fingerprint: str,
        client_message_id: str,
        # 默认扫描本轮末尾 24 步假设；若极端单轮工具调用超多导致错误步被顶出尾部，需按需调大 tail
        tail: int = 24,
    ) -> Dict[str, Any]:
        """查 /steps?tail= 核实正文指纹是否落盘、是否已有新回复，以及本轮新增步中是否出现 ERROR_MESSAGE。"""
        data = self.client.get_steps_tail(conv_id, tail=tail)
        offset = int(data.get("offset") or 0)
        step_count = int(data.get("stepCount") or 0)
        steps = data.get("steps") if isinstance(data.get("steps"), list) else []

        matched_user_idx: Optional[int] = None
        matched_cid = False
        matched_fp = False

        for i, step in enumerate(steps):
            if not isinstance(step, dict):
                continue
            abs_idx = offset + i
            if abs_idx < pre_step:
                continue
            if step.get("type") != STEP_USER_INPUT:
                continue
            step_core = extract_body_fingerprint(self._extract_user_step_text(step))
            fp_ok = bool(body_fingerprint) and (step_core == body_fingerprint)  # 全长核心对称比对（GPT复审#1）
            cid_ok = bool(client_message_id) and (step.get("clientMessageId") == client_message_id)
            # 扫全批新增step：优先正文＋CID双命中；异CID同文在先不得break漏掉后面正确step（GPT桥复审#1）
            if fp_ok and cid_ok:
                matched_user_idx = abs_idx
                matched_fp = True
                matched_cid = True
                break
            if fp_ok and matched_user_idx is None:
                matched_user_idx = abs_idx
                matched_fp = True
                matched_cid = False  # 仅同文待核：桥层按 association_missing 分流，不产证据

        # 扫描本轮 tail 内（abs_idx >= pre_step）所有 ERROR_MESSAGE，不限于紧跟 USER_INPUT 的那一条
        error_step_idx: Optional[int] = None
        short_error = ""
        fallback_err_idx: Optional[int] = None
        fallback_err_msg = ""
        for i, step in enumerate(steps):
            if not isinstance(step, dict):
                continue
            abs_idx = offset + i
            if abs_idx < pre_step:
                continue
            if step.get("type") != STEP_ERROR_MESSAGE:
                continue
            msg = self._extract_error_message(step)
            if matched_user_idx is not None and abs_idx > matched_user_idx:
                if error_step_idx is None:
                    error_step_idx = abs_idx
                    short_error = msg
            elif fallback_err_idx is None:
                fallback_err_idx = abs_idx
                fallback_err_msg = msg
        if error_step_idx is None and fallback_err_idx is not None:
            error_step_idx = fallback_err_idx
            short_error = fallback_err_msg

        reply_idx: Optional[int] = None
        reply_text = ""
        if matched_user_idx is not None:
            for i, step in enumerate(steps):
                if not isinstance(step, dict):
                    continue
                abs_idx = offset + i
                if abs_idx <= matched_user_idx:
                    continue
                if step.get("type") == STEP_PLANNER_RESPONSE and step.get("status") == STEP_STATUS_DONE:
                    rt = self._extract_reply_text(step)
                    if rt:
                        reply_idx = abs_idx
                        reply_text = rt

        return {
            "stepCount": step_count,
            "userStepIndex": matched_user_idx,
            "matchedBodyFingerprint": matched_fp,
            "matchedClientMessageId": matched_cid,
            "replyStepIndex": reply_idx,
            "replyHead": reply_text[:160],
            "hasReply": bool(reply_text),
            "errorStepIndex": error_step_idx,
            "shortError": short_error,
        }

    def deliver(self, conv_id: str, text: str, **options) -> Tuple[int, Dict[str, Any]]:
        code, info = self._deliver_impl(conv_id, text, **options)
        if options.get("dry_run"):
            info.update(status=None, resultKnown=False)
            return code, info

        http = info.get("http") or 0
        stage = info.get("stage")
        has_agent_error = (stage == "agent_error") or (info.get("error_step_index") is not None)
        landed = bool(info.get("matchedBodyFingerprint")) and not has_agent_error
        rejected = stage in {
            "validate",
            "binding_check",
            "final_reverify",
            "envelope_check",
            "model_resolve",
            "agent_error",
        }
        rejected = rejected or (stage == "verify_target" and code != EXIT_ENV)
        rejected = rejected or (400 <= http < 500 and http != 408)
        err_token = (
            (info.get("shortError") or info.get("reason"))
            if has_agent_error
            else (info.get("reason") if rejected else None)
        )
        info.update(receipt_tri.report(
            "porta", conv_id, landed=landed, accepted=True if 200 <= http < 300 else None,
            reply=bool(info.get("replyStepIndex") is not None) and not has_agent_error,
            error=err_token, reason=info.get("reason") or "",
        ))
        if landed:
            info["verified"] = True
        elif has_agent_error or stage == "model_resolve":
            info["verified"] = False
        return code, info

    def _deliver_impl(
        self,
        conv_id: str,
        text: str,
        *,
        peer_agent: str,
        dry_run: bool = False,
        allow_protected: bool = False,
        allow_running: bool = False,
        force_busy: bool = False,
        wait_for_reply: bool = True,
        poll_timeout_sec: float = DEFAULT_POLL_TIMEOUT_SEC,
        poll_interval_sec: float = DEFAULT_POLL_INTERVAL_SEC,
        expected_host: Optional[str] = None,
        expected_role: Optional[str] = None,
        expected_cwd: Optional[str] = None,
        binding: Optional[str] = None,
        from_addr: Optional[str] = None,
        confirmed: bool = False,
        confirmed_by: str = "",
        confirmed_basis: str = "",
        task: Optional[Dict[str, Any]] = None,
        auto_tier: bool = True,
        model: Optional[str] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        """投递前二次 verify_target → 强制 ORIGIN 幂等＋clientMessageId → 投后 /steps?tail= 真核验。
        expected_host/role/cwd＝选中键完整地址（GPT桥复审#2）：在真正用于 POST 的这次快照上终验，dry-run 同闸。"""
        if not (text or "").strip():
            return EXIT_ENV, {"ok": False, "code": EXIT_ENV, "stage": "validate", "reason": "empty_text", "at": _iso_stamp(self._now())}
        if not (peer_agent or "").strip():
            return EXIT_ENV, {"ok": False, "code": EXIT_ENV, "stage": "validate", "reason": "missing_peer_agent", "at": _iso_stamp(self._now())}

        # 投前二次复验（防选完卡片犹豫期间窗变 RUNNING/关闭/归档）；同一份枚举既供复验也供 POST（GPT桥复审#2）
        er = self.enumerate()
        if er.ok and conv_id and not any(c.id == conv_id.strip() for c in er.candidates):
            self._hydrate_missing_candidate(conv_id.strip(), er)

        # 投前现查绑定（单一正本 binding_verdict：排归档、按 lastModifiedTime 排、无关新窗放行、支持人点名确认）
        _binding = (binding if binding is not None else os.environ.get("PORTA_BINDING", "")).strip()
        rows = [
            {
                "id": c.id,
                "title": c.title,
                "cwd": c.cwd,
                "project": (c.meta or {}).get("projectId") or "",
                "last": (c.meta or {}).get("lastModifiedTime")
                or ("" if int((c.meta or {}).get("stepCount") or 0) <= 0 else c.lastActivity),
                "created": (c.meta or {}).get("createdTime") or "",
                "stepCount": (c.meta or {}).get("stepCount"),
                "archived": (c.status == "archived") or (getattr(c, "unusableReason", None) == "archived"),
                "reachable": c.reachable,
            }
            for c in er.candidates
        ]
        chk = binding_verdict(
            _binding,
            conv_id,
            rows,
            confirmed=confirmed,
            confirmed_by=confirmed_by,
            confirmed_basis=confirmed_basis,
            task=task,
        )
        if not chk["ok"]:
            return EXIT_TARGET_INVALID, {
                "ok": False, "code": EXIT_TARGET_INVALID, "stage": "binding_check",
                "reason": chk["reason"], "newer": chk.get("newer"), "convId": conv_id,
                "leg": self.LEG, "at": _iso_stamp(self._now()),
            }

        vr = self.verify_target(
            conv_id,
            er,
            allow_protected=allow_protected,
            allow_running=allow_running,
            force_busy=force_busy,
        )
        if not vr.ok or vr.candidate is None:
            return vr.code, {
                "ok": False,
                "code": vr.code,
                "stage": "verify_target",
                "reason": vr.reason,
                "detail": vr.detail,
                "leg": self.LEG,
                "convId": conv_id,
                "truncated": er.truncated,
                "hostId": er.hostId,
                "at": _iso_stamp(self._now()),
            }

        cand = vr.candidate
        # 终验在真正用于 POST 的这次快照上（GPT桥复审#2）：完整选中键/角色/选窗cwd，dry-run 同闸
        if expected_host is not None and cand.hostId != expected_host:
            return EXIT_TARGET_INVALID, {"ok": False, "code": EXIT_TARGET_INVALID, "stage": "final_reverify",
                                          "reason": "host_mismatch", "detail": "POST前快照host已漂移", "leg": self.LEG,
                                          "convId": conv_id, "hostId": cand.hostId, "at": _iso_stamp(self._now())}
        if expected_role is not None:
            sel_role = expected_role.strip()
            fresh_role = (cand.role or "").strip()
            # 干跑真投共用slot角色门（GPT终审）：选中或快照身份未知→待证据2；非peer白名单或角色漂移→权威6
            if sel_role in ("", "unknown") or fresh_role in ("", "unknown"):
                return EXIT_ENV, {"ok": False, "code": EXIT_ENV, "stage": "final_reverify",
                                  "reason": "identity_missing", "detail": "选中或POST前快照身份未知，待补证据", "leg": self.LEG,
                                  "convId": conv_id, "at": _iso_stamp(self._now())}
            if sel_role != "peer" or fresh_role != sel_role:
                return EXIT_TARGET_INVALID, {"ok": False, "code": EXIT_TARGET_INVALID, "stage": "final_reverify",
                                              "reason": "role_mismatch", "detail": "选中非peer白名单或POST前快照角色已变更", "leg": self.LEG,
                                              "convId": conv_id, "at": _iso_stamp(self._now())}
        if expected_cwd is not None:
            import codex_picker_adapter as _cxa  # 路径键单一正本（UNC/大小写/分隔符同口径）
            # 显式空cwd也参加路径键比较（选中空cwd≠无约束，GPT第三轮#2）
            if _cxa.fs_path_key(cand.cwd or "") != _cxa.fs_path_key(expected_cwd):
                return EXIT_TARGET_INVALID, {"ok": False, "code": EXIT_TARGET_INVALID, "stage": "final_reverify",
                                              "reason": "cwd_drift", "detail": "POST前快照工作区已漂移", "leg": self.LEG,
                                              "convId": conv_id, "at": _iso_stamp(self._now())}
        sender = (from_addr if from_addr is not None else os.environ.get("KIT_FROM_ADDR", "")).strip()
        tier_filled = False
        body_text = text
        if auto_tier:
            body_text, tier_filled = msg_envelope.ensure_tier_tag(text)
        try:
            wrapped = msg_envelope.for_delivery(body_text, from_addr=sender,
                                                to_addr=msg_envelope.addr(self.LEG, cand.hostId, cand.id),
                                                peer_agent=peer_agent)
        except ValueError as exc:
            return EXIT_TARGET_INVALID, {"ok": False, "stage": "envelope_check", "reason": "invalid_envelope",
                                         "detail": str(exc), "convId": cand.id, "leg": self.LEG}
        body_fp = extract_body_fingerprint(wrapped)
        cid = new_client_message_id()
        pre_step = int(cand.meta.get("stepCount") or 0)

        # 模型决策：老窗（pre_step > 0）一律不强传 model，仅在空窗或显式指定时传；空窗取默认失败严禁静默降级
        explicit_model = (model or "").strip()
        model_used: Optional[str] = None
        if explicit_model:
            model_used = explicit_model
        elif pre_step == 0:
            resolved_model, resolve_detail = self._resolve_default_model()
            if not resolved_model:
                return EXIT_MODEL_RESOLVE_FAIL, {
                    "at": _iso_stamp(self._now()),
                    "ok": False,
                    "code": EXIT_MODEL_RESOLVE_FAIL,
                    "stage": "model_resolve",
                    "reason": "default_model_resolve_failed",
                    "detail": resolve_detail,
                    "leg": self.LEG,
                    "hostId": cand.hostId,
                    "convId": cand.id,
                    "title": cand.title,
                    "cwd": cand.cwd,
                    "role": cand.role,
                    "peerAgent": peer_agent,
                    "clientMessageId": cid,
                    "preStep": pre_step,
                    "model_used": None,
                    "error_step_index": None,
                    "shortError": "",
                }
            model_used = resolved_model

        base_receipt: Dict[str, Any] = {
            "at": _iso_stamp(self._now()),
            "leg": self.LEG,
            "hostId": cand.hostId,
            "convId": cand.id,
            "title": cand.title,
            "cwd": cand.cwd,
            "role": cand.role,
            "peerAgent": peer_agent,
            "clientMessageId": cid,
            "preStep": pre_step,
            "chars": len(wrapped),
            "truncated": cand.truncated,
            "bindingVerdict": chk.get("reason"),
            "model_used": model_used,
            "error_step_index": None,
            "shortError": "",
        }
        if tier_filled:
            base_receipt["tierTagAutoFilled"] = True
            base_receipt["tierTag"] = "判断"
        if chk.get("reason") == "human_confirmed":
            base_receipt["humanConfirmation"] = {
                "by": chk.get("confirmed_by"),
                "basis": chk.get("confirmed_basis"),
                "at": chk.get("confirmed_at"),
            }
        if chk.get("ignored_newer"):
            base_receipt["ignoredNewerNotice"] = chk.get("notice") or ""

        if dry_run:
            return EXIT_OK, dict(
                base_receipt,
                ok=True,
                code=EXIT_OK,
                stage="dry_run",
                reason="dry_run_verified",
                bodyFingerprint=hashlib.sha1(body_fp.encode("utf-8")).hexdigest()[:16],  # 摘要而非全长正文（GPT桥复审#1建议）
                preview=wrapped[:240],
            )

        try:
            if model_used:
                http_status, resp = self.client.post_message(cand.id, wrapped, cid, model=model_used)
            else:
                http_status, resp = self.client.post_message(cand.id, wrapped, cid)
        except PortaHttpError as exc:
            return EXIT_DELIVER_VERIFY_FAIL, dict(
                base_receipt,
                ok=False,
                code=EXIT_DELIVER_VERIFY_FAIL,
                stage="post_message",
                reason="http_error",
                http=exc.status,
                detail=str(exc),
            )

        if http_status < 200 or http_status >= 300:
            return EXIT_DELIVER_VERIFY_FAIL, dict(
                base_receipt,
                ok=False,
                code=EXIT_DELIVER_VERIFY_FAIL,
                stage="post_message",
                reason="non_2xx",
                http=http_status,
                detail=str(resp)[:200],
            )

        # 投后有界轮询：核 stepCount 增长 ＋ /steps?tail= 命中正文指纹 ＋ 全量扫本轮 ERROR_MESSAGE
        deadline = self._now() + max(0.0, float(poll_timeout_sec))
        last_check: Dict[str, Any] = {}
        latest_status = ""
        no_wait_settled = False
        while True:
            try:
                last_check = self._inspect_delivery_steps(cand.id, pre_step, body_fp, cid)
                er_after = self.enumerate()
                if er_after.ok:
                    after_c = next((x for x in er_after.candidates if x.id == cand.id), None)
                    if after_c:
                        latest_status = after_c.status
            except PortaHttpError as exc:
                last_check = {"error": str(exc)}

            step_grew = int(last_check.get("stepCount") or 0) > pre_step
            fp_hit = bool(last_check.get("matchedBodyFingerprint"))
            has_reply = bool(last_check.get("hasReply"))
            err_idx = last_check.get("errorStepIndex")
            err_msg = str(last_check.get("shortError") or "")

            if err_idx is not None:
                return EXIT_AGENT_ERROR, dict(
                    base_receipt,
                    ok=False,
                    code=EXIT_AGENT_ERROR,
                    stage="agent_error",
                    reason="agent_execution_error",
                    http=http_status,
                    postStep=last_check.get("stepCount"),
                    userStepIndex=last_check.get("userStepIndex"),
                    matchedBodyFingerprint=fp_hit,
                    matchedClientMessageId=bool(last_check.get("matchedClientMessageId")),
                    error_step_index=err_idx,
                    shortError=err_msg,
                    postStatus=latest_status,
                    detail=f"目标会话步序 #{err_idx} 出现 ERROR_MESSAGE: {err_msg}",
                )

            if step_grew and fp_hit:
                if not wait_for_reply:
                    # 仅看到 USER_INPUT 一条且尚未复查时，做一次短延迟复查，拦截百毫秒内即炸的启动错误步
                    if (
                        not has_reply
                        and not no_wait_settled
                        and int(last_check.get("stepCount") or 0) == pre_step + 1
                        and self._now() < deadline
                    ):
                        no_wait_settled = True
                        self._sleep(min(0.5, float(poll_interval_sec)))
                        continue
                    return EXIT_OK, dict(
                        base_receipt,
                        ok=True,
                        code=EXIT_OK,
                        stage="verified",
                        reason="delivered_and_replied" if has_reply else "delivered_confirmed",
                        http=http_status,
                        postStep=last_check.get("stepCount"),
                        userStepIndex=last_check.get("userStepIndex"),
                        matchedBodyFingerprint=True,
                        matchedClientMessageId=bool(last_check.get("matchedClientMessageId")),
                        replyStepIndex=last_check.get("replyStepIndex"),
                        replyHead=last_check.get("replyHead", ""),
                        postStatus=latest_status,
                    )
                if has_reply and latest_status in ("idle", "busy_recent", ""):
                    return EXIT_OK, dict(
                        base_receipt,
                        ok=True,
                        code=EXIT_OK,
                        stage="verified",
                        reason="delivered_and_replied",
                        http=http_status,
                        postStep=last_check.get("stepCount"),
                        userStepIndex=last_check.get("userStepIndex"),
                        matchedBodyFingerprint=True,
                        matchedClientMessageId=bool(last_check.get("matchedClientMessageId")),
                        replyStepIndex=last_check.get("replyStepIndex"),
                        replyHead=last_check.get("replyHead", ""),
                        postStatus=latest_status,
                    )

            if self._now() >= deadline:
                break
            self._sleep(poll_interval_sec)

        # 超时分流：先查错误步，再看是否已确认落盘且在跑；未命中正文指纹（即使 stepCount 涨了）→ 判失败！
        step_grew = int(last_check.get("stepCount") or 0) > pre_step
        fp_hit = bool(last_check.get("matchedBodyFingerprint"))
        if last_check.get("errorStepIndex") is not None:
            err_idx = last_check.get("errorStepIndex")
            err_msg = str(last_check.get("shortError") or "")
            return EXIT_AGENT_ERROR, dict(
                base_receipt,
                ok=False,
                code=EXIT_AGENT_ERROR,
                stage="agent_error",
                reason="agent_execution_error",
                http=http_status,
                postStep=last_check.get("stepCount"),
                userStepIndex=last_check.get("userStepIndex"),
                matchedBodyFingerprint=fp_hit,
                matchedClientMessageId=bool(last_check.get("matchedClientMessageId")),
                error_step_index=err_idx,
                shortError=err_msg,
                postStatus=latest_status,
                detail=f"目标会话步序 #{err_idx} 出现 ERROR_MESSAGE: {err_msg}",
            )
        if step_grew and fp_hit:
            return EXIT_OK, dict(
                base_receipt,
                ok=True,
                code=EXIT_OK,
                stage="delivered_running",
                reason="delivered_still_running_do_not_retry",
                http=http_status,
                postStep=last_check.get("stepCount"),
                userStepIndex=last_check.get("userStepIndex"),
                matchedBodyFingerprint=True,
                matchedClientMessageId=bool(last_check.get("matchedClientMessageId")),
                postStatus=latest_status or "running",
                note="正文已确认落入会话且正在思考中（超过观察窗），切勿重投以免撞车",
            )

        return EXIT_DELIVER_VERIFY_FAIL, dict(
            base_receipt,
            ok=False,
            code=EXIT_DELIVER_VERIFY_FAIL,
            stage="post_verify",
            reason="fingerprint_not_found_in_steps" if step_grew else "step_count_unchanged",
            http=http_status,
            postStep=last_check.get("stepCount", pre_step),
            matchedBodyFingerprint=False,
            matchedClientMessageId=bool(last_check.get("matchedClientMessageId")),
            postStatus=latest_status,
            detail="stepCount 虽变化但 /steps?tail= 未命中本次正文指纹（可能为旁人同期输入）" if step_grew else "轮询超时且 stepCount 未增长",
        )
