"""Where the loop's messages go ([notify] in local.toml): an HTTP chat bridge, a shell command that
gets the text on stdin, or stdout. The chat ids and the bridge address live only in local.toml.

  http_url: POST {"chatId": chat_id, "message": text}
  poll_url: POST {"chatId", "question", "options", "selectableCount"} -> {"messageId": id}
  command:  run with the text on stdin
  token: [notify] token_file, else for a localhost bridge <hermes home>/whatsapp/session/.bridge-token ($HERMES_HOME, the store's home, ../hermes-config, ~/.hermes)
"""
import json
import os
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

import config


BRIDGE_TOKEN = Path("whatsapp") / "session" / ".bridge-token"  # where the Hermes WhatsApp gateway keeps it


def default_token_file(url):
    """No [notify] token_file: for a bridge on localhost, the token the Hermes gateway keeps in
    <hermes home>/whatsapp/session/.bridge-token. Hermes homes tried in order, first existing file wins:
    $HERMES_HOME, the home of the candidate store (paths.store lives in <hermes home>/state/),
    <repo root>/../hermes-config, ~/.hermes. None when none is there (then no header is sent, as before)."""
    if urllib.parse.urlsplit(url).hostname not in ("127.0.0.1", "localhost", "::1"):
        return None
    homes = [os.environ.get("HERMES_HOME")]
    try:
        homes.append(config.path("store").parent.parent)
    except (TypeError, KeyError):
        pass
    homes += [config.ROOT.parent / "hermes-config", "~/.hermes"]
    for home in homes:
        if home:
            f = Path(os.path.expanduser(str(home))) / BRIDGE_TOKEN
            if f.is_file():
                return f
    return None


def post_json(url, payload, timeout=60):
    headers = {"Content-Type": "application/json"}
    tf = config.get("notify", "token_file")
    if tf:
        try:
            headers["Authorization"] = "Bearer " + Path(os.path.expanduser(tf)).read_text().strip()
        except OSError:
            raise OSError("notify token_file unreadable") from None
    else:
        f = default_token_file(url)
        if f is not None:
            try:
                token = f.read_text(encoding="utf-8-sig").strip()
            except OSError:
                token = ""  # the default lookup is best effort: no header, no message
            if token:
                headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, json.dumps(payload).encode(), headers)
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read() or b"{}")


def send(text):
    url, command = config.get("notify", "http_url"), config.get("notify", "command")
    if url:
        post_json(url, {"chatId": config.get("notify", "chat_id"), "message": text})
    elif command:
        subprocess.run(command, shell=True, input=text, text=True, check=True)
    else:
        print(text)


def can_poll():
    return bool(config.get("notify", "poll_url"))


def send_poll(question, options, selectable):
    """The poll's message id; raises when polls are not configured or the bridge fails."""
    url = config.get("notify", "poll_url")
    if not url:
        raise OSError("no [notify] poll_url")
    sent = post_json(url, {"chatId": config.get("notify", "chat_id"), "question": question,
                           "options": options, "selectableCount": selectable})
    return sent["messageId"]
