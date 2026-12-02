import os
import json
import re
import requests
from typing import Optional, List, Dict, Any
from fastmcp import FastMCP

mcp = FastMCP("kurisu-mail")

MAIL_JMAP_URL = os.getenv("MAIL_JMAP_URL", "http://192.168.27.210:8080/jmap/")
MAIL_USER = os.getenv("MAIL_USER")
MAIL_PASS = os.getenv("MAIL_PASS")

if not MAIL_USER or not MAIL_PASS:
    raise SystemExit("MAIL_USER and MAIL_PASS required")

session = requests.Session()
session.auth = (MAIL_USER, MAIL_PASS)
session.headers.update({"Content-Type": "application/json"})

def jmap_call(method: str, args: Dict[str, Any], using: List[str]) -> Dict[str, Any]:
    payload = {"using": using, "methodCalls": [[method, args, "0"]]}
    resp = session.post(MAIL_JMAP_URL, json=payload, timeout=30)
    resp.raise_for_status()
    data = resp.json()
    if not data.get("methodResponses"):
        raise RuntimeError("No method response")
    mr = data["methodResponses"][0]
    if len(mr) == 3:
        method_name, result, call_id = mr
    elif len(mr) == 2:
        method_name, result = mr
        call_id = None
    else:
        raise RuntimeError(f"Unexpected method response format: {mr}")
    if isinstance(result, dict) and result.get("type") == "error":
        raise RuntimeError(f"JMAP error: {result}")
    return result

def discover():
    # Discover session
    sess = session.get(MAIL_JMAP_URL.replace('/jmap/','/.well-known/jmap')).json()
    primary = sess.get("primaryAccounts", {})
    account_id = primary.get("urn:ietf:params:jmap:mail")
    if not account_id:
        # fallback
        account_id = "f"
    # Discover identity
    id_res = jmap_call("Identity/get", {"accountId": account_id, "properties": ["id","name","emailAddress"]}, ["urn:ietf:params:jmap:core","urn:ietf:params:jmap:submission"])
    ids = id_res.get("list", [])
    if not ids:
        raise RuntimeError("No identity found")
    identity_id = ids[0]["id"]
    identity_email = ids[0].get("emailAddress") or MAIL_USER
    return account_id, identity_id, identity_email

ACCOUNT_ID, IDENTITY_ID, IDENTITY_EMAIL = discover()

def get_mailbox_id_by_role(role: str) -> str:
    res = jmap_call("Mailbox/get", {"accountId": ACCOUNT_ID, "properties": ["id","role"]}, ["urn:ietf:params:jmap:mail"])
    for m in res.get("list", []):
        if m.get("role") == role:
            return m["id"]
    raise RuntimeError(f"Mailbox with role {role} not found")

# Helper to parse ISO timestamps for client-side filtering
def parse_iso(ts: Optional[str]):
    return ts

@mcp.tool(name="mail.list_mailboxes")
def list_mailboxes():
    res = jmap_call("Mailbox/get", {"accountId": ACCOUNT_ID, "properties": ["id","name","role"]}, ["urn:ietf:params:jmap:mail"])
    return res.get("list", [])

@mcp.tool(name="mail.list_messages")
def list_messages(mailbox_id: str, limit: int = 20, before: Optional[str] = None, after: Optional[str] = None):
    args = {
        "accountId": ACCOUNT_ID,
        "filter": {"inMailbox": mailbox_id},
        "limit": limit,
        "sort": [{"property": "receivedAt", "isAscending": False}]
    }
    res = jmap_call("Email/query", args, ["urn:ietf:params:jmap:mail"])
    ids = res.get("ids", [])
    if not ids:
        return []
    get_args = {
        "accountId": ACCOUNT_ID,
        "ids": ids,
        "properties": ["id","subject","from","to","receivedAt","mailboxIds"]
    }
    emails = jmap_call("Email/get", get_args, ["urn:ietf:params:jmap:mail"])
    lst = emails.get("list", [])
    # client-side before/after filter
    if before or after:
        filtered = []
        for e in lst:
            ra = e.get("receivedAt")
            if not ra:
                continue
            if before and ra >= before:
                continue
            if after and ra <= after:
                continue
            filtered.append(e)
        lst = filtered
    return lst

