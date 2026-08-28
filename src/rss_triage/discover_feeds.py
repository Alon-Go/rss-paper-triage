#!/usr/bin/env python3
"""Discover and live-verify RSS/Atom feed URLs for journals in config/feeds.json.

Method (all free, keyless):
  1. Read each journal's ISSN already stored in config/feeds.json (or supplied
     via --add for a journal not yet in the file).
  2. Look up the ISSN via the OpenAlex Sources API (free, no key) to get the
     journal's homepage_url.
  3. Fetch the homepage HTML and look for an RSS/Atom autodiscovery <link> tag
     (the standard way sites advertise their feed) plus a few known publisher
     URL patterns as fallback candidates.
  4. Live-fetch every candidate feed URL and keep the first one that returns
     a parseable RSS/Atom document.
  5. Write results back into config/feeds.json.

Re-run any time to refresh feeds.json (publishers occasionally change URLs) —
merges into the existing file rather than overwriting it wholesale, so a
re-run only touches the journals you name (or all, if you name none).

Usage:
    rss-triage discover-feeds                    # re-check every journal already in feeds.json
    rss-triage discover-feeds "Nature" "PNAS"     # re-check specific journals only
    rss-triage discover-feeds --add "Some Journal" 1234-5678   # add + discover a new one
"""
from __future__ import annotations

import argparse
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urljoin

import feedparser

from . import config

REQUEST_HEADERS_EXTRA = {"Referer": "https://www.google.com/"}  # a bare UA gets 403'd by SAGE's bot filter

RSS_LINK_RE = re.compile(
    r'<link[^>]+type=["\'](?:application/rss\+xml|application/atom\+xml)["\'][^>]*>',
    re.IGNORECASE,
)
HREF_RE = re.compile(r'href=["\']([^"\']+)["\']', re.IGNORECASE)

