#!/usr/bin/env python3
"""Generate the black-and-white ASCII terminal profile SVG (assets/fastfetch.svg)
with auto-refreshing 30-day GitHub Stats.

Usage:
    # Rebuild assets/fastfetch.svg and README cache hash offline (no external deps):
    python3 scripts/build_fastfetch.py

    # Refresh live 30-day GitHub Stats from GitHub API and rebuild SVG + README:
    python3 scripts/build_fastfetch.py --refresh

    # Rebuild the monochrome ASCII portrait from _DSC4851_compressed.jpg (macOS: swift + ImageMagick):
    python3 scripts/build_fastfetch.py --rebuild-avatar
"""
from __future__ import annotations

import argparse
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
DEFAULT_PHOTO = ROOT / "_DSC4851_compressed.jpg"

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

# Classic single-color monochrome ASCII portrait parameters (neofetch / text-image.com style)
AVATAR_COLS = 42
AVATAR_ROWS = 28
AVATAR_FS = 14.5
AVATAR_LH = 19.2
AVATAR_CHARSET = " `'.\",:;!~^=*|/\\[]{}ilrjnhkxwypbdmgLHMNW%#@"
AVATAR_VISUAL_DENSITY: dict[str, float] = {
    " ": 0.00,
    "`": 0.06, "'": 0.10, ".": 0.10, ",": 0.15,
    "^": 0.19, '"': 0.21, "~": 0.21, ":": 0.23,
    "!": 0.26, ";": 0.29, "=": 0.31, "*": 0.34,
    "/": 0.34, "\\": 0.34, "r": 0.37, "i": 0.39,
    "l": 0.41, "|": 0.42, "[": 0.43, "]": 0.43,
    "L": 0.45, "{": 0.45, "}": 0.45, "j": 0.49,
    "n": 0.51, "x": 0.53, "y": 0.54, "w": 0.57,
    "h": 0.59, "k": 0.63, "p": 0.67, "m": 0.69,
    "b": 0.70, "d": 0.70, "g": 0.74, "%": 0.83,
    "H": 0.86, "#": 0.86, "W": 0.88, "M": 0.89,
    "N": 0.91, "@": 0.94,
}
AVATAR_CHAR_PENALTIES: dict[str, float] = {
    "{": 0.030, "}": 0.030,
    "[": 0.012, "]": 0.012,
    "#": 0.032,
    "d": 0.018, "b": 0.018,
    "\\": 0.018, "/": 0.014,
    "~": 0.014, "x": 0.012, "y": 0.012,
    "N": 0.010, "W": 0.010,
    "H": 0.007, "l": 0.005, "h": 0.005,
}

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
let cellH = 12
let scale = 6
let W = cellW * scale
let H = cellH * scale
let colorSpace = CGColorSpaceCreateDeviceGray()
let bitmapInfo = CGImageAlphaInfo.none.rawValue

// Match SVG typography ratio: font-size 14.5 / line-height 19.2 ~= 0.76
let fontSize = CGFloat(H) * 0.76
let font = CTFontCreateWithName("Menlo-Regular" as CFString, fontSize, nil)
let ascent = CTFontGetAscent(font)
let descent = CTFontGetDescent(font)
let baselineY = (CGFloat(H) - (ascent - descent)) / 2.0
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


def _glyph_profile(grid: list[float]) -> tuple[float, float, float, float, float, float]:
    """Measure a 6x12 glyph across its rendered vertical body (rows 2..10) + L/R balance."""
    def band(y0: int, y1: int) -> float:
        return sum(grid[y * 6 + x] for y in range(y0, y1) for x in range(6)) / ((y1 - y0) * 6.0)

    top = band(2, 5)
    mid = band(5, 8)
    bot_body = band(7, 10)
    left = sum(grid[y * 6 + x] for y in range(2, 11) for x in range(3)) / 27.0
    right = sum(grid[y * 6 + x] for y in range(2, 11) for x in range(3, 6)) / 27.0
    mean = (top + mid + bot_body) / 3.0
    return top, mid, bot_body, left, right, mean


def _cell_profile(cell: list[float]) -> tuple[float, float, float, float, float, float]:
    """Measure a 6x12 image cell across top/mid/bottom bands + L/R balance."""
    def band(y0: int, y1: int) -> float:
        return sum(cell[y * 6 + x] for y in range(y0, y1) for x in range(6)) / ((y1 - y0) * 6.0)

    top = band(0, 4)
    mid = band(4, 8)
    bot = band(8, 12)
    left = sum(cell[y * 6 + x] for y in range(12) for x in range(3)) / 36.0
    right = sum(cell[y * 6 + x] for y in range(12) for x in range(3, 6)) / 36.0
    mean = (top + mid + bot) / 3.0
    return top, mid, bot, left, right, mean


