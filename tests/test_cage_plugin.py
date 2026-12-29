# -*- coding: utf-8 -*-
"""Cage 插件（packaging/cage-plugin）：自动生成的文件没过期，外壳能接上 ECSuite。"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from ecsuite import __version__

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "packaging" / "cage-plugin" / "ecsuite"
SCRIPT = ROOT / "packaging" / "cage_plugin.py"
NODE = shutil.which("node")
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
READY = {"jsonrpc": "2.0", "method": "notifications/initialized"}


def _script(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, timeout=60)


def _talk(folder, *messages):
    """一条一条发，等到回答再发下一条（和真实客户端一样）。"""
    p = subprocess.Popen([NODE, str(PLUGIN / "server.js")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         env={**os.environ, "ECSUITE_DIR": str(folder)}, cwd=PLUGIN)
    out = []
    try:
        for m in messages:
            p.stdin.write((json.dumps(m) + "\n").encode())
            p.stdin.flush()
            if "id" in m:
                out.append(json.loads(p.stdout.readline().decode("utf-8")))
        p.stdin.close()
        assert p.wait(20) == 0                             # 客户端断开后要自己退出
    finally:
        if p.poll() is None:
            p.kill()
        p.stdout.close()
    return out


def test_generated_files_are_current():
    """改了版本号或命令行参数后会失败：运行 python packaging/cage_plugin.py sync。"""
    r = _script("check")
    assert r.returncode == 0, r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")
    manifest = json.loads((PLUGIN / "extension.json").read_text(encoding="utf-8"))
    assert manifest["version"] == __version__
    assert "default" not in manifest["contributes"]["settings"][0]      # 仓库里不能有个人路径


def test_draft_gets_the_folder(tmp_path):
    assert _script("draft", tmp_path, "--folder", "D:\\EC Suite").returncode == 0
    manifest = json.loads((tmp_path / "ecsuite" / "extension.json").read_text(encoding="utf-8"))
    assert manifest["contributes"]["settings"][0]["default"] == "D:\\EC Suite"
    assert {f.name for f in (tmp_path / "ecsuite").iterdir()} == {f.name for f in PLUGIN.iterdir()}


@pytest.mark.skipif(NODE is None, reason="没有 node")
def test_launcher_without_ecsuite_explains(tmp_path):
    out = _talk(tmp_path, INIT, READY, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ecsuite_schema", "arguments": {}}})
    assert [m["id"] for m in out] == [1, 2, 3]
    assert any(t["name"] == "ecsuite_inspect" for t in out[1]["result"]["tools"])
    assert out[2]["result"]["isError"] and str(tmp_path) in out[2]["result"]["content"][0]["text"]


@pytest.mark.skipif(NODE is None or not (ROOT / ".venv").is_dir(), reason="需要 node 和带 .venv 的源码文件夹")
def test_launcher_hands_over_to_ecsuite():
    out = _talk(f'"{ROOT}"', INIT, READY, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "ecsuite_schema", "arguments": {"command_name": "ecsuite_fit"}}})
    info = out[0]["result"]["serverInfo"]
    assert (info["name"], info["version"]) == ("ecsuite", __version__)
    assert out[1]["result"]["tools"] == json.loads((PLUGIN / "tools.json").read_text(encoding="utf-8"))
    assert json.loads(out[2]["result"]["content"][0]["text"])["ok"]
