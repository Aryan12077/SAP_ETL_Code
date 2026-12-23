"""E-mail alerts for scheduled runs (missed, skipped, failed), sent with the standard library's smtplib.

Settings live in the store's meta "notifications"; the SMTP password is kept in Windows Credential Manager
(SecretStore), never in the store file.
"""
from __future__ import annotations

import html
import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any, Dict, List, Optional

from ..errors import ApiError

log = logging.getLogger("portal_api.notify")

EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
SECRET_ID = "smtp_notifications"
DEFAULTS: Dict[str, Any] = {
    "enabled": False, "recipients": [], "smtpHost": "", "smtpPort": 587, "security": "starttls",
    "username": "", "fromAddress": "", "secretRef": None, "portalUrl": "http://localhost:5173",
    "notifyMissed": True, "notifyFailures": True, "verifyTls": True,
}
PUBLIC = ("enabled", "recipients", "smtpHost", "smtpPort", "security", "username", "fromAddress", "portalUrl",
          "notifyMissed", "notifyFailures", "verifyTls")


class Notifier:
    def __init__(self, repo, secrets, timeout_s: int = 20):
        self._repo, self._secrets, self._timeout = repo, secrets, timeout_s

    # ------------------------------------------------------------ settings
    def settings(self) -> Dict[str, Any]:
        return {**DEFAULTS, **(self._repo.get_meta("notifications") or {})}

    def public(self) -> Dict[str, Any]:
        s = self.settings()
        return {**{k: s[k] for k in PUBLIC}, "hasPassword": bool(s.get("secretRef")),
                "lastSent": s.get("lastSent"), "lastError": s.get("lastError")}

    def save(self, data: Dict[str, Any], password: Optional[str]) -> Dict[str, Any]:
        s = self.settings()
        recipients = [r.strip() for r in data.get("recipients") or [] if r and r.strip()]
        bad = [r for r in recipients if not EMAIL.match(r)]
        if bad:
            raise ApiError(422, "VALIDATION_FAILED", f"Not an e-mail address: {', '.join(bad)}.")
        sender = (data.get("fromAddress") or "").strip()
        if sender and not EMAIL.match(sender):
            raise ApiError(422, "VALIDATION_FAILED", f"Sender '{sender}' is not an e-mail address.")
        port = int(data.get("smtpPort") or 0)
        if not 1 <= port <= 65535:
            raise ApiError(422, "VALIDATION_FAILED", "SMTP port must be between 1 and 65535.")
        security = data.get("security") or "starttls"
        if security not in ("starttls", "ssl", "none"):
            raise ApiError(422, "VALIDATION_FAILED", "Security must be starttls, ssl or none.")
        if data.get("enabled") and (not recipients or not (data.get("smtpHost") or "").strip()):
            raise ApiError(422, "VALIDATION_FAILED", "Alerts need an SMTP server and at least one recipient.",
                           "Fill in the SMTP server and the e-mail address(es) to notify, or turn alerts off.")
        s.update({"enabled": bool(data.get("enabled")), "recipients": recipients,
                  "smtpHost": (data.get("smtpHost") or "").strip(), "smtpPort": port, "security": security,
                  "username": (data.get("username") or "").strip(), "fromAddress": sender,
                  "portalUrl": (data.get("portalUrl") or DEFAULTS["portalUrl"]).strip(),
                  "notifyMissed": bool(data.get("notifyMissed", True)),
                  "notifyFailures": bool(data.get("notifyFailures", True)),
                  "verifyTls": bool(data.get("verifyTls", True))})
        if password:
            s["secretRef"] = self._secrets.put(SECRET_ID, password)
        elif data.get("clearPassword"):
            self._secrets.delete(s.get("secretRef"))
            s["secretRef"] = None
        self._repo.set_meta("notifications", s)
        return self.public()

    # ------------------------------------------------------------ sending
    def send(self, subject: str, text: str, html_body: str, settings: Optional[Dict[str, Any]] = None) -> None:
        s = settings or self.settings()
        if not s.get("smtpHost") or not s.get("recipients"):
            raise ApiError(409, "NOT_CONFIGURED", "E-mail alerts are not set up.",
                           "Settings → Scheduler & e-mail alerts: enter the SMTP server and recipients.")
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = s.get("fromAddress") or s.get("username") or "sap-portal@localhost"
        msg["To"] = ", ".join(s["recipients"])
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid("sap-portal")
        msg.set_content(text)
        msg.add_alternative(html_body, subtype="html")
        password = self._secrets.get(s.get("secretRef")) if s.get("secretRef") else None
        ctx = _tls_context(bool(s.get("verifyTls", True)))
        try:
            server = _connect(s["smtpHost"], int(s["smtpPort"]), s.get("security") or "starttls", ctx, self._timeout)
            with server:
                if s.get("username") and password:
                    server.login(s["username"], password)
                server.send_message(msg)
        except ssl.SSLCertVerificationError as exc:
            names = certificate_names(s["smtpHost"], int(s["smtpPort"]), s.get("security") or "starttls", self._timeout)
            if names:
                hint = (f"The server at {s['smtpHost']}:{s['smtpPort']} presents a certificate for: {', '.join(names)}. "
                        f"Use one of these names as the SMTP server (a name without '*', e.g. "
                        f"{_example(names, s['smtpHost'])}).")
            else:
                hint = ("The server's certificate is not valid for this name (or is self-signed). Use the server name "
                        "your mail provider gives for SMTP, or turn off 'Verify the server certificate' for an "
                        "internal server you trust.")
            self._remember(error=f"{type(exc).__name__}: {exc}")
            raise ApiError(502, "EMAIL_FAILED", f"The e-mail could not be sent: {exc}", hint) from exc
        except (OSError, smtplib.SMTPException) as exc:
            self._remember(error=f"{type(exc).__name__}: {exc}")
            raise ApiError(502, "EMAIL_FAILED", f"The e-mail could not be sent: {exc}",
                           _hint(exc)) from exc
        self._remember(error=None)
        log.info("E-mail sent to %s: %s", ", ".join(s["recipients"]), subject)

    def _remember(self, error: Optional[str]) -> None:
        from .common import now
        cur = self.settings()
        if error:
            cur["lastError"] = {"at": now(), "message": error[:500]}
        else:
            cur["lastSent"] = now()
            cur["lastError"] = None
        self._repo.set_meta("notifications", cur)

    def send_test(self, by: str) -> Dict[str, Any]:
        s = self.settings()
        self.send("SAP Integration Portal: test e-mail",
                  f"This is a test e-mail from the SAP Integration Portal, sent by {by}.\n"
                  "Scheduled-run alerts (missed runs and failures) will arrive at this address.",
                  _page("Test e-mail", f"<p>This is a test e-mail from the SAP Integration Portal, sent by "
                        f"<b>{html.escape(by)}</b>.</p><p>Scheduled-run alerts (missed runs and failures) will arrive "
                        "at this address.</p>", s.get("portalUrl")), s)
        return self.public()

    def send_alert(self, items: List[Dict[str, Any]]) -> bool:
        """items: {kind: missed|skipped|failed|not_started, pipelineName, pipelineId, slot, reason, hint, executionId}"""
        s = self.settings()
        keep = [i for i in items if (i["kind"] == "failed" and s.get("notifyFailures"))
                or (i["kind"] != "failed" and s.get("notifyMissed"))]
        if not s.get("enabled") or not keep:
            return False
        n_failed = sum(1 for i in keep if i["kind"] == "failed")
        n_missed = len(keep) - n_failed
        parts = ([f"{n_missed} missed"] if n_missed else []) + ([f"{n_failed} failed"] if n_failed else [])
        subject = f"SAP Integration Portal: {' and '.join(parts)} scheduled run{'s' if len(keep) > 1 else ''}"
        label = {"missed": "Missed", "skipped": "Skipped", "failed": "Failed", "not_started": "Not started"}
        base = (s.get("portalUrl") or "").rstrip("/")
        rows, lines = [], []
        for i in keep:
            link = f"{base}/pipelines/{i['pipelineId']}" + (f"?tab=runs" if i.get("executionId") else "")
            reason = i.get("reason") or ""
            hint = i.get("hint") or ""
            rows.append(
                "<tr>"
                f"<td style='padding:6px 10px;border-bottom:1px solid #eee'><a href='{html.escape(link)}'>{html.escape(i['pipelineName'])}</a></td>"
                f"<td style='padding:6px 10px;border-bottom:1px solid #eee;white-space:nowrap'>{html.escape(i.get('slot') or '')}</td>"
                f"<td style='padding:6px 10px;border-bottom:1px solid #eee;color:{'#b42318' if i['kind'] == 'failed' else '#b54708'}'><b>{label[i['kind']]}</b></td>"
                f"<td style='padding:6px 10px;border-bottom:1px solid #eee'>{html.escape(reason)}"
                + (f"<div style='color:#667085;font-size:12px'>{html.escape(hint)}</div>" if hint else "")
                + (f"<div style='color:#667085;font-size:12px'>Run {html.escape(i['executionId'])}</div>" if i.get("executionId") else "")
                + "</td></tr>")
            lines.append(f"- {label[i['kind']]}: {i['pipelineName']} (scheduled {i.get('slot')}) — {reason}"
                         + (f" [{hint}]" if hint else "") + (f" (run {i['executionId']})" if i.get("executionId") else ""))
        table = ("<table style='border-collapse:collapse;font-size:14px'><thead><tr>"
                 + "".join(f"<th style='text-align:left;padding:6px 10px;border-bottom:2px solid #ddd'>{h}</th>"
                           for h in ("Pipeline", "Scheduled for", "Result", "Reason"))
                 + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table>")
        text = "Scheduled pipeline runs that need attention:\n\n" + "\n".join(lines) + f"\n\nPortal: {base}\n"
        self.send(subject, text, _page("Scheduled runs that need attention", table, base), s)
        return True


def _page(title: str, body: str, url: Optional[str]) -> str:
    link = f"<p style='color:#667085;font-size:12px'>Open the portal: <a href='{html.escape(url or '')}'>{html.escape(url or '')}</a></p>" if url else ""
    return (f"<div style='font-family:Segoe UI,Arial,sans-serif;color:#101828'><h2 style='font-size:18px'>"
            f"{html.escape(title)}</h2>{body}{link}<p style='color:#98a2b3;font-size:12px'>"
            "Sent by the SAP Integration Portal scheduler. Times are IST.</p></div>")


def _hint(exc: Exception) -> str:
    m = str(exc).lower()
    if isinstance(exc, smtplib.SMTPAuthenticationError) or "auth" in m:
        return ("The server refused the user name or password. For Gmail / Outlook.com use an app password "
                "(2-step verification must be on); for Microsoft 365 SMTP AUTH must be allowed for the mailbox.")
    if "timed out" in m or "getaddrinfo" in m or "refused" in m:
        return "The SMTP server could not be reached: check the server name, port and security, and the network/VPN."
    if "ssl" in m or "tls" in m:
        return "TLS mismatch: port 587 normally uses STARTTLS, port 465 uses SSL."
    return "Check the SMTP settings."


# ------------------------------------------------------------ TLS helpers
def _tls_context(verify: bool) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if not verify:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _connect(host: str, port: int, security: str, ctx: ssl.SSLContext, timeout: int) -> smtplib.SMTP:
    if security == "ssl":
        server: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=timeout, context=ctx)
    else:
        server = smtplib.SMTP(host, port, timeout=timeout)
    try:
        server.ehlo()
        if security == "starttls":
            server.starttls(context=ctx)
            server.ehlo()
    except BaseException:
        server.close()
        raise
    return server


