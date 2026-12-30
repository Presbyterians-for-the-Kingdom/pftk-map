#!/usr/bin/env python3
"""
Visits every church website linked from the map and hides the links that
should not be there. Old church domains often lapse and get bought by
gambling or porn sites.

  gambling or porn     hidden at once
  dead address         hidden after failing in two weekly checks
  anything unclear     left alone and listed for a person to look at

Hiding a link only removes the Website button: the church stays on the map
and the SharePoint sheet is never touched. Hidden links are kept in
data/link_status.json, which sync_sheet_to_geojson.py reads so that the next
sync doesn't bring them back. Correcting the link in the sheet clears it.

To show a link the checker got wrong, add it, exactly as it's written in
"hidden", to the "always_show" list in data/link_status.json.

Pages are only read as text: no scripts are run and nothing is saved.

Usage:
  python scripts/check_links.py              check every link (weekly job)
  python scripts/check_links.py --new-only   only links that aren't in the
                                             last committed data (each sync)
Prints a Markdown report.
"""

import argparse
import collections
import concurrent.futures
import datetime
import html
import json
import os
import re
import socket
import subprocess
import sys
import time
import warnings
from urllib.parse import urljoin, urlparse

GEOJSON_PATH = "data/PCUSA_Congregations.geojson"
STATUS_PATH = "data/link_status.json"

WORKERS = 40
TIMEOUT = (8, 12)          # connect, read (seconds)
MAX_SECONDS = 15           # per page, however slowly it arrives
MAX_BYTES = 400_000

DEAD_CHECKS_TO_HIDE = 2
MIN_DAYS_BETWEEN_DEAD_CHECKS = 5   # so re-running by hand doesn't count twice
# If more than this share look dead, the fault is ours, not theirs.
MAX_DEAD_SHARE = 0.3

GAMBLING = re.compile(
    r"\bcasinos?\b|\bcassinos?\b|\bslots?\s?(?:gacor|online|demo|machines?|game|resmi|\d{2,})|\bgacor\b|\btogel\b"
    r"|\btoto\s?(?:slot|macau|togel|4d)|\b[a-z]{4,}4d\b"
    r"|\bjudi\s(?:online|slot|bola|poker)|\bsitus\b|\bmaxwin\b|\bsbobet\b|\bsportsbook\b|\bbetting\b|\bbaccarat\b"
    r"|\bpoker\b|\bjackpot\b|\b1win\b|\bmostbet\b|\blive draw\b|\bnhà cái\b|\bcá cược\b|glücksspiel"
    r"|казино|สล็อต|บาคาร่า|คาสิโน|หวย|แทงบอล|เว็บพนัน"
    r"|赌场|赌博|博彩|娱乐城|百家乐|彩票|彩网|开奖|体彩|视讯|カジノ|オンラインスロット|카지노|바카라|먹튀",
    re.I,
)
PORN = re.compile(
    r"\bhentai\b|\bporn(?:hub|o|star|ographic)?\b|\bescorts\b|\bsex (?:cam|video|chat)s?\b|\bxvideos\b"
    r"|色情|无码|無修正|日韩\s?av|エロ|アダルト動画",
    re.I,
)
BAD_HOST = re.compile(
    r"casino|kasino|slot|togel|gacor|judi|poker|sbobet|hentai|porn|toto|hoki?\b|\d+hok|4d\b|bet\d|\d+bet|bet\b.*\d"
    r"|bolawin|dorado?bet|bedebis|\b88m\b",
    re.I,
)
# English, Spanish, Korean, Chinese and Japanese, so those churches' own
# sites aren't mistaken for spam.
CHURCH = re.compile(
    r"church|presbyter|worship|congregation|jesus|christ|gospel|ministr|iglesia|presbiteri|gereja"
    r"|교회|예배|教會|教会|基督|禮拜|礼拜",
    re.I,
)
# Site names like "KRATOS79" or "SOMATOTO". Titles only, and only on pages
# with no church wording at all.
SPAM_BRAND = re.compile(r"\b[A-Za-z]{3,}(?:69|77|79|88|89|99|138|168|303|777|987)\b|\b[A-Z]{3,}(?:TOTO|BET|HOKI)\b")
SIGN_IN_HOSTS = {"accounts.google.com", "accounts.cloversites.com", "login.microsoftonline.com"}
HACKED = re.compile(r"hacked by", re.I)
GONE = re.compile(
    r"not found|suspended|expired|no longer available|parked|domain (?:is |may be )?for sale|hugedomains"
    r"|customer cancelled|site not found|domain not valid",
    re.I,
)

