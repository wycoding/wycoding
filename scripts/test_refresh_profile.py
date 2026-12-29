from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import refresh_profile as profile


class ProfileRefreshTests(unittest.TestCase):
    def test_public_fetch_only_uses_job_token_after_rate_limiting(self):
        headers = []
        search_path = "search/issues?q=is%3Apr"

        def open_public(request, timeout):
            headers.append(request.get_header("Authorization"))
            self.assertNotIn("Authorization", request.headers)
            if len(headers) == 1:
                raise HTTPError(request.full_url, 403, "limited", {"X-RateLimit-Remaining": "0"}, BytesIO())
            return BytesIO(b'{"items": []}')

        with patch.dict(profile.os.environ, {"PROFILE_PUBLIC_READ_TOKEN": "test-token"}), \
                patch.object(profile, "urlopen", side_effect=open_public):
            self.assertEqual(profile.github(search_path), {"items": []})
        self.assertEqual(headers, [None, "Bearer test-token"])

        forbidden = HTTPError(f"{profile.API}/{search_path}", 403, "forbidden", {}, BytesIO())
        with patch.dict(profile.os.environ, {"PROFILE_PUBLIC_READ_TOKEN": "test-token"}), \
                patch.object(profile, "urlopen", side_effect=forbidden) as urlopen:
            with self.assertRaises(HTTPError):
                profile.github(search_path)
            urlopen.assert_called_once()

    def test_contributions_take_latest_five_by_merge_date_across_pages(self):
        def item(merged, updated):
            return {
                "title": f"Change {merged}",
                "updated_at": f"2026-12-{updated:02d}T01:00:00Z",
                "pull_request": {
                    "html_url": f"https://github.com/upstream/project/pull/{merged}",
                    "merged_at": f"2026-12-{merged:02d}T01:00:00Z",
                },
            }

        pages = [
            [item(1, 12), item(5, 11), item(4, 10), item(3, 9), item(2, 8)],
            [item(6, 7)],
        ]

        def github(path):
            parsed = urlsplit(path)
            params = parse_qs(parsed.query)
            self.assertEqual(parsed.path, "search/issues")
            self.assertEqual(params["q"], ["author:wycoding is:pr is:merged is:public -user:wycoding"])
            self.assertEqual(params["sort"], ["updated"])
            self.assertEqual(params["order"], ["desc"])
            self.assertEqual(params["per_page"], ["5"])
            return {"total_count": 6, "incomplete_results": False, "items": pages[int(params["page"][0]) - 1]}

        with patch.object(profile, "PAGE_SIZE", 5), patch.object(profile, "github", side_effect=github) as api:
            self.assertEqual(profile.contributions(), [
                f"- [upstream/project](https://github.com/upstream/project/pull/{number}) · Change {number}"
                for number in range(6, 1, -1)
            ])
        self.assertEqual(api.call_count, 2)

    def test_search_stops_when_later_updates_cannot_have_newer_merges(self):
        items = [
            {
                "title": f"Change {number}",
                "updated_at": f"2026-12-{number:02d}T01:00:00Z",
                "pull_request": {
                    "html_url": f"https://github.com/upstream/project/pull/{number}",
                    "merged_at": f"2026-12-{number:02d}T01:00:00Z",
                },
            }
            for number in range(6, 0, -1)
        ]
        result = {"total_count": 1001, "incomplete_results": False, "items": items}
        with patch.object(profile, "PAGE_SIZE", 6), patch.object(profile, "github", return_value=result) as api:
            self.assertEqual(len(profile.contributions()), 5)
        api.assert_called_once()

    def test_title_disables_markdown_and_github_autolinks(self):
        title = "`code` [link](https://example.org) | <b> *x*\n@octocat #42 :bug: 2d52844"
        self.assertEqual(
            profile.plain_title(title),
            r"\`code\` \[link\]\(https\:\/\/example\.org\) \| \<b\> \*x\* "
            r"\@<!-- -->octocat \#<!-- -->42 \:<!-- -->bug\: 2d5284<!-- -->4",
        )
        self.assertNotIn(profile.END, profile.plain_title(profile.END))
        self.assertEqual(profile.plain_title("x" * 180), "x" * 159 + "…")

    def test_unsafe_pull_request_url_is_rejected(self):
        result = {"incomplete_results": False, "items": [
            {"pull_request": {"html_url": "https://github.com/upstream/project/pull/1) ![x](https://example.org"}},
        ]}
        with patch.object(profile, "github", return_value=result):
            with self.assertRaisesRegex(ValueError, "invalid pull request URL"):
                profile.contributions()

    def test_only_changed_contributions_update_the_readme(self):
        before = f"# Hey\r\n\r\n## Recent contributions\r\n\r\n{profile.START}"
        after = f"{profile.END}\r\n\r\n*Small tools.*"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "README.md"
            path.write_bytes(f"{before}\r\n\r\n- Old list\r\n\r\n{after}".encode("utf-8"))
            with patch.object(profile, "contributions", return_value=["- New list"]):
                profile.refresh(path)
                updated = path.read_bytes()
                modified_at = path.stat().st_mtime_ns
                expected = f"{before}\r\n\r\n- New list\r\n\r\n{after}"
                self.assertEqual(updated, expected.encode("utf-8"))

                profile.refresh(path)
                self.assertEqual(path.read_bytes(), updated)
                self.assertEqual(path.stat().st_mtime_ns, modified_at)

    def test_request_failure_keeps_existing_readme(self):
        initial = f"{profile.START}\n\n- Old list\n\n{profile.END}\n".encode("utf-8")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "README.md"
            path.write_bytes(initial)
            with patch.object(profile, "github", side_effect=URLError("rate limited")):
                with self.assertRaises(URLError):
                    profile.refresh(path)
            self.assertEqual(path.read_bytes(), initial)

            with patch.object(profile, "github", return_value={"incomplete_results": True}):
                with self.assertRaisesRegex(ValueError, "incomplete pull request search results"):
                    profile.refresh(path)
            self.assertEqual(path.read_bytes(), initial)

    def test_malformed_markers_are_rejected_before_fetching(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "README.md"
            for contents in (profile.START, f"{profile.END}\n{profile.START}", f"{profile.START}\n" * 2 + profile.END):
                with self.subTest(contents=contents), patch.object(profile, "github") as api:
                    path.write_text(contents, encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "Invalid README contribution markers"):
                        profile.refresh(path)
                    api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