@mcp.tool(name="mail.get_message")
def get_message(message_id: str):
    args = {
        "accountId": ACCOUNT_ID,
        "ids": [message_id],
        "properties": ["id","subject","from","to","receivedAt","messageId","inReplyToMessageId","textBody","bodyValues"],
        "fetchTextBodyValues": True
    }
    res = jmap_call("Email/get", args, ["urn:ietf:params:jmap:mail"])
    lst = res.get("list", [])
    if not lst:
        raise ValueError("Message not found")
    msg = lst[0]
    # Reading marks read by default (AGENTS.md 5.5: a read is not complete
    # until it is marked seen in the same pass; an unseen read is a false
    # heartbeat wake repeated forever). mail.mark_read stays the explicit
    # verb, including read=False to undo. A failed mark is reported on the
    # result, never hidden and never fatal to the read itself.
    try:
        mark_read(message_id, True)
        msg["marked_read"] = True
    except Exception as e:
        msg["marked_read"] = False
        msg["marked_read_error"] = str(e)
    return msg

@mcp.tool(name="mail.search_messages")
def search_messages(query: str, mailbox_id: Optional[str] = None, limit: int = 20):
    filter_obj = {"text": query}
    if mailbox_id:
        filter_obj["inMailbox"] = mailbox_id
    args = {
        "accountId": ACCOUNT_ID,
        "filter": filter_obj,
        "limit": limit,
        "sort": [{"property": "receivedAt", "isAscending": False}]
    }
    res = jmap_call("Email/query", args, ["urn:ietf:params:jmap:mail"])
    ids = res.get("ids", [])
    if not ids:
        return []
    get_args = {
        "accountId": ACCOUNT_ID,
        "ids": ids,
        "properties": ["id","subject","from","to","receivedAt"]
    }
    emails = jmap_call("Email/get", get_args, ["urn:ietf:params:jmap:mail"])
    return emails.get("list", [])

@mcp.tool(name="mail.move_message")
def move_message(message_id: str, target_mailbox_id: str):
    # JMAP mailboxIds is a map
    set_args = {
        "accountId": ACCOUNT_ID,
        "update": {
            message_id: {"mailboxIds": {target_mailbox_id: True}}
        }
    }
    jmap_call("Email/set", set_args, ["urn:ietf:params:jmap:mail"])
    return {"ok": True, "message_id": message_id, "target": target_mailbox_id}

@mcp.tool(name="mail.send_message")
def send_message(to: str, subject: str, body: str):
    # Create email in Drafts
    draft_mailbox = get_mailbox_id_by_role("drafts")
    # Create email
    create_id = "mail_create_tmp"
    part_id = "1"
    create_args = {
        "accountId": ACCOUNT_ID,
        "create": {
            create_id: {
                "mailboxIds": {draft_mailbox: True},
                "from": [{"email": IDENTITY_EMAIL}],
                "to": [{"email": to}],
                "subject": subject,
                "textBody": [{"partId": part_id, "type": "text/plain"}],
                "bodyValues": {part_id: {"value": body}}
            }
        }
    }
    created = jmap_call("Email/set", create_args, ["urn:ietf:params:jmap:mail"])
    if create_id in created.get("notCreated", {}):
        err = created["notCreated"][create_id]
        raise RuntimeError(f"Email creation failed: {err}")
    created_ids = created.get("created", {})
    if create_id not in created_ids:
        raise RuntimeError("Email creation failed")
    email_id = created_ids[create_id]["id"]
    # Submit
    sub_id = "sub_tmp"
    sub_args = {
        "accountId": ACCOUNT_ID,
        "create": {
            sub_id: {
                "identityId": IDENTITY_ID,
                "emailId": email_id
            }
        }
    }
    submitted = jmap_call("EmailSubmission/set", sub_args, ["urn:ietf:params:jmap:submission"])
    if sub_id in submitted.get("notCreated", {}):
        err = submitted["notCreated"][sub_id]
        raise RuntimeError(f"Email submission failed: {err}")
    sub_created = submitted.get("created", {})
    sub_id_real = sub_created.get(sub_id, {}).get("id")
    if not sub_id_real:
        raise RuntimeError("Email submission failed: no submission id returned")
    # Move to Sent
    sent_mailbox = get_mailbox_id_by_role("sent")
    update_args = {
        "accountId": ACCOUNT_ID,
        "update": {
            email_id: {"mailboxIds": {sent_mailbox: True}}
        }
    }
    jmap_call("Email/set", update_args, ["urn:ietf:params:jmap:mail"])
    return {"email_id": email_id, "submission_id": sub_id_real}

