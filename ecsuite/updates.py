# -*- coding: utf-8 -*-
"""查 GitHub Releases 上有没有新版本。不依赖界面。

只读取公开的发布信息，请求里没有版本号、用户名等任何使用者的信息；不下载、不安装程序。
先问 GitHub 的接口（有更新内容）；接口用不了时（次数限制、被屏蔽）看“最新版”网址跳到哪个标签（只有版本号）。
"""
import json
import re
from dataclasses import asdict, dataclass

REPO = "TDChouQ/ECSuite"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
LATEST_URL = f"https://github.com/{REPO}/releases/latest"
TIMEOUT = 10             # 秒
MAX_BYTES = 2_000_000
_TAG = re.compile(r"v?(\d+(?:\.\d+){1,3})")


class UpdateError(RuntimeError):
    """查不到更新信息（界面上直接显示这句话）。"""


@dataclass
class Release:
    version: str             # 不带 v
    notes: str = ""          # 更新内容（Markdown）
    date: str = ""           # 发布日期 YYYY-MM-DD

    @property
    def url(self) -> str:
        """下载页。按版本号自己拼，不用接口返回的网址。"""
        return f"https://github.com/{REPO}/releases/tag/v{self.version}"

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, text):
        """读不出来或版本号不对时返回 None。"""
        try:
            d = json.loads(text)
            r = cls(parse_tag(d["version"]), str(d.get("notes", "")), str(d.get("date", "")))
        except (TypeError, ValueError, KeyError, AttributeError):
            return None
        return r


def parse_tag(tag) -> str:
    """“v1.9.0” → “1.9.0”；不是版本号时抛 ValueError。"""
    m = _TAG.fullmatch(str(tag).strip())
    if not m:
        raise ValueError(f"不是版本号：{tag!r}")
    return m.group(1)


def is_newer(version, current) -> bool:
    """version 是否比 current 新，逐段按数字比（1.10.0 比 1.9.0 新）。"""
    a, b = ([int(x) for x in parse_tag(v).split(".")] for v in (version, current))
    n = max(len(a), len(b))
    return a + [0] * (n - len(a)) > b + [0] * (n - len(b))


def _open(url, accept):
    """返回 (最终网址, 内容)。urllib 会用 Windows 里设置的系统代理。"""
    from urllib.request import Request, urlopen
    with urlopen(Request(url, headers={"User-Agent": "ECSuite", "Accept": accept}), timeout=TIMEOUT) as r:
        return r.geturl(), r.read(MAX_BYTES)


def fetch_latest(opener=_open) -> Release:
    """最新的正式版。两种办法都不行时抛 UpdateError。"""
    try:
        d = json.loads(opener(API_URL, "application/vnd.github+json")[1].decode("utf-8"))
        return Release(parse_tag(d["tag_name"]), str(d.get("body") or "").replace("\r\n", "\n"), str(d.get("published_at") or "")[:10])
    except Exception:                    # 网络错误的种类很多，都换另一种办法再试
        pass
    try:
        return Release(parse_tag(opener(LATEST_URL, "text/html")[0].rstrip("/").rsplit("/", 1)[-1]))
    except Exception as e:
        raise UpdateError("连不上 GitHub，没有查到更新信息。请检查网络，或过一会儿再试。") from e
