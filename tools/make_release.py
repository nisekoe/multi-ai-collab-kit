#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""打一个发布包，并生成 kit-manifest.json（维护者用）。

用法：
    python tools/make_release.py --version 0.3.3
    python tools/make_release.py --version 0.3.3 --out dist --notes "修了什么"

做四件事：
1. 按 git 跟踪清单打包成 kit-<版本>.zip（不把 .git、__pycache__、dist 打进去）；
2. 算 sha256 与字节数；
3. 在 ZIP 外生成 kit-manifest.json（记录版本、字节数与 SHA-256）；
4. 打印下一步：建 tag、传 Release、贴清单。

退出码：0 成功；2 参数或环境不对。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
KIT = "multi-ai-collab-kit"
EXCLUDE_DIRS = {".git", "__pycache__", "dist", ".pytest_cache", ".hand", "build", ".venv", "node_modules"}
FORBIDDEN_RUNTIME_PARTS = {".hand", "audit", "snapshots", "trash", "_local", "transcripts"}
FORBIDDEN_RUNTIME_NAMES = {
    "tokens.json",
    "launcher.pid.json",
    "tunnel_url.txt",
    "http_debug.jsonl",
    "session_id.txt",
    "sessions.json",
    "catalog.json",
    "live_state.json",
    "auto_approve_audit.jsonl",
}
FORBIDDEN_RUNTIME_SUFFIXES = (".pid", ".pid.json", ".log", ".secrets.json", ".tokens.json")
# A ZIP cannot contain a manifest with the SHA-256 of that same ZIP.
MANIFEST_NAME = "kit-manifest.json"
MAX_SCAN_BYTES = 2 * 1024 * 1024
CONTENT_SECRET_PATTERNS = {
    "凭据格式": re.compile(
        r"\b(?:sk-[a-zA-Z0-9_-]{20,}|gh[pousr]_[a-zA-Z0-9]{20,}|github_pat_[a-zA-Z0-9_]{20,}"
        r"|AKIA[A-Z0-9]{16}|xox[a-z]-[a-zA-Z0-9-]{20,})\b"
        r"|-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"
    ),
    "凭据赋值": re.compile(
        r"""\b(?:token|api[-_]?key|secret|password|authorization)\b["']?\s*[:=]\s*["']([^"'\r\n]{12,})["']""",
        re.I,
    ),
    "个人目录路径": re.compile(
        r"""(?<![\w])(?:[A-Za-z]:\\Users\\|[/]Users[/]|[/]home[/])[^\s<>"'\\/`]+""",
        re.I,
    ),
    "真实邮箱": re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I),
}
ALLOW_USER_TOKENS = (
    "<you>", "<user>", "<your-user>", "you", "yourname", "username",
    "alice", "bob", "demo", "example", "user", "test", "owner", "second", "ai_worker", "ai-worker",
)
ALLOW_EMAIL_DOMAINS = ("example.com", "example.org", "example.net", "localhost", "test.local")
ALLOW_SECRET_PLACEHOLDERS = (
    "example", "placeholder", "replace", "your-", "your_", "dummy",
    "fake", "demo", "test", "sample", "xxxx", "<", "{", "changeme",
)


def scan_release_contents(files: list[Path], deny_terms: list[str] | tuple[str, ...] = (), *, repo_root: Path | None = None) -> list[str]:
    """发版前正文隐私正则扫描（吸收自原 multi-ai-rules/tools/check_release.py）。"""
    root = repo_root or REPO
    norm_terms = [t.strip().casefold() for t in deny_terms if t and t.strip()]
    issues: list[str] = []
    for p in files:
        if not p.is_file():
            continue
        try:
            rel = p.relative_to(root).as_posix()
        except ValueError:
            rel = p.as_posix()
        if p.stat().st_size > MAX_SCAN_BYTES:
            continue
        try:
            text = p.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            continue
        is_test_file = rel.startswith("tests/") or "/tests/" in rel
        for lineno, line in enumerate(text.splitlines(), 1):
            low = line.casefold()
            for term in norm_terms:
                if term in low:
                    issues.append(f"{rel}:{lineno}：命中库外敏感词清单")
            if is_test_file:
                continue
            for label, pat in CONTENT_SECRET_PATTERNS.items():
                for m in pat.finditer(line):
                    val = m.group(0)
                    if label == "真实邮箱":
                        dom = val.rsplit("@", 1)[-1].lower()
                        if dom in ALLOW_EMAIL_DOMAINS or dom.endswith((".invalid", ".local")):
                            continue
                    elif label == "个人目录路径":
                        tail = re.split(r"[\\/]", val)[-1].lower()
                        if any(tok in tail for tok in ALLOW_USER_TOKENS) or tail.startswith(("<", "{")):
                            continue
                    elif label == "凭据赋值":
                        g1 = m.group(1).lower()
                        if any(w in g1 for w in ALLOW_SECRET_PLACEHOLDERS):
                            continue
                    issues.append(f"{rel}:{lineno}：发现疑似{label}")
    return issues


