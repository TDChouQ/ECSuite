# -*- coding: utf-8 -*-
"""让 Cage 插件（packaging/cage-plugin/ecsuite）和 ECSuite 保持一致。

    python packaging/cage_plugin.py sync                       把版本号和工具清单写进插件
    python packaging/cage_plugin.py check                      插件过期时退出码为 1
    python packaging/cage_plugin.py draft 草稿文件夹 --folder 目录  复制成草稿，并把目录设为默认的 ECSuite 文件夹（不进仓库）

插件只是一个外壳，实际运行的是设置里那个文件夹中的 ECSuite，所以软件更新后插件用的就是新版；
版本号和工具清单只在“找不到 ECSuite”时和插件列表里用到。改了命令行参数或版本号后要运行 sync。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PLUGIN = ROOT / "packaging" / "cage-plugin" / "ecsuite"


def _dump(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2) + "\n"


def expected() -> dict[str, str]:
    """自动生成的文件：文件名 → 内容。"""
    from ecsuite import __version__
    from ecsuite.mcp_server import _build_tools_registry

    manifest = json.loads((PLUGIN / "extension.json").read_text(encoding="utf-8"))
    manifest["version"] = __version__
    tools = [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in _build_tools_registry()[0]]
    return {"extension.json": _dump(manifest), "tools.json": _dump(tools)}


def outdated() -> dict[str, str]:
    return {name: text for name, text in expected().items()
            if not (PLUGIN / name).is_file() or (PLUGIN / name).read_text(encoding="utf-8") != text}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["sync", "check", "draft"])
    ap.add_argument("drafts", nargs="?", type=Path)
    ap.add_argument("--folder", default="", help="草稿里默认的 ECSuite 文件夹")
    a = ap.parse_args()
    if a.action == "draft" and a.drafts is None:
        ap.error("draft 需要草稿文件夹")
    old = outdated()
    if a.action == "check":
        print("Cage 插件：" + (f"过期：{', '.join(old)}（运行 python packaging/cage_plugin.py sync）" if old else "一致"))
        return 1 if old else 0
    for name, text in old.items():
        (PLUGIN / name).write_text(text, encoding="utf-8", newline="\n")
    print("已更新：" + (", ".join(old) or "没有变化"))
    if a.action == "draft":
        dest = a.drafts / PLUGIN.name
        dest.mkdir(parents=True, exist_ok=True)
        for src in PLUGIN.iterdir():
            (dest / src.name).write_bytes(src.read_bytes())
        if a.folder:
            manifest = json.loads((dest / "extension.json").read_text(encoding="utf-8"))
            manifest["contributes"]["settings"][0]["default"] = a.folder
            (dest / "extension.json").write_text(_dump(manifest), encoding="utf-8", newline="\n")
        print(f"草稿：{dest}")
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    sys.exit(main())