# Manual overrides for feeds already confirmed working, or where autodiscovery
# is known to fail / point somewhere unhelpful. Publisher platforms below
# (ACM, SAGE, Springer, APA, Wiley, Taylor & Francis) key their feeds on a
# short-code that isn't derivable from the ISSN alone, so these are hand-found
# once and reused rather than re-guessed on every discovery run.
MANUAL_CANDIDATES: dict[str, list[str]] = {
    "Nature": ["https://www.nature.com/nature.rss"],
    "Nature Human Behaviour": ["https://www.nature.com/nathumbehav.rss"],
    "Science": ["https://www.science.org/action/showFeed?type=etoc&feed=rss&jc=science"],
    "PNAS": [
        "https://www.pnas.org/action/showFeed?type=etoc&feed=rss&jc=pnas",
        "https://www.pnas.org/rss/current.xml",
    ],
    "Judgment and Decision Making": [
        "https://www.cambridge.org/core/rss/product/id/FDD872CC2D357744AF3372313641EB91",
        "https://sjdm.org/journal.rss",
    ],
    "ACM Transactions on Computer-Human Interaction (TOCHI)": [
        "https://dl.acm.org/action/showFeed?type=etoc&feed=rss&jc=tochi",
    ],
    "ACM Transactions on Interactive Intelligent Systems (TIIS)": [
        "https://dl.acm.org/action/showFeed?type=etoc&feed=rss&jc=tiis",
    ],
    "Proceedings of the ACM on Human-Computer Interaction (PACMHCI)": [
        "https://dl.acm.org/action/showFeed?type=etoc&feed=rss&jc=pacmhci",
    ],
    "Psychological Science (APS)": [
        "https://journals.sagepub.com/action/showFeed?type=etoc&feed=rss&jc=pss",
    ],
    "Perspectives on Psychological Science (APS)": [
        "https://journals.sagepub.com/action/showFeed?type=etoc&feed=rss&jc=pps",
    ],
    "Personality and Social Psychology Review (PSPR)": [
        "https://journals.sagepub.com/action/showFeed?type=etoc&feed=rss&jc=psr",
    ],
    "Personality and Social Psychology Bulletin (PSPB)": [
        "https://journals.sagepub.com/action/showFeed?type=etoc&feed=rss&jc=psp",
    ],
    "Medical Decision Making": [
        "https://journals.sagepub.com/action/showFeed?type=etoc&feed=rss&jc=mdma",
    ],
    "Psychological Bulletin (APA)": ["https://content.apa.org/journals/bul.rss"],
    "Psychological Review (APA)": ["https://content.apa.org/journals/rev.rss"],
    "Journal of Personality and Social Psychology (JPSP - APA)": ["https://content.apa.org/journals/psp.rss"],
    "Journal of Consulting and Clinical Psychology (JCCP - APA)": ["https://content.apa.org/journals/ccp.rss"],
    "Journal of Psychopathology and Clinical Science": ["https://content.apa.org/journals/abn.rss"],
    "JEP: General": ["https://content.apa.org/journals/xge.rss"],
    "JEP: Learning, Memory, and Cognition": ["https://content.apa.org/journals/xlm.rss"],
    "JEP: Human Perception and Performance": ["https://content.apa.org/journals/xhp.rss"],
    "JEP: Applied": ["https://content.apa.org/journals/xap.rss"],
    "Psychology of Consciousness: Theory, Research, and Practice": ["https://content.apa.org/journals/cns.rss"],
    "Decision": ["https://content.apa.org/journals/dec.rss"],
    "User Modeling and User-Adapted Interaction (UMUAI)": [
        "https://link.springer.com/search.rss?query=&facet-journal-id=11257",
    ],
    "Psychonomic Bulletin & Review": [
        "https://link.springer.com/search.rss?query=&facet-journal-id=13423",
    ],
    "Memory & Cognition": [
        "https://link.springer.com/search.rss?query=&facet-journal-id=13421",
    ],
    "Journal of Risk and Uncertainty": [
        "https://link.springer.com/search.rss?query=&facet-journal-id=11166",
    ],
    "Theory and Decision": [
        "https://link.springer.com/search.rss?query=&facet-journal-id=11238",
    ],
    "International Journal of Human-Computer Interaction (IJHCI)": [
        "https://www.tandfonline.com/feed/rss/hihc20",
    ],
    "Educational Psychologist": [
        "https://www.tandfonline.com/feed/rss/hedp20",
    ],
    "Behaviour & Information Technology (BIT)": [
        "https://www.tandfonline.com/feed/rss/tbit20",
    ],
    "Cognitive Science": [
        "https://onlinelibrary.wiley.com/action/showFeed?type=etoc&feed=rss&jc=15516709",
    ],
    "Journal of Behavioral Decision Making": [
        "https://onlinelibrary.wiley.com/action/showFeed?type=etoc&feed=rss&jc=10990771",
    ],
}


def pattern_candidates(homepage: str | None, publisher: str | None, issn: str) -> list[str]:
    """Publisher platforms with one reliable, ISSN-keyed RSS URL pattern that
    doesn't depend on scraping a (possibly stale) homepage."""
    hp_low = ((homepage or "") + " " + (publisher or "")).lower()
    issn8 = issn.replace("-", "").upper()
    out = []
    if "elsevier" in hp_low or "sciencedirect" in hp_low:
        out.append(f"https://rss.sciencedirect.com/publication/science/{issn8}")
    # Wiley, SAGE, Springer, and APA feeds are keyed on a journal short-code /
    # journal-id that isn't derivable from the ISSN alone — those are handled
    # via MANUAL_CANDIDATES once looked up by hand.
    return out


def _request_headers() -> dict:
    return {"User-Agent": config.USER_AGENT, **REQUEST_HEADERS_EXTRA}


def http_get(url: str, timeout: int = 20) -> tuple[int, bytes, str]:
    req = urllib.request.Request(url, headers=_request_headers())
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read(), resp.geturl()


def openalex_homepage(issn: str) -> tuple[str | None, str | None]:
    """Return (homepage_url, host_organization_name) for an ISSN via OpenAlex, or (None, None)."""
    contact = config.OPENALEX_CONTACT_EMAIL or "research@example.invalid"
    url = f"https://api.openalex.org/sources?filter=issn:{issn}&mailto={contact}"
    try:
        status, body, _ = http_get(url, timeout=20)
    except Exception:
        return None, None
    try:
        data = json.loads(body)
    except Exception:
        return None, None
    results = data.get("results") or []
    if not results:
        return None, None
    r = results[0]
    return r.get("homepage_url"), r.get("host_organization_name")


