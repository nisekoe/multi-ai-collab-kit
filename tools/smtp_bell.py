#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""smtp_bell.py — Generic SMTP/IMAP one-way doorbell provider for remote_bridge.

Design goals:
- Zero third-party dependencies (pure Python 3.10+ stdlib, including minimal SOCKS5 TCP dial).
- Zero hardcoded personal addresses, proxy ports, local hostnames, or machine paths.
- RFC 5321 compliant SMTP DATA transmission using ``email.policy.SMTP`` (strict CRLF).
- Pre-DATA vs post-DATA safety gate: fallback ports/proxies are ONLY attempted when a
  failure occurs BEFORE SMTP DATA submission. Once DATA is sent, any timeout or drop
  returns ``status="unknown"`` with the exact ``message_id`` and stops retrying so the
  doorbell never double-fires.
- Exact RFC-5322 ``Message-ID`` IMAP verification: ``SEARCH HEADER Message-ID`` followed
  by ``FETCH BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)]`` exact normalized comparison (never
  relies on substring-only SEARCH or Subject matching).

License: MIT.
"""
from __future__ import annotations

import base64
import email
import email.policy
import email.utils
import imaplib
import os
import secrets
import smtplib
import socket
import ssl
import struct
import time
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Callable, Sequence
from urllib.parse import urlparse


DEFAULT_MSGID_DOMAIN = "bridge.invalid"


class BellConfigError(ValueError):
    """Missing or invalid doorbell provider configuration."""


@dataclass(frozen=True)
class SmtpAttemptResult:
    """Structured outcome of a single doorbell send attempt."""

    status: str  # "queued" | "refused" | "unknown"
    ok: bool
    message_id: str
    reason: str
    stage: str  # "pre_data" | "data" | "accepted" | "config"
    port: int | None = None
    via_proxy: str = ""
    elapsed_sec: float = 0.0
    ambiguous: bool = False


def mask_address(address: str) -> str:
    """Mask an email address for safe logging."""
    addr = (address or "").strip()
    if "@" not in addr:
        return "***" if addr else ""
    local, domain = addr.split("@", 1)
    head = local[:2] if len(local) >= 2 else local[:1]
    return f"{head}***@{domain}"


def normalize_message_id(mid: str) -> str:
    """Normalize an RFC-5322 Message-ID by stripping whitespace and outer angle brackets."""
    s = (mid or "").strip()
    if s.startswith("<") and s.endswith(">") and len(s) >= 2:
        s = s[1:-1].strip()
    return s


def generate_message_id(domain: str = DEFAULT_MSGID_DOMAIN) -> str:
    """Generate a unique RFC-5322 Message-ID without leaking local machine hostname."""
    dom = (domain or DEFAULT_MSGID_DOMAIN).strip().lstrip("@")
    stamp = time.strftime("%Y%m%d%H%M%S", time.gmtime())
    rand = secrets.token_hex(8)
    return f"<rb-{stamp}-{rand}@{dom}>"


def parse_env_file(path: Path) -> dict[str, str]:
    """Read simple KEY=VALUE lines from an external secrets file."""
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            out[key] = val
    return out


def parse_socks5_proxy(url: str) -> tuple[str, int] | None:
    """Parse ``socks5://host:port`` or ``host:port`` into ``(host, port)``."""
    text = (url or "").strip()
    if not text:
        return None
    if "://" not in text:
        text = "socks5://" + text
    parsed = urlparse(text)
    if parsed.scheme.lower() not in {"socks5", "socks5h"}:
        raise BellConfigError(f"仅支持 socks5 代理协议：{url}")
    if not parsed.hostname or not parsed.port:
        raise BellConfigError(f"代理地址缺少主机或端口：{url}")
    return parsed.hostname, int(parsed.port)


