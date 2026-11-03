"""Gmail: OAuth creds load/refresh, metadata fetch, bucketing, brief build, pruning.

Uses AuthorizedSession against the REST API directly (no google-api-python-client: too heavy for 1 GB).
Logging rule: counts and error classes only. Never senders, subjects or tokens.
"""
import base64
import html
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from html.parser import HTMLParser

from flask import current_app

from .. import constants as C
from ..crypto import decrypt_str, encrypt_str
from ..db import get_json_setting, get_setting, set_setting
from . import now_iso, now_utc, today_local

log = logging.getLogger("cc.gmail")


class GmailError(Exception):
    pass


# ---- Credentials ------------------------------------------------------------
def store_credentials(conn, creds_json: str) -> None:
    set_setting(conn, "gmail_token_enc", encrypt_str(creds_json).decode())
    conn.commit()


def load_session(conn):
    from google.auth.transport.requests import AuthorizedSession, Request
    from google.oauth2.credentials import Credentials

    enc = get_setting(conn, "gmail_token_enc")
    if not enc:
        raise GmailError("not_authorized")
    creds = Credentials.from_authorized_user_info(json.loads(decrypt_str(enc)), [C.GMAIL_SCOPE])
    if not creds.valid:
        try:
            creds.refresh(Request())
        except Exception as e:  # RefreshError etc. — class name only
            raise GmailError(f"refresh_failed.{type(e).__name__}") from None
        store_credentials(conn, creds.to_json())
    return AuthorizedSession(creds)


# ---- Fetch ------------------------------------------------------------------
def _get(sess, path, params=None):
    r = sess.get(C.GMAIL_API + path, params=params, timeout=30)
    if r.status_code >= 400:
        raise GmailError(f"http.{r.status_code}")
    return r.json()


def list_ids(sess, q: str, limit: int = 500) -> list[dict]:
    out, token = [], None
    while len(out) < limit:
        params = {"q": q, "maxResults": 100}
        if token:
            params["pageToken"] = token
        page = _get(sess, "/messages", params)
        out += page.get("messages", [])
        token = page.get("nextPageToken")
        if not token:
            break
    return out[:limit]


def parse_metadata(msg: dict) -> dict:
    headers = {h["name"].lower(): h["value"] for h in (msg.get("payload") or {}).get("headers", [])}
    name, email = parseaddr(headers.get("from", ""))
    ts = int(msg.get("internalDate", "0")) / 1000
    return {
        "id": msg["id"],
        "thread_id": msg.get("threadId"),
        "received_at": datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds"),
        "sender_name": name or email,
        "sender_email": email.lower(),
        "subject": headers.get("subject", ""),
        # Gmail returns HTML-entity-encoded snippets; decode to plain text, Jinja re-escapes.
        "snippet": html.unescape(msg.get("snippet", "")),
        "labels": msg.get("labelIds", []),
    }


# ---- Bucketing --------------------------------------------------------------
def _domain_match(email: str, domains) -> bool:
    dom = email.rsplit("@", 1)[-1].lower() if "@" in email else ""
    return any(dom == d.lower() or dom.endswith("." + d.lower()) for d in domains if d)


def _kw_match(text: str, keywords) -> bool:
    t = (text or "").lower()
    return any(re.search(r"\b" + re.escape(k.lower()) + r"\b", t) for k in keywords if k)


def bucket_for(m: dict, rules: dict) -> str:
    labels = set(m.get("labels") or [])
    if _domain_match(m["sender_email"], rules.get("money_domains", [])) or _kw_match(
            m["subject"], rules.get("money_keywords", [])):
        return "money"
    if _domain_match(m["sender_email"], rules.get("business_domains", [])) or _kw_match(
            m["subject"], rules.get("business_keywords", [])):
        return "business"
    if _kw_match(m["subject"], rules.get("deadline_keywords", [])):
        return "deadlines"
    if ("UNREAD" in labels and "CATEGORY_PERSONAL" in labels
            and not any(p in m["sender_email"] for p in rules.get("noreply_patterns", []))):
        return "needs_reply"
    return "other"


def category_of(labels) -> str:
    for lab in labels or []:
        if lab in C.GMAIL_CATEGORY_LABELS:
            return C.GMAIL_CATEGORY_LABELS[lab]
    return "Primary"


def upsert_message(conn, m: dict, bucket: str) -> None:
    conn.execute(
        """INSERT INTO gmail_messages(id, thread_id, received_at, sender_name, sender_email, subject,
               snippet, labels, bucket) VALUES (?,?,?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET labels=excluded.labels, bucket=excluded.bucket""",
        (m["id"], m["thread_id"], m["received_at"], m["sender_name"], m["sender_email"], m["subject"],
         m["snippet"], ",".join(m["labels"]), bucket),
    )


