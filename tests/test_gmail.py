"""Gmail bucketing, brief build, pruning and untrusted-content escaping. All messages are synthetic."""
import base64
import json
import time
from datetime import timedelta

from app import constants as C
from app.services import gmail as G
from app.services import now_utc

RULES = {**C.DEFAULT_BRIEF_RULES, "business_domains": ["synthclient.example"]}


def m(sender="person@synth.example", subject="hello", labels=("INBOX",)):
    return {"sender_email": sender, "subject": subject, "labels": list(labels)}


# ---- Buckets ---------------------------------------------------------------------
def test_money_by_domain_and_subdomain():
    assert G.bucket_for(m("alerts@chase.com"), RULES) == "money"
    assert G.bucket_for(m("no-reply@alerts.capitalone.com"), RULES) == "money"


def test_lookalike_domain_not_money():
    assert G.bucket_for(m("x@notchase.com"), RULES) == "other"


def test_money_by_keyword():
    assert G.bucket_for(m(subject="Your statement is ready"), RULES) == "money"
    assert G.bucket_for(m(subject="PAST DUE notice"), RULES) == "money"  # money before deadlines


def test_business():
    assert G.bucket_for(m("a@synthclient.example"), RULES) == "business"
    assert G.bucket_for(m(subject="New lead from form"), RULES) == "business"


def test_deadlines():
    assert G.bucket_for(m(subject="Registration expires Friday"), RULES) == "deadlines"
    assert G.bucket_for(m(subject="Appointment tomorrow"), RULES) == "deadlines"


def test_keyword_word_boundary():
    assert G.bucket_for(m(subject="residue cleanup"), RULES) == "other"  # 'due' inside a word


def test_needs_reply():
    lab = ("INBOX", "UNREAD", "CATEGORY_PERSONAL")
    assert G.bucket_for(m("friend@synth.example", "lunch?", lab), RULES) == "needs_reply"
    assert G.bucket_for(m("noreply@synth.example", "lunch?", lab), RULES) == "other"
    assert G.bucket_for(m("notifications@synth.example", "hi", lab), RULES) == "other"
    assert G.bucket_for(m("friend@synth.example", "lunch?", ("INBOX", "CATEGORY_PERSONAL")), RULES) == "other"


def test_category_of():
    assert G.category_of(["INBOX", "CATEGORY_PROMOTIONS"]) == "Promotions"
    assert G.category_of(["INBOX"]) == "Primary"


def test_parse_metadata_decodes_snippet():
    raw = {"id": "m1", "threadId": "th1", "internalDate": str(int(time.time() * 1000)), "snippet": "it&#39;s &lt;b&gt;",
           "labelIds": ["INBOX"], "payload": {"headers": [{"name": "From", "value": "Synth Person <SP@Synth.Example>"},
                                                        {"name": "Subject", "value": "Hi"}]}}
    p = G.parse_metadata(raw)
    assert p["sender_name"] == "Synth Person" and p["sender_email"] == "sp@synth.example"
    assert p["snippet"] == "it's <b>"


# ---- HTML -> text ------------------------------------------------------------------
def test_html_to_text_strips_scripts_and_tags():
    out = G.html_to_text("<html><head><style>x{}</style></head><body><p>Hello <b>you</b></p>"
                         "<script>alert(1)</script><div>Line two &amp; more</div></body></html>")
    assert "alert" not in out and "<" not in out
    assert "Hello you" in out and "Line two & more" in out


def test_extract_body_prefers_plain():
    def b64(s):
        return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")
    payload = {"mimeType": "multipart/alternative", "parts": [
        {"mimeType": "text/html", "body": {"data": b64("<p>html</p>")}},
        {"mimeType": "text/plain", "body": {"data": b64("plain body")}}]}
    assert G.extract_body(payload) == "plain body"
    assert G.extract_body({"mimeType": "text/html", "body": {"data": b64("<p>only <i>html</i></p>")}}) == "only html"


# ---- End-to-end brief with a fake session --------------------------------------------
XSS = '<script>alert("x")</script><img src=x onerror=alert(1)>'


def _msg(mid, sender, subject, labels, snippet="synthetic snippet", hours_ago=1):
    return {"id": mid, "threadId": "th_" + mid, "labelIds": labels, "snippet": snippet,
            "internalDate": str(int((time.time() - hours_ago * 3600) * 1000)),
            "payload": {"headers": [{"name": "From", "value": sender}, {"name": "Subject", "value": subject}]}}


class FakeResp:
    def __init__(self, body, status=200):
        self._b, self.status_code = body, status

    def json(self):
        return self._b


