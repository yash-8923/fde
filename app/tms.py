"""Client for the Dellivery TMS: rate limit, retries, pagination, writes that are safe to repeat."""
import json, os, random, threading, time, urllib.error, urllib.request
from collections import deque

DEFAULT_BASE = "https://d2fx6o52qv8n2b.cloudfront.net"
PER_PAGE = 50
WRITE_PATHS = {"reattempt": "reattempt", "address": "address", "prepaid": "payment-mode",
               "rto": "rto", "opt_out": "opt-out"}


class TMSError(Exception):
    """The TMS refused the request (4xx). Do not retry. `code` is the TMS error code."""
    def __init__(self, status, code, message):
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message = status, code, message


class TMSUnavailable(Exception):
    """5xx, timeout or 429 after all retries. A write may or may not have been applied."""


class OutOfBudget(Exception):
    """The time for this job is used up. Stop and continue later."""


class Limiter:
    """At most `limit` requests in any `window` seconds.
    `reserve` keeps room for customer writes: low-priority work (polling) sets it above 0."""

    def __init__(self, limit=28, window=60.0, clock=time.monotonic, sleep=time.sleep):
        self.limit, self.window, self.clock, self.sleep = limit, window, clock, sleep
        self.times, self.lock = deque(), threading.Lock()

    def acquire(self, reserve=0, deadline=None):
        cap = max(1, self.limit - reserve)
        while True:
            with self.lock:
                now = self.clock()
                while self.times and now - self.times[0] >= self.window:
                    self.times.popleft()
                if len(self.times) < cap:
                    self.times.append(now)
                    return
                wait = self.window - (now - self.times[len(self.times) - cap]) + 0.01
            if deadline is not None and self.clock() + wait > deadline:
                raise OutOfBudget("rate limit: no time left to wait")
            self.sleep(wait)


_limiters, _limiters_lock = {}, threading.Lock()


def limiter_for(tenant_id):
    """One limiter for each TMS key, shared by everything in this process."""
    with _limiters_lock:
        return _limiters.setdefault(tenant_id, Limiter())


class TMS:
    def __init__(self, api_key, base_url=None, limiter=None, retries=4, backoff=0.5,
                 deadline=None, timeout=15, sleep=time.sleep):
        self.api_key = api_key
        self.base = (base_url or os.environ.get("TMS_BASE_URL") or DEFAULT_BASE).rstrip("/")
        self.limiter, self.retries, self.backoff = limiter or Limiter(), retries, backoff
        self.deadline, self.timeout, self.sleep = deadline, timeout, sleep

    def _pause(self, attempt, retry_after):
        delay = min(30.0, retry_after) if retry_after is not None else \
            min(10.0, self.backoff * 2 ** attempt * random.uniform(0.5, 1.5))
        if self.deadline is not None and time.monotonic() + delay > self.deadline:
            raise OutOfBudget("no time left to retry")
        self.sleep(delay)

    def request(self, method, path, body=None, idem_key=None, reserve=0):
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json",
                   "User-Agent": "ndr-rescue/0.1"}
        if idem_key:
            headers["Idempotency-Key"] = idem_key
        data = None if body is None else json.dumps(body).encode()
        last = "no attempt made"
        for attempt in range(self.retries):
            self.limiter.acquire(reserve, self.deadline)
            req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
            retry_after = None
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    status, text = resp.status, resp.read().decode()
            except urllib.error.HTTPError as e:
                status, text = e.code, e.read().decode(errors="replace")
                try:
                    retry_after = float(e.headers.get("Retry-After", ""))
                except ValueError:
                    pass
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                status, text = 0, repr(e)
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = text
            if status < 400 and status != 0:
                return parsed
            if status in (0, 429) or status >= 500:
                last = f"{method} {path}: {status or 'no reply'} {str(text)[:100]}"
                if attempt + 1 < self.retries:
                    self._pause(attempt, retry_after)
                continue
            err = parsed.get("error", {}) if isinstance(parsed, dict) else {}
            raise TMSError(status, err.get("code", f"HTTP_{status}"), err.get("message", str(text)[:200]))
        raise TMSUnavailable(last)

    # reads
    def list_ndrs(self, page=1, status="open", reserve=0):
        return self.request("GET", f"/v1/ndr?status={status}&page={page}&per_page={PER_PAGE}", reserve=reserve)

    def find_ndr(self, awb):
        """The NDR of one shipment, or None."""
        reply = self.request("GET", f"/v1/ndr?awb={awb}")
        found = reply.get("data") if isinstance(reply, dict) else reply
        if isinstance(found, dict):
            found = [found]
        if not found and isinstance(reply, dict) and reply.get("awb"):
            found = [reply]
        return next((i for i in found or [] if isinstance(i, dict) and i.get("awb") == awb), None)

    def shipment(self, awb):
        return self.request("GET", f"/v1/shipments/{awb}")

    def pincode(self, pin):
        return self.request("GET", f"/v1/pincodes/{pin}")

    # writes: the caller must give an idempotency key
    def write(self, awb, action, body, idem_key):
        return self.request("POST", f"/v1/shipments/{awb}/{WRITE_PATHS[action]}", body, idem_key=idem_key)