def open_socks5_socket(
    dest_host: str,
    dest_port: int,
    proxy_host: str,
    proxy_port: int,
    timeout: float = 30.0,
) -> socket.socket:
    """Open a TCP connection through a no-auth SOCKS5 proxy using stdlib sockets."""
    sock = socket.create_connection((proxy_host, proxy_port), timeout=timeout)
    try:
        sock.settimeout(timeout)
        sock.sendall(b"\x05\x01\x00")
        resp = _recv_exact(sock, 2)
        if resp != b"\x05\x00":
            raise OSError(f"SOCKS5 握手被拒：{resp!r}")

        host_bytes = dest_host.encode("idna")
        if len(host_bytes) > 255:
            raise OSError("目标主机名超过 SOCKS5 上限")
        req = b"\x05\x01\x00\x03" + bytes([len(host_bytes)]) + host_bytes + struct.pack("!H", dest_port)
        sock.sendall(req)

        hdr = _recv_exact(sock, 4)
        if len(hdr) < 4 or hdr[0] != 5 or hdr[1] != 0:
            code = hdr[1] if len(hdr) >= 2 else -1
            raise OSError(f"SOCKS5 连接目标失败（错误码 {code}）")
        atyp = hdr[3]
        if atyp == 1:
            _recv_exact(sock, 4 + 2)
        elif atyp == 3:
            alen = _recv_exact(sock, 1)[0]
            _recv_exact(sock, alen + 2)
        elif atyp == 4:
            _recv_exact(sock, 16 + 2)
        else:
            raise OSError(f"SOCKS5 返回未知地址类型：{atyp}")
        return sock
    except Exception:
        sock.close()
        raise


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise OSError("SOCKS5 连接意外关闭")
        buf.extend(chunk)
    return bytes(buf)


def build_bell_message(
    sender: str,
    recipient: str,
    subject: str,
    body: str,
    *,
    message_id: str | None = None,
    msgid_domain: str = DEFAULT_MSGID_DOMAIN,
) -> tuple[EmailMessage, str]:
    """Build a UTF-8 plain-text doorbell email with CRLF SMTP policy and safe Message-ID."""
    msg = EmailMessage(policy=email.policy.SMTP)
    msg["From"] = sender
    msg["To"] = recipient
    msg["Subject"] = subject
    msg["Date"] = email.utils.formatdate(localtime=True)
    mid = (message_id or "").strip() or generate_message_id(domain=msgid_domain)
    if not (mid.startswith("<") and mid.endswith(">")):
        mid = f"<{normalize_message_id(mid)}>"
    msg["Message-ID"] = mid
    msg.set_content(body, subtype="plain", charset="utf-8")
    return msg, mid


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _auth_login_only(smtp: smtplib.SMTP, username: str, password: str) -> None:
    """Authenticate using a single AUTH LOGIN roundtrip (no multi-mechanism retry storm)."""
    code, resp = smtp.docmd("AUTH", "LOGIN " + _b64(username))
    if code == 334:
        code, resp = smtp.docmd(_b64(password))
    if code != 235:
        raise smtplib.SMTPAuthenticationError(code, resp)


class _ProxiedSMTP(smtplib.SMTP):
    def __init__(self, proxy: tuple[str, int], *args: Any, **kwargs: Any) -> None:
        self._proxy = proxy
        super().__init__(*args, **kwargs)

    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        return open_socks5_socket(host, port, self._proxy[0], self._proxy[1], timeout=timeout)


class _ProxiedSMTPSSL(smtplib.SMTP_SSL):
    def __init__(self, proxy: tuple[str, int], *args: Any, **kwargs: Any) -> None:
        self._proxy = proxy
        super().__init__(*args, **kwargs)

    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        raw = open_socks5_socket(host, port, self._proxy[0], self._proxy[1], timeout=timeout)
        return self.context.wrap_socket(raw, server_hostname=host)


