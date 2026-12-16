"""Offline regression tests for the sliced fastfetch SVGs, stats fetcher, and workflow."""
from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import build_fastfetch as bf  # noqa: E402


class FastfetchProfileTests(unittest.TestCase):
    def test_generated_svg_slices_are_valid_self_contained_xml(self) -> None:
        total_bytes = 0
        for filename in bf.SLICE_FILES:
            svg_path = ROOT / "assets" / filename
            self.assertTrue(svg_path.exists(), f"assets/{filename} must exist")
            svg_text = svg_path.read_text(encoding="utf-8")
            tree = ET.fromstring(svg_text)
            self.assertEqual(tree.tag, "{http://www.w3.org/2000/svg}svg")
            self.assertNotIn("<script", svg_text.lower())
            self.assertNotIn("<foreignObject", svg_text)
            urls = re.findall(r'https?://[^\s"\'<>]+', svg_text)
            self.assertEqual(urls, ["http://www.w3.org/2000/svg"])
            total_bytes += len(svg_text.encode("utf-8"))
        self.assertLess(total_bytes, 200_000)
        # Ensure legacy unsliced SVG is not left behind
        self.assertFalse((ROOT / "assets" / "fastfetch.svg").exists())

    def test_readme_embeds_all_seamless_slices_and_linkedin_link(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertEqual(readme, bf.render_readme_markdown())
        for filename in bf.SLICE_FILES:
            self.assertIn(f'./assets/{filename}', readme)
        self.assertIn(f'<a href="{bf.LINKEDIN_URL}">', readme)
        self.assertIn('width="42%"', readme)
        self.assertIn('width="58%"', readme)
        self.assertIn('align="top"', readme)
        self.assertNotIn('align="left"', readme)

    def test_offline_render_is_deterministic_and_aligned(self) -> None:
        avatar = json.loads((ROOT / "assets" / "avatar-ascii.json").read_text(encoding="utf-8"))
        stats = bf.load_stats_snapshot(ROOT / "assets" / "github-stats.json")
        slices = bf.render_svg_slices(avatar, stats)

        for filename, rendered in slices.items():
            on_disk = (ROOT / "assets" / filename).read_text(encoding="utf-8")
            self.assertEqual(rendered, on_disk, f"Drift detected in assets/{filename}")

        # Verify exact seamless geometry across slices (top + mid + bottom = full height; left + right = full width)
        dims = {}
        for filename, svg in slices.items():
            root_el = ET.fromstring(svg)
            dims[filename] = (int(root_el.attrib["width"]), int(root_el.attrib["height"]))

        top_w, _ = dims[bf.SLICE_TOP]
        mid_l_w, mid_l_h = dims[bf.SLICE_LINKEDIN_LEFT]
        mid_r_w, mid_r_h = dims[bf.SLICE_LINKEDIN_RIGHT]
        bot_w, _ = dims[bf.SLICE_BOTTOM]
        self.assertEqual(top_w, bot_w)
        self.assertEqual(mid_l_w + mid_r_w, top_w)
        self.assertEqual(mid_l_h, mid_r_h)
        self.assertEqual(mid_l_w * 100, top_w * bf.SPLIT_LEFT_PCT)

        # Verify key content across slices
        top_svg = slices[bf.SLICE_TOP]
        mid_r_svg = slices[bf.SLICE_LINKEDIN_RIGHT]
        bot_svg = slices[bf.SLICE_BOTTOM]

        self.assertIn("Vo\u00a0Ngoc\u00a0Thanh\u00a0(21)", top_svg)
        self.assertNotIn("Work:", top_svg)
        self.assertNotIn("FPT\u00a0Software", top_svg)
        self.assertIn("DevOps\u00a0&amp;\u00a0Tools:", top_svg)
        self.assertIn("Docker,\u00a0VPS,\u00a0Vercel,\u00a0GitHub\u00a0Actions", top_svg)
        self.assertIn("LinkedIn:", mid_r_svg)
        self.assertIn("linkedin.com/in/võ-ngọc-thanh-761067324", mid_r_svg)
        self.assertIn("GitHub\u00a0Stats\u00a0(Last\u00a030\u00a0Days)", bot_svg)
        self.assertIn("Repos:", bot_svg)
        self.assertIn("Top\u00a0Languages", bot_svg)
        self.assertNotIn("Public\u00a0Repos:", bot_svg)
        self.assertNotIn("(30d)", bot_svg)

        # Verify Repos, PRs, and Lines of Code rows share the exact 58-char line grid
        tree = ET.fromstring(bot_svg)
        ns = {"svg": "http://www.w3.org/2000/svg"}
        info_texts = [
            "".join(el.itertext()).replace("\u00a0", " ")
            for el in tree.findall(".//svg:g[@class='mono info']/svg:text", ns)
        ]
        stat_rows = [row for row in info_texts if row.startswith((". Repos:", ". PRs:", ". Lines of Code:"))]
        self.assertEqual(len(stat_rows), 3)
        for row in stat_rows:
            self.assertEqual(len(row), bf.RIGHT_COLS, f"Row length mismatch: {row!r}")
        self.assertEqual(stat_rows[0].index("|"), stat_rows[1].index("|"))
        self.assertEqual(stat_rows[0].index("|"), stat_rows[2].index("("))

        # Verify Top 5 Languages are stacked vertically with energy bars and NO percentage text
        top_langs = stats["top_languages"][:5]
        self.assertEqual(len(top_langs), 5)
        lang_labels = [row for row in info_texts if any(row.startswith(f". {lg['name']}:") for lg in top_langs)]
        self.assertEqual(len(lang_labels), len(top_langs))
        for row in lang_labels:
            self.assertNotIn("%", row)

        bar_rects = tree.findall(".//svg:g[@class='mono info']/svg:rect", ns)
        # 2 rects (track + fill) per language
        self.assertEqual(len(bar_rects), 2 * len(top_langs))
        tracks = [bar_rects[i] for i in range(0, len(bar_rects), 2)]
        fills = [bar_rects[i + 1] for i in range(0, len(bar_rects), 2)]
        track_xs = {r.attrib["x"] for r in tracks}
        track_ws = {r.attrib["width"] for r in tracks}
        self.assertEqual(len(track_xs), 1)
        self.assertEqual(len(track_ws), 1)
        track_w = float(tracks[0].attrib["width"])
        for lg, fill_rect in zip(top_langs, fills):
            expected_w = max(4.0, track_w * float(lg["pct"]) / 100.0)
            self.assertAlmostEqual(float(fill_rect.attrib["width"]), expected_w, delta=0.2)

    def test_ignored_lockfiles_and_generated_assets(self) -> None:
        for ignored in (
            "package-lock.json",
            "frontend/pnpm-lock.yaml",
            "web/yarn.lock",
            "rust/Cargo.lock",
            "backend/go.sum",
            "static/app.min.js",
            "dist/bundle.js",
            "assets/fastfetch-top.svg",
            "assets/fastfetch-bottom.svg",
            "assets/github-stats.json",
            "assets/avatar-ascii.json",
        ):
            self.assertTrue(bf.is_ignored_file(ignored), f"Expected ignored: {ignored}")

        for code_file in (
            "src/Main.java",
            "cmd/server/main.go",
            "web/src/App.tsx",
            "scripts/build_fastfetch.py",
            "README.md",
        ):
            self.assertFalse(bf.is_ignored_file(code_file), f"Expected kept: {code_file}")

    def test_lines_formatting_handles_negative_zero_and_huge_values(self) -> None:
        avatar = json.loads((ROOT / "assets" / "avatar-ascii.json").read_text(encoding="utf-8"))
        for sample in (
            {"total_repos": 0, "commits_30d": 0, "prs_30d": 0, "issues_30d": 0, "lines_added_30d": 0, "lines_deleted_30d": 0},
            {"total_repos": 12, "commits_30d": 45, "prs_30d": 2, "issues_30d": 1, "lines_added_30d": 1200, "lines_deleted_30d": 3500},
            {"total_repos": 120, "commits_30d": 9876, "prs_30d": 543, "issues_30d": 321, "lines_added_30d": 123_456_789, "lines_deleted_30d": 23_456_789},
        ):
            slices = bf.render_svg_slices(avatar, sample)
            bot_svg = slices[bf.SLICE_BOTTOM]
            ET.fromstring(bot_svg)
            if sample["lines_added_30d"] < sample["lines_deleted_30d"]:
                self.assertIn("-2,300", bot_svg)
            if sample["lines_added_30d"] > 100_000_000:
                self.assertIn("100.0M", bot_svg)

    def test_refresh_deduplicates_skips_merges_filters_lockfiles_and_prunes_cache(self) -> None:
        now = datetime(2026, 12, 14, 15, 0, 0, tzinfo=timezone.utc)
        old_date = (now - timedelta(days=40)).isoformat()
        recent_date = (now - timedelta(days=2)).isoformat()

        previous = {
            "commit_cache": {
                "expired_oid": {"add": 999, "del": 999, "date": old_date, "repo": "ThanhMiLa/old"},
                "cached_oid": {"add": 50, "del": 10, "date": recent_date, "repo": "ThanhMiLa/reallive"},
            }
        }

        def fake_graphql(query: str, variables: dict, token: str) -> dict:
            if "contributionsCollection" in query:
                return {
                    "user": {
                        "id": "U_123",
                        "repositories": {"totalCount": 19},
                        "contributionsCollection": {
                            "totalCommitContributions": 12,
                            "totalPullRequestContributions": 2,
                            "totalIssueContributions": 5,
                            "commitContributionsByRepository": [
                                {
                                    "repository": {
                                        "nameWithOwner": "ThanhMiLa/reallive",
                                        "isPrivate": False,
                                        "defaultBranchRef": {"name": "main"},
                                    },
                                    "contributions": {"totalCount": 12},
                                }
                            ],
                            "pullRequestContributionsByRepository": [],
                            "issueContributionsByRepository": [],
                        },
                    },
                    "privatePrs": {"issueCount": 1},
                    "privateIssues": {"issueCount": 2},
                }
            if "isFork: false" in query:
                return {
                    "viewer": {
                        "repositories": {
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                            "nodes": [
                                {
                                    "nameWithOwner": "ThanhMiLa/reallive",
                                    "isPrivate": False,
                                    "languages": {"edges": [{"size": 5000, "node": {"name": "Java", "color": "#b07219"}}, {"size": 2000, "node": {"name": "Go", "color": "#00ADD8"}}]},
                                },
                                {
                                    "nameWithOwner": "ThanhMiLa/private-app",
                                    "isPrivate": True,
                                    "languages": {"edges": [{"size": 2000, "node": {"name": "TypeScript", "color": "#3178c6"}}, {"size": 600, "node": {"name": "Kotlin", "color": "#A97BFF"}}, {"size": 400, "node": {"name": "Python", "color": "#3572A5"}}]},
                                },
                                {
                                    "nameWithOwner": "ThanhMiLa/codelearning-frontend",
                                    "isPrivate": True,
                                    "languages": {"edges": [{"size": 999999, "node": {"name": "CSS", "color": "#563d7c"}}]},
                                },
                                {
                                    "nameWithOwner": "ThanhMiLa/source-fe-su26",
                                    "isPrivate": True,
                                    "languages": {"edges": [{"size": 999999, "node": {"name": "HTML", "color": "#e34c26"}}]},
                                },
                                {
                                    "nameWithOwner": "ThanhMiLa/smartflow_simulator",
                                    "isPrivate": True,
                                    "languages": {"edges": [{"size": 999999, "node": {"name": "Vue", "color": "#41b883"}}]},
                                },
                            ],
                        }
                    }
                }
            if "affiliations:" in query:
                return {
                    "viewer": {
                        "repositories": {
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                            "nodes": [
                                {
                                    "nameWithOwner": "ThanhMiLa/private-app",
                                    "isPrivate": True,
                                    "pushedAt": recent_date,
                                    "defaultBranchRef": {"name": "main"},
                                },
                                {
                                    "nameWithOwner": "ThanhMiLa/ancient-private",
                                    "isPrivate": True,
                                    "pushedAt": old_date,
                                    "defaultBranchRef": {"name": "main"},
                                },
                            ],
                        }
                    }
                }
            if "refPrefix:" in query:
                return {
                    "repository": {
                        "refs": {
                            "nodes": [
                                {
                                    "name": "main",
                                    "target": {
                                        "history": {
                                            "nodes": [
                                                {"oid": "priv_oid_1", "additions": 200, "deletions": 40, "committedDate": recent_date, "parents": {"totalCount": 1}},
                                                {"oid": "priv_oid_2", "additions": 80, "deletions": 10, "committedDate": recent_date, "parents": {"totalCount": 1}},
                                            ]
                                        }
                                    },
                                }
                            ]
                        }
                    }
                }
            return {
                "repository": {
                    "defaultBranchRef": {
                        "target": {
                            "history": {
                                "pageInfo": {"hasNextPage": False, "endCursor": None},
                                "nodes": [
                                    {"oid": "cached_oid", "additions": 999, "deletions": 999, "committedDate": recent_date, "parents": {"totalCount": 1}},
                                    {"oid": "cached_oid", "additions": 999, "deletions": 999, "committedDate": recent_date, "parents": {"totalCount": 1}},
                                    {"oid": "merge_oid", "additions": 5000, "deletions": 2000, "committedDate": recent_date, "parents": {"totalCount": 2}},
                                    {"oid": "small_oid", "additions": 120, "deletions": 30, "committedDate": recent_date, "parents": {"totalCount": 1}},
                                    {"oid": "big_oid", "additions": 2100, "deletions": 520, "committedDate": recent_date, "parents": {"totalCount": 1}},
                                ],
                            }
                        }
                    }
                }
            }

        def fake_api_request(url: str, *, payload=None, token=None) -> dict:
            self.assertIn("/commits/big_oid", url)
            return {
                "files": [
                    {"filename": "frontend/package-lock.json", "additions": 2000, "deletions": 500},
                    {"filename": "src/Service.java", "additions": 100, "deletions": 20},
                ]
            }

        with mock.patch.object(bf, "fetch_graphql", side_effect=fake_graphql), \
             mock.patch.object(bf, "api_request", side_effect=fake_api_request):
            updated = bf.refresh_github_stats(previous, token="test-token", now=now)

        self.assertEqual(updated["total_repos"], 19)
        self.assertEqual(updated["commits_30d"], 14)
        self.assertEqual(updated["prs_30d"], 3)
        self.assertEqual(updated["issues_30d"], 7)
        self.assertEqual(updated["lines_added_30d"], 550)
        self.assertEqual(updated["lines_deleted_30d"], 110)
        self.assertEqual(updated["lines_net_30d"], 440)
        self.assertNotIn("expired_oid", updated["commit_cache"])
        self.assertIn("big_oid", updated["commit_cache"])
        self.assertIn("priv_oid_1", updated["commit_cache"])
        self.assertEqual(updated["commit_cache"]["big_oid"]["add"], 100)
        self.assertEqual([lang["name"] for lang in updated["top_languages"]], ["Java", "Go", "TypeScript", "Kotlin", "Python"])
        self.assertEqual(updated["top_languages"][0]["pct"], 50.0)

    def test_failed_refresh_preserves_previous_snapshot_in_non_strict_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            avatar_cache = tmp_dir / "avatar.json"
            stats_cache = tmp_dir / "stats.json"
            readme = tmp_dir / "README.md"

            avatar_cache.write_text((ROOT / "assets" / "avatar-ascii.json").read_text(encoding="utf-8"), encoding="utf-8")
            prev = bf.default_stats_snapshot()
            prev.update({"total_repos": 19, "commits_30d": 111, "prs_30d": 4, "issues_30d": 7, "lines_added_30d": 800, "lines_deleted_30d": 200, "lines_net_30d": 600})
            stats_cache.write_text(json.dumps(prev), encoding="utf-8")

            with mock.patch.object(bf, "ASSETS", tmp_dir), \
                 mock.patch.object(bf, "AVATAR_CACHE", avatar_cache), \
                 mock.patch.object(bf, "STATS_CACHE", stats_cache), \
                 mock.patch.object(bf, "README_PATH", readme), \
                 mock.patch.object(bf, "refresh_github_stats", side_effect=RuntimeError("API down")):
                code = bf.main(["--refresh"])
                self.assertEqual(code, 0)
                bot_svg = (tmp_dir / bf.SLICE_BOTTOM).read_text(encoding="utf-8")
                self.assertIn("19", bot_svg)
                self.assertIn("111", bot_svg)

                strict_code = bf.main(["--refresh", "--strict"])
                self.assertEqual(strict_code, 1)

    def test_workflow_schedule_and_safety_guards(self) -> None:
        wf = (ROOT / ".github" / "workflows" / "update-activity.yml").read_text(encoding="utf-8")
        self.assertIn("cron: '0 */3 * * *'", wf)
        self.assertIn("workflow_dispatch:", wf)
        self.assertIn("[skip ci]", wf)
        self.assertIn("GH_PAT: ${{ secrets.GH_PAT }}", wf)
        self.assertIn("assets/fastfetch-*.svg", wf)
        self.assertIn("python scripts/build_fastfetch.py --refresh --strict", wf)
        self.assertIn("unittest discover -s .github/tests -v", wf)


if __name__ == "__main__":
    unittest.main()
