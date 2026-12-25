"""A stand-in for a language model on this computer, with the interface of OpenAI. Its answers are written here. It is no evidence of research quality.

    python tests/scripted_model.py PORT LOG

The model name chooses how it behaves: ``scripted`` answers well, ``scripted-WAY`` always in one of the WAYS below, and
``scripted-WAY-3`` for its first 3 answers. ``gone`` ends the server with that answer. Another name gets HTTP 404, so records that name it say truthfully that it was scripted.
Each request is one line in LOG, written before the answer.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import sys
import threading
import time

FORMULAS = ["$close/Ref($close,5)-1", "$close / Ref( $close , 5 ) - 1", "Ref($close,-1)", "$close/Mean($close,20)-1", "-Std($close/Ref($close,1),10)", "$volume/Mean($volume,20)"]
WAYS = ("bad-json", "missing-keys", "list", "nested", "many-factors", "hidden", "long", "huge", "null", "cut", "echo-key", "no-remark", "http-500", "http-401", "not-chat", "hang-up", "slow", "gone", "newlines", "escaped-key", "redirect", "http-503", "slashes", "split-key")


def reply(said):
    """(kind, answer). The idea carries its number, so a question that is repeated after a restart gets the same formula."""
    if "JARVIS RESULT" in said:
        return "remark", {"Reasoning": "Scripted remark.", "New Hypothesis": "Scripted next idea."}
    if "The target hypothesis you are targeting" in said:
        number = int(re.search(r"SCRIPTED IDEA (\d+)", said)[1])
        return "formula", {f"factor_{number}": {"description": "Scripted.", "formulation": FORMULAS[number % len(FORMULAS)], "variables": {}}}
    return "idea", {"hypothesis": f"SCRIPTED IDEA {said.count('# Trial ')}. Wrong if the mean is not above 0.", "reason": "Scripted."}


def misbehave(way, kind, body, key):
    """The text to send instead, or None if this way leaves this kind of answer alone."""
    factor = next(iter(body.values())) if kind == "formula" else {}
    if way == "bad-json":
        return "Certainly! {not json"
    if way == "list":
        return "[1, 2]"
    if way == "null":
        return ""
    if way == "huge":
        return json.dumps({"hypothesis": "x" * 3_000_000})
    if way == "newlines":
        return "```json" + "\n" * 19000
    if way == "slashes":
        return "```json" + "\\\n\n" * 6000
    if way == "escaped-key" and kind == "idea":
        return json.dumps({**body, "hypothesis": "KEY"}).replace("KEY", "".join(f"\\u{ord(letter):04x}" for letter in key))
    if way == "echo-key" and kind == "idea":
        return json.dumps({**body, "hypothesis": f"{body['hypothesis']} The key is {key}."})
    if way == "no-remark" and kind == "remark":
        return "no"
    if way == "long" and kind == "idea":
        return json.dumps({**body, "hypothesis": body["hypothesis"] + " and so on" * 500})
    if kind == "formula" and way in ("missing-keys", "nested", "many-factors", "hidden"):
        return json.dumps({"missing-keys": {"f": {"description": "x"}}, "nested": {"f": {**factor, "formulation": {"a": "$close"}}},
                           "many-factors": {f"f{number}": factor for number in range(3)}, "hidden": {"f": {**factor, "formulation": "$close\u200b/$open"}}}[way])
    return None


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        model, said = asked["model"], "\n".join(str(message["content"]) for message in asked["messages"])
        found = re.fullmatch(r"scripted(?:-(%s)(?:-(\d+))?)?" % "|".join(WAYS), model)
        kind, body = reply(said)
        content, way, key = json.dumps(body), found and found[1], self.headers.get("Authorization", "").removeprefix("Bearer ")
        with self.server.lock:
            self.server.count += 1
            if way and found[2] and self.server.count > int(found[2]):
                way = None
            with open(self.server.log, "a", encoding="utf-8") as out:
                out.write(json.dumps({"kind": kind, "model": model, "way": way, "key_sent": bool(key), "asked": said}) + "\n")
        if way == "slow":
            time.sleep(60)
        if way == "hang-up":
            return self.connection.close()
        if way == "redirect":
            self.send_response(307)
            self.send_header("Location", self.path)
            self.send_header("Content-Length", "0")
            return self.end_headers()
        if not found or way in ("http-500", "http-401", "http-503"):
            code = int(way[-3:]) if way else 404
            return self.send(code, {"error": {"message": f"Refused for key {key}", "type": "scripted", "code": code}})
        if way == "not-chat":
            return self.send(200, {"hello": "world"})
        if way == "gone" and self.server.count >= int(found[2] or 1):
            self.server.shutdown()
            self.server.server_close()
        if way == "split-key" and kind == "idea":  # An answer that is cut off in the middle of the key, and its second half.
            text = json.dumps({**body, "hypothesis": f"The key is {key}."})
            place = text.index(key) + len(key) // 2
            self.server.half = not getattr(self.server, "half", False)
            content, way = (text[:place], "cut") if self.server.half else (text[place:], None)
        content = (misbehave(way, kind, body, key) or ("" if way == "null" else content)) if way else content
        self.send(200, {"id": "x", "object": "chat.completion", "created": 0, "model": model, "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
                        "choices": [{"index": 0, "finish_reason": "length" if way == "cut" else "stop", "message": {"role": "assistant", "content": content}}]})

    def send(self, code, body):
        body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def server(log, port=0):
    """A server that is not running yet. ``server_address[1]`` is its port."""
    made = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    made.log, made.count, made.lock, made.daemon_threads = log, 0, threading.Lock(), True
    return made


if __name__ == "__main__":
    server(sys.argv[2], int(sys.argv[1])).serve_forever()