class _ProxiedIMAP4SSL(imaplib.IMAP4_SSL):
    def __init__(self, proxy: tuple[str, int], *args: Any, **kwargs: Any) -> None:
        self._proxy = proxy
        super().__init__(*args, **kwargs)

    def _create_socket(self, timeout: float | None = None) -> socket.socket:
        raw = open_socks5_socket(
            self.host,
            self.port,
            self._proxy[0],
            self._proxy[1],
            timeout=timeout or 30.0,
        )
        return self.ssl_context.wrap_socket(raw, server_hostname=self.host)


def load_smtp_settings(
    secrets_file: Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Load SMTP/IMAP doorbell configuration from env vars and an optional secrets file."""
    environ = os.environ if env is None else env
    file_vals = parse_env_file(secrets_file) if secrets_file else {}

    def pick(*keys: str, default: str = "") -> str:
        for key in keys:
            val = environ.get(key)
            if val is not None and val.strip():
                return val.strip()
        for key in keys:
            val = file_vals.get(key)
            if val is not None and val.strip():
                return val.strip()
        return default

    return {
        "address": pick("REMOTE_BRIDGE_EMAIL", "SMTP_USER", "GMAIL_ADDRESS"),
        "recipient": pick("REMOTE_BRIDGE_TO", "REMOTE_BRIDGE_EMAIL", "SMTP_USER", "GMAIL_ADDRESS"),
        "password": pick("REMOTE_BRIDGE_PASSWORD", "SMTP_PASSWORD", "GMAIL_APP_PASSWORD"),
        "smtp_host": pick("REMOTE_BRIDGE_SMTP_HOST", "SMTP_HOST", default="smtp.gmail.com"),
        "imap_host": pick("REMOTE_BRIDGE_IMAP_HOST", "IMAP_HOST", default="imap.gmail.com"),
        "proxy": pick("REMOTE_BRIDGE_PROXY", "SMTP_PROXY", default=""),
        "msgid_domain": pick("REMOTE_BRIDGE_MSGID_DOMAIN", default=DEFAULT_MSGID_DOMAIN),
    }


def _extract_message_id_from_fetch(fetch_data: Any) -> str:
    """Parse exact Message-ID header from an IMAP FETCH response tuple list."""
    if not fetch_data:
        return ""
    for item in fetch_data:
        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray)):
            parsed = email.message_from_bytes(bytes(item[1]), policy=email.policy.default)
            val = parsed.get("Message-ID")
            if val:
                return str(val).strip()
    return ""


class SmtpImapBell:
    """One-way SMTP doorbell with exact Message-ID IMAP verification.

    ``smtp_opener`` and ``imap_opener`` can be injected in tests for 100% offline execution.
    """

    def __init__(
        self,
        *,
        address: str,
        password: str,
        recipient: str = "",
        smtp_host: str = "smtp.gmail.com",
        imap_host: str = "imap.gmail.com",
        ports: Sequence[int] = (587, 465),
        proxy: str = "",
        msgid_domain: str = DEFAULT_MSGID_DOMAIN,
        timeout: float = 30.0,
        smtp_opener: Callable[[str, int, tuple[str, int] | None, float], Any] | None = None,
        imap_opener: Callable[[str, int, tuple[str, int] | None, float], Any] | None = None,
    ) -> None:
        self.address = (address or "").strip()
        self.recipient = (recipient or self.address).strip()
        self.password = (password or "").strip()
        self.smtp_host = (smtp_host or "").strip()
        self.imap_host = (imap_host or "").strip()
        self.ports = tuple(int(p) for p in ports)
        self.proxy = parse_socks5_proxy(proxy) if proxy else None
        self.msgid_domain = (msgid_domain or DEFAULT_MSGID_DOMAIN).strip()
        self.timeout = float(timeout)
        self._smtp_opener = smtp_opener or self._default_open_smtp
        self._imap_opener = imap_opener or self._default_open_imap

    def _default_open_smtp(
        self,
        host: str,
        port: int,
        proxy: tuple[str, int] | None,
        timeout: float,
    ) -> smtplib.SMTP:
        ctx = ssl.create_default_context()
        if port == 465:
            client = (
                _ProxiedSMTPSSL(proxy, host, port, timeout=timeout, context=ctx)
                if proxy
                else smtplib.SMTP_SSL(host, port, timeout=timeout, context=ctx)
            )
            client.ehlo()
            return client
        client = (
            _ProxiedSMTP(proxy, host, port, timeout=timeout)
            if proxy
            else smtplib.SMTP(host, port, timeout=timeout)
        )
        client.ehlo()
        client.starttls(context=ctx)
        client.ehlo()
        return client

    def _default_open_imap(
        self,
        host: str,
        port: int,
        proxy: tuple[str, int] | None,
        timeout: float,
    ) -> imaplib.IMAP4_SSL:
        ctx = ssl.create_default_context()
        if proxy:
            return _ProxiedIMAP4SSL(proxy, host, port, ssl_context=ctx, timeout=timeout)
        return imaplib.IMAP4_SSL(host, port, ssl_context=ctx, timeout=timeout)

    def _routes(self) -> list[tuple[int, tuple[str, int] | None]]:
        routes: list[tuple[int, tuple[str, int] | None]] = []
        proxies: list[tuple[str, int] | None] = [None]
        if self.proxy is not None:
            proxies.append(self.proxy)
        for prx in proxies:
            for port in self.ports:
                routes.append((port, prx))
        return routes

    def send(
        self,
        *,
        subject: str,
        body: str,
        message_id: str | None = None,
    ) -> SmtpAttemptResult:
        """Send one doorbell email using RFC-5321 CRLF DATA bytes.

        Fallback routes are ONLY tried if failure happens BEFORE SMTP DATA submission.
        If an error occurs during/after DATA submission (timeout / socket drop), returns
        ``status="unknown"`` immediately without retrying another route.
        """
        if not self.address or not self.password or not self.smtp_host:
            return SmtpAttemptResult(
                status="refused",
                ok=False,
                message_id=message_id or "",
                reason="missing_credentials",
                stage="config",
            )

        msg, mid = build_bell_message(
            self.address,
            self.recipient,
            subject,
            body,
            message_id=message_id,
            msgid_domain=self.msgid_domain,
        )
        raw_bytes = msg.as_bytes(policy=email.policy.SMTP)
        last_error = "no_route_attempted"
        last_port: int | None = None
        last_proxy = ""

        for port, prx in self._routes():
            started = time.monotonic()
            proxy_label = f"{prx[0]}:{prx[1]}" if prx else ""
            last_port = port
            last_proxy = proxy_label
            client = None
            data_submitted = False
            try:
                client = self._smtp_opener(self.smtp_host, port, prx, self.timeout)
                if hasattr(client, "docmd"):
                    _auth_login_only(client, self.address, self.password)
                else:
                    client.login(self.address, self.password)

                if hasattr(client, "mail") and hasattr(client, "rcpt") and hasattr(client, "data"):
                    code, resp = client.mail(self.address)
                    if code != 250:
                        raise smtplib.SMTPSenderRefused(code, resp, self.address)
                    code, resp = client.rcpt(self.recipient)
                    if code not in (250, 251):
                        raise smtplib.SMTPRecipientsRefused({self.recipient: (code, resp)})
                    data_submitted = True
                    code, resp = client.data(raw_bytes)
                    if code != 250:
                        raise smtplib.SMTPDataError(code, resp)
                else:
                    data_submitted = True
                    client.send_message(msg)

                try:
                    client.quit()
                except Exception:
                    pass
                return SmtpAttemptResult(
                    status="queued",
                    ok=True,
                    message_id=mid,
                    reason="smtp_accepted",
                    stage="accepted",
                    port=port,
                    via_proxy=proxy_label,
                    elapsed_sec=round(time.monotonic() - started, 3),
                    ambiguous=False,
                )
            except smtplib.SMTPAuthenticationError as exc:
                return SmtpAttemptResult(
                    status="refused",
                    ok=False,
                    message_id=mid,
                    reason=f"smtp_auth_refused:{exc.smtp_code}",
                    stage="pre_data",
                    port=port,
                    via_proxy=proxy_label,
                    elapsed_sec=round(time.monotonic() - started, 3),
                )
            except (smtplib.SMTPSenderRefused, smtplib.SMTPRecipientsRefused, smtplib.SMTPDataError) as exc:
                return SmtpAttemptResult(
                    status="refused",
                    ok=False,
                    message_id=mid,
                    reason=f"smtp_rejected:{type(exc).__name__}",
                    stage="data" if data_submitted else "pre_data",
                    port=port,
                    via_proxy=proxy_label,
                    elapsed_sec=round(time.monotonic() - started, 3),
                )
            except (OSError, smtplib.SMTPException) as exc:
                elapsed = round(time.monotonic() - started, 3)
                if data_submitted:
                    return SmtpAttemptResult(
                        status="unknown",
                        ok=False,
                        message_id=mid,
                        reason=f"post_data_ambiguous:{type(exc).__name__}:{exc}",
                        stage="data",
                        port=port,
                        via_proxy=proxy_label,
                        elapsed_sec=elapsed,
                        ambiguous=True,
                    )
                last_error = f"pre_data_connect_failed:{type(exc).__name__}:{exc}"
            finally:
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass

        return SmtpAttemptResult(
            status="refused",
            ok=False,
            message_id=mid,
            reason=last_error,
            stage="pre_data",
            port=last_port,
            via_proxy=last_proxy,
        )

    def verify_message_id(self, message_id: str, mailbox: str = "INBOX") -> dict[str, Any]:
        """Verify whether the exact RFC-5322 ``Message-ID`` landed in IMAP inbox.

        RFC 9051 ``SEARCH HEADER`` performs substring matching, so every candidate returned
        by SEARCH is fetched via ``BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)]`` and compared
        by exact normalized Message-ID value.
        """
        mid = (message_id or "").strip()
        target_norm = normalize_message_id(mid)
        if not target_norm:
            return {"ok": False, "found": False, "reason": "empty_message_id"}
        if not self.address or not self.password or not self.imap_host:
            return {"ok": False, "found": False, "reason": "missing_credentials"}

        proxies: list[tuple[str, int] | None] = [None]
        if self.proxy is not None:
            proxies.append(self.proxy)

        last_err = "imap_unreachable"
        for prx in proxies:
            client = None
            try:
                client = self._imap_opener(self.imap_host, 993, prx, self.timeout)
                client.login(self.address, self.password)
                typ, _ = client.select(mailbox, readonly=True)
                if typ != "OK":
                    return {"ok": False, "found": False, "reason": f"select_failed:{typ}"}
                typ, data = client.search(None, "HEADER", "Message-ID", f'"{mid}"')
                if typ != "OK":
                    return {"ok": False, "found": False, "reason": f"search_failed:{typ}"}
                raw_ids = data[0].split() if data and data[0] else []
                exact_matches = 0
                for seq_id in raw_ids:
                    ftyp, fdata = client.fetch(seq_id, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
                    if ftyp != "OK":
                        continue
                    header_mid = _extract_message_id_from_fetch(fdata)
                    if normalize_message_id(header_mid) == target_norm:
                        exact_matches += 1
                return {
                    "ok": True,
                    "found": exact_matches > 0,
                    "match_count": exact_matches,
                    "candidate_count": len(raw_ids),
                    "message_id": mid,
                    "mailbox": mailbox,
                }
            except Exception as exc:
                last_err = f"{type(exc).__name__}:{exc}"
            finally:
                if client is not None:
                    try:
                        client.logout()
                    except Exception:
                        pass
        return {"ok": False, "found": False, "reason": last_err, "message_id": mid}