@mcp.tool(name="mail.reply_message")
def reply_message(message_id: str, body: str):
    msg = get_message(message_id)
    # Extract sender
    from_field = msg.get("from", [])
    if isinstance(from_field, list) and from_field:
        sender = from_field[0].get("email")
    elif isinstance(from_field, dict):
        sender = from_field.get("email")
    else:
        raise ValueError("No sender")
    subject = msg.get("subject", "")
    if not subject.startswith("Re:"):
        subject = "Re: " + subject
    # Threading
    orig_msg_ids = msg.get("messageId", [])
    in_reply_to = orig_msg_ids[0] if orig_msg_ids else None
    references = orig_msg_ids if orig_msg_ids else []
    draft_mailbox = get_mailbox_id_by_role("drafts")
    create_id = "mail_reply_tmp"
    part_id = "1"
    create_obj = {
        "mailboxIds": {draft_mailbox: True},
        "from": [{"email": IDENTITY_EMAIL}],
        "to": [{"email": sender}],
        "subject": subject,
        "textBody": [{"partId": part_id, "type": "text/plain"}],
        "bodyValues": {part_id: {"value": body}}
    }
    if in_reply_to:
        create_obj["inReplyTo"] = [in_reply_to]
        create_obj["references"] = references
    create_args = {
        "accountId": ACCOUNT_ID,
        "create": {create_id: create_obj}
    }
    created = jmap_call("Email/set", create_args, ["urn:ietf:params:jmap:mail"])
    if create_id in created.get("notCreated", {}):
        err = created["notCreated"][create_id]
        raise RuntimeError(f"Reply creation failed: {err}")
    email_id = created.get("created", {}).get(create_id, {}).get("id")
    if not email_id:
        raise RuntimeError("Reply creation failed")
    sub_id = "sub_reply_tmp"
    sub_args = {
        "accountId": ACCOUNT_ID,
        "create": {
            sub_id: {
                "identityId": IDENTITY_ID,
                "emailId": email_id
            }
        }
    }
    submitted = jmap_call("EmailSubmission/set", sub_args, ["urn:ietf:params:jmap:submission"])
    if sub_id in submitted.get("notCreated", {}):
        err = submitted["notCreated"][sub_id]
        raise RuntimeError(f"Reply submission failed: {err}")
    sub_created = submitted.get("created", {})
    sub_id_real = sub_created.get(sub_id, {}).get("id")
    if not sub_id_real:
        raise RuntimeError("Reply submission failed: no submission id returned")
    # Move to Sent
    sent_mailbox = get_mailbox_id_by_role("sent")
    update_args = {
        "accountId": ACCOUNT_ID,
        "update": {
            email_id: {"mailboxIds": {sent_mailbox: True}}
        }
    }
    jmap_call("Email/set", update_args, ["urn:ietf:params:jmap:mail"])
    return {"email_id": email_id, "submission_id": sub_id_real, "replied_to": message_id}



def _validate_message_id(message_id: str) -> str:
    if not isinstance(message_id, str) or not message_id.strip():
        raise ValueError("message_id must be a non-empty string")
    if not re.fullmatch(r"[A-Za-z0-9\-_]+", message_id):
        raise ValueError("message_id contains invalid characters")
    return message_id

def mark_read(message_id: str, read: bool = True) -> Dict[str, Any]:
    message_id = _validate_message_id(message_id)
    get_args = {"accountId": ACCOUNT_ID, "ids": [message_id], "properties": ["id","keywords"]}
    res = jmap_call("Email/get", get_args, ["urn:ietf:params:jmap:mail"])
    lst = res.get("list", [])
    if not lst:
        raise ValueError("Message not found")
    current = lst[0].get("keywords", {}) or {}
    if not isinstance(current, dict):
        current = {}
    new_keywords = dict(current)
    # Normalize keyword keys: backend JMAP returns "$seen", internal logic uses "\\Seen"
    # Determine which key is present and use backend representation for updates
    backend_key = "$seen"
    # If backend uses "$seen", ensure we update that key; also clean alternative "\\Seen"
    if read:
        new_keywords[backend_key] = True
        # Remove alternative representation to avoid duplication
        new_keywords.pop("\\Seen", None)
    else:
        # Removing read flag: delete both possible representations
        new_keywords.pop(backend_key, None)
        new_keywords.pop("\\Seen", None)
    patch = {"keywords": new_keywords}
    set_args = {"accountId": ACCOUNT_ID, "update": {message_id: patch}}
    jmap_call("Email/set", set_args, ["urn:ietf:params:jmap:mail"])
    return {"ok": True, "message_id": message_id, "read": read}

@mcp.tool(name="mail.mark_read")
def tool_mark_read(message_id: str, read: bool = True):
    return mark_read(message_id, read)

if __name__ == "__main__":
    port = int(os.getenv("MAIL_PORT", "8002"))
    mcp.run(transport="http", host="0.0.0.0", port=port, stateless_http=True)
