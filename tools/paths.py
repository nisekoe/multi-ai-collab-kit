"""档案库单一路径解析入口（v0.3 §2.1 寻根契约；F3 一页纸 2026-11-22 用户批准）。

外部 4 级寻根链 ＋ 内部零绝对路径 ＋ 写根本机绑定 ＋ 安全闸。
读取优先级：CLI --root ＞ env ARCHIVE_ROOT ＞ 从 cwd 向上找哨兵 ＞ 用户级单行指针。
写根（for_write）：只认 CLI／env／指针（本机绑定），哨兵向上发现只供读取——
防恢复副本带同一 archive_id 时从副本 cwd 命中哨兵而写错根（GPT 复审补）。
安全闸：根不在／哨兵缺失／版本不支持／命名空间含绝对路径或逃逸 → 报错停写。

依据：12factor.net/config、Windows Known Folder IDs、XDG Base Dir、platformdirs、
Cargo Workspaces；寻根链适配／写根绑定／相对解析为自拟适配（v0.3 三方复审过）。
本机先例：channel_params.py（模块位置推导部署根＋DSH_CHANNEL_FILE 覆盖）。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

SENTINEL = ".archive-root.json"
SUPPORTED_VERSIONS = {"0.4.0"}
# 仅嵌入式安装带站点别名。独立工具包不访问上层工程或其配置。
_MODULE_DIR = Path(__file__).resolve().parent
EMBEDDED = _MODULE_DIR.name == "hostkit"
TOOLS_DIR = _MODULE_DIR.parent if EMBEDDED else _MODULE_DIR
SITE = json.loads((_MODULE_DIR / "_local_names.json").read_text(encoding="utf-8-sig")) if EMBEDDED else {}
DEFAULT_ARCHIVE_ID = SITE.get("archive_id", "user-multiagent-hub")
FEISHU_ROLE = SITE.get("feishu", "feishu_bot")


def feishu_presets(registry: dict) -> list[str]:
    """旧缓存允许只有站点字段，两份证据同时存在时必须一致。"""
    key = FEISHU_ROLE + "_presets"
    generic = registry.get("feishu_bot_presets")
    local = registry.get(key)
    if generic is not None and local is not None and set(generic) != set(local):
        raise ValueError("飞书预设的两个缓存字段冲突，需刷新会话身份")
    return list(generic if generic is not None else (local or []))


class RootError(Exception):
    """寻根／校验失败（调用方应停止写入，绝不悄悄另建库）。"""


def user_pointer() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "agent-archive" / "root.txt"


def secrets_dir() -> Path:
    """库外凭据存储（本机专属，不入档案库／不打包／不上公网）。env ARCHIVE_SECRETS_DIR 可覆盖。"""
    override = os.environ.get("ARCHIVE_SECRETS_DIR")
    if override:
        return Path(override).expanduser().absolute()
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "agent-archive" / "secrets"


def __getattr__(name: str):
    if name == "DEFAULT_DSH_RUNTIME_ROOT":
        return runtime_root()
    raise AttributeError(name)


def _runtime_config(name: str) -> str:
    if not EMBEDDED:
        return ""
    file = TOOLS_DIR.parent / "_local" / "machine_bindings.json"
    if not file.is_file():
        return ""
    return (json.loads(file.read_text(encoding="utf-8-sig")).get("runtime") or {}).get(name, "")


def runtime_root() -> Path:
    root = os.environ.get("DSH_RUNTIME_ROOT") or _runtime_config("backup_root")
    if not root:
        raise RootError("缺少运行备份根，请设置 DSH_RUNTIME_ROOT 或 runtime.backup_root")
    return Path(root).expanduser().absolute()


def runtime_python() -> Path:
    value = os.environ.get("DSH_PYTHON") or _runtime_config("python")
    if not value and EMBEDDED:
        pointer = TOOLS_DIR.parent / "mar" / "local" / "python.txt"
        if pointer.is_file():
            value = pointer.read_text(encoding="utf-8-sig").strip()
    return Path(value or sys.executable).expanduser().absolute()


def log_path(filename: str) -> Path:
    if not filename or Path(filename).name != filename or filename in {".", ".."}:
        raise RootError("日志名必须是单个文件名")
    return resolve(f"_local/logs/{filename}", cwd=TOOLS_DIR, for_write=True)


def _read_sentinel(root: Path) -> dict:
    p = root / SENTINEL
    if not p.is_file():
        raise RootError("哨兵缺失：%s" % p)
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError) as exc:
        raise RootError("哨兵不可读：%s（%s）" % (p, exc))
    if not isinstance(data, dict):
        raise RootError("哨兵结构非法：%s" % p)
    return data


def _is_relative_ns(value: str) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if value.startswith(("/", "\\")) or ":" in value:
        return False
    parts = value.replace("\\", "/").split("/")
    return ".." not in parts


def _validate(root: Path, data: dict) -> None:
    if not root.exists():
        raise RootError("盘符／根不在：%s" % root)
    aid = data.get("archive_id")
    if not isinstance(aid, str) or not aid.strip():
        raise RootError("哨兵缺 archive_id：%s" % root)
    expected = _expected_archive_id(root)
    if aid != expected:
        raise RootError("archive_id 不符：%s（期望 %s）停写" % (aid, expected))
    ver = data.get("structure_version")
    if ver not in SUPPORTED_VERSIONS:
        raise RootError("结构版本不支持：%s（支持 %s）" % (ver, sorted(SUPPORTED_VERSIONS)))
    ns = data.get("namespaces") or {}
    for key, val in ns.items():
        if not _is_relative_ns(val):
            raise RootError("命名空间须库内相对路径：%s=%s" % (key, val))


def _find_up_sentinel(cwd: Path):
    cur = cwd.resolve()
    for d in [cur, *cur.parents]:
        if (d / SENTINEL).is_file():
            return d
    return None


def _pointer_root():
    ptr = user_pointer()
    if not ptr.is_file():
        return None
    lines = ptr.read_text(encoding="utf-8-sig").strip().splitlines()
    if not lines or not lines[0].strip():
        return None
    return Path(lines[0].strip()).expanduser().absolute()


def _expected_archive_id(root: Path) -> str:
    override = os.environ.get("ARCHIVE_ID_EXPECTED")
    if override is not None:
        return override
    try:
        metadata = json.loads(user_pointer().with_name("root-binding.json").read_text(encoding="utf-8"))
        bound_root = _pointer_root()
        if (bound_root is not None and bound_root.resolve() == root.resolve()
                and metadata.get("root") == str(bound_root.resolve())):
            archive_id = metadata.get("archive_id")
            if isinstance(archive_id, str) and archive_id:
                return archive_id
    except (OSError, ValueError, AttributeError):
        pass
    return DEFAULT_ARCHIVE_ID


def resolve_root(cli_root=None, cwd=None, for_write=False):
    """返回 (root, source, sentinel_data)。写根只认本机绑定，哨兵发现只供读取。"""
    cwd = Path(cwd or os.getcwd())
    if cli_root:
        root = Path(cli_root).expanduser().absolute()
        data = _read_sentinel(root)
        _validate(root, data)
        return root, "cli", data
    env = os.environ.get("ARCHIVE_ROOT")
    if env:
        root = Path(env).expanduser().absolute()
        data = _read_sentinel(root)
        _validate(root, data)
        return root, "env:ARCHIVE_ROOT", data
    if for_write:
        pr = _pointer_root()
        if pr is not None:
            data = _read_sentinel(pr)
            _validate(pr, data)
            return pr, "pointer:%s" % user_pointer(), data
        raise RootError("写根须本机绑定（ARCHIVE_ROOT 或指针 %s）；哨兵发现只供读取" % user_pointer())
    found = _find_up_sentinel(cwd)
    if found is not None:
        data = _read_sentinel(found)
        _validate(found, data)
        return found, "sentinel-up", data
    pr = _pointer_root()
    if pr is not None:
        data = _read_sentinel(pr)
        _validate(pr, data)
        return pr, "pointer:%s" % user_pointer(), data
    raise RootError("寻根失败：CLI／env／哨兵／指针皆无（cwd=%s）" % cwd)


def resolve(rel: str, cli_root=None, cwd=None, for_write=False) -> Path:
    """相对路径解析到库内，防 ../ 逃逸出库；拒绝对路径入参。"""
    if Path(rel).is_absolute() or rel.startswith(("/", chr(92))) or ":" in rel:
        raise RootError("resolve 只接受库内相对路径，拒绝绝对入参：%s" % rel)
    root, _src, _data = resolve_root(cli_root, cwd, for_write)
    target = (root / rel.replace("/", os.sep)).resolve()
    root_r = root.resolve()
    if target != root_r and root_r not in target.parents:
        raise RootError("路径逃逸出库：%s" % rel)
    return target


def _unconfigured(cli_root, cwd, for_write) -> bool:
    # 仅独立工具首次启动可以用用户目录。已绑定却失效时必须拒绝。
    if EMBEDDED or cli_root or os.environ.get("ARCHIVE_ROOT") or user_pointer().is_file():
        return False
    return for_write or not _find_up_sentinel(Path(cwd or os.getcwd()))


def _private_path(folder: str, rel: str) -> Path:
    if not _is_relative_ns(rel):
        raise RootError("只接受相对路径")
    base = (Path.home() / ".multi-ai-collab-kit" / folder).resolve()
    target = (base / rel).resolve()
    if base not in target.parents and target != base:
        raise RootError("路径超出用户工作区")
    return target


def state_path(rel: str, cli_root=None, cwd=None, for_write: bool = False) -> Path:
    if _unconfigured(cli_root, cwd, for_write):
        return _private_path("_state", rel)
    return resolve(f"_state/{rel}", cli_root=cli_root, cwd=cwd, for_write=for_write)


def cache_path(rel: str, cli_root=None, cwd=None) -> Path:
    if _unconfigured(cli_root, cwd, False):
        return _private_path("cache", rel)
    return resolve(f"_local/cache/{rel}", cli_root=cli_root, cwd=cwd, for_write=False)


def codex_registry_path(cli_root=None, cwd=None, for_write: bool = True) -> Path:
    """本机 Host 的会话登记册。"""
    primary = state_path("codex_sessions.json", cli_root=cli_root, cwd=cwd, for_write=for_write)
    if EMBEDDED or primary.exists():
        return primary
    for name in ("window_registry/GPT桌面端会话登记.json", "GPT桌面端会话登记.json"):
        legacy = state_path(name, cli_root=cli_root, cwd=cwd, for_write=for_write)
        if legacy.exists():
            return legacy
    return primary


def card_port(default: int = 8790) -> int:
    """解析选窗卡片服务端口：CARD_PORT ＞ 通用环境变量 ＞ 本机绑定 ＞ 通道文件 ＞ 默认值。"""
    env_val = (os.environ.get("CARD_PORT") or os.environ.get("HUB_VAR_SERVICES_CARD_UI_PORT") or "").strip()
    if not env_val and EMBEDDED:
        bindings = TOOLS_DIR.parent / "_local" / "machine_bindings.json"
        if bindings.is_file():
            services = json.loads(bindings.read_text(encoding="utf-8-sig")).get("services", {})
            port = (services.get("card_ui") or {}).get("port")
            if port is not None:
                env_val = str(port)
    if env_val:
        try:
            port = int(env_val)
        except ValueError as exc:
            raise ValueError(f"CARD_PORT 无效：{env_val}") from exc
        if not 1 <= port <= 65535:
            raise ValueError(f"CARD_PORT 必须在 1–65535 之间：{port}")
        return port
    channel_file = os.environ.get("DSH_CHANNEL_FILE")
    candidates: list[Path] = []
    if channel_file:
        candidates.append(Path(channel_file))
    else:
        try:
            candidates.append(resolve("_state/通道.json", for_write=False))
        except RootError:
            pass
    for p in candidates:
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict) and data.get("card_port") is not None:
                    port = int(data["card_port"])
                    if 1 <= port <= 65535:
                        return port
            except (OSError, ValueError, TypeError):
                pass
    return default


def _write_pointer(root: Path, archive_id: str) -> Path:
    ptr = user_pointer()
    ptr.parent.mkdir(parents=True, exist_ok=True)
    root = root.resolve()
    metadata = {"root": str(root), "archive_id": archive_id}
    # Keep root.txt a single line for the JavaScript Harbor plugin and older clients.
    ptr.with_name("root-binding.json").write_text(
        json.dumps(metadata, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    ptr.write_text(str(root) + "\n", encoding="utf-8", newline="\n")
    return ptr


def set_pointer(root_str: str) -> Path:
    root = Path(root_str).expanduser().absolute()
    data = _read_sentinel(root)
    _validate(root, data)
    return _write_pointer(root, data["archive_id"])


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="档案库路径解析（输出实际根＋来源）")
    ap.add_argument("--root", help="CLI 显式根（最高优先）")
    ap.add_argument("--cwd", help="模拟 cwd（哨兵向上发现用）")
    ap.add_argument("--write", action="store_true", help="写根模式（须本机绑定）")
    ap.add_argument("--resolve", help="解析相对路径到库内")
    ap.add_argument("--set-pointer", help="把根写入本机指针（切换写根）")
    a = ap.parse_args(argv)
    try:
        if a.set_pointer:
            ptr = set_pointer(a.set_pointer)
            print("指针已设：%s" % ptr)
            return 0
        if a.resolve:
            print(resolve(a.resolve, a.root, a.cwd, a.write))
            return 0
        root, src, data = resolve_root(a.root, a.cwd, a.write)
        print(json.dumps({"root": str(root), "source": src,
                          "archive_id": data.get("archive_id"),
                          "structure_version": data.get("structure_version")}, ensure_ascii=False))
        return 0
    except RootError as exc:
        print("ROOT_ERROR: %s" % exc, file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
