"""Create one ordinary local Codex Thread through an already connected Host."""
from pathlib import Path
from time import sleep
from uuid import UUID

if __package__:
    from .channel import Reject, same_dir
    from .host_members import non_primary_reason
else:
    from channel import Reject, same_dir
    from host_members import non_primary_reason


def _matches(row, tid, cwd):
    actual = row.get("cwd")
    return (
        row.get("id") == tid
        and isinstance(actual, str) and Path(actual).is_absolute()
        and same_dir(actual, cwd)
        and row.get("ephemeral", False) is False
        and not row.get("archived")
        and not row.get("forkedFromId")
        and non_primary_reason(row) is None
        and row.get("canAcceptDirectInput") is not False
        and not row.get("nativeSendError")
    )


def create(h, cwd, title):
    """Only 'created' confirms ID, directory and title. Never auto-retry 'unknown'."""
    tid = None

    def failure(state, reason):
        return {"state": state, "thread_id": tid, "reason": reason}

    if (
        not isinstance(title, str)
        or not title.strip()
        or any(ord(c) < 32 or c in "\x7f\x85\u2028\u2029" for c in title)
    ):
        return failure("refused", "需要非空的单行标题")
    title = title.strip()
    try:
        path = Path(cwd)
        if not path.is_absolute() or not path.is_dir():
            return failure("refused", "工作区必须是已存在的绝对目录")
        cwd = str(path.resolve(strict=True))
    except (OSError, TypeError, ValueError, RuntimeError):
        return failure("refused", "工作区无效或不可访问")

    # Inherit the Host's native workspace settings and permissions.
    try:
        result = h.rpc("thread/start", cwd=cwd, ephemeral=False, historyMode="paginated")
    except Reject:
        return failure("refused", "Host 拒绝新建会话")
    except Exception:
        return failure("unknown", "新建结果未确认，请先核对会话列表")

    try:
        row = result["thread"]
        candidate = row["id"]
        if not isinstance(candidate, str) or str(UUID(candidate)) != candidate.lower():
            raise ValueError
        tid = candidate
    except (KeyError, TypeError, ValueError):
        return failure("unknown", "新建返回缺少有效的本机会话 ID")

    try:
        if not _matches(row, tid, cwd) or not same_dir(result.get("cwd", cwd), cwd):
            return failure("unknown", "新建会话的目录或属性不符，未改名")
    except Exception:
        return failure("unknown", "无法核对新建会话，未改名")

    # A lost rename response can still be confirmed by a read. Never replay a write.
    reason = "标题未确认"
    try:
        h.rpc("thread/name/set", threadId=tid, name=title)
    except Reject:
        reason = "会话已建，Host 拒绝改名"
    except Exception:
        reason = "会话已建，改名结果未确认"

    for delay in (0, 0.15, 0.35):
        if delay:
            sleep(delay)
        try:
            check = h.rpc("thread/read", threadId=tid, includeTurns=False)["thread"]
            if not _matches(check, tid, cwd):
                return failure("unknown", "回读的 ID、目录或会话属性不符")
            if check.get("name") == title:
                return {"state": "created", "thread_id": tid}
        except Exception:
            reason = "会话已建，回读未确认"
    return failure("unknown", reason)
