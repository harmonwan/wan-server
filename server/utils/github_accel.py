"""
GitHub 资源统一加速模块（进程级共享，并发测速取最快）

本地需要访问 GitHub 资源的几处（proxy / tvbox / iptv scheduler）统一走这里：
  - 所有候选加速源统一放在 config.json 顶层 proxy_domains（单一字段、统一管理）
  - 池内可混放 jsDelivr 系与 gh-proxy 系域名，按域名特征自动识别拼法
  - 并发探测同一个探针文件，取耗时最短的一个源
  - 三类资源共用这一个源

设计要点：
  - 进程级单例 + threading.Lock + TTL：三个 scheduler 在同一进程，只测一次，
    main.py 启动线程前 warmup() 预热，运行期零测速。
  - 无主源/备源分层，无下载失败回退链：简单直接，取最快。
  - 全部候选探测失败时，退而用第一个候选（仅防空值，不构成回退链）。

注：GitHub Actions 里的采集脚本不经过本模块（它们直连 raw 本来就快）。
"""
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import requests
import urllib3

from .constants import REQUEST_TIMEOUT, DEFAULT_PROXY_DOMAINS

# 与项目其它下载器一致：内网工具，个别加速节点证书可能异常，关闭校验并抑制警告
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

CACHE_TTL = 12 * 3600  # 缓存有效期（秒），一天内复用测速结果

# 探针：仓库内一个小规则集文件（约 8.5KB），校验 HTTP 200 + 体积 + JSON 结构
PROBE_RAW_URL = (
    'https://raw.githubusercontent.com/harmonwan/wan-server/main/'
    'singbox-rules/output/Direct_All.json'
)
MIN_PROBE_SIZE = 1024

# 规则集固定位于同一仓库
RULESET_RAW_PREFIX = (
    'https://raw.githubusercontent.com/harmonwan/wan-server/main/'
    'singbox-rules/output/'
)

# raw.githubusercontent.com URL 解析
_RAW_RE = re.compile(
    r'^https?://raw\.githubusercontent\.com/'
    r'(?P<owner>[^/]+)/(?P<repo>[^/]+)/'
    r'(?:refs/heads/|refs/tags/)?(?P<ref>[^/]+)/(?P<path>.+)$'
)


@dataclass(frozen=True)
class Source:
    """一个候选加速源：base + 类型（决定 URL 拼法）。"""
    base: str
    kind: str  # 'jsdelivr' | 'ghproxy'


def parse_github_raw(url: str) -> Optional[Tuple[str, str, str, str]]:
    """解析 GitHub raw URL -> (owner, repo, ref, path)；非 raw 返回 None。"""
    m = _RAW_RE.match((url or '').strip())
    if not m:
        return None
    return m.group('owner'), m.group('repo'), m.group('ref'), m.group('path')


def _jsdelivr_url(base: str, owner: str, repo: str, ref: str, path: str) -> str:
    return f"{base.rstrip('/')}/gh/{owner}/{repo}@{ref}/{path}"


def _ghproxy_url(base: str, raw_url: str) -> str:
    return base.rstrip('/') + '/' + raw_url.lstrip('/')


def _probe_url(src: Source, raw_url: str) -> str:
    """按源类型，把一个 raw URL 转成该源的探测/加速 URL。"""
    if src.kind == 'jsdelivr':
        parsed = parse_github_raw(raw_url)
        if not parsed:
            return raw_url
        owner, repo, ref, path = parsed
        return _jsdelivr_url(src.base, owner, repo, ref, path)
    # ghproxy：前缀拼完整 raw URL
    return _ghproxy_url(src.base, raw_url)


def _guess_kind(base: str) -> str:
    """按域名特征自动识别 URL 拼法类型，新增域名无需标注。

    jsDelivr 系域名含 jsdelivr / jsdmirror / b-cdn -> /gh/owner/repo@ref/path
    其余（gh-proxy / ghproxy / ghfast / gitmirror 等通用代理）-> base/完整raw URL
    """
    host = (base or '').lower()
    if any(k in host for k in ('jsdelivr', 'jsdmirror', 'b-cdn')):
        return 'jsdelivr'
    return 'ghproxy'


