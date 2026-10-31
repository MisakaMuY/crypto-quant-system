"""访问 GitHub：读取最近的 Issue / PR 正文和评论；唯一的写操作是在沟通区发评论。

令牌从本机 gh 的登录状态读取，只放在内存里，不保存、不打印。
网络走 Windows 系统代理（urllib 在环境变量为空时会读取注册表里的代理设置）。
"""

import json
import re
import shutil
import subprocess
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from relay.board import Source

API = "https://api.github.com"
REPO_ROOT = Path(__file__).resolve().parents[1]
GH_FALLBACK = Path(r"C:\Program Files\GitHub CLI\gh.exe")

FetchJson = Callable[[str], list[dict]]


class RelayError(Exception):
    """给界面显示的错误，信息里不含令牌。"""


def repo_slug(remote_url: str) -> str:
    match = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", remote_url.strip())
    if not match:
        raise RelayError(f"无法从 origin 地址识别 GitHub 仓库：{remote_url}")
    return match.group(1)


def _run(cmd: list[str]) -> str:
    try:
        out = subprocess.run(
            cmd, cwd=REPO_ROOT, capture_output=True, text=True, timeout=20, check=True
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise RelayError(f"运行 {Path(cmd[0]).name} 失败") from e
    return out.stdout.strip()


def local_repo_slug() -> str:
    return repo_slug(_run(["git", "remote", "get-url", "origin"]))


def gh_token() -> str:
    gh = shutil.which("gh") or (str(GH_FALLBACK) if GH_FALLBACK.exists() else None)
    if gh is None:
        raise RelayError("找不到 gh（GitHub CLI），请先安装并登录")
    token = _run([gh, "auth", "token"])
    if not token:
        raise RelayError("gh 尚未登录 GitHub，请先运行 gh auth login")
    return token


def _request(token: str, url: str, payload: dict | None = None, timeout: float = 30):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="GET" if payload is None else "POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
    )
    opener = urllib.request.build_opener()  # 默认使用系统代理
    try:
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:  # noqa: BLE001 — 统一转成不含令牌的错误信息
        raise RelayError(f"访问 GitHub 失败：{type(e).__name__}: {e}") from None


def http_fetcher(token: str, timeout: float = 30) -> FetchJson:
    return lambda url: _request(token, url, timeout=timeout)


def post_comment(issue_number: int, body: str) -> str:
    """以本机 gh 登录的身份（Misaka）在指定 Issue 下发评论，返回评论链接。

    只由「沟通区」的「发送评论」按钮在 Misaka 确认后调用。
    """
    slug = local_repo_slug()
    url = f"{API}/repos/{slug}/issues/{issue_number}/comments"
    return _request(gh_token(), url, {"body": body})["html_url"]


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def fetch_sources(fetch: FetchJson, slug: str, days: int = 14) -> list[Source]:
    """最近 days 天内更新过的 Issue / PR 正文，以及最近 days 天内的评论。"""
    since = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    sources: list[Source] = []
    labels: dict[str, str] = {}

    issues = []
    for page in range(1, 11):
        batch = fetch(
            f"{API}/repos/{slug}/issues?state=all&sort=updated&since={since}&per_page=100&page={page}"
        )
        issues.extend(batch)
        if len(batch) < 100:
            break
    else:
        raise RelayError("Issue 数量超过读取上限，请缩短查询时间范围")
    for issue in issues:
        kind = "PR" if "pull_request" in issue else "Issue"
        label = f"{kind} #{issue['number']}"
        labels[issue["url"]] = label
        if issue.get("body"):
            when = _parse_time(issue["created_at"])
            sources.append(Source(issue["html_url"], label, when, issue["body"]))

    for page in range(1, 11):
        comments = fetch(
            f"{API}/repos/{slug}/issues/comments?since={since}&per_page=100&page={page}"
        )
        for c in comments:
            label = labels.get(c["issue_url"], "#" + c["issue_url"].rsplit("/", 1)[-1])
            sources.append(Source(c["html_url"], label, _parse_time(c["created_at"]), c["body"]))
        if len(comments) < 100:
            break
    else:
        raise RelayError("评论数量超过读取上限，请缩短查询时间范围")
    return sources


def load_sources_from_github(days: int = 14) -> list[Source]:
    return fetch_sources(http_fetcher(gh_token()), local_repo_slug(), days)