def find_feed_links(homepage_url: str, html: str) -> list[str]:
    candidates = []
    for tag in RSS_LINK_RE.findall(html):
        m = HREF_RE.search(tag)
        if m:
            candidates.append(urljoin(homepage_url, m.group(1)))
    # crude fallback: any anchor with "rss" in the href near the word RSS
    for href in re.findall(r'href=["\']([^"\']*rss[^"\']*)["\']', html, re.IGNORECASE):
        full = urljoin(homepage_url, href)
        if full not in candidates:
            candidates.append(full)
    return candidates


def verify_feed(url: str) -> tuple[bool, str]:
    try:
        status, body, final_url = http_get(url, timeout=20)
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}"
    except Exception as e:
        return False, f"fetch error: {e}"
    if status != 200:
        return False, f"HTTP {status}"
    parsed = feedparser.parse(body)
    if parsed.get("bozo") and not parsed.get("entries"):
        return False, "not parseable as RSS/Atom"
    n = len(parsed.get("entries", []))
    if n == 0:
        return False, "parsed but 0 entries"
    return True, f"{n} entries"


def discover_one(name: str, issn: str) -> dict:
    tried: list[str] = []
    candidates: list[str] = list(MANUAL_CANDIDATES.get(name, []))

    homepage, publisher = (None, None)
    try:
        homepage, publisher = openalex_homepage(issn)
    except Exception:
        pass

    if homepage:
        try:
            _, body, final_url = http_get(homepage, timeout=20)
            html = body.decode("utf-8", errors="ignore")
            for c in find_feed_links(final_url, html):
                if c not in candidates:
                    candidates.append(c)
        except Exception as e:
            tried.append(f"homepage fetch failed ({homepage}): {e}")

    for c in pattern_candidates(homepage, publisher, issn):
        if c not in candidates:
            candidates.append(c)

    for c in candidates:
        ok, detail = verify_feed(c)
        tried.append(f"{c} -> {detail}")
        if ok:
            return {
                "issn": issn,
                "publisher": publisher or "",
                "rss_url": c,
                "verified": True,
                "note": detail,
                "homepage": homepage or "",
            }

    note = "; ".join(tried) if tried else "no candidates found"
    if homepage and not candidates:
        note = f"no RSS link found on homepage {homepage}"
    return {
        "issn": issn,
        "publisher": publisher or "",
        "rss_url": candidates[0] if candidates else "",
        "verified": False,
        "note": note[:500],
        "homepage": homepage or "",
    }


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("journals", nargs="*", help="Only re-check these journal names (default: all in feeds.json)")
    parser.add_argument("--add", nargs=2, metavar=("NAME", "ISSN"),
                         help="Add a new journal by name + ISSN and discover its feed")
    parser.add_argument("--feeds-config", type=Path, default=None)


def run(args: argparse.Namespace) -> int:
    feeds_path = args.feeds_config or config.FEEDS_PATH
    results = json.loads(feeds_path.read_text(encoding="utf-8")) if feeds_path.exists() else {}

    if args.add:
        name, issn = args.add
        results.setdefault(name, {"issn": issn, "publisher": "", "rss_url": "", "verified": False, "note": "", "homepage": ""})
        targets = {name: results[name]["issn"] or issn}
    elif args.journals:
        missing = [n for n in args.journals if n not in results]
        if missing:
            print(f"Not in {feeds_path}, skipping (use --add to introduce a new journal): {missing}")
        targets = {n: results[n]["issn"] for n in args.journals if n in results}
    else:
        targets = {n: meta.get("issn", "") for n, meta in results.items()}

    if not targets:
        print("Nothing to discover.")
        return 0

    for i, (name, issn) in enumerate(targets.items(), 1):
        print(f"[{i}/{len(targets)}] {name} ({issn}) ...", end=" ", flush=True)
        result = discover_one(name, issn)
        results[name] = result
        print("OK" if result["verified"] else "FAIL", "-", result["rss_url"] or result["note"][:80])
        feeds_path.parent.mkdir(parents=True, exist_ok=True)
        feeds_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
        time.sleep(0.3)

    n_ok = sum(1 for r in results.values() if r.get("verified"))
    print(f"\n{n_ok}/{len(results)} verified. Written to {feeds_path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
