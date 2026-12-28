"""Refresh the two generated sections from public GitHub REST endpoints."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from string import punctuation
import sys
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen


API = "https://api.github.com"
GITHUB = "https://github.com"
USERNAME = "wycoding"
README = Path(__file__).resolve().parents[1] / "README.md"
REPO_NAME = r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+"
MARKDOWN_ENTITIES = {ord(char): f"&#{ord(char)};" for char in punctuation}

# The descriptions are maintained here and only public, licensed candidates are used.
PROJECTS = {
    "bigww41/xiaogit": ("MIT", "Browse open-source projects in a Chinese-language catalog."),
    "tw93/Pake": ("GPL-3.0", "Wrap a website into a lightweight desktop app."),
    "BYVoid/OpenCC": ("Apache-2.0", "Convert between Simplified and Traditional Chinese."),
    "sharkdp/fd": ("Apache-2.0", "Find files by name from the command line, with Git ignore support."),
    "junegunn/fzf": ("MIT", "Fuzzy-search files, shell history, and other lists from the terminal."),
}


def github(path, **params):
    url = f"{API}/{path}"
    if params:
        url += f"?{urlencode(params)}"
    request = Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "wycoding-profile"})
    try:
        with urlopen(request, timeout=15) as response:
            return json.load(response)
    except HTTPError as error:
        token = os.environ.get("PROFILE_PUBLIC_READ_TOKEN")
        limited = error.code == 429 or (error.code == 403 and error.headers.get("X-RateLimit-Remaining") == "0")
        if not token or not limited:
            raise
        error.close()
        # The job token only has access to the public profile repository.
        # Never forward its Authorization header if an endpoint redirects.
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urlopen(request, timeout=15) as response:
        return json.load(response)


def timestamp(value):
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def markdown_text(value):
    # Keep a title on one line and make Markdown punctuation render literally.
    visible = "".join(char for char in value if char.isspace() or unicodedata.category(char) not in {"Cc", "Cf"})
    single_line = " ".join(visible.split())
    if not single_line:
        raise ValueError("GitHub returned an empty link label")
    return single_line.translate(MARKDOWN_ENTITIES)


def search_contributions(query):
    items = []
    page = 1
    total = None
    while total is None or len(items) < total:
        result = github("search/issues", q=query, sort="created", order="desc", per_page=100, page=page)
        count = result["total_count"]
        if result["incomplete_results"] or count > 1000 or (total is not None and count != total):
            raise ValueError("GitHub returned an incomplete PR search")
        total = count
        batch = result["items"]
        if len(batch) != min(100, total - len(items)):
            raise ValueError("GitHub returned an incomplete PR page")
        items.extend(batch)
        page += 1
    if len({item["id"] for item in items}) != total:
        raise ValueError("GitHub returned duplicate PR search entries")
    return items


def contributions():
    query = f"is:pr is:merged is:public author:{USERNAME} -user:{USERNAME}"
    since = (datetime.now(timezone.utc) - timedelta(days=30)).date()
    items = search_contributions(f"{query} merged:>={since}")
    if len(items) < 5:
        items = search_contributions(query)

    newest = sorted(items, key=lambda item: (timestamp(item["pull_request"]["merged_at"]), item["id"]), reverse=True)
    lines = []
    for item in newest[:5]:
        repo_url = re.fullmatch(fr"{re.escape(API)}/repos/({REPO_NAME})", item["repository_url"])
        number = item["number"]
        if not repo_url or type(number) is not int or number < 1:
            raise ValueError("GitHub returned an invalid PR reference")
        repo = repo_url[1]
        if repo.split("/")[0].lower() == USERNAME:
            raise ValueError("GitHub returned a PR from an owned repository")
        pr = github(f"repos/{repo}/pulls/{number}")
        base = pr["base"]["repo"]
        merged = pr["merged_at"]
        if (
            base["full_name"].lower() != repo.lower()
            or base["private"] is not False
            or base["visibility"] != "public"
            or base["owner"]["login"].lower() == USERNAME
            or pr["user"]["login"].lower() != USERNAME
            or pr["merged"] is not True
            or merged != item["pull_request"]["merged_at"]
        ):
            raise ValueError("GitHub could not verify a public merged PR")
        title = markdown_text(pr["title"])
        lines.append(f"- [{title}]({GITHUB}/{repo}/pull/{number}) · `{repo}#{number}` · {timestamp(merged).date()}")
    return lines or ["No public merged pull requests found."]


def discoveries():
    releases = []
    for repo, (license_id, description) in PROJECTS.items():
        info = github(f"repos/{repo}")
        if (
            info["full_name"].lower() != repo.lower()
            or info["visibility"] != "public"
            or info["private"] is not False
            or (info["license"] or {}).get("spdx_id") != license_id
        ):
            raise ValueError(f"Could not verify public open-source repository {repo}")
        release = github(f"repos/{repo}/releases/latest")
        if release["draft"] is not False or release["prerelease"] is not False or not release["tag_name"]:
            raise ValueError(f"No stable release verified for {repo}")
        releases.append((timestamp(release["published_at"]), repo, release["tag_name"], description))

    lines = []
    for published, repo, tag, description in sorted(releases, reverse=True)[:3]:
        name = repo.split("/")[1]
        release_url = f"{GITHUB}/{repo}/releases/tag/{quote(tag, safe='')}"
        lines.append(f"- [{name}]({GITHUB}/{repo}) — {description} [{markdown_text(tag)}]({release_url}) · {published.date()}")
    return lines


def replace_section(readme, name, lines):
    start = f"<!-- {name}:start -->"
    end = f"<!-- {name}:end -->"
    if readme.count(start) != 1 or readme.count(end) != 1 or readme.index(start) > readme.index(end):
        raise ValueError(f"Invalid README markers for {name}")
    before, _, rest = readme.partition(start)
    _, _, after = rest.partition(end)
    return f"{before}{start}\n\n" + "\n".join(lines) + f"\n\n{end}{after}"


def refresh(path):
    current = path.read_text(encoding="utf-8")
    updated = replace_section(current, "contributions", contributions())
    updated = replace_section(updated, "discoveries", discoveries())
    if updated == current:
        print("README already up to date.")
        return
    # Both sections must succeed before writing. Replace the whole file atomically.
    temporary = path.with_suffix(".md.tmp")
    temporary.write_text(updated, encoding="utf-8")
    temporary.replace(path)
    print("Refreshed the README with public GitHub data.")


if __name__ == "__main__":
    try:
        refresh(README)
    except (URLError, OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(f"Profile refresh failed: {error}")
