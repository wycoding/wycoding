import html
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import refresh_profile as profile


class ProfileRefreshTests(unittest.TestCase):
    def test_public_fetch_only_uses_job_token_after_rate_limiting(self):
        request_headers = []

        def open_public(request, timeout):
            request_headers.append(request.get_header("Authorization"))
            if len(request_headers) == 1:
                raise HTTPError(request.full_url, 403, "limited", {"X-RateLimit-Remaining": "0"}, BytesIO())
            return BytesIO(b'{"private": false}')

        with patch.dict(profile.os.environ, {"PROFILE_PUBLIC_READ_TOKEN": "test-token"}), \
                patch.object(profile, "urlopen", side_effect=open_public):
            self.assertEqual(profile.github("repos/example/tools"), {"private": False})
        self.assertEqual(request_headers, [None, "Bearer test-token"])

        forbidden = HTTPError("https://api.github.com/repos/example/tools", 403, "forbidden", {}, BytesIO())
        with patch.dict(profile.os.environ, {"PROFILE_PUBLIC_READ_TOKEN": "test-token"}), \
                patch.object(profile, "urlopen", side_effect=forbidden) as urlopen:
            with self.assertRaises(HTTPError):
                profile.github("repos/example/tools")
            urlopen.assert_called_once()

    def test_markdown_label_cannot_add_markup_or_markers(self):
        title = 'Fix [anchors](javascript:alert(1)) <img src="x">\n<!-- contributions:end -->\t@owner'
        safe = profile.markdown_text(title)
        self.assertEqual(html.unescape(safe), " ".join(title.split()))
        self.assertFalse(set("[]()<>@`\n\t") & set(safe))
        self.assertNotIn("<!-- contributions:end -->", safe)

    def test_search_collects_all_pages_and_rejects_incomplete_results(self):
        first = {"total_count": 101, "incomplete_results": False, "items": [{"id": i} for i in range(100)]}
        last = {"total_count": 101, "incomplete_results": False, "items": [{"id": 100}]}
        with patch.object(profile, "github", side_effect=[first, last]) as github:
            self.assertEqual(len(profile.search_contributions("query")), 101)
            self.assertEqual(github.call_args.kwargs["page"], 2)
        with patch.object(profile, "github", return_value={**first, "incomplete_results": True}):
            with self.assertRaises(ValueError):
                profile.search_contributions("query")

    def test_contributions_sort_by_merge_and_verify_the_top_five(self):
        items = [
            {
                "id": number,
                "repository_url": f"{profile.API}/repos/example/tools",
                "number": number,
                "pull_request": {"merged_at": f"2026-12-{number:02d}T01:00:00Z"},
            }
            for number in (2, 3, 6, 1, 5, 4)
        ]

        def pull(path):
            number = int(path.rsplit("/", 1)[1])
            return {
                "merged": True,
                "merged_at": f"2026-12-{number:02d}T01:00:00Z",
                "title": "Fix a link",
                "user": {"login": "wycoding"},
                "base": {"repo": {
                    "full_name": "example/tools", "private": False, "visibility": "public",
                    "owner": {"login": "example"},
                }},
            }

        with patch.object(profile, "search_contributions", return_value=items), \
                patch.object(profile, "github", side_effect=pull) as github:
            lines = profile.contributions()
            self.assertEqual(github.call_count, 5)
            self.assertEqual([line.split(" · ")[-1] for line in lines], [
                "2026-12-06", "2026-12-05", "2026-12-04", "2026-12-03", "2026-12-02",
            ])
        private = pull("repos/example/tools/pulls/6")
        private["base"]["repo"]["private"] = True
        with patch.object(profile, "search_contributions", return_value=items), \
                patch.object(profile, "github", return_value=private):
            with self.assertRaisesRegex(ValueError, "public merged PR"):
                profile.contributions()

    def test_discoveries_order_by_release_publication_date(self):
        repos = list(profile.PROJECTS)

        def github(path):
            _, owner, name, *release = path.split("/")
            repo = f"{owner}/{name}"
            if release:
                return {
                    "draft": False, "prerelease": False, "tag_name": "stable/1.0",
                    "published_at": f"2026-12-{repos.index(repo) + 1:02d}T01:00:00Z",
                }
            return {
                "full_name": repo, "private": False, "visibility": "public",
                "license": {"spdx_id": profile.PROJECTS[repo][0]},
            }

        with patch.object(profile, "github", side_effect=github):
            lines = profile.discoveries()
        self.assertEqual(len(lines), 3)
        for line, repo in zip(lines, reversed(repos)):
            self.assertIn(f"({profile.GITHUB}/{repo})", line)
            self.assertIn("/releases/tag/stable%2F1.0)", line)

    def test_unchanged_data_does_not_rewrite_readme_and_errors_keep_old_data(self):
        initial = (
            "Heading\n<!-- contributions:start -->\n\nold\n\n<!-- contributions:end -->\n"
            "<!-- discoveries:start -->\n\nold\n\n<!-- discoveries:end -->\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "README.md"
            path.write_text(initial, encoding="utf-8")
            with patch.object(profile, "contributions", return_value=["- Merged PR"]), \
                    patch.object(profile, "discoveries", side_effect=URLError("rate limited")):
                with self.assertRaises(URLError):
                    profile.refresh(path)
            self.assertEqual(path.read_text(encoding="utf-8"), initial)
            with patch.object(profile, "contributions", return_value=["- Merged PR"]), \
                    patch.object(profile, "discoveries", return_value=["- Stable release"]):
                profile.refresh(path)
                updated = path.read_bytes()
                modified_at = path.stat().st_mtime_ns
                profile.refresh(path)
                self.assertIn(b"- Merged PR", updated)
                self.assertIn(b"- Stable release", updated)
                self.assertEqual(path.read_bytes(), updated)
                self.assertEqual(path.stat().st_mtime_ns, modified_at)

    def test_malformed_section_markers_are_rejected(self):
        with self.assertRaises(ValueError):
            profile.replace_section("<!-- discoveries:end --><!-- discoveries:start -->", "discoveries", [])


if __name__ == "__main__":
    unittest.main()
