"""Small shared helpers: credential-safe logging above all.

Rule (2026-10-23 camera-stack audit): a URL carrying credentials must
never reach a log file, a crash report, or the screen. Every string
that might contain one goes through :func:`redact` first.
"""
import re
import threading
import time

_URL_CRED_RE = re.compile(r"(?i)\b(rtsp|rtsps|http|https)://([^/@\s:]+)(:[^/@\s]*)?@")
_PW_SHAPE_RE = re.compile(r"(?i)\b(password|passwd|pwd)\s*[:=]\s*[^\s&\"',;]+")


def redact(text):
    """Strip credential shapes from text: ``scheme://user:pass@``
    userinfo AND bare ``password=<value>`` shapes (the XMEye path
    form, an exception message carrying a login — Pack D F04:
    redaction that only knows URLs is blind to both)."""
    if text is None:
        return ""
    out = _URL_CRED_RE.sub(lambda m: "%s://***@" % m.group(1), str(text))
    return _PW_SHAPE_RE.sub(lambda m: "%s=***" % m.group(1), out)


def build_url(scheme, host, port, path, username="", password=""):
    """Build a stream URL in memory. The result is sensitive: use it to
    connect, never to log or store (audit item 2 — URLs are built at
    connect time from a separate credentials object, never stored).

    Some families (XMEye / legacy CN) take the login inside the path
    itself. Templates carry ``{user}`` / ``{password}`` placeholders —
    never a baked credential (Pack D) — and the login is substituted
    here, at connect time, from the camera's own credentials. When a
    path carries its own login, the userinfo form is not added."""
    if not path.startswith("/"):
        path = "/" + path
    from urllib.parse import quote
    path_login = "{user}" in path or "{password}" in path
    if path_login:
        path = path.replace("{user}", quote(username, safe=""))
        path = path.replace("{password}", quote(password, safe=""))
    auth = ""
    if username and not path_login:
        auth = quote(username, safe="")
        if password:
            auth += ":" + quote(password, safe="")
        auth += "@"
    if port:
        return "%s://%s%s:%d%s" % (scheme, auth, host, int(port), path)
    return "%s://%s%s%s" % (scheme, auth, host, path)


class Log:
    """Thread-safe in-memory log with redaction; keeps a tail for the
    diagnostics view and crash reports."""

    def __init__(self, keep=400):
        self._lines = []
        self._keep = keep
        self._lock = threading.Lock()

    def __call__(self, message):
        line = "%s  %s" % (time.strftime("%H:%M:%S"), redact(message))
        with self._lock:
            self._lines.append(line)
            if len(self._lines) > self._keep:
                del self._lines[: len(self._lines) - self._keep]

    def tail(self, n=80):
        with self._lock:
            return list(self._lines[-n:])


LOG = Log()
