"""Local only. A peer can deliver text to a confirmed, open CodexHost thread."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True

try:
    import msvcrt
except ImportError:
    msvcrt = None  # type: ignore[assignment]

from channel import DATA, ROOT, Host, Reject, Uncertain
import codex_picker_adapter as picker
import msg_envelope as env
import reach_gpt
import receipt_tri


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def norm(path) -> str:
    return os.path.normcase(str(Path(path).resolve()).removeprefix("\\\\?\\"))


@contextlib.contextmanager
def serialize(tid: str):
    DATA.mkdir(parents=True, exist_ok=True)
    lock_path = DATA / ("send-" + tid + ".lck")
    with lock_path.open("a+b") as fp:
        if msvcrt is not None:
            try:
                fp.seek(0)
                msvcrt.locking(fp.fileno(), msvcrt.LK_LOCK, 1)
            except OSError:
                raise Reject("另一笔正在处理，请用原消息号核对")
            try:
                yield
            finally:
                fp.seek(0)
                msvcrt.locking(fp.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(fp.fileno(), fcntl.LOCK_EX)
            except OSError:
                raise Reject("另一笔正在处理，请用原消息号核对")
            try:
                yield
            finally:
                fcntl.flock(fp.fileno(), fcntl.LOCK_UN)


def _check_live_thread(t: dict, expected_id: str) -> None:
    if t.get("id") != expected_id:
        raise Reject("后台会话与目标不一致")
    reason = picker.host_members.non_primary_reason(t)
    if reason:
        raise Reject(reason)
    if t.get("archived"):
        raise Reject("archived")


def ready(s: dict, a):
    t = s["thread"]
    _check_live_thread(t, a.thread)
    status = t["status"]
    active = s.get("activeTurnId")
    if t.get("nativeSendError") or t.get("canAcceptDirectInput") is False:
        raise Reject("只读或被占用")
    if norm(t["cwd"]) != norm(a.expected_cwd):
        raise Reject("后台目录发生变化")
    if s.get("interactions") or status.get("activeFlags"):
        raise Reject("等待用户处理，未发送")
    if status["type"] != ("active" if active else "idle"):
        raise Reject("状态正在变化")
    recent = s["turnsPage"]["data"]
    if (
        not active
        and recent
        and recent[0]["status"] == "interrupted"
        and any(
            i.get("status") == "inProgress" and i.get("type") in ("commandExecution", "fileChange")
            for i in recent[0]["items"]
        )
    ):
        raise Reject("上一轮已停，仍有工具未结束")
    if active:
        turn = next((x for x in recent if x["id"] == active), None)
        if not turn or turn["status"] != "inProgress":
            raise Reject("当前轮次未确认")
        review = compact = False
        for i in turn["items"]:
            if i["type"] in ("enteredReviewMode", "exitedReviewMode"):
                review = i["type"] == "enteredReviewMode"
            if i["type"] == "contextCompaction":
                compact = not i.get("completedAtMs") and i.get("status") not in ("completed", "failed", "interrupted")
        if review or compact:
            raise Reject("审查或压缩中")
    if a.mode == "steer" and (not active or (a.expected_turn_id and a.expected_turn_id != active)):
        raise Reject("指定轮次已经结束或改变，未另开一轮")
    q = s.get("queue") or {}
    if a.mode == "auto" and "items" not in q:
        raise Reject("当前后台无法确认队列")
    if q.get("pausedReason") or (a.mode == "auto" and q.get("items")) or (a.mode == "queue" and not active and q.get("items")):
        raise Reject("有待处理的队列")
    return active


def history(h, r: dict, s: dict, deep: bool):
    yield from s["turnsPage"]["data"]
    cursor = s["turnsPage"].get("nextCursor")
    if deep:
        for _ in range(24):
            if not cursor:
                break
            page = h.rpc(
                "thread/turns/list",
                threadId=r["thread_id"],
                cursor=cursor,
                limit=5,
                itemsView="full",
                sortDirection="desc",
            )
            yield from page["data"]
            cursor = page.get("nextCursor")


def evidence(h, r: dict, deep: bool = False) -> dict:
    if deep:
        first = h.rpc("thread/turns/list", threadId=r["thread_id"], limit=5, itemsView="full", sortDirection="desc")
        s = {"turnsPage": first}
    else:
        s = h.snapshot(r["thread_id"])
    matches = []
    for t in history(h, r, s, deep):
        for pos, i in enumerate(t["items"]):
            if i["type"] != "userMessage":
                continue
            txt = "\n".join(z.get("text", "") for z in i.get("content", []) if z.get("type") == "text")
            if (i.get("clientId") == r["message_id"] or env.parse(txt).get("msgId") == r["message_id"]) and digest(txt) == r["text_sha"]:
                matches.append((t, pos))
        if matches and not deep:
            break
    if len(matches) > 1:
        r.update(state="unknown", reason="重复记录，需人工核查")
    elif matches:
        t, pos = matches[0]
        if r.get("turn_id") and t["id"] != r["turn_id"]:
            r.update(state="unknown", reason="实际轮次与受理回执不符")
        elif r.get("mode") == "queue" and t["id"] == r.get("active_before"):
            r.update(state="unknown", reason="排队进入原轮，请检查")
        else:
            later = any(i["type"] == "agentMessage" and i.get("text") for i in t["items"][pos + 1 :])
            state, reason = receipt_tri.judge(landed=True, reply=bool(later))
            r.update(state=state, turn_id=t["id"], reason=reason, reply_after=bool(later), turn_status=t["status"])
    elif r.get("queue_id") and any(i.get("id") == r["queue_id"] for i in ((s.get("queue") or {}).get("items") or [])):
        r.update(state="queued", reason="队列中")
    if deep and not matches and r.get("queue_id") and r.get("state") == "queued":
        q = h.rpc("thread/queue/list", threadId=r["thread_id"], limit=50)
        if any(i.get("id") == r["queue_id"] for i in q["data"]):
            r["check"] = "队列中已核实"
            return r
    if deep:
        r["check"] = "已从历史核实" if len(matches) == 1 and r["state"] == "consumed" else "近 125 轮未能重新证实，保留原回执"
    return r


def send(h, a, body: str, r: dict) -> None:
    tid = a.thread
    fields = dict(threadId=tid, input=[dict(type="text", text=body)], clientUserMessageId=a.message_id)
    active = r["active_before"]
    if a.mode == "steer" or (a.mode == "auto" and active):
        result = h.rpc("turn/steer", expectedTurnId=active, **fields)
        if result.get("turnId") != active:
            raise Uncertain()
        r.update(turn_id=active, route="turn/steer")
    elif a.mode == "auto":
        turn = h.rpc("turn/start", **fields)["turn"]["id"]
        if not turn:
            raise Uncertain()
        r.update(turn_id=turn, route="turn/start")
    else:
        item = h.rpc("thread/queue/add", **fields)["queuedSubmission"]["id"]
        if not item:
            raise Uncertain()
        r.update(queue_id=item, route="thread/queue/add")
        if not active:
            try:
                q = h.rpc("thread/queue/list", threadId=tid, limit=1)["data"]
                if q and q[0]["id"] == item:
                    t = h.rpc("thread/queue/start", threadId=tid, queuedSubmissionId=item)
                    r.update(turn_id=t["turn"]["id"])
            except (Reject, Uncertain, KeyError, TypeError):
                pass
    r.update(state="queued", reason="后台已受理，待核对")


def bound_host(start: bool = False):
    try:
        return Host()
    except Reject:
        if not start:
            raise
    start_cmd = (os.environ.get("CODEX_HOST_START_CMD") or "").strip()
    if not start_cmd:
        raise Reject("Codex Host 后台不可用，未发送（可配置 CODEX_HOST_START_CMD 自动检查/拉起）")
    cmd = shlex.split(start_cmd, posix=(os.name != "nt"))
    kwargs = {"capture_output": True, "timeout": 75}
    if ROOT.is_dir():
        kwargs["cwd"] = ROOT
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    result = subprocess.run(cmd, **kwargs)
    if result.returncode:
        raise Reject("Codex Host 后台不可用，未发送")
    return Host()


def verify(h, a, *, resume: bool = False):
    snap = reach_gpt.read_snapshot(a.registry)
    k = picker.address("local", a.thread)
    if a.registry and snap.sources.get("registry") != "ok":
        raise Reject("registry_invalid")
    v = picker.verify_target(snap, k, workspace_allowed=picker.default_workspace_allowed)
    if v.reason:
        raise Reject(v.reason)
    row = snap.threads[k]
    if not a.expected_cwd or not Path(a.expected_cwd).is_dir() or norm(row["cwd"]) != norm(a.expected_cwd):
        raise Reject("cwd_drift")
    if not (a.confirmed or a.ask or a.reply_to) and time.time() - v.mtime > 259200:
        raise Reject("需要重新选窗，三天内未活动")
    th = h.rpc("thread/read", threadId=a.thread, includeTurns=False)["thread"]
    _check_live_thread(th, a.thread)
    if norm(th["cwd"]) != norm(a.expected_cwd):
        raise Reject("后台目标不一致")
    if th.get("nativeSendError") or th["status"]["type"] not in ("active", "idle", "notLoaded"):
        raise Reject("后台未就绪或会话已被占用")
    if th["status"]["type"] == "notLoaded":
        if not resume or a.mode == "steer":
            raise Reject("会话未加载，需要确认窗口后再恢复")
        if a.dry_run:
            return "需要在提交时由 Host 恢复会话"
    s = h.snapshot(a.thread)
    active = ready(s, a)
    prev = s["turnsPage"]["data"]
    if not active and prev and prev[0].get("status") == "interrupted":
        if a.mode == "queue" or not (a.confirmed or a.ask):
            raise Reject("上轮中断，暂缓排队，请重新选窗确认")
    return s


def check(mid: str, tid: str = "") -> dict:
    db_path = DATA / "delivery.sqlite3"
    if not db_path.is_file():
        raise Reject("暂无回执")
    with contextlib.closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT receipt FROM sent WHERE mid=?", (mid,)).fetchone()
    if not row:
        raise Reject("未查到此消息号，不自动重投")
    r = json.loads(row[0])
    if tid and tid != r.get("thread_id"):
        raise Reject("回执与目标不符")
    if r.get("state") != "refused" and r.get("thread_id") and r.get("text_sha"):
        try:
            r = evidence(bound_host(), r.copy(), True)
        except Exception:
            r["check"] = "暂时无法重新核实，保留原回执"
    return r


def deliver(a, text: str, *, create_new: bool = False, title: str = "") -> dict:
    mid = a.message_id
    if a.basis and len(a.basis) > 1200:
        raise Reject("依据过长")
    if not text.strip():
        raise Reject("正文为空")
    text = env.ensure_tier_tag(text)[0]
    if len(text) > 60000:
        raise Reject("请提供不超过 60000 字的正文")
    if not a.sender or not re.fullmatch(r"[\w.-]+(?:\|[\w.-]+){2}", a.sender):
        raise Reject("请提供发送者的真实三段地址 --from-addr")
    if not re.fullmatch(r"[\w.-]{1,50}", a.peer_agent):
        raise Reject("发件人格式不符")
    if a.mode != "steer" and a.expected_turn_id:
        raise Reject("指定轮次须用 steer")
    if create_new and a.mode == "steer":
        raise Reject("新建会话请使用 auto 或 queue")
    if not a.expected_cwd or not Path(a.expected_cwd).is_dir() or not picker.default_workspace_allowed(("local", ""), norm(a.expected_cwd)):
        raise Reject("工作区不存在或不可投递")
    if create_new and env.parse(text).get("to"):
        raise Reject("已有收件地址，请按原目标投递")

    def wrap(tid: str) -> str:
        try:
            return env.for_delivery(
                text,
                to_addr="codex/local/" + tid,
                from_addr=a.sender,
                peer_agent=a.peer_agent,
                msg_id=mid,
                task_id=a.task,
                reply_mode="none" if a.no_reply else "required",
            )
        except ValueError as e:
            raise Reject(str(e))

    body = wrap("new" if create_new else a.thread)
    sig = digest(
        json.dumps(
            [a.thread, norm(a.expected_cwd), body, a.mode, a.expected_turn_id, a.sender, a.peer_agent, create_new, title],
            ensure_ascii=False,
        )
    )
    r = dict(
        message_id=mid,
        thread_id=a.thread,
        mode=a.mode,
        state="unknown",
        reason="需按消息号核查，勿重复提交",
        created=int(time.time()),
    )
    if a.dry_run:
        h = bound_host()
        snap = None if create_new else verify(h, a, resume=True)
        r.update(
            state="preview",
            reason="仅预览，不发送、不建窗、不恢复未加载的会话",
            route=(
                "thread/start"
                if create_new
                else snap
                if isinstance(snap, str)
                else "thread/queue/add"
                if a.mode == "queue"
                else "turn/steer"
                if snap.get("activeTurnId")
                else "turn/start"
            ),
        )
        return r

    with serialize("create" if create_new else a.thread), contextlib.closing(
        sqlite3.connect(DATA / "delivery.sqlite3", timeout=10, isolation_level=None)
    ) as db:
        db.execute("CREATE TABLE IF NOT EXISTS sent(mid TEXT PRIMARY KEY,signature TEXT,receipt TEXT)")
        old = db.execute("SELECT signature,receipt FROM sent WHERE mid=?", (mid,)).fetchone()
        if old:
            if old[0] != sig:
                raise Reject("同号请求的目标或内容不同")
            return dict(json.loads(old[1]), replay=True)

        def save(**updates):
            r.update(**updates)
            db.execute("UPDATE sent SET receipt=? WHERE mid=?", (json.dumps(r, ensure_ascii=False), mid))
            return r

        h = bound_host(True)
        if not create_new:
            s = verify(h, a, resume=bool(a.confirmed or a.ask or a.reply_to or a.task))
        if db.execute("INSERT OR IGNORE INTO sent VALUES(?,?,?)", (mid, sig, json.dumps(r))).rowcount != 1:
            raise Reject("同号正在处理，查原回执")
        if create_new:
            from host_create import create

            try:
                cr = create(h, a.expected_cwd, title)
                r["thread_id"] = a.thread = cr.get("thread_id") or ""
                if not a.thread or cr.get("state") != "created":
                    return save(
                        state="refused" if cr.get("state") == "refused" else "unknown",
                        reason=cr.get("reason") or "创建结果不明",
                    )
                save(reason="窗口已创建，尚未提交首条")
                body = wrap(a.thread)
                # 首轮提交前可能尚无 rollout，按本次创建的确切地址和目录核对 Host。
                s = h.snapshot(a.thread)
                if ready(s, a):
                    return save(state="refused", reason="窗口已创建但已有其他活动，未提交首条")
            except Exception as e:
                return save(reason="创建或复核失败，请先查原消息号 " + type(e).__name__)
        active = ready(s, a)
        save(
            active_before=active,
            text_sha=digest(body),
            epoch=h.epoch,
            watermark=s["cursor"]["sequence"],
            confirmed_by="reply" if a.reply_to else "card" if a.ask else a.confirmed_by or "task",
            basis_sha=digest(a.basis or a.task or a.reply_to or ""),
        )
        try:
            send(h, a, body, r)
        except Reject as e:
            if e.code in (-32601, -32602, -32600, -32078):
                return save(state="refused", reason="Host 明确拒绝 " + str(e.code))
            return save()
        except Exception:
            return save()
        save()
        try:
            for _ in range(5):
                if evidence(h, r)["state"] != "queued" or (a.mode == "queue" and active):
                    break
                time.sleep(0.25)
        except Exception:
            pass
        return save()