# ---- Claude brief body ------------------------------------------------------
class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "head", "title"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self._skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(s: str) -> str:
    p = _TextExtractor()
    p.feed(s)
    p.close()
    text = "".join(p.parts)
    return re.sub(r"\n\s*\n+", "\n\n", re.sub(r"[ \t]+", " ", text)).strip()


def _b64(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")


def extract_body(payload: dict) -> str:
    plain, htm = [], []

    def walk(p):
        mt, data = p.get("mimeType", ""), (p.get("body") or {}).get("data")
        if data and mt == "text/plain":
            plain.append(_b64(data))
        elif data and mt == "text/html":
            htm.append(_b64(data))
        for c in p.get("parts", []) or []:
            walk(c)

    walk(payload or {})
    if plain:
        return "\n".join(plain).strip()[:20000]
    return html_to_text("\n".join(htm))[:20000]


def fetch_claude_brief(sess, query: str) -> dict | None:
    ids = list_ids(sess, f"({query}) newer_than:1d", limit=1)
    if not ids:
        return None
    msg = _get(sess, f"/messages/{ids[0]['id']}", {"format": "full"})
    meta = parse_metadata(msg)
    return {"thread_id": meta["thread_id"], "received_at": meta["received_at"],
            "subject": meta["subject"], "body": extract_body(msg.get("payload"))}


# ---- Brief ------------------------------------------------------------------
def build_brief(conn, since_iso: str) -> dict:
    rows = conn.execute(
        "SELECT * FROM gmail_messages WHERE received_at>=? ORDER BY received_at DESC", (since_iso,)
    ).fetchall()
    content = {"buckets": {b: [] for b in C.BUCKETS if b != "other"}, "other_counts": {}, "total": len(rows)}
    for r in rows:
        if r["bucket"] == "other":
            cat = category_of((r["labels"] or "").split(","))
            content["other_counts"][cat] = content["other_counts"].get(cat, 0) + 1
            continue
        content["buckets"].setdefault(r["bucket"], []).append({
            k: r[k] for k in ("thread_id", "received_at", "sender_name", "sender_email", "subject", "snippet")
        })
    return content


def prune(conn) -> None:
    now = now_utc()
    conn.execute("DELETE FROM gmail_messages WHERE received_at<?",
                 ((now - timedelta(days=C.GMAIL_KEEP_DAYS)).isoformat(timespec="seconds"),))
    conn.execute("DELETE FROM briefs WHERE date<?",
                 ((today_local() - timedelta(days=C.BRIEF_KEEP_DAYS)).isoformat(),))
    conn.commit()


def run_brief(conn, sess=None) -> tuple[bool, str]:
    cfg = current_app.config["CC"]
    try:
        sess = sess or load_session(conn)
        rules = {**C.DEFAULT_BRIEF_RULES, **get_json_setting(conn, "brief_rules", {})}
        ids = list_ids(sess, "newer_than:1d")
        for i in ids:
            msg = _get(sess, f"/messages/{i['id']}",
                       [("format", "metadata"), ("metadataHeaders", "From"),
                        ("metadataHeaders", "Subject"), ("metadataHeaders", "Date")])
            m = parse_metadata(msg)
            upsert_message(conn, m, bucket_for(m, rules))
        conn.commit()
        content = build_brief(conn, (now_utc() - timedelta(days=1)).isoformat(timespec="seconds"))
        content["claude_brief"] = (
            fetch_claude_brief(sess, cfg.GMAIL_CLAUDE_BRIEF_QUERY) if cfg.GMAIL_CLAUDE_BRIEF_QUERY else None
        )
        conn.execute(
            "INSERT INTO briefs(date, generated_at, content_json) VALUES (?,?,?) "
            "ON CONFLICT(date) DO UPDATE SET generated_at=excluded.generated_at, content_json=excluded.content_json",
            (today_local().isoformat(), now_iso(), json.dumps(content)),
        )
        conn.commit()
        prune(conn)
    except GmailError as e:
        log.warning("brief failed code=%s", e)
        return False, f"error={e}"
    except Exception as e:  # network etc.: class only
        log.warning("brief failed class=%s", type(e).__name__)
        return False, f"error={type(e).__name__}"
    msg = f"messages={len(ids)} total_24h={content['total']}"
    log.info("brief %s", msg)
    return True, msg
