"""email: console (log), file (data/mail/*.eml, the development default) or SMTP"""
from __future__ import annotations

import logging
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import make_msgid, formatdate
from pathlib import Path

log = logging.getLogger("portal.mail")


class Mailer:
    def __init__(self, cfg):
        self.cfg = cfg
        self.sent = []                                   # the last messages (tests, console backend)

    def send(self, to, subject, body, attachments=(), cc=()):
        msg = EmailMessage()
        msg["From"] = self.cfg.mail_from
        msg["To"] = to
        if cc:
            msg["Cc"] = ", ".join(c for c in cc if c)
        msg["Subject"] = subject
        msg["Date"] = formatdate(localtime=False)
        msg["Message-ID"] = make_msgid(domain="print.local")
        msg.set_content(body)
        for name, data, ctype in attachments:
            main, sub = ctype.split("/", 1)
            msg.add_attachment(data, maintype=main, subtype=sub, filename=name)
        self.sent.append(dict(to=to, cc=list(cc), subject=subject, body=body,
                              attachments=[a[0] for a in attachments], time=time.time()))
        del self.sent[:-200]
        b = self.cfg.mail_backend
        if b == "smtp":
            self._smtp(msg)
        elif b == "file":
            d = Path(self.cfg.data_dir) / "mail"
            d.mkdir(parents=True, exist_ok=True)
            safe = "".join(ch if ch.isalnum() else "_" for ch in to)[:60]
            (d / f"{time.strftime('%Y%m%d-%H%M%S')}-{int(time.time() * 1e6) % 1_000_000:06d}-{safe}.eml") \
                .write_bytes(bytes(msg))
        log.info("mail to %s: %s", to, subject)
        if b == "console":
            print(f"--- mail to {to}: {subject}\n{body}\n---")
        return msg

    def _smtp(self, msg):
        c = self.cfg
        if c.smtp_tls == "ssl":
            s = smtplib.SMTP_SSL(c.smtp_host, c.smtp_port, context=ssl.create_default_context(), timeout=30)
        else:
            s = smtplib.SMTP(c.smtp_host, c.smtp_port, timeout=30)
            if c.smtp_tls == "starttls":
                s.starttls(context=ssl.create_default_context())
        with s:
            if c.smtp_user:
                s.login(c.smtp_user, c.smtp_password)
            s.send_message(msg)