HEADERS = {
    # Many small church sites refuse anything that isn't a browser, and
    # hijacked ones often show spam only to visitors from a search.
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/140.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.google.com/",
}

# Results that aren't about the page's content.
OK, BAD, DEAD, REVIEW, UNCHECKED = "ok", "bad", "dead", "review", "unchecked"


# --- Hidden-link list (also used by the sync) ---------------------------

def load_status(path=STATUS_PATH):
    """A missing file is an empty list. A damaged one raises: better a failed
    sync, which leaves the last good data up, than hidden links coming back."""
    status = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            status = json.load(f)
    return {
        "always_show": status.get("always_show", []),
        "hidden": status.get("hidden", {}),
        "dead_checks": status.get("dead_checks", {}),
    }


def save_status(status, path=STATUS_PATH):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(status, f, indent=1, sort_keys=True, ensure_ascii=False)
        f.write("\n")


def hide_links(features, status):
    """Blanks hidden links in place. Returns the hidden links that were found."""
    found = set()
    for feature in features:
        url = feature["properties"].get("url")
        if url in status["hidden"] and url not in status["always_show"]:
            feature["properties"]["url"] = None
            found.add(url)
    return found


# --- Checking one link --------------------------------------------------

def host_of(url):
    return (urlparse(url).hostname or "").lower()


def site_of(url):
    host = host_of(url)
    return ".".join(host.split(".")[-2:])


def resolves(host):
    """True, False (no such address), or None (couldn't tell)."""
    try:
        socket.getaddrinfo(host, 443)
        return True
    except socket.gaierror as exc:
        gone = {socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME)}
        return False if exc.errno in gone else None
    except (UnicodeError, OSError):
        return None


def fetch(url):
    import requests

    def get(target, verify=True):
        started = time.monotonic()
        with requests.get(target, headers=HEADERS, timeout=TIMEOUT, stream=True, verify=verify) as resp:
            body = b""
            for chunk in resp.iter_content(32768):
                body += chunk
                if len(body) > MAX_BYTES or time.monotonic() - started > MAX_SECONDS:
                    break
        declared = resp.encoding if "charset" in resp.headers.get("content-type", "").lower() else None
        try:
            return resp.status_code, resp.url, body.decode(declared or "utf-8", "replace")
        except LookupError:
            return resp.status_code, resp.url, body.decode("utf-8", "replace")

    try:
        return get(url)
    except requests.exceptions.SSLError:
        # A bad certificate is common on church sites. Only text is read and
        # nothing is sent, so look anyway.
        return get(url, verify=False)
    except requests.exceptions.ConnectionError:
        if url.startswith("https://"):
            return get("http://" + url[len("https://"):])
        raise


META_REFRESH = re.compile(r"<meta[^>]+http-equiv=[\"']?refresh[^>]+url=[\"']?([^\"'>\s]+)", re.I)


def read_page(raw):
    title = re.search(r"<title[^>]*>(.*?)</title>", raw, re.S | re.I)
    title = html.unescape(re.sub(r"\s+", " ", title.group(1))).strip() if title else ""
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", raw, flags=re.S | re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    meta = html.unescape(" ".join(re.findall(r"<meta[^>]+content=[\"']([^\"']*)", raw, re.I)))
    return title, f"{title} {meta} {text}"


