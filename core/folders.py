"""IMAP4rev1 LIST names use modified UTF-7."""

import base64
import re


def decode_name(value):
    def decode(match):
        data = match[1].replace(",", "/")
        return base64.b64decode(data + "===").decode("utf-16be") if data else "&"

    return re.sub(r"&([A-Za-z0-9+,]*)-", decode, value)


def quoted(name):
    def encode(match):
        data = base64.b64encode(match[0].encode("utf-16be")).decode().rstrip("=")
        return "&" + data.replace("/", ",") + "-"

    wire = re.sub(r"[^ -~]+", encode, name.replace("&", "&-"))
    return '"' + wire.replace("\\", "\\\\").replace('"', '\\"') + '"'


def discover(lines):
    names = ["INBOX"]
    sent = None
    for line in lines:
        if not line:
            continue
        header, literal = line if isinstance(line, tuple) else (line, None)
        match = re.match(rb'\((.*?)\) (?:NIL|"[^"]*") (.+)', header)
        if not match or b"\\noselect" in match[1].lower().split():
            continue
        raw = literal or re.sub(rb"\\(.)", rb"\1", match[2].strip(b'"'))
        name = decode_name(raw.decode())
        if name.upper() == "INBOX":
            continue
        if b"\\sent" in match[1].lower().split():
            sent = name
        elif not sent and name.casefold() in (
            "sent",
            "sent items",
            "sent messages",
            "отправленные",
        ):
            sent = name
        names.append(name)
    return list(dict.fromkeys(names)), sent or "Sent"
