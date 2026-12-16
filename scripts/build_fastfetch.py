#!/usr/bin/env python3
"""Generate the black-and-white ASCII terminal profile SVG (assets/fastfetch.svg)
with auto-refreshing 30-day GitHub Stats.

Usage:
    # Rebuild assets/fastfetch.svg and README cache hash offline (no external deps):
    python3 scripts/build_fastfetch.py

    # Refresh live 30-day GitHub Stats from GitHub API and rebuild SVG + README:
    python3 scripts/build_fastfetch.py --refresh

    # Rebuild the monochrome ASCII portrait from Profile.jpeg (macOS: swift + ImageMagick):
    python3 scripts/build_fastfetch.py --rebuild-avatar
"""
from __future__ import annotations

import argparse
import bisect
import concurrent.futures
import json
import math
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
AVATAR_CACHE = ASSETS / "avatar-ascii.json"
STATS_CACHE = ASSETS / "github-stats.json"
README_PATH = ROOT / "README.md"
DEFAULT_PHOTO = ROOT / "Profile.jpeg"

LINKEDIN_URL = "https://www.linkedin.com/in/v%C3%B5-ng%E1%BB%8Dc-thanh-761067324/"
SLICE_TOP = "fastfetch-top.svg"
SLICE_LINKEDIN_LEFT = "fastfetch-linkedin-left.svg"
SLICE_LINKEDIN_RIGHT = "fastfetch-linkedin-right.svg"
SLICE_BOTTOM = "fastfetch-bottom.svg"
SLICE_FILES = (SLICE_TOP, SLICE_LINKEDIN_LEFT, SLICE_LINKEDIN_RIGHT, SLICE_BOTTOM)
SPLIT_LEFT_PCT = 42
SPLIT_RIGHT_PCT = 58

GITHUB_USER = "ThanhMiLa"
WINDOW_DAYS = 30
CACHE_RETENTION_DAYS = 35
LOCKFILE_INSPECT_THRESHOLD = 400
EXCLUDED_LANGUAGE_REPOSITORIES = frozenset({
    "thanhmila/codelearning-frontend",
    "thanhmila/source-fe-su26",
    "thanhmila/smartflow_simulator",
})

# Lockfiles and generated artifacts excluded from 30-day LOC stats
IGNORED_BASENAMES = frozenset({
    "package-lock.json",
    "npm-shrinkwrap.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "bun.lock",
    "bun.lockb",
    "cargo.lock",
    "go.sum",
    "poetry.lock",
    "pipfile.lock",
    "uv.lock",
    "composer.lock",
    "gemfile.lock",
    "podfile.lock",
    "gradle.lockfile",
    "flake.lock",
    "packages.lock.json",
    "fastfetch.svg",
    "fastfetch-top.svg",
    "fastfetch-linkedin-left.svg",
    "fastfetch-linkedin-right.svg",
    "fastfetch-bottom.svg",
    "avatar-ascii.json",
    "github-stats.json",
    "profile-data.json",
})
IGNORED_SUFFIXES = (
    ".min.js",
    ".min.css",
    ".bundle.js",
    ".map",
    ".lock",
    ".pb.go",
    ".generated.ts",
    ".generated.js",
)

# ---------------------------------------------------------------------------
# Right-column terminal profile specification (static sections).
# Edit any line below and run `python3 scripts/build_fastfetch.py` to update.
# ---------------------------------------------------------------------------
RIGHT_COLS = 58
SPLIT_LEFT_COLS = 31   # 31 + 3 (" | " or " ( ") + 24 = 58
SPLIT_RIGHT_COLS = 24

STATIC_SPEC: list[tuple[str, ...]] = [
    ("header", "thanhmila@ThanhMiLa"),
    ("kv", "Name", "Vo Ngoc Thanh (21)"),
    ("kv", "Role", "Software Engineer"),
    ("kv", "Education", "FPT University"),
    ("kv", "Location", "Da Nang, Vietnam"),
    ("blank",),
    ("section", "Tech Stack"),
    ("kv", "Languages", "Java, Go, TypeScript, Kotlin"),
    ("kv", "Framework & Library", "Spring Ecosystem"),
    ("kv", "Databases", "PostgreSQL, MongoDB, Redis, MySQL"),
    ("kv", "Messaging", "Apache Kafka, RabbitMQ"),
    ("kv", "DevOps & Tools", "Docker, VPS, Vercel, GitHub Actions"),
    ("blank",),
    ("section", "Contact"),
    ("kv", "Email", "vntvlogs@gmail.com"),
    ("kv", "LinkedIn", "linkedin.com/in/võ-ngọc-thanh-761067324"),
]

# GitHub Dark terminal card palette
BG_HEX = "#161b22"
BG_LUM = 22.0
BORDER_HEX = "#30363d"
TITLE_FG = "#c9d1d9"
DASH_FG = "#6e7681"
DOT_FG = "#484f58"
KEY_FG = "#ffa657"
VAL_FG = "#a5d6ff"
ADD_FG = "#3fb950"
DEL_FG = "#f85149"
PAREN_FG = "#8b949e"
LANG_TRACK_BG = "#21262d"
LANG_TRACK_BORDER = "#30363d"
LANG_COLOR_OVERRIDES = {
    "java": "#d28a32",  # Brighter amber than GitHub's #b07219 for dark terminal contrast
}

# Pure black-and-white grayscale ASCII portrait parameters (calibrated physical luminance + edge-aware)
AVATAR_COLS = 92
AVATAR_ROWS = 78
AVATAR_FS = 6.75
AVATAR_LH = 6.6
AVATAR_BG_LUM = 24.0
AVATAR_CHARSET = ".'`,-_~^!;:|=+*/\\()[]<>oxvcnruaes0OQ#%8@"
AVATAR_LEVELS = (46, 62, 78, 94, 112, 130, 148, 168, 188, 208, 226, 242, 255)

OVERVIEW_QUERY = """
query($login: String!, $from: DateTime!, $to: DateTime!, $privatePrQuery: String!, $privateIssueQuery: String!) {
  user(login: $login) {
    id
    repositories(ownerAffiliations: OWNER) {
      totalCount
    }
    contributionsCollection(from: $from, to: $to) {
      totalCommitContributions
      totalPullRequestContributions
      totalIssueContributions
      commitContributionsByRepository(maxRepositories: 100) {
        repository {
          nameWithOwner
          isPrivate
          defaultBranchRef {
            name
          }
        }
        contributions {
          totalCount
        }
      }
      pullRequestContributionsByRepository(maxRepositories: 100) {
        repository {
          isPrivate
        }
      }
      issueContributionsByRepository(maxRepositories: 100) {
        repository {
          isPrivate
        }
      }
    }
  }
  privatePrs: search(query: $privatePrQuery, type: ISSUE, first: 1) {
    issueCount
  }
  privateIssues: search(query: $privateIssueQuery, type: ISSUE, first: 1) {
    issueCount
  }
}
"""

