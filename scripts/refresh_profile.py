"""Refresh Recently discovered from public GitHub releases."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


API = "https://api.github.com"
GITHUB = "https://github.com"
README = Path(__file__).resolve().parents[1] / "README.md"
START = "<!-- discoveries:start -->"
END = "<!-- discoveries:end -->"
SHANGHAI = timezone(timedelta(hours=8))

# Candidate descriptions and verified open-source licenses.
PROJECTS = {
    "bigww41/xiaogit": ("MIT", "用中文浏览和发现开源项目。"),
    "tw93/Pake": ("GPL-3.0", "把网站打包成轻量桌面应用。"),
    "BYVoid/OpenCC": ("Apache-2.0", "在简体和繁体中文之间转换。"),
    "sharkdp/fd": ("Apache-2.0", "在命令行按名称查找文件，支持 Git 忽略规则。"),
    "junegunn/fzf": ("MIT", "在终端模糊查找文件、命令历史和其他列表。"),
}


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
        if release["draft"] is not False or release["prerelease"] is not False:
            raise ValueError(f"No stable release verified for {repo}")
        published = datetime.strptime(release["published_at"], "%Y-%m-%dT%H:%M:%SZ")
        releases.append((published, repo, description))

    lines = []
    for _, repo, description in sorted(releases, reverse=True)[:3]:
        name = repo.split("/")[1]
        lines.append(f"- [{name}]({GITHUB}/{repo}) · {description}")
    return lines


def refresh(path):
    current = path.read_bytes().decode("utf-8")
    if current.count(START) != 1 or current.count(END) != 1 or current.index(START) > current.index(END):
        raise ValueError("Invalid README discovery markers")

    before, _, rest = current.partition(START)
    previous, _, after = rest.partition(END)
    newline = "\r\n" if previous.startswith("\r\n") else "\n"
    separator = newline * 2
    lines = newline.join(discoveries())
    previous_lines, _, _ = previous.strip("\r\n").partition(separator)
    if lines == previous_lines:
        print("Discoveries unchanged.")
        return

    today = datetime.now(SHANGHAI).date()
    updated = f"{before}{START}{separator}{lines}{separator}*更新于 {today}（北京时间）*{separator}{END}{after}"
    temporary = path.with_suffix(".md.tmp")
    temporary.write_bytes(updated.encode("utf-8"))
    temporary.replace(path)
    print("Updated Recently discovered.")


if __name__ == "__main__":
    try:
        refresh(README)
    except (URLError, OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(f"Discovery refresh failed: {error}")
