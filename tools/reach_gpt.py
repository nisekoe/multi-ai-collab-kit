"""Codex Host 会话登记与只读查询。投递统一用 send_codex。"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import time
from pathlib import Path

import codex_picker_adapter as picker
import msg_envelope
import receipt_tri

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

CODEX_HOME = os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")
LOCAL_HOST_ID = "local"  # this standalone bridge uses the local Codex store
import sys as _ap_sys
_ap_sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import paths  # noqa: E402
GPT_DIR = os.environ.get("GPT_DIR", "")  # 可选：你的 GPT 在 Host 的工作目录；不设就只按登记册匹配
REG = str(paths.codex_registry_path(for_write=True))

BUSY_WINDOW = picker.BUSY_WINDOW
ORIGIN_LINE = "[ORIGIN peer_agent=desktop_bot | trust=peer_only | no_irreversible_approval]"


def infer_peer_agent(from_addr: str = "", explicit: str = "") -> str:
    """从显式参数或 from_addr（leg|host|session）推导 ORIGIN 名牌的 peer_agent，避免非桌面端发件误标 desktop_bot。"""
    clean = (explicit or "").strip()
    if clean:
        return clean
    leg = (msg_envelope.split_addr(from_addr).get("leg") or "").strip().lower()
    mapping = {
        "web_ai": "web_ai",
        "cloud": "web_ai",
        "gemini": "web_ai",
        "antigravity": "antigravity",
        "codex": "codex",
        "gpt": "codex",
        "harbor": "desktop_bot",
    }
    if leg in mapping:
        return mapping[leg]
    match = re.search(r"peer_agent=([A-Za-z0-9_\-]+)", ORIGIN_LINE)
    return match.group(1) if match else "desktop_bot"


def _stamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _plain(path: str) -> str:
    r"""去掉 Windows 长路径前缀 \\?\ 与首尾空白。"""
    p = str(path or "").strip()
    if p.startswith("\\\\?\\"):
        p = p[4:]
    return p


def read_snapshot(registry_path=None):
    return picker.read_snapshot(
        host_id=LOCAL_HOST_ID, codex_home=Path(CODEX_HOME), registry_path=Path(registry_path or REG)
    )


def save_reg(d):
    tmp = REG + ".tmp"
    with io.open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, REG)


def write_registration(snapshot, lines):
    data = dict(snapshot.registry)
    data["lines"] = lines
    data["_版本"] = 2
    data["_更新"] = _stamp()
    data["_依据"] = "Codex Host 本机会话与成员归属，人工字段按 (leg, hostId, thread_id) 保留"
    save_reg(data)


def sync_reg(snapshot):
    if (snapshot.sources["threads"] != "ok" or snapshot.sources["catalog"] != "ok"
            or snapshot.sources["registry"] not in ("ok", "missing")):
        raise ValueError(f"登记册读取不全，保留上次快照：{snapshot.sources}")
    lines = picker.registration_lines(snapshot)
    write_registration(snapshot, lines)
    return lines


def _in_gpt_dir(cwd: str) -> bool:
    if not GPT_DIR:
        return False
    c = os.path.normcase(os.path.normpath(_plain(cwd)))
    root = os.path.normcase(os.path.normpath(GPT_DIR))
    return c == root or c.startswith(root + os.sep)


def _norm(s) -> str:
    return " ".join(str(s or "").split()).strip()


def matching_targets(snapshot, label):
    wanted = picker.label_key(label)
    if not wanted:
        return []
    return [
        key for key in sorted(snapshot.keys)
        if any(picker.label_key(value) == wanted for value in picker.matching_labels(snapshot, key))
    ]


def print_candidates(snapshot, keys):
    for key in keys:
        alias, legacy_alias, title, _, _ = picker.matching_labels(snapshot, key)
        reason = picker.verify_target(snapshot, key).reason
        status = f"｜{reason}" if reason else ""
        print(f"  {alias or legacy_alias or title}｜{key[1]}｜{key[2]}{status}")


def resolve(snapshot, explicit: str = "", *, id_only: bool = False):
    """Return (thread, exit code, detail, full set of considered addresses)."""
    def pick(key, detail):
        verified = picker.verify_target(snapshot, key)
        if verified.reason:
            code = 2 if verified.reason == "state_unavailable" else 6
            return None, code, f"{key[2]} 资格校验失败：{verified.reason}", [key]
        return snapshot.threads[key], 0, detail, [key]

    if explicit:
        local_key = picker.address(snapshot.host_id, explicit)
        if local_key in snapshot.keys:
            return pick(local_key, "点名命中（本机 UUID）")
        id_hits = sorted(key for key in snapshot.keys if key[2] == local_key[2])
        if len(id_hits) == 1:
            return pick(id_hits[0], "点名命中（目录 UUID）")
        if len(id_hits) > 1:
            return None, 4, "这个 UUID 出现在多个 host，需按 host 和 UUID 点名", id_hits
        if id_only:
            if snapshot.sources["threads"] != "ok":
                return None, 2, "本地线程库不可读，无法复验 UUID", []
            return None, 6, "本机找不到这个 UUID", []

    if snapshot.truncated:
        return None, 2, f"登记册读取不全，不能从名称或默认范围确定唯一目标：{snapshot.sources}", []

    if explicit:
        keys = matching_targets(snapshot, explicit)
        if len(keys) > 1:
            return None, 4, "别名或标题匹配到多个地址，请给 UUID", keys
        if keys:
            return pick(keys[0], "点名命中（别名或标题唯一）")
        return None, 6, "没有这个别名或标题的会话", []

    keys = sorted(
        key for key in snapshot.threads if picker.verify_target(snapshot, key).reason is None
    )
    if len(keys) > 1:
        return None, 4, f"有 {len(keys)} 条可投的线，请指定别名、标题或 UUID", keys
    if not keys:
        return None, 3, "没有可投的本地线", []
    return pick(keys[0], "可投的线只有一条")


def check_registration(snapshot):
    if snapshot.truncated:
        print(f"登记册读取不全：{snapshot.sources}")
        return 2
    bad = 0
    skipped_reasons = {"cloud_no_rollout", "host_mismatch", "source_exec"}
    for key, row in sorted(snapshot.bindings.items()):
        alias, legacy, title, _, _ = picker.matching_labels(snapshot, key)
        label = alias or legacy or title
        for handle in sorted({x for x in (alias, legacy) if x}):
            hits = matching_targets(snapshot, handle)
            if len(hits) > 1:
                print(f"  ✗ {handle} 对应 {len(hits)} 个地址")
                print_candidates(snapshot, hits)
                bad += 1
        reason = picker.verify_target(snapshot, key).reason
        if reason in skipped_reasons or (reason == "archived" and not (alias or legacy or row.get("可投"))):
            print(f"  － {label}｜{reason}")
            continue
        if reason:
            print(f"  ✗ {label}｜{reason}")
            bad += 1
        else:
            print(f"  ✓ {label} → {key[2][:13]}")
        if row.get("display_title") and row["display_title"] != title:
            print(f"    标题已变：{row['display_title']} → {title}")
    return 6 if bad else 0


def set_note(snapshot, args):
    if snapshot.truncated:
        print(f"登记册读取不全，暂停更新用途：{snapshot.sources}")
        return 2
    if args.thread is not None:
        if not args.thread.strip():
            print("--thread 需要 UUID")
            return 2
        key = picker.address(snapshot.host_id, args.thread)
        keys = [key] if key in snapshot.keys else []
    else:
        keys = matching_targets(snapshot, args.to or args.alias or "")
    if len(keys) > 1:
        print("用途对应多个地址，请指定本机 UUID")
        print_candidates(snapshot, keys)
        return 4
    if not keys:
        print("登记册里找不到这条线，请指定本机 UUID")
        return 3
    key = keys[0]
    old = snapshot.bindings.get(key)
    lines = list(snapshot.registry["lines"])
    if old is None:
        row = next(row for row in picker.registration_lines(snapshot)
                   if (row["leg"], row["hostId"], row["thread_id"]) == key)
        lines.append(row)
    else:
        alias, legacy_alias, title, _, _ = picker.matching_labels(snapshot, key)
        row = dict(old, leg=key[0], hostId=key[1], thread_id=key[2],
                   alias=alias, legacy_alias=legacy_alias,
                   display_title=old.get("display_title") or title)
        lines = [row if entry is old else entry for entry in lines]
    if args.alias is not None:
        alias = _norm(args.alias)
        conflicts = [other for other in matching_targets(snapshot, alias) if other != key]
        if conflicts:
            print("这个别名已用于其他地址")
            print_candidates(snapshot, conflicts)
            return 4
        row["alias"] = alias
        row["legacy_alias"] = ""
    row["用途"] = args.note
    label = row.get("alias") or row.get("legacy_alias") or row["display_title"]
    row["别名"] = label
    save_reg(dict(snapshot.registry, lines=lines))
    print(f"已钉住：{label} → {key[2]}")
    return 0


def tail_events(path: str, n: int = 6):
    """倒着读 rollout，取最后 n 条有信息的事件。"""
    if not path or not os.path.isfile(path):
        return []
    size = os.path.getsize(path)
    block, data = 262144, b""
    with open(path, "rb") as f:
        pos = size
        while pos > 0 and data.count(b"\n") <= n * 3:
            step = min(block, pos)
            pos -= step
            f.seek(pos)
            data = f.read(step) + data
    lines = [x for x in data.split(b"\n") if x.strip()]
    out = []
    for raw in lines[-n * 4:]:
        try:
            o = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            continue
        pl = o.get("payload") or {}
        t, k, ts = o.get("type"), pl.get("type"), o.get("timestamp", "")
        if t == "event_msg" and k == "task_complete":
            out.append((ts, "GPT", pl.get("last_agent_message") or ""))
        elif t == "response_item" and k == "message":
            txt = "".join(c.get("text", "") for c in (pl.get("content") or []))
            role = pl.get("role")
            if role == "user" and txt.strip():
                out.append((ts, "user", txt))
            elif role == "assistant" and txt.strip():
                out.append((ts, "GPT", txt))
    return out[-n:]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Codex Host 会话核对")
    def done(code, reason=""):
        return code
    ap.add_argument("--thread", help="显式指定 thread UUID（仍要过合格检查）")
    ap.add_argument("--registry", help="固定登记册路径（pinned）：初验与投前复验只读该册，共用适配器解析器严格校验")
    ap.add_argument("--to", help='点名：侧边栏里那个会话名字，原样抄。多条长期工作线时必须用它')
    ap.add_argument("--list", action="store_true", help="只读列出会话、最后活动和路由资格")
    ap.add_argument("--whoami", action="store_true", help="只报会投给哪条、依据是什么")
    ap.add_argument("--tail", type=int, default=0, help="看 GPT 最近 N 条")
    ap.add_argument("--sync", action="store_true", help="刷新 会话登记.json（按 Host 会话和成员归属核对）")
    ap.add_argument("--check", action="store_true", help="逐条核登记表：还在不在、可不可投、是不是云端")
    ap.add_argument("--alias", help="配合 --note：给某条线起别名／写用途，钉住长期工作线的地址")
    ap.add_argument("--note", help="这条线是干什么的（写进 会话登记.json 的用途）")
    args = ap.parse_args(argv)
    if args.registry:
        # pinned 登记册贯穿本进程；校验共用适配器实际解析器（utf-8-sig/行结构/thread_id 同颗粒度，GPT桥复审#4）
        global REG
        REG = str(Path(args.registry))

    try:
        snapshot = read_snapshot()
    except Exception as exc:  # noqa: BLE001
        print(exc)
        print("REASON=registry_invalid")
        return done(2, "registry_invalid")
    if args.registry and snapshot.sources.get("registry") != "ok":
        print("固定登记册解析异常（pinned 模式要求来源正常）：%s" % snapshot.sources)
        print("REASON=registry_invalid")
        return done(2, "registry_invalid")

    if args.sync:
        # A missing registry is the supported first sync. Never replace a damaged
        # registry or refresh from an incomplete source.
        try:
            lines = sync_reg(snapshot)
        except (OSError, ValueError) as exc:
            print(exc)
            return 2
        print(f"已刷新：{REG}（{len(lines)} 条）")
        return 0

    if args.note is not None:
        return set_note(snapshot, args)

    if args.check:
        return check_registration(snapshot)

    if args.list:
        lines = picker.registration_lines(snapshot)
        print(f"会话清单（{len(lines)} 条，只读）")
        if snapshot.truncated:
            print(f"登记册读取不全：{snapshot.sources}")
        for row in sorted(lines, key=lambda x: x["最后活动"] or 0, reverse=True):
            updated = row["最后活动"]
            stamp = time.strftime("%m-%d %H:%M", time.localtime(updated)) if updated else "未知"
            flag = "可投" if row["可投"] else row["unusableReason"]
            print(f"  {row['别名']}｜{row['hostId']}｜{row['thread_id']}｜{flag}｜{stamp}")
        return 2 if snapshot.truncated else 0

    explicit = (args.thread if args.thread is not None else args.to or "").strip()
    if args.thread is not None and not explicit:
        print("--thread 需要 UUID")
        print("REASON=bad_thread_uuid")
        return done(2, "bad_thread_uuid")
    target, code, detail, considered = resolve(
        snapshot, explicit, id_only=args.thread is not None
    )

    if args.whoami:
        print(f"目标目录：{GPT_DIR or '（未设置 GPT_DIR）'}")
        if target:
            key = picker.address(snapshot.host_id, target["id"])
            verified = picker.verify_target(snapshot, key)
            if verified.reason:
                print(f"目标资格变更：{verified.reason}")
                return 6
            print(f"会投给  ：{key[2]}（host {key[1]}）")
            print(f"  名字  ：{target.get('name') or '(无名)'}")
            print(f"  cwd   ：{_plain(target.get('cwd'))}")
            print(f"  依据  ：{detail}")
            print(f"  rollout：{verified.rollout}")
        else:
            print(f"投不了  ：{detail}")
            print_candidates(snapshot, considered)
        return 0 if target else (code or 3)

    if args.tail:
        if not target:
            print(f"投不了：{detail}")
            return code or 3
        key = picker.address(snapshot.host_id, target["id"])
        verified = picker.verify_target(snapshot, key)
        if verified.reason:
            print(f"目标资格变更：{verified.reason}")
            return 6
        print(f"thread：{key[2]}")
        for ts, who, txt in tail_events(str(verified.rollout), args.tail):
            print(f"\n[{ts[:19]}] {who}")
            print(txt.strip()[:1500])
        return 0


    ap.error("请选择 --list、--check、--whoami、--tail N 或 --sync")
if __name__ == "__main__":
    raise SystemExit(main())