def judge(url, status_code, final_url, title, text):
    """Sorts a fetched page into (result, reason)."""
    if host_of(final_url) in SIGN_IN_HOSTS:
        return REVIEW, "asks visitors to sign in"
    church = len(CHURCH.findall(text))
    gambling, porn = len(GAMBLING.findall(text)), len(PORN.findall(text))
    spam = gambling + porn
    title_spam = bool(GAMBLING.search(title) or PORN.search(title))
    moved = site_of(final_url) != site_of(url)
    host_spam = moved and bool(BAD_HOST.search(host_of(final_url)))

    # A real church page can mention a casino (one is on Casino Road), so a
    # page has to look like spam AND not like a church to be hidden.
    if (title_spam and church <= 6 and not CHURCH.search(title)) \
            or (spam >= 3 and church <= 1) or (church == 0 and (host_spam or SPAM_BRAND.search(title))):
        return BAD, "porn" if porn > gambling else "gambling"
    if title_spam or spam >= 5 or HACKED.search(title):
        return REVIEW, "church site that may be hacked"
    if status_code in (404, 410) or (church <= 1 and GONE.search(f"{title} {final_url}")):
        return REVIEW, "page missing, expired or for sale"
    if status_code >= 400:
        return UNCHECKED, f"site refused the check ({status_code})"
    if church == 0:
        return REVIEW, "goes to another site with no church wording" if moved else "no church wording"
    return OK, ""


def check(url):
    """Returns {"url", "result", "reason", "final", "title"}."""
    out = {"url": url, "result": UNCHECKED, "reason": "", "final": "", "title": ""}
    target = url if "://" in url else "https://" + url
    try:
        host = host_of(target)
        if "@" in target or re.search(r"\s", target) or "." not in host:
            raise ValueError
    except ValueError:
        return {**out, "result": REVIEW, "reason": "not a web address"}

    try:
        found = resolves(host)
        if found is False:
            other = host[4:] if host.startswith("www.") else "www." + host
            hint = f" ({other} works)" if resolves(other) else ""
            return {**out, "result": DEAD, "reason": "address doesn't exist" + hint}
        code, final, raw = fetch(target)
        hop = META_REFRESH.search(raw)
        if hop:
            onward = urljoin(final, html.unescape(hop.group(1)))
            if onward.startswith(("http://", "https://")) and onward != final:
                try:
                    code, final, raw = fetch(onward)
                except Exception:  # noqa: BLE001  (judge the page we have)
                    pass
        title, text = read_page(raw)
        result, reason = judge(target, code, final, title, text)
        return {**out, "result": result, "reason": reason, "final": final, "title": title[:120]}
    except Exception as exc:  # noqa: BLE001  (one odd site must not stop the rest)
        return {**out, "reason": f"no answer ({type(exc).__name__})"}


def check_all(urls):
    warnings.filterwarnings("ignore", message="Unverified HTTPS request")
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(check, urls))


# --- Turning results into hidden links ----------------------------------

def update_status(status, results, today):
    """Applies results to status in place. Returns notes for the report."""
    notes = []
    hidden, dead = status["hidden"], status["dead_checks"]
    dead_count = sum(r["result"] == DEAD for r in results)
    trust_dead = len(results) < 20 or dead_count <= MAX_DEAD_SHARE * len(results)
    if not trust_dead:
        notes.append(f"{dead_count} of {len(results)} addresses looked dead, which is too many to believe, "
                     "so none were counted.")

    for r in results:
        url, result = r["url"], r["result"]
        if result == BAD:
            dead.pop(url, None)
            since = hidden.get(url, {}).get("since", today.isoformat())
            hidden[url] = {"reason": r["reason"], "since": since}
        elif result == DEAD:
            if not trust_dead or url in hidden:
                continue
            seen = dead.get(url)
            if not seen:
                dead[url] = {"checks": 1, "last": today.isoformat()}
            elif (today - datetime.date.fromisoformat(seen["last"])).days >= MIN_DAYS_BETWEEN_DEAD_CHECKS:
                seen["checks"] += 1
                seen["last"] = today.isoformat()
            if dead[url]["checks"] >= DEAD_CHECKS_TO_HIDE:
                del dead[url]
                hidden[url] = {"reason": "dead address", "since": today.isoformat()}
        else:
            if result != UNCHECKED:
                dead.pop(url, None)
            # A hidden link only comes back once it reads as a church again,
            # not because the spam site happened to be down or blocked us.
            if result == OK and url in hidden:
                del hidden[url]
                notes.append(f"{plain(url)} looks like a church site again and will be back after the next sync.")
    return notes