def build_avatar_data(photo_path: Path) -> dict:
    """Segment the bust portrait and generate single-color classic monochrome ASCII art."""
    cw, ch = 6, 12
    cols, rows = AVATAR_COLS, AVATAR_ROWS
    w_px, h_px = cols * cw, rows * ch

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        # Normalize EXIF orientation so Vision segmentation and ImageMagick crops agree.
        oriented_path = tmp_dir / "oriented.png"
        subprocess.run(
            ["magick", str(photo_path), "-auto-orient", "-strip", str(oriented_path)],
            check=True,
        )
        dims = subprocess.check_output(
            ["magick", "identify", "-format", "%w %h", str(oriented_path)]
        ).decode().split()
        img_w, img_h = int(dims[0]), int(dims[1])
        target_ratio = (cols * (AVATAR_FS * 0.602)) / (rows * AVATAR_LH)
        crop = exact_crop_for_box(img_w, img_h, target_ratio, center_x=1955, top_y=1370, bottom_y=2890)
        cx, cy, crop_w, crop_h = crop
        geom = f"{crop_w}x{crop_h}+{cx}+{cy}"
        sharpen = "0x2.2+1.4+0.01"

        seg_script = tmp_dir / "segment.swift"
        glyph_script = tmp_dir / "glyphs.swift"
        mask_path = tmp_dir / "mask.png"
        glyphs_path = tmp_dir / "glyphs.json"

        seg_script.write_text(SEGMENT_SWIFT)
        glyph_script.write_text(GLYPHS_SWIFT)

        subprocess.run(["swift", str(seg_script), str(oriented_path), str(mask_path)], check=True)
        subprocess.run(["swift", str(glyph_script), str(glyphs_path)], check=True)
        glyphs_dict = json.loads(glyphs_path.read_text())

        gray_raw = subprocess.check_output([
            "magick", str(oriented_path), "-crop", geom, "+repage", "-colorspace", "Gray",
            "-unsharp", sharpen,
            "-filter", "Lanczos", "-resize", f"{w_px}x{h_px}!", "-depth", "8", "gray:-",
        ])
        clahe_raw = subprocess.check_output([
            "magick", str(oriented_path), "-crop", geom, "+repage", "-colorspace", "Gray",
            "-clahe", "16x16%+128+3.2", "-unsharp", sharpen,
            "-filter", "Lanczos", "-resize", f"{w_px}x{h_px}!", "-depth", "8", "gray:-",
        ])
        hair_clahe_raw = subprocess.check_output([
            "magick", str(oriented_path), "-crop", geom, "+repage", "-colorspace", "Gray",
            "-level", "0%,18%", "-clahe", "10x10%+128+3.5",
            "-filter", "Lanczos", "-resize", f"{w_px}x{h_px}!", "-depth", "8", "gray:-",
        ])
        mask_raw = subprocess.check_output([
            "magick", str(mask_path), "-crop", geom, "+repage",
            "-filter", "Lanczos", "-resize", f"{w_px}x{h_px}!", "-depth", "8", "gray:-",
        ])
        rgb_raw = subprocess.check_output([
            "magick", str(oriented_path), "-crop", geom, "+repage",
            "-filter", "Lanczos", "-resize", f"{w_px}x{h_px}!", "-depth", "8", "rgb:-",
        ])

    n_px = w_px * h_px
    mask_f = [mask_raw[i] / 255.0 for i in range(n_px)]

    # Isolate the cool blue-gray glasses frame (higher B/R than warm skin) and eye/lens zones.
    raw_frame = [0.0] * n_px
    eye_pupil_zone = [0.0] * n_px
    lower_lens_zone = [0.0] * n_px
    for y in range(h_px):
        yy = cy + (y / max(1, h_px - 1)) * crop_h
        fy = math.exp(-0.5 * ((yy - 1998.0) / 148.0) ** 6)
        for x in range(w_px):
            xx = cx + (x / max(1, w_px - 1)) * crop_w
            fx = math.exp(-0.5 * ((xx - 1960.0) / 338.0) ** 6)
            idx = y * w_px + x
            in_g = fy * fx
            ep_l = math.exp(-0.5 * (((xx - 1832.0) / 56.0) ** 2 + ((yy - 1954.0) / 26.0) ** 2))
            ep_r = math.exp(-0.5 * (((xx - 2108.0) / 56.0) ** 2 + ((yy - 1964.0) / 26.0) ** 2))
            eye_pupil_zone[idx] = max(ep_l, ep_r)
            ll_l = math.exp(-0.5 * (((xx - 1820.0) / 68.0) ** 4 + ((yy - 2028.0) / 40.0) ** 4))
            ll_r = math.exp(-0.5 * (((xx - 2115.0) / 68.0) ** 4 + ((yy - 2036.0) / 40.0) ** 4))
            lower_lens_zone[idx] = max(ll_l, ll_r)

            if in_g < 0.05:
                continue
            r = rgb_raw[idx * 3]
            g = rgb_raw[idx * 3 + 1]
            b = rgb_raw[idx * 3 + 2]
            mx, mn = max(r, g, b), min(r, g, b)
            br = b / (r + 1.0)
            is_glare = 1.0 if (mx > 215 and mx - mn < 35) else 0.0
            not_hair = max(0.0, min(1.0, (mx - 50.0) / 35.0))
            cool = max(0.0, min(1.0, (br - 0.74) / 0.14))
            d_left = math.hypot((xx - 1820.0) / 92.0, (yy - 2015.0) / 72.0)
            d_right = math.hypot((xx - 2115.0) / 92.0, (yy - 2025.0) / 72.0)
            in_lens_interior = max(
                math.exp(-0.5 * (d_left / 0.62) ** 6),
                math.exp(-0.5 * (d_right / 0.62) ** 6),
            )
            raw_frame[idx] = in_g * cool * not_hair * (1.0 - is_glare) * (1.0 - 0.90 * in_lens_interior)

    frame_rad = 1
    tmp_frame = [0.0] * n_px
    for y in range(h_px):
        row_off = y * w_px
        for x in range(w_px):
            tmp_frame[row_off + x] = max(raw_frame[row_off + max(0, x - frame_rad):row_off + min(w_px, x + frame_rad + 1)])
    frame_map = [0.0] * n_px
    for y in range(h_px):
        a = max(0, y - frame_rad)
        b = min(h_px, y + frame_rad + 1)
        row_off = y * w_px
        for x in range(w_px):
            mx_v = 0.0
            for yy in range(a, b):
                v = tmp_frame[yy * w_px + x]
                if v > mx_v:
                    mx_v = v
            frame_map[row_off + x] = mx_v

    # Silhouette contour map so bright cheeks/ears/shoulders stay crisp against the dark card.
    sil_edge = [0.0] * n_px
    for y in range(2, h_px - 2):
        for x in range(2, w_px - 2):
            idx = y * w_px + x
            if mask_f[idx] > 0.25:
                min_nb = 1.0
                for dy in (-2, 0, 2):
                    for dx in (-2, 0, 2):
                        v = mask_f[(y + dy) * w_px + (x + dx)]
                        if v < min_nb:
                            min_nb = v
                sil_edge[idx] = max(0.0, mask_f[idx] - min_nb)

    white_pt = 0.67
    black_pt = 0.03
    gamma = 1.10
    hair_texture = 0.14
    glasses_strength = 0.98
    eye_darken = 0.64
    face_clahe = 0.50
    sil_edge_ink = 0.26
    shirt_darken = 0.60
    neck_shadow_boost = 0.38

    ink = [0.0] * n_px
    for y in range(h_px):
        yy = cy + (y / max(1, h_px - 1)) * crop_h
        shirt_zone = max(0.0, min(1.0, (yy - 2560.0) / 110.0))
        hair_zone = max(0.0, min(1.0, (1910.0 - yy) / 160.0))
        neck_zone = math.exp(-0.5 * ((yy - 2540.0) / 220.0) ** 4)
        for x in range(w_px):
            xx = cx + (x / max(1, w_px - 1)) * crop_w
            idx = y * w_px + x
            alpha = mask_f[idx]
            if alpha < 0.18:
                continue

            g0 = gray_raw[idx] / 255.0
            g1 = clahe_raw[idx] / 255.0
            gh = hair_clahe_raw[idx] / 255.0
            r = rgb_raw[idx * 3]
            g = rgb_raw[idx * 3 + 1]
            b = rgb_raw[idx * 3 + 2]
            mx, mn = max(r, g, b), min(r, g, b)

            lum = (1.0 - face_clahe) * g0 + face_clahe * g1

            # Clean eyes and keep the bright cheek behind the lower lens open.
            ep = eye_pupil_zone[idx]
            if ep > 0.08:
                if mx > 175 and (mx - mn) < 42:
                    lum = min(lum, 0.28)
                elif g0 < 0.54:
                    lum *= 1.0 - eye_darken * ep
            ll = lower_lens_zone[idx]
            if ll > 0.15 and frame_map[idx] < 0.15 and ep < 0.25:
                lum = max(lum, 0.58 + 0.08 * ll)

            # Darken the bluish glasses frame so rims read crisply in classic ASCII.
            fm = frame_map[idx]
            if fm > 0.02:
                lum *= 1.0 - glasses_strength * fm

            # Lift subtle hair-strand highlights so black hair renders with organic texture.
            if hair_zone > 0.05 and g0 < 0.22:
                strand_lift = hair_texture * hair_zone * (gh ** 1.35) * max(0.0, 1.0 - g0 / 0.22)
                lum = min(0.36, lum + strand_lift)

            # Enrich chin/finger/neck shadows and anchor the T-shirt collar & shoulders.
            if neck_zone > 0.1 and lum < 0.58:
                lum *= 1.0 - neck_shadow_boost * neck_zone * max(0.0, 1.0 - lum / 0.58)
            if shirt_zone > 0.0:
                sat = (mx - mn) / (mx + 1.0)
                is_shirt = max(0.0, min(1.0, (0.16 - sat) / 0.09))
                dist_x = abs(xx - 1955.0) / 560.0
                taper = max(0.45, 1.0 - 0.50 * max(0.0, dist_x - 0.30))
                lum *= 1.0 - shirt_darken * shirt_zone * is_shirt * taper

            t = (white_pt - lum) / max(1e-5, white_pt - black_pt)
            t = max(0.0, min(1.0, t)) ** gamma
            if sil_edge_ink > 0.0 and yy > 1800.0:
                t = max(t, sil_edge_ink * sil_edge[idx])
            ink[idx] = t * alpha

    # Prepare calibrated classic ASCII glyph descriptors.
    glyph_items: list[tuple[str, float, float, float, float, float, float]] = []
    for char in AVATAR_CHARSET:
        if char not in glyphs_dict or char not in AVATAR_VISUAL_DENSITY:
            continue
        top, mid, bot, left, right, mean = _glyph_profile(glyphs_dict[char])
        vd = AVATAR_VISUAL_DENSITY[char]
        if mean > 1e-6:
            scale = vd / mean
            v_top = min(1.15, top * scale)
            v_mid = min(1.15, mid * scale)
            v_bot = min(1.15, bot * scale)
            v_lr = (right - left) * scale
        else:
            v_top = v_mid = v_bot = v_lr = 0.0
        glyph_items.append((char, v_top, v_mid, v_bot, v_lr, vd, AVATAR_CHAR_PENALTIES.get(char, 0.0)))

    n_sub = cw * ch
    shape_w = 0.65
    lr_w = 0.16
    mean_w = 3.2
    encoded_rows: list[dict] = []

    for row in range(rows):
        y0 = row * ch
        row_chars: list[str] = []
        for col in range(cols):
            x0 = col * cw
            alpha_sum = 0.0
            cell: list[float] = []
            for sy in range(ch):
                base = (y0 + sy) * w_px + x0
                for sx in range(cw):
                    idx = base + sx
                    alpha_sum += mask_f[idx]
                    cell.append(ink[idx])
            if alpha_sum / n_sub < 0.14:
                row_chars.append(" ")
                continue

            top, mid, bot, left, right, mean = _cell_profile(cell)
            lr = right - left
            best_char = " "
            best_loss = 1e9
            for char, gt, gm, gb, glr, gmean, pen in glyph_items:
                v_err = ((top - gt) ** 2 + (mid - gm) ** 2 + (bot - gb) ** 2) / 3.0
                lr_err = (lr - glr) ** 2
                m_err = (mean - gmean) ** 2
                loss = shape_w * v_err + lr_w * lr_err + mean_w * m_err + pen
                if loss < best_loss:
                    best_loss = loss
                    best_char = char
            row_chars.append(best_char)

        line_str = "".join(row_chars).rstrip()
        stripped = line_str.lstrip(" ")
        if not stripped:
            encoded_rows.append({"start": 0, "runs": []})
        else:
            start_c = len(line_str) - len(stripped)
            encoded_rows.append({"start": start_c, "runs": [[None, stripped]]})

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
    av_h = max(0, avatar_data["rows"] - 1) * AVATAR_LH

    info_fs = 14.5
    info_lh = 19.2
    info_cw = info_fs * 0.602
    info_w = RIGHT_COLS * info_cw
    info_h = (len(right_spec) - 1) * info_lh

    # Use width=950 so 42% (399px) and 58% (551px) are exact integers in the empty gutter
    width = 950
    split_x = width * SPLIT_LEFT_PCT // 100  # 399px (avatar ends at ~383px, info starts at 415px)
    left_x = round((split_x - av_w) / 2.0, 1)
    right_x = 415.0
    content_h = max(av_h, info_h)
    height = int(round(content_h + 52.0))

    av_top = (height - av_h) / 2.0 + 4.0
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
        y = av_top + row_idx * AVATAR_LH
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
        f'  .avatar {{ font-family: "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace; font-size: {AVATAR_FS:g}px; fill: {TITLE_FG}; }}',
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
            vis_av = [el for y_val, el in avatar_elems if (vy - 12) <= y_val <= (vy + vh + 18)]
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
    parser.add_argument("--rebuild-avatar", action="store_true", help="Regenerate ASCII portrait from the source photo.")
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
