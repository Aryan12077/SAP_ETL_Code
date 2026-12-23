"""E-mail alerts against a real (local) SMTP server whose certificate is for a different name — the
"Hostname mismatch" seen with smtp.essindia.com — over SSL (465-style) and STARTTLS (587-style)."""
import socket
import ssl
import subprocess
import threading

import pytest

from portal_api.errors import ApiError
from portal_api.services.notify import Notifier, certificate_names


class Repo:
    def __init__(self):
        self.meta = {}

    def get_meta(self, k, d=None):
        return self.meta.get(k, d)

    def set_meta(self, k, v):
        self.meta[k] = v


class Secrets:
    def __init__(self):
        self.d = {}

    def put(self, i, pw):
        self.d["keyring:" + i] = pw
        return "keyring:" + i

    def get(self, ref):
        return self.d.get(ref)

    def delete(self, ref):
        self.d.pop(ref, None)


@pytest.fixture(scope="module")
def cert(tmp_path_factory):
    d = tmp_path_factory.mktemp("cert")
    key, crt = d / "k.pem", d / "c.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(crt),
                    "-days", "2", "-subj", "/CN=mail.hostingprovider.test",
                    "-addext", "subjectAltName=DNS:mail.hostingprovider.test,DNS:*.hostingprovider.test"],
                   check=True, capture_output=True)
    return str(crt), str(key)


class MiniSmtp:
    """Just enough SMTP: EHLO, STARTTLS, AUTH PLAIN/LOGIN, MAIL, RCPT, DATA, QUIT."""

    def __init__(self, cert, implicit_tls):
        self.ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        self.ctx.load_cert_chain(*cert)
        self.implicit = implicit_tls
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.messages = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._session, args=(c,), daemon=True).start()

    def _session(self, c):
        try:
            if self.implicit:
                c = self.ctx.wrap_socket(c, server_side=True)
            f = c.makefile("rwb")

            def say(t):
                f.write(t.encode() + b"\r\n")
                f.flush()
            say("220 mini ESMTP")
            data, in_data = [], False
            while True:
                line = f.readline()
                if not line:
                    return
                t = line.decode().rstrip("\r\n")
                if in_data:
                    if t == ".":
                        self.messages.append("\n".join(data))
                        in_data, data = False, []
                        say("250 queued")
                    else:
                        data.append(t)
                    continue
                cmd = t.split(" ")[0].upper()
                if cmd in ("EHLO", "HELO"):
                    say("250-mini")
                    if not self.implicit:
                        say("250-STARTTLS")
                    say("250 AUTH PLAIN LOGIN")
                elif cmd == "STARTTLS":
                    say("220 go ahead")
                    c = self.ctx.wrap_socket(c, server_side=True)
                    f = c.makefile("rwb")
                elif cmd == "AUTH":
                    say("235 ok")
                elif cmd in ("MAIL", "RCPT", "RSET", "NOOP"):
                    say("250 ok")
                elif cmd == "DATA":
                    in_data = True
                    say("354 end with .")
                elif cmd == "QUIT":
                    say("221 bye")
                    return
                else:
                    say("502 ?")
        except (OSError, ssl.SSLError):
            return


@pytest.mark.parametrize("security", ["ssl", "starttls"])
def test_hostname_mismatch_names_the_right_server_and_verify_off_sends(cert, security):
    srv = MiniSmtp(cert, implicit_tls=security == "ssl")
    repo, secrets = Repo(), Secrets()
    n = Notifier(repo, secrets, timeout_s=5)
    n.save({"enabled": True, "recipients": ["me@example.com"], "smtpHost": "127.0.0.1", "smtpPort": srv.port,
            "security": security, "username": "me@example.com", "fromAddress": "me@example.com"}, "pw")
    assert certificate_names("127.0.0.1", srv.port, security, 5) == ["mail.hostingprovider.test", "*.hostingprovider.test"]
    with pytest.raises(ApiError) as e:
        n.send_test("tester")
    assert e.value.code == "EMAIL_FAILED"
    assert "mail.hostingprovider.test" in e.value.hint and "use one of these names" in e.value.hint.lower()
    assert n.public()["lastError"]["message"].startswith("SSLCertVerificationError")
    # an internal server you trust: verification off → delivered
    n.save({**n.public(), "verifyTls": False}, None)
    n.send_test("tester")
    assert srv.messages and "test e-mail" in srv.messages[-1].lower()
    assert n.public()["lastError"] is None and n.public()["lastSent"]
