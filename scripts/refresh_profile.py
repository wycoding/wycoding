"""Refresh recent contributions from public GitHub pull requests."""

from datetime import datetime
import json
import os
from pathlib import Path
import re
from string import punctuation
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


API = "https://api.github.com"
README = Path(__file__).resolve().parents[1] / "README.md"
START = "<!-- contributions:start -->"
END = "<!-- contributions:end -->"
SEARCH_QUERY = "author:wycoding is:pr is:merged is:public -user:wycoding"
PAGE_SIZE = 100
CONTRIBUTION_COUNT = 5
TITLE_LIMIT = 160
TIMESTAMP = "%Y-%m-%dT%H:%M:%SZ"
PR_URL = re.compile(r"https://github\.com/([a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+)/pull/[1-9][0-9]*")
TITLE_MARKUP = re.compile(
    r"(?P<sha>\b[0-9a-fA-F]{7,40}\b)|(?P<github>[@#]|:(?=[\w+-]+:))"
    rf"|[{re.escape(punctuation)}]"
)


def github(path):
    request = Request(
        f"{API}/{path}", headers={"Accept": "application/vnd.github+json", "User-Agent": "wycoding-profile"}
    )
    try:
        with urlopen(request, timeout=15) as response:
            return json.load(response)
    except HTTPError as error:
        token = os.environ.get("PROFILE_PUBLIC_READ_TOKEN")
        limited = error.code == 429 or (error.code == 403 and error.headers.get("X-RateLimit-Remaining") == "0")
        if not token or not limited:
            raise
        error.close()
        # Never forward the read-only job token if an endpoint redirects.
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urlopen(request, timeout=15) as response:
        return json.load(response)


def plain_title(title):
    title = re.sub(r"[\u202a-\u202e\u2066-\u2069]", "", title)
    title = " ".join(title.split())
    if len(title) > TITLE_LIMIT:
        title = title[:TITLE_LIMIT - 1].rstrip() + "…"

    def escape(match):
        value = match[0]
        # GitHub also expands mentions, references, emoji, and SHAs after parsing Markdown.
        if match.lastgroup == "sha":
            return "<!-- -->".join(value[index:index + 6] for index in range(0, len(value), 6))
        return f"\\{value}" + ("<!-- -->" if match.lastgroup == "github" else "")

    return TITLE_MARKUP.sub(escape, title)


def contributions():
    merged = {}
    for page in range(1, 1000 // PAGE_SIZE + 1):
        query = urlencode(dict(q=SEARCH_QUERY, sort="updated", order="desc", per_page=PAGE_SIZE, page=page))
        result = github(f"search/issues?{query}")
        if result["incomplete_results"] is not False:
            raise ValueError("GitHub returned incomplete pull request search results")

        items = result["items"]
        for item in items:
            pr = item["pull_request"]
            url = pr["html_url"]
            match = PR_URL.fullmatch(url)
            if not match:
                raise ValueError("GitHub returned an invalid pull request URL")
            merged_at = datetime.strptime(pr["merged_at"], TIMESTAMP)
            merged[url] = (merged_at, match[1], item["title"])

        latest = sorted(merged, key=lambda url: (merged[url][0], url), reverse=True)[:CONTRIBUTION_COUNT]
        if page * PAGE_SIZE >= result["total_count"]:
            break
        if len(latest) == CONTRIBUTION_COUNT and items:
            # A PR's last update is at least as recent as its merge.
            last_updated = datetime.strptime(items[-1]["updated_at"], TIMESTAMP)
            if last_updated < merged[latest[-1]][0]:
                break
    else:
        raise ValueError("GitHub search limit reached before finding the latest contributions")

    if len(latest) != CONTRIBUTION_COUNT:
        raise ValueError(f"GitHub returned fewer than {CONTRIBUTION_COUNT} merged pull requests")

    lines = []
    for url in latest:
        _, repo, title = merged[url]
        label = repo.replace("_", r"\_")
        lines.append(f"- [{label}]({url}) · {plain_title(title)}")
    return lines


def refresh(path):
    current = path.read_bytes().decode("utf-8")
    if current.count(START) != 1 or current.count(END) != 1 or current.index(START) > current.index(END):
        raise ValueError("Invalid README contribution markers")

    before, _, rest = current.partition(START)
    previous, _, after = rest.partition(END)
    newline = "\r\n" if previous.startswith("\r\n") else "\n"
    separator = newline * 2
    lines = newline.join(contributions())
    block = f"{separator}{lines}{separator}"
    if block == previous:
        print("Contributions unchanged.")
        return

    updated = f"{before}{START}{block}{END}{after}"
    temporary = path.with_suffix(".md.tmp")
    temporary.write_bytes(updated.encode("utf-8"))
    temporary.replace(path)
    print("Updated Recent contributions.")


if __name__ == "__main__":
    try:
        refresh(README)
    except (URLError, OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(f"Contribution refresh failed: {error}")