def certificate_names(host: str, port: int, security: str, timeout: int = 15) -> List[str]:
    """The host names in the server's certificate (subject CN + subjectAltName DNS), read without verifying it,
    so the user can see which SMTP server name matches. Empty when it cannot be read."""
    try:
        der = _peer_der(host, port, security, timeout)
        if not der:
            return []
        return _names_from_der(der)
    except Exception as exc:  # diagnostics only
        log.info("Certificate names of %s:%s not readable: %s", host, port, exc)
        return []


def _peer_der(host: str, port: int, security: str, timeout: int) -> Optional[bytes]:
    ctx = _tls_context(False)
    if security == "ssl":
        import socket
        with socket.create_connection((host, port), timeout=timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname=host) as tls:
                return tls.getpeercert(binary_form=True)
    server = smtplib.SMTP(host, port, timeout=timeout)
    try:
        server.ehlo()
        server.starttls(context=ctx)
        return server.sock.getpeercert(binary_form=True)  # type: ignore[union-attr]
    finally:
        try:
            server.close()
        except Exception:
            pass


def _names_from_der(der: bytes) -> List[str]:
    import os
    import tempfile
    pem = ssl.DER_cert_to_PEM_cert(der)
    fd, path = tempfile.mkstemp(suffix=".pem")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(pem)
        info = ssl._ssl._test_decode_cert(path)  # type: ignore[attr-defined]
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    names: List[str] = []
    for typ, val in info.get("subjectAltName", ()):
        if typ == "DNS" and val not in names:
            names.append(val)
    for rdn in info.get("subject", ()):
        for k, v in rdn:
            if k == "commonName" and v not in names:
                names.append(v)
    return names


def _example(names: List[str], host: str) -> str:
    plain = [n for n in names if "*" not in n]
    if plain:
        return plain[0]
    wild = names[0]
    return wild.replace("*", "smtp", 1) if wild.startswith("*.") else wild