def _candidates_from_config(config: dict) -> List[Source]:
    """从单一字段 proxy_domains 读取全部候选源，平铺成一个池。

    两类域名混放，类型由 _guess_kind 自动识别；config 未配置时用默认池。
    """
    domains = config.get('proxy_domains') or DEFAULT_PROXY_DOMAINS

    out: List[Source] = []
    seen = set()
    for base in domains:
        base = (base or '').rstrip('/')
        if not base or base in seen:
            continue
        seen.add(base)
        out.append(Source(base, _guess_kind(base)))
    return out


def _probe_one(src: Source, url: str, timeout: int) -> Optional[float]:
    """探测单个源，成功返回耗时（秒），失败返回 None。"""
    start = time.monotonic()
    try:
        resp = requests.get(
            url, timeout=timeout,
            headers={'User-Agent': 'Mozilla/5.0'}, verify=False,
        )
        if resp.status_code != 200:
            return None
        content = resp.content
        if len(content) < MIN_PROBE_SIZE:
            return None
        data = json.loads(content.decode('utf-8'))
        if 'rules' not in data:
            return None
        return time.monotonic() - start
    except Exception:
        return None


class GitHubAccelerator:
    """进程级单例：并发测速选最快源，缓存供所有 scheduler 共享。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._source: Optional[Source] = None
        self._candidates: List[Source] = []
        self._checked_at: float = 0.0
        self._detail: str = ''

    def _detect(self, config: dict) -> None:
        """实际测速（调用方需持锁）。并发探测全部候选，取最快。"""
        timeout = config.get('request_timeout', REQUEST_TIMEOUT)
        # 探测超时收紧：可用源通常 1~2s 返回，慢源不必等满 timeout 拖慢预热
        probe_timeout = min(timeout, 6)

        candidates = _candidates_from_config(config)
        self._candidates = candidates
        if not candidates:
            self._source = None
            self._detail = '无候选源'
            return

        results: Dict[Source, float] = {}
        with ThreadPoolExecutor(max_workers=len(candidates)) as ex:
            futures = {
                ex.submit(_probe_one, src, _probe_url(src, PROBE_RAW_URL),
                          probe_timeout): src
                for src in candidates
            }
            for fut in as_completed(futures):
                src = futures[fut]
                elapsed = fut.result()
                if elapsed is not None:
                    results[src] = elapsed

        if results:
            fastest = min(results, key=results.get)
            self._source = fastest
            self._detail = (f'{fastest.base} [{fastest.kind}] '
                            f'{results[fastest]:.2f}s (共 {len(results)} 源可用)')
        else:
            # 全部失败：退用第一个候选，仅防空值（不构成回退链）
            self._source = candidates[0]
            self._detail = (f'全部探测失败，用首个候选 {candidates[0].base} '
                            f'[{candidates[0].kind}]')

        self._checked_at = time.monotonic()

    def warmup(self, config: dict, force: bool = False) -> None:
        """启动预热 / 缓存过期后重测。线程安全，并发调用只测一次。"""
        with self._lock:
            fresh = (self._source and
                     (time.monotonic() - self._checked_at) < CACHE_TTL)
            if fresh and not force:
                return
            self._detect(config)

    def _ensure(self, config: Optional[dict] = None) -> None:
        fresh = (self._source and
                 (time.monotonic() - self._checked_at) < CACHE_TTL)
        if fresh:
            return
        if config is None:
            from .constants import load_config
            config = load_config()
        self.warmup(config, force=False)

    def accelerate(self, raw_url: str, config: Optional[dict] = None) -> str:
        """把一个 GitHub raw URL 转成选中源的加速 URL；非 raw 原样返回。"""
        parsed = parse_github_raw(raw_url)
        if not parsed:
            return raw_url
        self._ensure(config)
        if not self._source:
            return raw_url
        return _probe_url(self._source, raw_url)

    def ruleset_url(self, filename: str, config: Optional[dict] = None) -> str:
        """拼规则集（Global/Geosite/Direct）加速 URL。"""
        return self.accelerate(RULESET_RAW_PREFIX + filename, config)

    def status(self) -> str:
        return self._detail or '未测速'


# 进程级单例
_accelerator = GitHubAccelerator()


def warmup(config: dict, force: bool = False) -> None:
    """模块级入口：main.py 在启动 scheduler 线程前调用一次。"""
    _accelerator.warmup(config, force=force)


def accelerate(raw_url: str, config: Optional[dict] = None) -> str:
    return _accelerator.accelerate(raw_url, config)


def ruleset_url(filename: str, config: Optional[dict] = None) -> str:
    return _accelerator.ruleset_url(filename, config)


def status() -> str:
    return _accelerator.status()
