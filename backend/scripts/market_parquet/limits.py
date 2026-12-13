"""One shared persistent gate per SSI consumer on this host."""

import asyncio
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

BASE = "https://api.ssi.com.vn"
MAX_BYTES = 32 * 1024 * 1024
VN = timezone(timedelta(hours=7))


def log(*args):
    print(datetime.now(VN).isoformat(timespec="seconds"), *args, flush=True)


def reset_delay(headers, now):
    waits = []
    for key in ("retry-after", "x-ratelimit-reset"):
        value = headers.get(key)
        if not value:
            continue
        try:
            n = float(value)
            if n > 1e12:
                n /= 1000
            waits.append(n - now if key != "retry-after" and n > 1e9 else n)
        except ValueError:
            try:
                waits.append(parsedate_to_datetime(value).timestamp() - now)
            except (ValueError, TypeError, OverflowError):
                try:
                    waits.append(datetime.fromisoformat(value).timestamp() - now)
                except ValueError:
                    pass
    return max([0, *waits])


class Pause(Exception):
    pass


class Gate:
    def __init__(self, db):
        self.db = db
        self.last = 0
        self.count = 0
        self.minimum = None
        self.interval = 0.5
        self.last_remaining = None

    def pause(self, seconds):
        self.db.execute("UPDATE guard SET until=max(until,?)", (time.time() + seconds,))
        self.db.commit()

    async def wait(self):
        until = self.db.execute("SELECT until FROM guard").fetchone()[0]
        delay = max(until - time.time(), self.last + self.interval - time.monotonic())
        if delay > 90:
            raise Pause
        if delay > 0:
            await asyncio.sleep(delay)
        self.last = time.monotonic()

    async def get(self, c, url, **kwargs):
        await self.wait()
        async with c.stream("GET", url, follow_redirects=False, **kwargs) as response:
            body = bytearray()
            async for chunk in response.aiter_bytes(65536):
                body.extend(chunk)
                if len(body) > MAX_BYTES:
                    raise ValueError("oversize")
            r = httpx.Response(
                response.status_code,
                headers={
                    k: v
                    for k, v in response.headers.items()
                    if k.lower()
                    in {
                        "retry-after",
                        "x-ratelimit-limit",
                        "x-ratelimit-remaining",
                        "x-ratelimit-reset",
                    }
                },
                request=response.request,
                content=bytes(body),
            )
        self.count += 1
        h = r.headers
        if r.status_code == 429:
            self.pause(max(300, reset_delay(h, time.time()) + 5))
            log("429 paused")
            raise Pause
        if r.status_code in (401, 403):
            self.pause(900)
            log("auth paused", r.status_code)
            raise Pause
        self.observe(h)
        r.raise_for_status()
        return r

    def observe(self, h):
        left = h.get("x-ratelimit-remaining", "")
        cap = h.get("x-ratelimit-limit", "")
        if left.isdigit() and cap.isdigit() and 0 <= int(left) <= int(cap) and int(cap) > 0:
            self.minimum = min(int(left), self.minimum if self.minimum is not None else int(left))
            # Increase only after observing replenishment, and never above 4 calls/s.
            if (
                self.last_remaining is not None
                and int(left) > self.last_remaining
                and int(cap) >= 20
            ):
                self.interval = 0.26
            self.last_remaining = int(left)
            if int(left) < int(cap) * 0.65:
                self.interval = 1
            if int(left) <= max(2, int(cap) * 0.4):
                delay = max(65, reset_delay(h, time.time()) + 3)
                self.pause(delay)
                log("reserve", left, cap, "pause", round(delay))
        else:
            self.pause(10)
        self.pause(self.interval)


async def download(c, gate, t):
    try:
        r = await gate.get(c, BASE + "/api/v3/data/file", params={"symbol": t, "timeFrame": "1d"})
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 400:
            try:
                payload = exc.response.json()
            except ValueError:
                payload = None
            if (
                isinstance(payload, dict)
                and str(payload.get("code")) == "400"
                and payload.get("msg") == "No data in requested range"
                and payload.get("files", []) == []
            ):
                return None
        raise
    metadata = r.json()
    if not isinstance(metadata, dict):
        raise ValueError("metadata")
    files = metadata.get("files")
    if files == []:
        return None
    if not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], dict):
        raise ValueError("unexpected file list")
    (item,) = files
    link = item["dataLink"]
    u = urlsplit(link)
    if (
        not isinstance(link, str)
        or u.fragment
        or (u.scheme, u.netloc, u.path)
        != (
            "https",
            "api.ssi.com.vn",
            "/api/v3/data/download",
        )
    ):
        raise ValueError("host")
    buf = (await gate.get(c, link)).content
    if not (buf.startswith(b"PAR1") and buf.endswith(b"PAR1")):
        raise ValueError("file")
    return buf


def next_due(now):
    # Daily after close. Weekend files are loaded once, not polled every weekend.
    d = now.replace(hour=18, minute=15, second=0, microsecond=0)
    while d <= now or d.weekday() >= 5:
        d += timedelta(days=1)
    return d.timestamp()