OWNED_LANGUAGES_QUERY = """
query($cursor: String) {
  viewer {
    repositories(
      first: 100
      after: $cursor
      ownerAffiliations: OWNER
      isFork: false
    ) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        nameWithOwner
        isPrivate
        languages(first: 20, orderBy: {field: SIZE, direction: DESC}) {
          edges {
            size
            node {
              name
              color
            }
          }
        }
      }
    }
  }
}
"""

RECENT_REPOS_QUERY = """
query($cursor: String) {
  viewer {
    repositories(
      first: 100
      after: $cursor
      affiliations: [OWNER, COLLABORATOR, ORGANIZATION_MEMBER]
      orderBy: {field: PUSHED_AT, direction: DESC}
    ) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        nameWithOwner
        isPrivate
        pushedAt
        defaultBranchRef {
          name
        }
      }
    }
  }
}
"""

BRANCH_REFS_QUERY = """
query($owner: String!, $name: String!, $authorId: ID!, $since: GitTimestamp!, $until: GitTimestamp!) {
  repository(owner: $owner, name: $name) {
    refs(refPrefix: "refs/heads/", first: 25) {
      nodes {
        name
        target {
          ... on Commit {
            history(author: { id: $authorId }, since: $since, until: $until, first: 100) {
              nodes {
                oid
                additions
                deletions
                committedDate
                parents {
                  totalCount
                }
              }
            }
          }
        }
      }
    }
  }
}
"""

HISTORY_QUERY = """
query($owner: String!, $name: String!, $authorId: ID!, $since: GitTimestamp!, $until: GitTimestamp!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    defaultBranchRef {
      target {
        ... on Commit {
          history(author: { id: $authorId }, since: $since, until: $until, first: 100, after: $cursor) {
            pageInfo {
              hasNextPage
              endCursor
            }
            nodes {
              oid
              additions
              deletions
              committedDate
              parents {
                totalCount
              }
            }
          }
        }
      }
    }
  }
}
"""

SEGMENT_SWIFT = r"""
import Foundation
import Vision
import CoreImage
import AppKit

let args = CommandLine.arguments
let inputPath = args[1]
let maskOut = args[2]

guard let ciInput = CIImage(contentsOf: URL(fileURLWithPath: inputPath)) else {
    fputs("Failed to load input image\n", stderr)
    exit(1)
}
let request = VNGenerateForegroundInstanceMaskRequest()
let handler = VNImageRequestHandler(ciImage: ciInput, options: [:])
try handler.perform([request])
guard let result = request.results?.first else {
    fputs("No foreground mask detected\n", stderr)
    exit(1)
}
let maskBuf = try result.generateScaledMaskForImage(forInstances: result.allInstances, from: handler)
let maskCI = CIImage(cvPixelBuffer: maskBuf)
let ctx = CIContext()
guard let cg = ctx.createCGImage(maskCI, from: maskCI.extent),
      let data = NSBitmapImageRep(cgImage: cg).representation(using: .png, properties: [:]) else {
    exit(2)
}
try data.write(to: URL(fileURLWithPath: maskOut))
"""

GLYPHS_SWIFT = r"""
import Foundation
import CoreGraphics
import CoreText

let outPath = CommandLine.arguments[1]
let cellW = 6
let cellH = 10
let scale = 6
let W = cellW * scale
let H = cellH * scale
let colorSpace = CGColorSpaceCreateDeviceGray()
let bitmapInfo = CGImageAlphaInfo.none.rawValue

let fontSize = CGFloat(H) * (1.0 / 0.96)
let font = CTFontCreateWithName("Menlo-Bold" as CFString, fontSize, nil)
let ascent = CTFontGetAscent(font)
let descent = CTFontGetDescent(font)
let baselineY = (CGFloat(H) - (ascent - descent)) / 2.0 + descent * 0.35
var result: [String: [Double]] = [:]

for code in 32...126 {
    let ch = String(UnicodeScalar(code)!)
    guard let ctx = CGContext(data: nil, width: W, height: H, bitsPerComponent: 8, bytesPerRow: W, space: colorSpace, bitmapInfo: bitmapInfo) else { continue }
    ctx.setFillColor(gray: 0, alpha: 1)
    ctx.fill(CGRect(x: 0, y: 0, width: W, height: H))
    ctx.setAllowsAntialiasing(true)
    ctx.setShouldAntialias(true)
    ctx.setAllowsFontSmoothing(false)

    let attrs: [NSAttributedString.Key: Any] = [
        NSAttributedString.Key(rawValue: kCTFontAttributeName as String): font,
        NSAttributedString.Key(rawValue: kCTForegroundColorAttributeName as String): CGColor(gray: 1.0, alpha: 1.0),
    ]
    let line = CTLineCreateWithAttributedString(NSAttributedString(string: ch, attributes: attrs))
    let width = CTLineGetTypographicBounds(line, nil, nil, nil)
    ctx.textPosition = CGPoint(x: (CGFloat(W) - CGFloat(width)) / 2.0, y: baselineY)
    CTLineDraw(line, ctx)

    let ptr = ctx.data!.assumingMemoryBound(to: UInt8.self)
    var grid = [Double](repeating: 0, count: cellW * cellH)
    for cy in 0..<cellH {
        for cx in 0..<cellW {
            var sum = 0.0
            for sy in 0..<scale {
                let py = cy * scale + sy
                for sx in 0..<scale {
                    sum += Double(ptr[py * W + (cx * scale + sx)]) / 255.0
                }
            }
            grid[cy * cellW + cx] = sum / Double(scale * scale)
        }
    }
    result[ch] = grid
}

let jsonData = try JSONSerialization.data(withJSONObject: result, options: [])
try jsonData.write(to: URL(fileURLWithPath: outPath))
"""


def is_ignored_file(filename: str) -> bool:
    """Return True if filename is a lockfile or generated artifact excluded from LOC."""
    norm = filename.replace("\\", "/").lower()
    base = norm.rsplit("/", 1)[-1]
    if base in IGNORED_BASENAMES:
        return True
    if any(norm.endswith(suffix) for suffix in IGNORED_SUFFIXES):
        return True
    if "/dist/" in f"/{norm}" or "/build/" in f"/{norm}" or "/vendor/" in f"/{norm}":
        return True
    return False


