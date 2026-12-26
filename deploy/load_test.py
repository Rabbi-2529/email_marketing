"""How many people can use the server at once?

    LOAD_PASSWORD=... python deploy/load_test.py https://mail.example.com owner@a.test --people 40

Each "person" signs in once and then keeps opening pages without a pause, which is far busier than
a real one. Use an account made for this, on a server without real customers on it.
"""

import argparse
import http.client
import os
import random
import re
import ssl
import statistics
import threading
import time
from collections import defaultdict
from urllib.parse import urlencode, urlsplit

PAGES = {
    "website": "/",
    "dashboard": "/app/",
    "contacts table": "/app/contacts/?draw=1&start=0&length=25",
    "contact search": "/app/contacts/?draw=1&start=0&length=25&search%5Bvalue%5D=person12",
    "campaigns": "/app/campaigns/?draw=1&start=0&length=25",
    "reports": "/app/reports/",
    "send email page": "/app/send/",
}


class Person:
    def __init__(self, base, insecure):
        self.base, self.cookies = urlsplit(base), {}
        context = ssl._create_unverified_context() if insecure else None  # noqa: S323  own server
        self.https = {"context": context} if self.base.scheme == "https" else {}
        self.connect()

    def connect(self):
        kind = http.client.HTTPSConnection if self.https else http.client.HTTPConnection
        self.line = kind(self.base.hostname, self.base.port, timeout=30, **self.https)

    def ask(self, path, form=None, host=None):
        headers = {
            "Host": host or self.base.netloc,
            "Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items()),
        }
        if "draw=" in path:
            headers["X-Requested-With"] = "XMLHttpRequest"
        body = None
        if form is not None:
            body = urlencode(form)
            headers |= {
                "Content-Type": "application/x-www-form-urlencoded",
                "Referer": f"{self.base.scheme}://{headers['Host']}{path}",
            }
        self.line.request("POST" if form is not None else "GET", path, body, headers)
        answer = self.line.getresponse()
        for cookie in answer.headers.get_all("Set-Cookie") or []:
            name, _, value = cookie.partition(";")[0].partition("=")
            self.cookies[name] = value
        return answer.status, answer.read().decode(errors="replace")

    def sign_in(self, email, password, host):
        _, page = self.ask("/login/", host=host)
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page)[1]
        form = {"csrfmiddlewaretoken": token, "username": email, "password": password}
        status, _ = self.ask("/login/", form, host)
        if status != 302:
            raise SystemExit(f"Sign-in failed ({status}).")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("address")
    parser.add_argument("email")
    parser.add_argument("--people", type=int, default=40)
    parser.add_argument("--seconds", type=int, default=30)
    parser.add_argument("--host", help="the name to ask for, when the address is only an IP")
    parser.add_argument("--insecure", action="store_true", help="for a test certificate")
    args = parser.parse_args()

    first = Person(args.address, args.insecure)
    first.sign_in(args.email, os.environ["LOAD_PASSWORD"], args.host)
    times, wrong = defaultdict(list), defaultdict(int)
    start = time.monotonic() + 1
    end = start + args.seconds

    def visit(seed):
        pick = random.Random(seed)  # noqa: S311
        person = Person(args.address, args.insecure)
        person.cookies = dict(first.cookies)
        time.sleep(max(start - time.monotonic(), 0))
        while time.monotonic() < end:
            name = pick.choice(list(PAGES))
            began = time.monotonic()
            try:
                status, _ = person.ask(PAGES[name], host=args.host)
            except (OSError, http.client.HTTPException):
                status = 0
                person.connect()
            times[name].append(time.monotonic() - began)
            if status != 200:
                wrong[f"{name}: {status or 'no answer'}"] += 1

    crowd = [threading.Thread(target=visit, args=(n,)) for n in range(args.people)]
    for one in crowd:
        one.start()
    for one in crowd:
        one.join()

    every = [t for found in times.values() for t in found]
    print(f"{args.people} people, {len(every) / args.seconds:.0f} pages a second")
    for name, found in [*sorted(times.items()), ("all", every)]:
        found.sort()
        print(
            f"  {name:<16}{len(found):>6}  middle {statistics.median(found) * 1000:>5.0f} ms"
            f"  slowest 5% {found[int(len(found) * 0.95)] * 1000:>5.0f} ms"
        )
    print("Errors:", dict(wrong) or "none")


if __name__ == "__main__":
    main()