class FakeGmail:
    def __init__(self, msgs, claude=None):
        self.msgs = {x["id"]: x for x in msgs}
        self.claude = claude

    def get(self, url, params=None, timeout=None):
        path = url.removeprefix(C.GMAIL_API)
        if path == "/messages":
            q = dict(params)["q"]
            if "synth-brief" in q:
                return FakeResp({"messages": [{"id": "claude1"}]} if self.claude else {})
            return FakeResp({"messages": [{"id": i} for i in self.msgs]})
        mid = path.rsplit("/", 1)[-1]
        return FakeResp(self.claude if mid == "claude1" else self.msgs[mid])


def _run(app, db, sess):
    with app.app_context():
        return G.run_brief(db, sess)


def test_run_brief_buckets_and_counts(app, db):
    sess = FakeGmail([
        _msg("a", "Bank <alerts@chase.com>", "Payment received", ["INBOX"]),
        _msg("b", "Synth Friend <f@synth.example>", "dinner?", ["INBOX", "UNREAD", "CATEGORY_PERSONAL"]),
        _msg("c", "Shop <deals@shop.example>", "50% off", ["INBOX", "CATEGORY_PROMOTIONS"]),
        _msg("d", "Shop <deals@shop.example>", "70% off", ["INBOX", "CATEGORY_PROMOTIONS"]),
        _msg("e", "Clinic <c@clinic.example>", "Appointment reminder", ["INBOX", "CATEGORY_UPDATES"]),
    ])
    ok, msg = _run(app, db, sess)
    assert ok, msg
    content = json.loads(db.execute("SELECT content_json FROM briefs").fetchone()[0])
    assert [x["subject"] for x in content["buckets"]["money"]] == ["Payment received"]
    assert [x["subject"] for x in content["buckets"]["needs_reply"]] == ["dinner?"]
    assert [x["subject"] for x in content["buckets"]["deadlines"]] == ["Appointment reminder"]
    assert content["other_counts"] == {"Promotions": 2}
    assert content["total"] == 5 and content["claude_brief"] is None
    assert "synth" not in msg.lower()  # log message: counts only


def test_untrusted_content_is_escaped(app, db, auth_client):
    sess = FakeGmail([_msg("x", f'"{XSS}" <alerts@chase.com>', f"Payment {XSS}", ["INBOX"], snippet=XSS)])
    _run(app, db, sess)
    html = auth_client.get("/brief/").get_data(as_text=True)
    assert "<script>alert" not in html and "<img src=x" not in html
    assert "&lt;script&gt;" in html


def test_claude_brief_ingested_as_escaped_text(app, db, auth_client, monkeypatch):
    body = base64.urlsafe_b64encode(f"<p>Today's brief</p>{XSS}".encode()).decode()
    claude = _msg("claude1", "Brief <brief@synth.example>", "Daily brief", ["INBOX"])
    claude["payload"].update({"mimeType": "text/html", "body": {"data": body}})
    cfg = app.config["CC"]
    monkeypatch.setitem(app.config, "CC", cfg.__class__(**{**cfg.__dict__, "GMAIL_CLAUDE_BRIEF_QUERY": "synth-brief"}))
    _run(app, db, FakeGmail([], claude=claude))
    content = json.loads(db.execute("SELECT content_json FROM briefs").fetchone()[0])
    assert "Today's brief" in content["claude_brief"]["body"]
    assert "<script" not in content["claude_brief"]["body"]
    html = auth_client.get("/brief/").get_data(as_text=True)
    assert "Today&#39;s brief" in html and "<img src=x" not in html


def test_prune(app, db):
    old = (now_utc() - timedelta(days=15)).isoformat(timespec="seconds")
    new = (now_utc() - timedelta(days=2)).isoformat(timespec="seconds")
    db.execute("INSERT INTO gmail_messages(id, received_at, bucket) VALUES ('old', ?, 'other'), ('new', ?, 'other')",
               (old, new))
    db.execute("INSERT INTO briefs(date, generated_at, content_json) VALUES ('2000-01-01','x','{}'), ('2999-01-01','x','{}')")
    db.commit()
    with app.app_context():
        G.prune(db)
    assert [r[0] for r in db.execute("SELECT id FROM gmail_messages")] == ["new"]
    assert [r[0] for r in db.execute("SELECT date FROM briefs")] == ["2999-01-01"]


def test_not_authorized_fails_cleanly(app, db):
    with app.app_context():
        ok, msg = G.run_brief(db)
    assert not ok and msg == "error=not_authorized"


def test_gmail_token_encrypted(app, db):
    with app.app_context():
        G.store_credentials(db, json.dumps({"refresh_token": "synthetic_refresh"}))
    raw = db.execute("SELECT value FROM settings WHERE key='gmail_token_enc'").fetchone()[0]
    assert "synthetic_refresh" not in raw


def test_brief_page_and_refresh_route(auth_client):
    assert auth_client.get("/brief/").status_code == 200
    r = auth_client.post("/brief/refresh")
    assert r.status_code == 302  # fails cleanly (not authorized) and redirects with a flash