# --- Report -------------------------------------------------------------

def plain(value):
    return re.sub(r"[`\r\n|<>]", " ", str(value))


def report(results, status, names, notes, new_only):
    def line(r):
        who = "; ".join(sorted(names.get(r["url"], []))) or "(hidden link)"
        text = f"{who}\n    {r['url']}: {r['reason']}"
        if r["final"] and site_of(r["final"]) != site_of("//" + r["url"].split("://")[-1]):
            text += f"\n    goes to {host_of(r['final'])}"
        return plain_block(text)

    def plain_block(text):
        return "\n".join(re.sub(r"`", "'", part) for part in text.split("\n"))

    def section(heading, rows, folded=False):
        if not rows:
            return
        if folded:
            print(f"\n<details><summary>{heading}: {len(rows)}</summary>\n")
        else:
            print(f"\n#### {heading}: {len(rows)}")
        # In a code block so that nothing here is a clickable link.
        print("\n```")
        for r in sorted(rows, key=lambda r: (r["reason"], line(r))):
            print(line(r))
        print("```")
        if folded:
            print("\n</details>")

    is_hidden = lambda r: r["url"] in status["hidden"] and r["url"] not in status["always_show"]  # noqa: E731
    shown = [r for r in results if not is_hidden(r)]
    print(f"### Link check: {len(results)} {'new ' if new_only else ''}links checked, "
          f"{sum(map(is_hidden, results))} hidden")
    for note in notes:
        print(f"\n{note}")
    section("Hidden from the map (correct these in the sheet)", [r for r in results if is_hidden(r)])
    section("Needs a person to look", [r for r in shown if r["result"] in (REVIEW, BAD)])
    section("Dead address, hidden if it fails again next week", [r for r in shown if r["result"] == DEAD])
    section("Couldn't be checked (often fine: Facebook and some sites block this)",
            [r for r in shown if r["result"] == UNCHECKED], folded=True)


# --- Main ---------------------------------------------------------------

def committed_urls():
    raw = subprocess.run(["git", "show", f"HEAD:{GEOJSON_PATH}"], capture_output=True, check=True).stdout
    return {f["properties"].get("url") for f in json.loads(raw)["features"]}


def write_geojson(collection):
    """Same layout as the sync writes, so the diff is only the hidden links."""
    with open(GEOJSON_PATH, "w", newline="\n") as f:
        f.write('{"type":"FeatureCollection","features":[\n')
        f.write(",\n".join(json.dumps(feat, separators=(",", ":")) for feat in collection["features"]))
        f.write("\n]}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--new-only", action="store_true", help="only links not in the last committed data")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    with open(GEOJSON_PATH, encoding="utf-8") as f:
        collection = json.load(f)
    status = load_status()

    names = collections.defaultdict(set)
    for feature in collection["features"]:
        p = feature["properties"]
        if p.get("url"):
            names[p["url"]].add(f"{p['church_name']}, {p.get('full_address') or ''}")

    urls = set(names)
    if args.new_only:
        urls -= committed_urls()
    else:
        # Hidden links aren't in the data file, so add them to see if any
        # have recovered. Forget dead counts for links no longer in use.
        urls |= set(status["hidden"])
        status["dead_checks"] = {u: v for u, v in status["dead_checks"].items() if u in urls}

    results = check_all(sorted(urls))
    notes = update_status(status, results, datetime.date.today())
    if hide_links(collection["features"], status):
        write_geojson(collection)
    save_status(status)
    report(results, status, names, notes, args.new_only)


if __name__ == "__main__":
    main()
