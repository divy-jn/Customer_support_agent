"""Check the deployed release using only public, read-only requests."""

import argparse
from html.parser import HTMLParser
from http.client import HTTPException
import json
import re
import time
from urllib.request import HTTPRedirectHandler, Request, build_opener


ORIGIN = "https://csa.divyjain.me"
PORTALS = {
    "/support": "Sign in for support",
    "/agent": "Staff sign-in",
    "/admin": "Administrator sign-in",
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links = set()
        self.headings = []
        self.heading = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.add(dict(attrs).get("href"))
        elif tag == "h1":
            self.heading = []

    def handle_data(self, data):
        if self.heading is not None:
            self.heading.append(data)

    def handle_endtag(self, tag):
        if tag == "h1" and self.heading is not None:
            self.headings.append(" ".join("".join(self.heading).split()))
            self.heading = None


def get(path):
    req = Request(ORIGIN + path, headers={
        "Cache-Control": "no-cache", "User-Agent": "CSA-release-check",
    })
    with build_opener(NoRedirect()).open(req, timeout=8) as response:
        if response.status != 200 or response.url != ORIGIN + path:
            raise ValueError(f"Unexpected response for {path}")
        return response.read().decode("utf-8")


def check(expected):
    health = json.loads(get("/health"))
    if (not isinstance(health, dict) or health.get("git_sha") != expected
            or health.get("status") != "healthy" or health.get("supabase_connected") is not True):
        raise ValueError("Expected healthy revision and database connection")
    if not PORTALS.keys() <= Page(get("/")).links:
        raise ValueError("Missing homepage portal links")
    for path, heading in PORTALS.items():
        if heading not in Page(get(path)).headings:
            raise ValueError(f"Missing sign-in heading on {path}")


def verify(expected, wait_seconds=120):
    if not re.fullmatch("[0-9a-f]{40}", expected):
        raise ValueError("Expected a full commit SHA")
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            check(expected)
        except (OSError, HTTPException, ValueError) as exc:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            print(f"Release check retry: {exc}", flush=True)
            time.sleep(min(10, remaining))
        else:
            print(f"Verified {expected}, database connection and all three portal sign-ins")
            return


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision")
    verify(parser.parse_args().revision)
