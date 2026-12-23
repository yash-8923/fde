"""A small fake of the TMS. It can fail, rate-limit, and lose a reply after it applied a write."""
import json, re, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


class FakeTMS:
    def __init__(self, n=120):
        self.ndrs = [self.make(i) for i in range(n)]
        self.events = {}     # awb -> list of events the TMS applied
        self.replay = {}     # idempotency key -> reply
        self.script = []     # next requests: 500, 429, or "lose" (apply the write, then answer 500)
        self.requests = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, code, obj, headers=None):
                body = json.dumps(obj).encode()
                self.send_response(code)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def handle_any(self, method):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                fake.requests.append((method, self.path))
                step = fake.script.pop(0) if fake.script else None
                if step == 429:
                    return self.send(429, {"error": {"code": "RATE_LIMITED"}}, {"Retry-After": "0"})
                if step == 500:
                    return self.send(500, {"error": "Upstream timeout"})
                url = urlparse(self.path)
                if method == "GET" and url.path == "/v1/ndr":
                    q = parse_qs(url.query)
                    page, per = int(q["page"][0]), int(q["per_page"][0])
                    data = fake.ndrs[(page - 1) * per: page * per]
                    more = page * per < len(fake.ndrs)
                    return self.send(200, {"data": data, "page": page, "per_page": per,
                                           "total": len(fake.ndrs), "next_page": page + 1 if more else None})
                m = re.match(r"/v1/shipments/(.+)/(.+)", url.path)
                if method == "POST" and m:
                    awb, action = m.groups()
                    if body.get("slot") == "night":
                        return self.send(422, {"error": {"code": "BAD_SLOT", "message": "bad slot"}})
                    key = self.headers.get("Idempotency-Key")
                    if key in fake.replay:
                        reply = fake.replay[key]
                    else:
                        fake.events.setdefault(awb, []).append((action, body))
                        reply = {"awb": awb, "status": "REATTEMPT_SCHEDULED",
                                 "next_attempt": {"date": body.get("date"), "slot": body.get("slot")}}
                        fake.replay[key] = reply
                    if step == "lose":
                        return self.send(500, {"error": "Upstream timeout"})
                    return self.send(200, reply)
                self.send(404, {"error": {"code": "NOT_FOUND"}})

            def do_GET(self):
                self.handle_any("GET")

            def do_POST(self):
                self.handle_any("POST")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @staticmethod
    def make(i):
        return {"ndr_id": f"N{i:05}", "awb": f"A{i:05}", "reason_code": "CUSTOMER_NOT_REACHABLE"}

    def add_ndr(self):
        self.ndrs.append(self.make(len(self.ndrs)))

    def close(self):
        self.server.shutdown()
