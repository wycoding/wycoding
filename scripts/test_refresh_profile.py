from datetime import datetime
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import refresh_profile as profile


class ProfileRefreshTests(unittest.TestCase):
    def test_public_fetch_only_uses_job_token_after_rate_limiting(self):
        headers = []

        def open_public(request, timeout):
            headers.append(request.get_header("Authorization"))
            if len(headers) == 1:
                raise HTTPError(request.full_url, 403, "limited", {"X-RateLimit-Remaining": "0"}, BytesIO())
            return BytesIO(b'{"private": false}')

        with patch.dict(profile.os.environ, {"PROFILE_PUBLIC_READ_TOKEN": "test-token"}), \
                patch.object(profile, "urlopen", side_effect=open_public):
            self.assertEqual(profile.github("repos/example/tools"), {"private": False})
        self.assertEqual(headers, [None, "Bearer test-token"])

        forbidden = HTTPError("https://api.github.com/repos/example/tools", 403, "forbidden", {}, BytesIO())
        with patch.dict(profile.os.environ, {"PROFILE_PUBLIC_READ_TOKEN": "test-token"}), \
                patch.object(profile, "urlopen", side_effect=forbidden) as urlopen:
            with self.assertRaises(HTTPError):
                profile.github("repos/example/tools")
            urlopen.assert_called_once()

    def test_discoveries_use_only_public_repository_and_release_endpoints(self):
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

        with patch.object(profile, "github", side_effect=github) as api:
            lines = profile.discoveries()
        self.assertEqual(len(lines), 3)
        for line, repo in zip(lines, reversed(repos)):
            self.assertIn(f"({profile.GITHUB}/{repo})", line)
            self.assertNotIn("stable/1.0", line)
        self.assertEqual([call.args[0] for call in api.call_args_list], [
            path for repo in repos for path in (f"repos/{repo}", f"repos/{repo}/releases/latest")
        ])

    def test_only_changed_discoveries_update_the_readme_and_date(self):
        before = f"# Hey\r\n\r\n## Recently exploring\r\n\r\nA note.\r\n{profile.START}"
        after = f"{profile.END}\r\n\r\n*Small tools.*"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "README.md"
            path.write_bytes(f"{before}\r\n\r\n- Old list\r\n\r\n*更新于 2026-12-27*\r\n\r\n{after}".encode("utf-8"))
            with patch.object(profile, "discoveries", return_value=["- New list"]), \
                    patch.object(profile, "datetime") as clock:
                clock.now.return_value = datetime(2026, 12, 29, tzinfo=profile.SHANGHAI)
                profile.refresh(path)
                updated = path.read_bytes()
                modified_at = path.stat().st_mtime_ns
                expected = f"{before}\r\n\r\n- New list\r\n\r\n*更新于 2026-12-29（北京时间）*\r\n\r\n{after}"
                self.assertEqual(updated, expected.encode("utf-8"))

                clock.now.return_value = datetime(2026, 12, 30, tzinfo=profile.SHANGHAI)
                profile.refresh(path)
                self.assertEqual(path.read_bytes(), updated)
                self.assertEqual(path.stat().st_mtime_ns, modified_at)

    def test_request_failure_keeps_existing_readme(self):
        initial = f"{profile.START}\n\n- Old list\n\n{profile.END}\n".encode("utf-8")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "README.md"
            path.write_bytes(initial)
            with patch.object(profile, "discoveries", side_effect=URLError("rate limited")):
                with self.assertRaises(URLError):
                    profile.refresh(path)
            self.assertEqual(path.read_bytes(), initial)

    def test_malformed_markers_are_rejected_before_fetching(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "README.md"
            path.write_text(f"{profile.END}\n{profile.START}", encoding="utf-8")
            with patch.object(profile, "github") as api:
                with self.assertRaisesRegex(ValueError, "Invalid README discovery markers"):
                    profile.refresh(path)
                api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