def api_request(url: str, *, payload: dict | None = None, token: str | None = None) -> dict:
    headers = {
        "User-Agent": "ThanhMiLa-Profile",
        "Accept": "application/vnd.github+json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_graphql(query: str, variables: dict, token: str) -> dict:
    result = api_request(
        "https://api.github.com/graphql",
        payload={"query": query, "variables": variables},
        token=token,
    )
    if result.get("errors"):
        raise RuntimeError(f"GitHub GraphQL error: {result['errors']}")
    return result["data"]


def filter_commit_loc(
    repo_full: str,
    oid: str,
    raw_add: int,
    raw_del: int,
    token: str,
) -> tuple[int, int]:
    """Exclude lockfile/generated file changes for large commits while preserving exact totals."""
    if raw_add + raw_del <= LOCKFILE_INSPECT_THRESHOLD:
        return raw_add, raw_del
    try:
        detail = api_request(f"https://api.github.com/repos/{repo_full}/commits/{oid}", token=token)
    except (urllib.error.URLError, TimeoutError, ValueError):
        return raw_add, raw_del

    ignored_add = 0
    ignored_del = 0
    for fobj in detail.get("files") or []:
        if is_ignored_file(fobj.get("filename", "")):
            ignored_add += int(fobj.get("additions", 0))
            ignored_del += int(fobj.get("deletions", 0))
    return max(0, raw_add - ignored_add), max(0, raw_del - ignored_del)


def default_stats_snapshot() -> dict:
    return {
        "total_repos": 0,
        "commits_30d": 0,
        "prs_30d": 0,
        "issues_30d": 0,
        "lines_added_30d": 0,
        "lines_deleted_30d": 0,
        "lines_net_30d": 0,
        "active_repositories_30d": 0,
        "top_languages": [],
        "includes_private": True,
        "window_days": WINDOW_DAYS,
        "from": None,
        "to": None,
        "updated_at": None,
        "commit_cache": {},
    }


def load_stats_snapshot(path: Path | None = None) -> dict:
    target = path or STATS_CACHE
    if not target.exists():
        return default_stats_snapshot()
    data = json.loads(target.read_text(encoding="utf-8"))
    base = default_stats_snapshot()
    base.update(data)
    if not isinstance(base.get("commit_cache"), dict):
        base["commit_cache"] = {}
    return base


def prune_commit_cache(cache: dict, cutoff_dt: datetime) -> dict:
    pruned = {}
    for oid, entry in cache.items():
        stamp = entry.get("date")
        if not stamp:
            continue
        try:
            dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if dt >= cutoff_dt:
            pruned[oid] = entry
    return pruned


def fetch_top_languages(token: str, limit: int = 5) -> list[dict]:
    """Aggregate language bytes across all non-fork public and private owned repositories."""
    totals: dict[str, int] = {}
    colors: dict[str, str | None] = {}
    cursor: str | None = None
    while True:
        data = fetch_graphql(OWNED_LANGUAGES_QUERY, {"cursor": cursor}, token)
        conn = (data.get("viewer") or {}).get("repositories") or {}
        for repo in conn.get("nodes") or []:
            full_name = (repo.get("nameWithOwner") or "").lower()
            if full_name in EXCLUDED_LANGUAGE_REPOSITORIES:
                continue
            edges = (repo.get("languages") or {}).get("edges") or []
            for edge in edges:
                size = int(edge.get("size", 0))
                node = edge.get("node") or {}
                name = node.get("name")
                if not name or size <= 0:
                    continue
                totals[name] = totals.get(name, 0) + size
                if name not in colors and node.get("color"):
                    colors[name] = node["color"]
        page_info = conn.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            break
        cursor = page_info.get("endCursor")

    grand_total = sum(totals.values())
    if grand_total <= 0:
        return []
    ranked = sorted(totals.items(), key=lambda item: (-item[1], item[0].lower()))[:limit]
    return [
        {
            "name": name,
            "bytes": byte_count,
            "pct": round(byte_count * 100.0 / grand_total, 2),
            "color": colors.get(name),
        }
        for name, byte_count in ranked
    ]


def fetch_recent_viewer_repos(since_dt: datetime, token: str) -> list[dict]:
    """List viewer-accessible repos (public + private, owned/collab/org) pushed within window."""
    repos: list[dict] = []
    cursor: str | None = None
    while True:
        data = fetch_graphql(RECENT_REPOS_QUERY, {"cursor": cursor}, token)
        conn = (data.get("viewer") or {}).get("repositories") or {}
        nodes = conn.get("nodes") or []
        reached_older = False
        for repo in nodes:
            pushed_at = repo.get("pushedAt")
            if not pushed_at:
                continue
            pushed_dt = datetime.fromisoformat(pushed_at.replace("Z", "+00:00"))
            if pushed_dt.tzinfo is None:
                pushed_dt = pushed_dt.replace(tzinfo=timezone.utc)
            if pushed_dt < since_dt:
                reached_older = True
                break
            repos.append(repo)
        page_info = conn.get("pageInfo") or {}
        if reached_older or not page_info.get("hasNextPage"):
            break
        cursor = page_info.get("endCursor")
    return repos


def refresh_github_stats(
    previous: dict,
    *,
    token: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Fetch live 30-day GitHub stats (public + private repos) via GraphQL + commit cache."""
    auth_token = token or os.environ.get("GH_PAT") or os.environ.get("GITHUB_TOKEN")
    if not auth_token:
        raise RuntimeError("Missing GH_PAT or GITHUB_TOKEN for GitHub GraphQL refresh.")

    now_dt = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    since_dt = now_dt - timedelta(days=WINDOW_DAYS)
    prune_dt = now_dt - timedelta(days=CACHE_RETENTION_DAYS)
    since_search = since_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    overview = fetch_graphql(
        OVERVIEW_QUERY,
        {
            "login": GITHUB_USER,
            "from": since_dt.isoformat(),
            "to": now_dt.isoformat(),
            "privatePrQuery": f"author:{GITHUB_USER} is:pr is:private created:>={since_search}",
            "privateIssueQuery": f"author:{GITHUB_USER} is:issue is:private created:>={since_search}",
        },
        auth_token,
    )
    user = overview.get("user")
    if not user:
        raise RuntimeError(f"GitHub user {GITHUB_USER!r} was not found.")

    user_id = user["id"]
    total_repos = int(user["repositories"]["totalCount"])
    cc = user["contributionsCollection"]
    commits_30d = int(cc["totalCommitContributions"])
    prs_30d = int(cc["totalPullRequestContributions"])
    issues_30d = int(cc["totalIssueContributions"])

    # If GitHub's contributionsCollection excludes private PRs/Issues, add them via search
    cc_has_private_prs = any(
        (entry.get("repository") or {}).get("isPrivate")
        for entry in (cc.get("pullRequestContributionsByRepository") or [])
    )
    if not cc_has_private_prs:
        prs_30d += int((overview.get("privatePrs") or {}).get("issueCount", 0))

    cc_has_private_issues = any(
        (entry.get("repository") or {}).get("isPrivate")
        for entry in (cc.get("issueContributionsByRepository") or [])
    )
    if not cc_has_private_issues:
        issues_30d += int((overview.get("privateIssues") or {}).get("issueCount", 0))

    # Build deduplicated union of active repos from contributionsCollection + viewer recent repos
    cc_repo_names: set[str] = set()
    active_repos: dict[str, dict] = {}
    for entry in cc.get("commitContributionsByRepository") or []:
        repo = entry.get("repository") or {}
        full_name = repo.get("nameWithOwner")
        if full_name and "/" in full_name and repo.get("defaultBranchRef"):
            key = full_name.lower()
            cc_repo_names.add(key)
            active_repos[key] = repo

    for repo in fetch_recent_viewer_repos(since_dt, auth_token):
        full_name = repo.get("nameWithOwner")
        if full_name and "/" in full_name and repo.get("defaultBranchRef"):
            key = full_name.lower()
            if key not in active_repos:
                active_repos[key] = repo

    commit_cache: dict = dict(previous.get("commit_cache") or {})
    seen_oids: set[str] = set()
    window_commits: list[tuple[str, str, int, int, str]] = []
    extra_private_commits = 0

    for key, repo in active_repos.items():
        full_name = repo["nameWithOwner"]
        owner, name = full_name.split("/", 1)
        is_private = bool(repo.get("isPrivate"))
        is_uncounted_private = is_private and (key not in cc_repo_names)

        if is_private:
            # Scan all active branches on private repos (catches feature-branch work too)
            branch_data = fetch_graphql(
                BRANCH_REFS_QUERY,
                {
                    "owner": owner,
                    "name": name,
                    "authorId": user_id,
                    "since": since_dt.isoformat(),
                    "until": now_dt.isoformat(),
                },
                auth_token,
            )
            refs = ((branch_data.get("repository") or {}).get("refs") or {}).get("nodes") or []
            private_repo_all_oids: set[str] = set()
            for ref in refs:
                target = ref.get("target") or {}
                for node in (target.get("history") or {}).get("nodes") or []:
                    oid = node["oid"]
                    private_repo_all_oids.add(oid)
                    if oid in seen_oids:
                        continue
                    if (node.get("parents") or {}).get("totalCount", 1) > 1:
                        continue
                    seen_oids.add(oid)
                    window_commits.append((
                        full_name,
                        oid,
                        int(node.get("additions", 0)),
                        int(node.get("deletions", 0)),
                        node.get("committedDate", now_dt.isoformat()),
                    ))
            if is_uncounted_private:
                extra_private_commits += len(private_repo_all_oids)
        else:
            cursor: str | None = None
            while True:
                hist_data = fetch_graphql(
                    HISTORY_QUERY,
                    {
                        "owner": owner,
                        "name": name,
                        "authorId": user_id,
                        "since": since_dt.isoformat(),
                        "until": now_dt.isoformat(),
                        "cursor": cursor,
                    },
                    auth_token,
                )
                branch_ref = (hist_data.get("repository") or {}).get("defaultBranchRef")
                if not branch_ref or not branch_ref.get("target"):
                    break
                history = branch_ref["target"]["history"]
                for node in history.get("nodes") or []:
                    oid = node["oid"]
                    if oid in seen_oids:
                        continue
                    if (node.get("parents") or {}).get("totalCount", 1) > 1:
                        continue  # Exclude merge commits to prevent double counting
                    seen_oids.add(oid)
                    window_commits.append((
                        full_name,
                        oid,
                        int(node.get("additions", 0)),
                        int(node.get("deletions", 0)),
                        node.get("committedDate", now_dt.isoformat()),
                    ))

                page_info = history.get("pageInfo") or {}
                if not page_info.get("hasNextPage"):
                    break
                cursor = page_info.get("endCursor")

    commits_30d += extra_private_commits

    # Fetch REST file lists concurrently only for uncached large commits (> threshold)
    to_inspect = [
        (full_name, oid, raw_add, raw_del, cdate)
        for full_name, oid, raw_add, raw_del, cdate in window_commits
        if oid not in commit_cache and (raw_add + raw_del) > LOCKFILE_INSPECT_THRESHOLD
    ]
    if to_inspect:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            futures = {
                pool.submit(filter_commit_loc, full_name, oid, raw_add, raw_del, auth_token): (full_name, oid, cdate)
                for full_name, oid, raw_add, raw_del, cdate in to_inspect
            }
            for fut in concurrent.futures.as_completed(futures):
                full_name, oid, cdate = futures[fut]
                c_add, c_del = fut.result()
                commit_cache[oid] = {"add": c_add, "del": c_del, "date": cdate, "repo": full_name}

    lines_added = 0
    lines_deleted = 0
    for full_name, oid, raw_add, raw_del, cdate in window_commits:
        cached = commit_cache.get(oid)
        if isinstance(cached, dict) and "add" in cached and "del" in cached:
            c_add, c_del = int(cached["add"]), int(cached["del"])
        else:
            c_add, c_del = raw_add, raw_del
            commit_cache[oid] = {"add": c_add, "del": c_del, "date": cdate, "repo": full_name}
        lines_added += c_add
        lines_deleted += c_del

    commit_cache = prune_commit_cache(commit_cache, prune_dt)
    top_languages = fetch_top_languages(auth_token, limit=5)

    return {
        "total_repos": total_repos,
        "commits_30d": commits_30d,
        "prs_30d": prs_30d,
        "issues_30d": issues_30d,
        "lines_added_30d": lines_added,
        "lines_deleted_30d": lines_deleted,
        "lines_net_30d": lines_added - lines_deleted,
        "active_repositories_30d": len(active_repos),
        "top_languages": top_languages,
        "includes_private": True,
        "window_days": WINDOW_DAYS,
        "from": since_dt.isoformat(),
        "to": now_dt.isoformat(),
        "updated_at": now_dt.isoformat(),
        "commit_cache": commit_cache,
    }


def format_int(value: int) -> str:
    return f"{int(value):,}"


def format_compact(value: int) -> str:
    sign = "-" if value < 0 else ""
    n = abs(int(value))
    if n >= 1_000_000:
        return f"{sign}{n / 1_000_000:.1f}M"
    if n >= 10_000:
        return f"{sign}{n / 1_000:.1f}k"
    return f"{sign}{n:,}"


def exact_crop_for_box(
    img_w: int,
    img_h: int,
    target_ratio: float,
    *,
    center_x: int,
    top_y: int,
    bottom_y: int,
) -> tuple[int, int, int, int]:
    """Compute an exact aspect-ratio crop (x, y, w, h) so the portrait has zero distortion."""
    h = bottom_y - top_y
    w = int(round(h * target_ratio))
    if w > img_w:
        w = img_w
        h = int(round(w / target_ratio))
    x = max(0, min(img_w - w, int(round(center_x - w / 2))))
    y = max(0, min(img_h - h, top_y))
    return (x, y, w, h)


def _cell_features(patch: list[float], cw: int, ch: int, se: float, sm: float) -> list[float]:
    """Build combined [subpixel, grad_x, grad_y, weighted_mean] feature vector for a cw x ch cell."""
    feat = list(patch)
    for y in range(ch):
        row_off = y * cw
        for x in range(cw - 1):
            feat.append(se * (patch[row_off + x + 1] - patch[row_off + x]))
    for y in range(ch - 1):
        row_off = y * cw
        next_off = (y + 1) * cw
        for x in range(cw):
            feat.append(se * (patch[next_off + x] - patch[row_off + x]))
    feat.append(sm * (sum(patch) / len(patch)))
    return feat


def build_avatar_data(photo_path: Path) -> dict:
    """Segment the portrait and solve calibrated physical-luminance + edge-aware B&W ASCII rows."""
    cw, ch = 6, 10
    cols, rows = AVATAR_COLS, AVATAR_ROWS
    w_px, h_px = cols * cw, rows * ch
    bg = AVATAR_BG_LUM

    dims = subprocess.check_output(["magick", "identify", "-format", "%w %h", str(photo_path)]).decode().split()
    img_w, img_h = int(dims[0]), int(dims[1])
    target_ratio = (cols * (AVATAR_FS * 0.602)) / (rows * AVATAR_LH)
    crop = exact_crop_for_box(img_w, img_h, target_ratio, center_x=img_w // 2, top_y=92, bottom_y=910)
    cx, cy, crop_w, crop_h = crop
    geom = f"{crop_w}x{crop_h}+{cx}+{cy}"
    sharpen = "0x1.3+1.35+0.01"

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        seg_script = tmp_dir / "segment.swift"
        glyph_script = tmp_dir / "glyphs.swift"
        mask_path = tmp_dir / "mask.png"
        glyphs_path = tmp_dir / "glyphs.json"

        seg_script.write_text(SEGMENT_SWIFT)
        glyph_script.write_text(GLYPHS_SWIFT)

        subprocess.run(["swift", str(seg_script), str(photo_path), str(mask_path)], check=True)
        subprocess.run(["swift", str(glyph_script), str(glyphs_path)], check=True)
        glyphs_dict = json.loads(glyphs_path.read_text())

        gray_raw = subprocess.check_output([
            "magick", str(photo_path), "-crop", geom, "+repage", "-colorspace", "Gray",
            "-unsharp", sharpen,
            "-filter", "Lanczos", "-resize", f"{w_px}x{h_px}!", "-depth", "8", "gray:-",
        ])
        clahe_raw = subprocess.check_output([
            "magick", str(photo_path), "-crop", geom, "+repage", "-colorspace", "Gray",
            "-clahe", "14x14%+128+2.2", "-unsharp", sharpen,
            "-filter", "Lanczos", "-resize", f"{w_px}x{h_px}!", "-depth", "8", "gray:-",
        ])
        mask_raw = subprocess.check_output([
            "magick", str(mask_path), "-crop", geom, "+repage",
            "-filter", "Lanczos", "-resize", f"{w_px}x{h_px}!", "-depth", "8", "gray:-",
        ])

    chars = [c for c in AVATAR_CHARSET if c in glyphs_dict and c != " "]
    max_cov = max(sum(glyphs_dict[c]) / (cw * ch) for c in chars)
    max_delta = max_cov * (255.0 - bg) * 1.32

    target = [bg] * (w_px * h_px)
    mask_arr = [0.0] * (w_px * h_px)
    for y in range(h_px):
        yy = cy + (y / max(1, h_px - 1)) * crop_h
        gl_y = math.exp(-0.5 * ((yy - 280.0) / 42.0) ** 4)
        fc_y = math.exp(-0.5 * ((yy - 285.0) / 135.0) ** 4)
        for x in range(w_px):
            xx = cx + (x / max(1, w_px - 1)) * crop_w
            in_gl = gl_y * math.exp(-0.5 * ((xx - 378.0) / 98.0) ** 4)
            in_fc = fc_y * math.exp(-0.5 * ((xx - 375.0) / 110.0) ** 4)

            idx = y * w_px + x
            alpha = mask_raw[idx] / 255.0
            mask_arr[idx] = alpha
            if alpha < 0.01:
                continue

            g0 = gray_raw[idx] / 255.0
            g1 = clahe_raw[idx] / 255.0
            dark_reg = max(0.0, min(1.0, 1.0 - g0 / 0.30)) * (1.0 - in_gl)
            cw_mix = min(0.80, 0.46 * in_fc + 0.28 * dark_reg)
            tone = g0 * (1.0 - cw_mix) + g1 * cw_mix
            tone = max(0.0, min(1.0, tone)) ** 0.92

            lift = 0.10 * (1.0 - in_gl * 0.95) * (max(0.0, min(1.0, 1.0 - g0 / 0.28)) ** 1.2)
            tone = max(0.0, min(1.0, tone + lift))

            dark_frame = in_gl * max(0.0, min(1.0, 1.0 - g0 / 0.32))
            tone *= 1.0 - 0.85 * dark_frame

            fg_lum = bg + tone * max_delta
            target[idx] = alpha * fg_lum + (1.0 - alpha) * bg

    edge_weight = 1.6
    mean_weight = 2.2
    se = math.sqrt(edge_weight)
    sm = math.sqrt(mean_weight * (cw * ch))

    glyph_feats: list[tuple[str, list[float], float]] = []
    for char in chars:
        gf = _cell_features(glyphs_dict[char], cw, ch, se, sm)
        gg = sum(v * v for v in gf)
        if gg > 1e-6:
            glyph_feats.append((char, gf, gg))

    lv_deltas = [float(lv) - bg for lv in AVATAR_LEVELS]
    n_lv = len(lv_deltas)
    n_sub = cw * ch
    encoded_rows: list[dict] = []

    for row in range(rows):
        y0 = row * ch
        row_cells: list[tuple[str, str | None]] = []
        for col in range(cols):
            x0 = col * cw
            patch: list[float] = []
            alpha_sum = 0.0
            for sy in range(ch):
                base = (y0 + sy) * w_px + x0
                for sx in range(cw):
                    idx = base + sx
                    patch.append(target[idx] - bg)
                    alpha_sum += mask_arr[idx]
            if alpha_sum / n_sub < 0.14:
                row_cells.append((" ", None))
                continue

            tf = _cell_features(patch, cw, ch, se, sm)
            tt = sum(v * v for v in tf)
            best_loss = tt  # space loss = TT
            best_char = " "
            best_hex: str | None = None

            for char, gf, gg in glyph_feats:
                gt = sum(a * b for a, b in zip(tf, gf))
                if gt <= 0.0:
                    continue
                opt_dl = gt / gg
                pos = bisect.bisect_left(lv_deltas, opt_dl)
                cand_indices = ()
                if pos == 0:
                    cand_indices = (0,)
                elif pos >= n_lv:
                    cand_indices = (n_lv - 1,)
                else:
                    cand_indices = (pos - 1, pos)
                for li in cand_indices:
                    dl = lv_deltas[li]
                    loss = tt - 2.0 * dl * gt + (dl * dl) * gg
                    if loss < best_loss:
                        best_loss = loss
                        best_char = char
                        v_int = AVATAR_LEVELS[li]
                        best_hex = f"#{v_int:02x}{v_int:02x}{v_int:02x}"

            row_cells.append((best_char, best_hex))

        non_space = [c for c, (ch_val, _) in enumerate(row_cells) if ch_val != " "]
        if not non_space:
            encoded_rows.append({"start": 0, "runs": []})
            continue

        start_c, end_c = non_space[0], non_space[-1]
        runs: list[list[str | None]] = []
        cur_color: str | None = None
        buf: list[str] = []
        for c in range(start_c, end_c + 1):
            ch_val, hex_c = row_cells[c]
            if ch_val == " ":
                buf.append(" ")
            elif hex_c == cur_color:
                buf.append(ch_val)
            else:
                if buf:
                    runs.append([cur_color, "".join(buf)])
                cur_color = hex_c
                buf = [ch_val]
        if buf:
            runs.append([cur_color, "".join(buf)])
        encoded_rows.append({"start": start_c, "runs": runs})

    return {"cols": cols, "rows": rows, "lines": encoded_rows}


def _nbsp(text: str) -> str:
    return escape(text).replace(" ", "\u00a0")


def _build_split_half(key: str, val: str, total_cols: int, *, leading_dot: bool) -> str:
    prefix_len = 2 if leading_dot else 0
    used = prefix_len + len(key) + 1 + 1 + 1 + len(val)  # "[. ]Key: <dots> Val"
    dots_n = max(1, total_cols - used)
    dots = "." * dots_n
    lead = '<tspan class="dot">.\u00a0</tspan>' if leading_dot else ""
    return (
        f'{lead}<tspan class="key">{_nbsp(key)}:</tspan>'
        f'<tspan class="dot">\u00a0{dots}\u00a0</tspan>'
        f'<tspan class="val">{_nbsp(val)}</tspan>'
    )


def _build_lines_row(add_n: int, del_n: int, right_x: float, y: float, info_w: float) -> str:
    net = add_n - del_n
    key = "Lines of Code"
    net_s, add_s, del_s = format_int(net), f"{format_int(add_n)}++", f"{format_int(del_n)}--"

    # Left half: ". Lines of Code: ... <net>" right-aligned to SPLIT_LEFT_COLS (same column as Repos/PRs!)
    left_fixed = 2 + len(key) + 1 + 1 + 1  # ". " + key + ":" + " " + " "
    # Right half after " ( ": "<add++>,<gap><del--> )" aligned to SPLIT_RIGHT_COLS
    right_min = len(add_s) + 1 + 1 + len(del_s) + 2
    if (SPLIT_LEFT_COLS - left_fixed - len(net_s) < 1) or (right_min > SPLIT_RIGHT_COLS):
        net_s = format_compact(net)
        add_s = f"{format_compact(add_n)}++"
        del_s = f"{format_compact(del_n)}--"

    left_dots = "." * max(1, SPLIT_LEFT_COLS - left_fixed - len(net_s))
    gap_spaces = "\u00a0" * max(1, SPLIT_RIGHT_COLS - len(add_s) - 1 - len(del_s) - 2)

    return (
        f'<text x="{right_x:.1f}" y="{y:.1f}" textLength="{info_w:.1f}" lengthAdjust="spacing">'
        f'<tspan class="dot">.\u00a0</tspan>'
        f'<tspan class="key">{_nbsp(key)}:</tspan>'
        f'<tspan class="dot">\u00a0{left_dots}\u00a0</tspan>'
        f'<tspan class="val">{_nbsp(net_s)}</tspan>'
        f'<tspan class="paren">\u00a0(\u00a0</tspan>'
        f'<tspan class="add">{_nbsp(add_s)}</tspan>'
        f'<tspan class="paren">,{gap_spaces}</tspan>'
        f'<tspan class="del">{_nbsp(del_s)}</tspan>'
        f'<tspan class="paren">\u00a0)</tspan>'
        "</text>"
    )


def _build_lang_bar_row(
    name: str,
    pct: float,
    color: str | None,
    prefix_cols: int,
    right_x: float,
    y: float,
    info_cw: float,
    info_w: float,
) -> str:
    """Render `. <Lang>: ....` followed by a proportional energy bar parsed from pct."""
    dots_n = max(1, prefix_cols - (2 + len(name) + 2 + 1))
    dots = "." * dots_n
    prefix_w = (prefix_cols - 1) * info_cw
    bar_x = right_x + prefix_cols * info_cw
    bar_w = info_w - prefix_cols * info_cw
    bar_y = y - 10.2
    bar_h = 10.5

    raw_color = (color or VAL_FG).strip()
    fill_color = LANG_COLOR_OVERRIDES.get(name.lower(), raw_color)
    clamped_pct = max(0.0, min(100.0, float(pct)))
    fill_w = max(4.0, bar_w * clamped_pct / 100.0) if clamped_pct > 0.0 else 0.0

    fill_rect = (
        f'<rect x="{bar_x:.1f}" y="{bar_y:.1f}" width="{min(bar_w, fill_w):.1f}" '
        f'height="{bar_h:.1f}" rx="3" fill="{escape(fill_color)}"/>'
        if fill_w > 0.0
        else ""
    )
    return (
        f'<text x="{right_x:.1f}" y="{y:.1f}" textLength="{prefix_w:.1f}" lengthAdjust="spacing">'
        f'<tspan class="dot">.\u00a0</tspan>'
        f'<tspan class="key">{_nbsp(name)}:</tspan>'
        f'<tspan class="dot">\u00a0{dots}</tspan>'
        "</text>"
        f'<rect x="{bar_x:.1f}" y="{bar_y:.1f}" width="{bar_w:.1f}" height="{bar_h:.1f}" '
        f'rx="3" fill="{LANG_TRACK_BG}" stroke="{LANG_TRACK_BORDER}" stroke-width="1"/>'
        f"{fill_rect}"
    )


def build_right_spec(stats: dict) -> list[tuple]:
    repos_count = stats.get("total_repos", stats.get("public_repos", 0))
    spec: list[tuple] = [
        *STATIC_SPEC,
        ("blank",),
        ("section", "GitHub Stats (Last 30 Days)"),
        (
            "split",
            "Repos",
            format_int(repos_count),
            "Commits",
            format_int(stats.get("commits_30d", 0)),
        ),
        (
            "split",
            "PRs",
            format_int(stats.get("prs_30d", 0)),
            "Issues",
            format_int(stats.get("issues_30d", 0)),
        ),
        (
            "lines",
            int(stats.get("lines_added_30d", 0)),
            int(stats.get("lines_deleted_30d", 0)),
        ),
    ]
    top_langs = (stats.get("top_languages") or [])[:5]
    if top_langs:
        prefix_cols = max(17, max(len(lang["name"]) for lang in top_langs) + 7)
        spec.append(("blank",))
        spec.append(("section", "Top Languages"))
        for lang in top_langs:
            spec.append((
                "langbar",
                lang["name"],
                float(lang["pct"]),
                lang.get("color"),
                prefix_cols,
            ))
    return spec


def render_svg_slices(avatar_data: dict, stats: dict) -> dict[str, str]:
    """Render the card as 4 seamless viewBox-cropped SVG slices so the LinkedIn row is clickable."""
    right_spec = build_right_spec(stats)
    av_cw = AVATAR_FS * 0.602
    av_w = avatar_data["cols"] * av_cw
    av_h = avatar_data["rows"] * AVATAR_LH

    info_fs = 14.5
    info_lh = 19.2
    info_cw = info_fs * 0.602
    info_w = RIGHT_COLS * info_cw
    info_h = (len(right_spec) - 1) * info_lh

    # Use width=950 so 42% (399px) and 58% (551px) are exact integers in the empty gutter
    width = 950
    split_x = width * SPLIT_LEFT_PCT // 100  # 399px (avatar ends at ~386px, info starts at 415px)
    left_x = 20.0
    right_x = 415.0
    content_h = max(av_h, info_h)
    height = int(round(content_h + 52.0))

    av_top = (height - av_h) / 2.0
    info_top = (height - info_h) / 2.0 + 4.0

    # Locate LinkedIn row baseline to define exact horizontal slice boundaries [y1, y2]
    linkedin_idx = next(
        idx for idx, item in enumerate(right_spec) if item[0] == "kv" and item[1] == "LinkedIn"
    )
    linkedin_y = info_top + linkedin_idx * info_lh
    slice_y1 = int(round(linkedin_y - 14.0))
    slice_y2 = int(round(linkedin_y + 24.0))

    # Build individual positioned avatar rows and right-column rows so each slice only embeds visible elements
    avatar_elems: list[tuple[float, str]] = []
    for row_idx, row_obj in enumerate(avatar_data["lines"]):
        runs = row_obj["runs"]
        if not runs:
            continue
        start_c = row_obj["start"]
        run_len = sum(len(text) for _, text in runs)
        x = left_x + start_c * av_cw
        y = av_top + (row_idx + 1) * AVATAR_LH
        spans = []
        for color, text in runs:
            safe = escape(text.replace(" ", "\u00a0"))
            if color:
                spans.append(f'<tspan fill="{color}">{safe}</tspan>')
            else:
                spans.append(safe)
        tl = f' textLength="{run_len * av_cw:.1f}" lengthAdjust="spacing"' if run_len > 1 else ""
        avatar_elems.append((y, f'<text x="{x:.1f}" y="{y:.1f}"{tl}>{"".join(spans)}</text>'))

    info_elems: list[tuple[float, str]] = []
    for idx, item in enumerate(right_spec):
        y = info_top + idx * info_lh
        kind = item[0]
        if kind == "blank":
            continue
        if kind == "blank_dot":
            info_elems.append((y, f'<text x="{right_x:.1f}" y="{y:.1f}" class="dot">.</text>'))
        elif kind == "header":
            title = item[1]
            dashes = "-" * max(3, RIGHT_COLS - len(title) - 1)
            info_elems.append((
                y,
                f'<text x="{right_x:.1f}" y="{y:.1f}" textLength="{info_w:.1f}" lengthAdjust="spacing">'
                f'<tspan class="title">{_nbsp(title)}</tspan>'
                f'<tspan class="dash">\u00a0{dashes}</tspan>'
                "</text>",
            ))
        elif kind == "section":
            prefix = f"- {item[1]} "
            dashes = "-" * max(3, RIGHT_COLS - len(prefix))
            info_elems.append((
                y,
                f'<text x="{right_x:.1f}" y="{y:.1f}" textLength="{info_w:.1f}" lengthAdjust="spacing">'
                f'<tspan class="title">{_nbsp(prefix)}</tspan>'
                f'<tspan class="dash">{dashes}</tspan>'
                "</text>",
            ))
        elif kind == "kv":
            key, val = item[1], item[2]
            used = 2 + len(key) + 2 + 1 + len(val)
            dots = "." * max(2, RIGHT_COLS - used)
            info_elems.append((
                y,
                f'<text x="{right_x:.1f}" y="{y:.1f}" textLength="{info_w:.1f}" lengthAdjust="spacing">'
                f'<tspan class="dot">.\u00a0</tspan>'
                f'<tspan class="key">{_nbsp(key)}:</tspan>'
                f'<tspan class="dot">\u00a0{dots}\u00a0</tspan>'
                f'<tspan class="val">{_nbsp(val)}</tspan>'
                "</text>",
            ))
        elif kind == "split":
            lk, lv, rk, rv = item[1], item[2], item[3], item[4]
            left_markup = _build_split_half(lk, lv, SPLIT_LEFT_COLS, leading_dot=True)
            right_markup = _build_split_half(rk, rv, SPLIT_RIGHT_COLS, leading_dot=False)
            info_elems.append((
                y,
                f'<text x="{right_x:.1f}" y="{y:.1f}" textLength="{info_w:.1f}" lengthAdjust="spacing">'
                f"{left_markup}"
                f'<tspan class="dash">\u00a0|\u00a0</tspan>'
                f"{right_markup}"
                "</text>",
            ))
        elif kind == "lines":
            info_elems.append((y, _build_lines_row(item[1], item[2], right_x, y, info_w)))
        elif kind == "langbar":
            info_elems.append((
                y,
                _build_lang_bar_row(item[1], item[2], item[3], item[4], right_x, y, info_cw, info_w),
            ))

    style_block = "\n".join([
        "<style>",
        '  .mono { font-family: "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace; }',
        f'  .avatar {{ font-family: Menlo, SFMono-Regular, ui-monospace, Consolas, "Liberation Mono", monospace; font-size: {AVATAR_FS:g}px; font-weight: 700; }}',
        f"  .info {{ font-size: {info_fs:g}px; }}",
        f"  .title {{ fill: {TITLE_FG}; }}",
        f"  .dash {{ fill: {DASH_FG}; }}",
        f"  .dot {{ fill: {DOT_FG}; }}",
        f"  .key {{ fill: {KEY_FG}; }}",
        f"  .val {{ fill: {VAL_FG}; }}",
        f"  .add {{ fill: {ADD_FG}; }}",
        f"  .del {{ fill: {DEL_FG}; }}",
        f"  .paren {{ fill: {PAREN_FG}; }}",
        "</style>",
    ])
    card_rect = (
        f'<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" '
        f'rx="12" fill="{BG_HEX}" stroke="{BORDER_HEX}" stroke-width="1"/>'
    )

    def build_slice(vx: int, vy: int, vw: int, vh: int, title: str, desc: str, *, include_avatar: bool, include_info: bool) -> str:
        parts = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{vw}" height="{vh}" '
            f'viewBox="{vx} {vy} {vw} {vh}" role="img" aria-labelledby="title desc">',
            f'<title id="title">{escape(title)}</title>',
            f'<desc id="desc">{escape(desc)}</desc>',
            style_block,
            card_rect,
        ]
        if include_avatar:
            vis_av = [el for y_val, el in avatar_elems if (vy - 12) <= y_val <= (vy + vh + 14)]
            if vis_av:
                parts.append('<g class="avatar">')
                parts.extend(vis_av)
                parts.append("</g>")
        if include_info:
            vis_in = [el for y_val, el in info_elems if (vy - 10) <= y_val <= (vy + vh + 18)]
            if vis_in:
                parts.append('<g class="mono info">')
                parts.extend(vis_in)
                parts.append("</g>")
        parts.append("</svg>")
        return "\n".join(parts) + "\n"

    return {
        SLICE_TOP: build_slice(
            0, 0, width, slice_y1,
            "thanhmila@ThanhMiLa — Terminal Profile",
            "Black-and-white ASCII portrait, personal details, tech stack, and email for Vo Ngoc Thanh (ThanhMiLa).",
            include_avatar=True, include_info=True,
        ),
        SLICE_LINKEDIN_LEFT: build_slice(
            0, slice_y1, split_x, slice_y2 - slice_y1,
            "ASCII portrait slice",
            "Left portrait continuation beside the clickable LinkedIn link.",
            include_avatar=True, include_info=False,
        ),
        SLICE_LINKEDIN_RIGHT: build_slice(
            split_x, slice_y1, width - split_x, slice_y2 - slice_y1,
            "LinkedIn — Võ Ngọc Thanh",
            "Click to open Vo Ngoc Thanh's LinkedIn profile.",
            include_avatar=False, include_info=True,
        ),
        SLICE_BOTTOM: build_slice(
            0, slice_y2, width, height - slice_y2,
            "GitHub Stats (Last 30 Days)",
            "30-day GitHub statistics (public and private repositories) for ThanhMiLa.",
            include_avatar=True, include_info=True,
        ),
    }


def render_readme_markdown() -> str:
    """Render seamless zero-gap HTML in README.md with clickable LinkedIn slice."""
    return (
        "<p>\n"
        f'  <img align="top" src="./assets/{SLICE_TOP}" width="100%" alt="thanhmila@ThanhMiLa — Terminal Profile" />'
        f'<img align="top" src="./assets/{SLICE_LINKEDIN_LEFT}" width="{SPLIT_LEFT_PCT}%" alt="" />'
        f'<a href="{LINKEDIN_URL}">'
        f'<img align="top" src="./assets/{SLICE_LINKEDIN_RIGHT}" width="{SPLIT_RIGHT_PCT}%" alt="LinkedIn — Võ Ngọc Thanh" />'
        "</a>"
        f'<img align="top" src="./assets/{SLICE_BOTTOM}" width="100%" alt="GitHub Stats (Last 30 Days)" />\n'
        "</p>\n"
    )


def sync_readme(readme_path: Path | None = None) -> bool:
    """Ensure README.md embeds all 4 seamless relative SVG slices."""
    target_readme = readme_path or README_PATH
    expected = render_readme_markdown()
    if not target_readme.exists() or target_readme.read_text(encoding="utf-8") != expected:
        target_readme.write_text(expected, encoding="utf-8")
        return True
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the B&W ASCII fastfetch profile SVGs with GitHub Stats.")
    parser.add_argument("--refresh", action="store_true", help="Fetch fresh 30-day GitHub Stats before rendering.")
    parser.add_argument("--rebuild-avatar", action="store_true", help="Regenerate ASCII portrait from Profile.jpeg.")
    parser.add_argument("--photo", type=Path, default=DEFAULT_PHOTO, help="Source avatar photo path.")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero if --refresh fails instead of falling back.")
    args = parser.parse_args(argv)

    ASSETS.mkdir(parents=True, exist_ok=True)
    if args.rebuild_avatar or not AVATAR_CACHE.exists():
        avatar_data = build_avatar_data(args.photo)
        AVATAR_CACHE.write_text(json.dumps(avatar_data, separators=(",", ":")), encoding="utf-8")
    else:
        avatar_data = json.loads(AVATAR_CACHE.read_text(encoding="utf-8"))

    stats = load_stats_snapshot()
    refresh_failed = False
    if args.refresh:
        try:
            stats = refresh_github_stats(stats)
            STATS_CACHE.write_text(json.dumps(stats, indent=2) + "\n", encoding="utf-8")
        except Exception as exc:
            refresh_failed = True
            print(f"Warning: GitHub stats refresh failed, keeping last snapshot: {exc}", file=sys.stderr)
            if args.strict:
                return 1

    slices = render_svg_slices(avatar_data, stats)
    total_bytes = 0
    for filename, svg in slices.items():
        ET.fromstring(svg)
        raw = svg.encode("utf-8")
        total_bytes += len(raw)
        (ASSETS / filename).write_bytes(raw)

    sync_readme()
    repos_count = stats.get("total_repos", stats.get("public_repos", 0))
    print(
        f"Wrote {len(slices)} SVG slices ({total_bytes / 1024:.1f} KB total) "
        f"[repos={repos_count}, commits={stats['commits_30d']}, prs={stats['prs_30d']}, "
        f"issues={stats['issues_30d']}, lines={stats['lines_net_30d']:+,} "
        f"(+{stats['lines_added_30d']:,}/-{stats['lines_deleted_30d']:,})]"
    )
    return 1 if (refresh_failed and args.strict) else 0


if __name__ == "__main__":
    raise SystemExit(main())