def validate_release_files(files: list[Path]) -> None:
    """打包前安全门禁：拒收任何运行态审计流水、快照、回收站、PID、日志或实机凭据。"""
    bad: list[str] = []
    for p in files:
        rel = p.relative_to(REPO)
        posix = rel.as_posix()
        parts_lower = {part.lower() for part in rel.parts}
        name_lower = rel.name.lower()
        if parts_lower & FORBIDDEN_RUNTIME_PARTS:
            bad.append(f"{posix}（运行态目录）")
            continue
        if name_lower in FORBIDDEN_RUNTIME_NAMES or name_lower.endswith(FORBIDDEN_RUNTIME_SUFFIXES):
            bad.append(f"{posix}（运行态文件）")
            continue
        if posix == "tools/local_mcp_bridge/config.json":
            bad.append(f"{posix}（实机 MCP 配置，仅允许打包 config.example.json）")
            continue
        if posix == "tools/local_mcp_bridge/cf_worker/wrangler.toml":
            bad.append(f"{posix}（实机 Worker 配置，仅允许打包 wrangler.toml.example）")
    if bad:
        raise SystemExit("打包安全门禁拒收运行态/敏感文件：\n  - " + "\n  - ".join(bad))


def tracked_files() -> list[Path]:
    out = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z"], capture_output=True)
    if out.returncode != 0:
        raise SystemExit("读不到 git 跟踪清单：%s" % out.stderr.decode("utf-8", "replace").strip())
    files = []
    for name in dict.fromkeys(out.stdout.decode("utf-8").split("\0")):
        relative = Path(name)
        if not name or name == MANIFEST_NAME or EXCLUDE_DIRS.intersection(relative.parts):
            continue
        path = REPO / relative
        if path.is_symlink() or not path.is_file():
            raise SystemExit(f"无法打包跟踪文件：{name}")
        files.append(path)
    validate_release_files(files)
    return files


def build_zip(files: list[Path], target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p in files:
            entry = zipfile.ZipInfo(p.relative_to(REPO).as_posix())
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            zf.writestr(entry, p.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="打发布包 + 生成清单")
    ap.add_argument("--version", default="", help="与 VERSION 文件相同的发布版本（--check-only 时可省略）")
    ap.add_argument("--out", default="dist", help="输出目录（默认 dist）")
    ap.add_argument("--notes", default="", help="一句话说明这版改了什么")
    ap.add_argument("--min-dsh", default="0.4.0", help="要求的最低 DSH 版本")
    ap.add_argument("--channel", default="stable")
    ap.add_argument("--manifest-out", default=MANIFEST_NAME, help="外置清单路径（默认仓库根）")
    ap.add_argument("--deny-file", type=Path, default=None, help="可选：库外敏感词清单路径（每行一个词）")
    ap.add_argument("--check-only", action="store_true", help="仅执行文件名门禁与正文隐私扫描，不生成 ZIP")
    a = ap.parse_args(argv)

    version = (REPO / "VERSION").read_text(encoding="utf-8-sig").strip()
    if not a.check_only:
        if a.version != version or not re.fullmatch(r"\d+\.\d+\.\d+(?:[-.][A-Za-z0-9]+)*", version):
            ap.error(f"--version 应是与 VERSION 一致的发布版本号（当前为 {version}）")
    files = tracked_files()
    if not files:
        print("没有可打包的文件")
        return 2
    deny_terms: list[str] = []
    if a.deny_file:
        deny_terms = [
            line.strip()
            for line in a.deny_file.read_text(encoding="utf-8-sig").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
    content_issues = scan_release_contents(files, deny_terms=deny_terms)
    if content_issues:
        raise SystemExit("发版正文隐私扫描未通过：\n  - " + "\n  - ".join(content_issues))
    if a.check_only:
        print(f"发版安全检查通过（共 {len(files)} 个文件，文件名门禁与正文隐私扫描 0 命中）。")
        return 0
    out_dir = REPO / a.out
    zip_path = out_dir / ("kit-%s.zip" % a.version)
    manifest_path = REPO / a.manifest_out
    if zip_path.resolve() == manifest_path.resolve():
        ap.error("清单路径不能与 ZIP 路径相同")
    build_zip(files, zip_path)

    data = zip_path.read_bytes()
    manifest = {
        "kit": KIT,
        "version": a.version,
        "channel": a.channel,
        "releasedAt": time.strftime("%Y-%m-%d"),
        "minDsh": a.min_dsh,
        "assets": [{"name": zip_path.name,
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "size": len(data)}],
        "plugins": [],
        "notes": a.notes or "见仓库提交记录",
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    print("打包：", zip_path, "（%d 个文件，%.1f KB）" % (len(files), len(data) / 1024.0))
    print("清单：", manifest_path)
    print("sha256：", manifest["assets"][0]["sha256"])
    print("\n下一步：")
    print("  1) git tag v%s && git push origin v%s" % (a.version, a.version))
    print("  2) 先上传并核对 Release 附件 %s" % zip_path.name)
    print("  3) 如需公布校验清单，可将外置 kit-manifest.json 随 Release 一并发布")
    return 0


if __name__ == "__main__":
    sys.exit(main())