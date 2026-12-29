# -*- coding: utf-8 -*-
"""ECSuite stdio MCP 服务测试。全部使用合成数据。"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import anyio
import pytest
from PIL import Image

from conftest import make_cv_excel, make_eis_excel, write_spectra
from ecsuite import cli, mcp_server

REPO_ROOT = Path(__file__).resolve().parent.parent


def _server_params(cwd: Path | None = None, **extra_env):
    from mcp.client.stdio import StdioServerParameters

    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["MPLBACKEND"] = "Agg"
    # 确保即使在仓库外的 cwd 启动，测试进程也能找到 ecsuite
    old_py = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{REPO_ROOT}{os.pathsep}{old_py}" if old_py else str(REPO_ROOT)
    env.update(extra_env)
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "ecsuite", "mcp"],
        env=env,
        cwd=str(cwd) if cwd is not None else None,
    )


def _run_cli_direct(argv: list[str]) -> tuple[int, dict]:
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", MPLBACKEND="Agg")
    proc = subprocess.run(
        [sys.executable, "-m", "ecsuite", *argv, "--ascii"],
        cwd=str(REPO_ROOT),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    return proc.returncode, json.loads(proc.stdout)


def _parse_tool_json(res) -> dict:
    assert res.content, "工具未返回内容"
    text = res.content[0].text
    return json.loads(text)


# ------------------------------------------------------------------ 1. 入口与隔离
def test_import_cli_does_not_import_mcp():
    code = (
        "import sys; import ecsuite.cli; "
        "bad = [k for k in sys.modules if k == 'mcp' or k.startswith('mcp.')]; "
        "assert not bad, bad; print('OK')"
    )
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert proc.returncode == 0, proc.stderr
    assert "OK" in proc.stdout


def test_mcp_help_and_missing_mcp_message():
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    p_help = subprocess.run(
        [sys.executable, "-m", "ecsuite", "mcp", "-h"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert p_help.returncode == 0
    assert "MCP" in p_help.stdout

    # 主 --help epilog 提到 mcp，schema 中不包含 mcp
    p_main_help = subprocess.run(
        [sys.executable, "-m", "ecsuite", "--help"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert p_main_help.returncode == 0
    assert "mcp" in p_main_help.stdout.lower()

    rc, schema_data = _run_cli_direct(["schema"])
    assert rc == 0
    assert "mcp" not in schema_data["result"]["commands"]

    # 模拟未安装 mcp 包
    code = (
        "import sys; sys.modules['mcp'] = None; "
        "from ecsuite import cli; "
        "raise SystemExit(cli.main(['mcp']))"
    )
    p_missing = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert p_missing.returncode == 1
    assert "mcp" in p_missing.stderr.lower()


# ------------------------------------------------------------------ 2. 工具列表与 argparse 严格一致
def test_tools_match_cli_argparse():
    _, sub_map = cli._build_parser()
    tools, cmd_map = mcp_server._build_tools_registry()
    tool_map = {t.name.removeprefix("ecsuite_"): t for t in tools}
    assert all(t.name.startswith("ecsuite_") for t in tools)

    expected_names = {name.replace("-", "_") for name in sub_map} | {"show_figure", "job"}
    assert set(tool_map.keys()) == expected_names
    assert set(cmd_map.keys()) == {"ecsuite_" + name.replace("-", "_") for name in sub_map}

    hidden = {"quiet", "ascii", "json_file", "debug", "help"}
    readonly = {"schema", "inspect", "show_figure"}

    for cmd_name, sp in sub_map.items():
        tname = cmd_name.replace("-", "_")
        tool = tool_map[tname]
        schema = tool.input_schema
        assert schema["additionalProperties"] is False

        expected_props = set()
        expected_req = []
        for act in sp._actions:
            if isinstance(act, (argparse._HelpAction, argparse._VersionAction)):
                continue
            if act.dest in hidden:
                assert act.dest not in schema["properties"]
                continue
            expected_props.add(act.dest)
            is_pos = not act.option_strings
            is_req = bool(act.required) if not is_pos else act.nargs not in ("?", "*")
            if is_req:
                expected_req.append(act.dest)

        assert set(schema["properties"].keys()) == expected_props, f"{tname} 参数与 argparse 不一致"
        assert sorted(schema.get("required", [])) == sorted(expected_req), f"{tname} required 不一致"
        assert "overwrite" in schema["properties"]
        assert "同意覆盖" in schema["properties"]["overwrite"]["description"]

        ann = tool.annotations
        assert ann is not None
        assert ann.open_world_hint is False
        if tname in readonly:
            assert ann.read_only_hint is True
        else:
            assert ann.read_only_hint is False
            assert ann.destructive_hint is True

    # 关键特殊类型校验
    assert tool_map["cv_kinetics"].input_schema["properties"]["ox_range"]["minItems"] == 2
    assert tool_map["cv_kinetics"].input_schema["properties"]["ox_range"]["maxItems"] == 2
    assert tool_map["inspect"].input_schema["properties"]["paths"]["minItems"] == 1
    assert tool_map["cv_map"].input_schema["properties"]["paper"]["enum"] == ["pdf", "svg", "pdf,svg"]
    assert "anyOf" in tool_map["cv_map"].input_schema["properties"]["pick"]
    assert tool_map["arrhenius"].input_schema["properties"]["r"]["items"]["type"] == "array"
    part_item = tool_map["eis_drt"].input_schema["properties"]["part"]["items"]
    assert part_item["type"] == "object"
    assert set(part_item["properties"].keys()) == {"path", "initial", "direction"}
    assert part_item["additionalProperties"] is False
    assert tool_map["method"].input_schema["properties"]["set"]["type"] == "object"
    assert "params" in tool_map["method"].input_schema["properties"]

    sf = tool_map["show_figure"]
    assert sf.annotations.read_only_hint is True
    assert sf.annotations.open_world_hint is False
    assert sf.input_schema["additionalProperties"] is False


# ------------------------------------------------------------------ 3. K=V 往返与截短单元测试
def test_kv_roundtrip_types_and_unicode():
    parser, sub_map = cli._build_parser()
    kv_in = {
        "str_num": "1",
        "str_bool": "true",
        "str_null": "null",
        "str_space": "hello world",
        "str_cn": "中文 测试 含空格",
        "str_dash": "-abc",
        "str_quote": 'a "quoted" \\ path',
        "int_val": 3,
        "float_val": 0.25,
        "list_val": [0.1, 0.5],
        "nested_list": [[0.001, 2], [0.005, 3]],
        "bool_true": True,
        "bool_false": False,
        "null_val": None,
        "dict_val": {"x": 1, "y": "2"},
    }
    argv = mcp_server._build_cli_argv(
        "method",
        {"kind": "battery", "instrument": "neware", "dry_run": True, "set": kv_in},
        sub_map["method"],
    )
    ns = parser.parse_args(argv)
    parsed = cli._parse_kv_pairs(ns.set, option_name="--set")
    assert parsed == kv_in
    # 严格校验类型（特别是 "1" 仍是 str，True 不是 int）
    assert type(parsed["str_num"]) is str
    assert type(parsed["str_bool"]) is str
    assert type(parsed["str_null"]) is str
    assert type(parsed["int_val"]) is int
    assert type(parsed["bool_true"]) is bool
    assert parsed["null_val"] is None


def test_truncate_payload_keeps_error_and_warnings():
    big_rows = [{"i": i, "text": f"数据行_{i}_" + "x" * 40} for i in range(2500)]
    payload = {
        "ok": True,
        "command": "cycler",
        "version": "1.12.0",
        "outputs": ["D:/out/res.zip"],
        "warnings": ["重要警告：请告知用户"],
        "error": {"type": "None", "message": "保留错误字段"},
        "result": {"rows": big_rows, "summary": "ok"},
    }
    raw_text = mcp_server._truncate_payload(payload, output_arg="D:/out")
    assert len(raw_text) <= mcp_server.MAX_JSON_CHARS
    parsed = json.loads(raw_text)
    assert parsed["warnings"] == payload["warnings"]
    assert parsed["error"] == payload["error"]
    assert "truncated" in parsed
    assert parsed["truncated"]["fields"][0]["path"] == "result.rows"
    assert parsed["truncated"]["fields"][0]["kept_length"] < len(big_rows)
    assert "D:/out/res.zip" in parsed["truncated"]["where_full"]

    # 未给 output 时应提示传 output 或缩小范围
    payload_no_out = dict(payload, outputs=[])
    parsed2 = json.loads(mcp_server._truncate_payload(payload_no_out, output_arg=None))
    assert "output" in parsed2["truncated"]["where_full"]


# ------------------------------------------------------------------ 4. show_figure（PNG / ZIP / 拒绝非 PNG）
def test_show_figure_png_zip_and_rejects(tmp_path):
    big_png = tmp_path / "大图 中文.png"
    img = Image.new("RGB", (2400, 1200), color=(40, 120, 200))
    img.save(big_png, format="PNG")
    before_bytes = big_png.read_bytes()

    res = mcp_server._handle_show_figure({"path": str(big_png), "max_width": 600})
    assert res.is_error is False
    img_block = res.content[0]
    assert img_block.type == "image" and img_block.mime_type == "image/png"
    decoded = Image.open(io.BytesIO(base64.b64decode(img_block.data)))
    assert decoded.size == (600, 300)
    assert big_png.read_bytes() == before_bytes

    # ZIP：不传 member 返回清单；传 member 返回图
    zpath = tmp_path / "figs.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("sub/a.png", before_bytes)
        zf.writestr("notes.txt", b"hello")

    res_list = mcp_server._handle_show_figure({"path": str(zpath)})
    assert res_list.is_error is False
    info = json.loads(res_list.content[0].text)
    assert info["png_members"] == ["sub/a.png"]

    res_member = mcp_server._handle_show_figure({"path": str(zpath), "member": "sub/a.png", "max_width": 400})
    assert res_member.is_error is False
    dec2 = Image.open(io.BytesIO(base64.b64decode(res_member.content[0].data)))
    assert dec2.size == (400, 200)

    # 非 PNG / 假 PNG / 越界 max_width 拒绝
    txt_file = tmp_path / "not_img.txt"
    txt_file.write_text("abc", encoding="utf-8")
    assert mcp_server._handle_show_figure({"path": str(txt_file)}).is_error is True

    fake_png = tmp_path / "fake.png"
    fake_png.write_text("not a png", encoding="utf-8")
    assert mcp_server._handle_show_figure({"path": str(fake_png)}).is_error is True

    assert mcp_server._handle_show_figure({"path": str(big_png), "max_width": 100}).is_error is True
    assert mcp_server._handle_show_figure({"path": str(big_png), "max_width": 3000}).is_error is True


# ------------------------------------------------------------------ 5. 端到端 stdio 协议 + 结果一致 + 取消 + paper 隔离
def test_stdio_e2e_modern_legacy_and_commands(tmp_path):
    from mcp.client import Client
    from mcp.client.stdio import stdio_client
    from mcp.client.session import ClientSession
    import mcp.types as types

    # 准备含中文与空格的合成数据目录 & 外部启动 cwd
    data_dir = tmp_path / "数据 目录"
    data_dir.mkdir()
    other_cwd = tmp_path / "外部 工作目录"
    other_cwd.mkdir()

    cv_xlsx = make_cv_excel(data_dir / "合成 CV.xlsx", n_seg=3)
    eis_dir = write_spectra(data_dir / "eis_2条", n=2)
    # drt 目录用 2 条谱（加快测试）
    spec_file = sorted(eis_dir.glob("*.txt"))[0]
    eis_xlsx = make_eis_excel(data_dir / "eis.xlsx", n_freq=15)

    # 5a. 新协议（2026-07-28）全量验证
    async def run_modern():
        async with Client(_server_params(cwd=other_cwd), mode="2026-07-28") as client:
            listed = await client.list_tools()
            names = {t.name.removeprefix("ecsuite_") for t in listed.tools}
            assert {"inspect", "cv", "fit", "drt", "arrhenius", "method", "schema", "show_figure"} <= names

            # inspect 对照
            r_ins = await client.call_tool("ecsuite_inspect", {"paths": [str(cv_xlsx), str(eis_xlsx)]})
            assert r_ins.is_error is False
            rc, direct_ins = _run_cli_direct(["inspect", str(cv_xlsx), str(eis_xlsx)])
            assert rc == 0
            assert _parse_tool_json(r_ins)["result"] == direct_ins["result"]

            # cv 对照 + 覆盖保护
            cv_out_mcp = tmp_path / "cv out mcp"
            cv_out_cli = tmp_path / "cv out cli"
            r_cv = await client.call_tool("ecsuite_cv", {"paths": [str(cv_xlsx)], "output": str(cv_out_mcp), "no_figures": True})
            assert r_cv.is_error is False
            rc_cv, direct_cv = _run_cli_direct(["cv", str(cv_xlsx), "-o", str(cv_out_cli), "--no-figures"])
            assert rc_cv == 0
            mcp_cv_j = _parse_tool_json(r_cv)
            assert mcp_cv_j["result"]["segments"] == direct_cv["result"]["segments"]
            assert mcp_cv_j["result"]["extrema_rows"] == direct_cv["result"]["extrema_rows"]

            # 覆盖保护：再次写入相同目录应 isError 且原文件不变
            zip_file = Path(mcp_cv_j["result"]["zip_path"])
            orig_bytes = zip_file.read_bytes()
            r_cv_dup = await client.call_tool("ecsuite_cv", {"paths": [str(cv_xlsx)], "output": str(cv_out_mcp), "no_figures": True})
            assert r_cv_dup.is_error is True
            assert _parse_tool_json(r_cv_dup)["error"]["type"] == "OutputExists"
            assert zip_file.read_bytes() == orig_bytes

            # overwrite=True 有效
            r_cv_ov = await client.call_tool(
                "ecsuite_cv",
                {"paths": [str(cv_xlsx)], "output": str(cv_out_mcp), "no_figures": True, "overwrite": True},
            )
            assert r_cv_ov.is_error is False

            # fit 对照
            r_fit = await client.call_tool("ecsuite_fit", {"paths": [str(spec_file)], "circuit": "double_wo", "no_origin": True})
            assert r_fit.is_error is False
            rc_fit, direct_fit = _run_cli_direct(["fit", str(spec_file), "--circuit", "double_wo", "--no-origin"])
            assert rc_fit == 0
            assert _parse_tool_json(r_fit)["result"] == direct_fit["result"]

            # drt 对照 + progress 通知
            progress_msgs: list[str] = []

            async def on_progress(progress, total, message):
                if message:
                    progress_msgs.append(message)

            drt_out_mcp = tmp_path / "drt mcp"
            drt_out_cli = tmp_path / "drt cli"
            r_drt = await client.call_tool(
                "ecsuite_drt",
                {"folder": str(eis_dir), "output": str(drt_out_mcp), "set": {"lambda_reg": 0.001}, "no_origin": True},
                progress_callback=on_progress,
            )
            assert r_drt.is_error is False
            rc_drt, direct_drt = _run_cli_direct(
                ["drt", str(eis_dir), "-o", str(drt_out_cli), "--set", "lambda_reg=0.001", "--no-origin"]
            )
            assert rc_drt == 0
            m_drt = _parse_tool_json(r_drt)["result"]
            d_drt = direct_drt["result"]
            assert m_drt["ok_count"] == 2
            assert {**m_drt, "zip_path": ""} == {**d_drt, "zip_path": ""}
            with zipfile.ZipFile(m_drt["zip_path"]) as a, zipfile.ZipFile(d_drt["zip_path"]) as b:
                assert a.namelist() == b.namelist()
                curves = [n for n in a.namelist() if n.endswith((".csv", ".txt")) and "parameters" not in n]
                assert curves and all(a.read(n) == b.read(n) for n in curves)
            assert progress_msgs, "DRT 期间未收到 progress 通知"

            # show_figure 读导出的 DRT ZIP
            r_list = await client.call_tool("ecsuite_show_figure", {"path": m_drt["zip_path"]})
            assert r_list.is_error is False
            pngs = _parse_tool_json(r_list)["png_members"]
            assert pngs
            r_img = await client.call_tool("ecsuite_show_figure", {"path": m_drt["zip_path"], "member": pngs[0], "max_width": 600})
            assert r_img.is_error is False
            assert r_img.content[0].type == "image"

            # arrhenius：负数温度（含科学计数法）+ 多组 r + paper 隔离
            arr_out1 = tmp_path / "arr1"
            arr_out2 = tmp_path / "arr2"
            r_arr1 = await client.call_tool(
                "ecsuite_arrhenius",
                {
                    "t": [-10.0, -1e-2, 25.0, 45.0],
                    "r": [[120.0, 90.0, 40.0, 20.0], [30.0, 22.0, 12.0, 7.0]],
                    "names": ["Rct", "Rsei"],
                    "output": str(arr_out1),
                    "paper": "pdf",
                },
            )
            assert r_arr1.is_error is False
            rc_arr, direct_arr = _run_cli_direct([
                "arrhenius",
                "--t", "-10.0", " -0.01", "25.0", "45.0",
                "--r", "120.0", "90.0", "40.0", "20.0",
                "--r", "30.0", "22.0", "12.0", "7.0",
                "--names", "Rct", "Rsei",
            ])
            assert rc_arr == 0
            assert _parse_tool_json(r_arr1)["result"] == direct_arr["result"]
            assert any("_论文图" in p.name for p in arr_out1.iterdir())

            # 下一次不传 paper，不能串入上次的论文图设置
            r_arr2 = await client.call_tool(
                "ecsuite_arrhenius",
                {
                    "t": [5.0, 25.0, 45.0],
                    "r": [[90.0, 40.0, 20.0]],
                    "output": str(arr_out2),
                },
            )
            assert r_arr2.is_error is False
            assert not any("_论文图" in p.name for p in arr_out2.iterdir())

            # method dry_run（set 用对象）
            method_set = {
                "program": "rate",
                "first": "discharge",
                "v_low": 0.01,
                "v_high": 2.0,
                "mass_mg": 1.5,
                "spec_cap": 372,
                "rates": [0.1, 0.5],
                "per_rate": 2,
                "name": "MCP_TEST",
            }
            r_m = await client.call_tool(
                "ecsuite_method",
                {"kind": "battery", "instrument": "neware", "dry_run": True, "set": method_set},
            )
            assert r_m.is_error is False
            rc_m, direct_m = _run_cli_direct([
                "method", "battery", "--instrument", "neware", "--dry-run",
                "--set", 'program="rate"', "--set", 'first="discharge"',
                "--set", "v_low=0.01", "--set", "v_high=2.0",
                "--set", "mass_mg=1.5", "--set", "spec_cap=372",
                "--set", "rates=[0.1,0.5]", "--set", "per_rate=2",
                "--set", 'name="MCP_TEST"',
            ])
            assert rc_m == 0
            assert _parse_tool_json(r_m)["result"] == direct_m["result"]

            # 未知参数返回 isError
            r_bad = await client.call_tool("ecsuite_schema", {"bad_param": 1})
            assert r_bad.is_error is True

    anyio.run(run_modern)

    # 5b. 旧握手（2025-11-25）
    async def run_legacy():
        async with Client(_server_params(cwd=other_cwd), mode="legacy") as client:
            assert client.protocol_version == "2025-11-25"
            listed = await client.list_tools()
            assert any(t.name == "ecsuite_schema" for t in listed.tools)
            res = await client.call_tool("ecsuite_schema", {"command_name": "fit"})
            assert res.is_error is False
            assert _parse_tool_json(res)["result"]["command"]["name"] == "fit"

    anyio.run(run_legacy)

    # 5c. 更早握手版本（2024-11-05）
    async def run_old_handshake():
        async with stdio_client(_server_params(cwd=other_cwd)) as (r, w):
            async with ClientSession(r, w) as session:
                init_raw = await session.send_request(
                    types.InitializeRequest(
                        params=types.InitializeRequestParams(
                            protocol_version="2024-11-05",
                            capabilities=types.ClientCapabilities(),
                            client_info=types.Implementation(name="old-client", version="0.1"),
                        )
                    ),
                    types.InitializeResult,
                )
                assert init_raw.protocol_version == "2024-11-05"
                assert init_raw.instructions
                await session.send_notification(types.InitializedNotification())
                listed = await session.list_tools()
                assert any(t.name == "ecsuite_inspect" for t in listed.tools)
                res = await session.call_tool("ecsuite_inspect", {"paths": [str(cv_xlsx)]})
                assert res.is_error is False

    anyio.run(run_old_handshake)


# ------------------------------------------------------------------ 6. 取消测试（含子进程树清理 + 服务继续可用）
def test_child_waits_until_it_is_in_the_job(tmp_path, monkeypatch):
    """电脑忙的时候，子进程不能在挂进 Job 之前就开始运行（否则它生出的进程取消时杀不掉）。"""
    if mcp_server.win32job is None:
        pytest.skip("需要 pywin32")
    started = tmp_path / "started"
    assign, early = mcp_server._assign_win_job, []

    def slow_assign(pid, job):
        time.sleep(1.5)
        early.append(started.exists())
        return assign(pid, job)

    monkeypatch.setattr(mcp_server, "_assign_win_job", slow_assign)
    proc, job = mcp_server._spawn_popen([sys.executable, "-c", f"open({str(started)!r}, 'w').close()"], dict(os.environ))
    try:
        assert proc.wait(20) == 0
    finally:
        mcp_server._terminate_tree_sync(proc.pid, job, proc)
        proc.stdout.close()
        proc.stderr.close()
    assert early == [False] and started.exists()


def test_cancel_kills_subprocess_tree_and_keeps_server_alive(tmp_path):
    # 直接测试 _run_cli_subprocess 取消时会连同孙进程一起结束
    pid_file = tmp_path / "child_pids.json"
    code = f"""
import json, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
with open({str(pid_file)!r}, "w", encoding="utf-8") as fh:
    json.dump({{"parent": __import__("os").getpid(), "child": child.pid}}, fh)
time.sleep(60)
"""

    def _pid_alive(pid: int) -> bool:
        proc = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return f'"{pid}"' in proc.stdout

    async def run_cancel_tree():
        orig_builder = mcp_server._build_subprocess_cmd_and_env
        try:
            mcp_server._build_subprocess_cmd_and_env = lambda argv: ([sys.executable, "-c", code], dict(os.environ))
            with anyio.CancelScope() as scope:
                async with anyio.create_task_group() as tg:
                    async def killer():
                        deadline = anyio.current_time() + 10.0
                        while not pid_file.exists() and anyio.current_time() < deadline:
                            await anyio.sleep(0.05)
                        assert pid_file.exists(), "子进程未按时写出 PID 文件"
                        await anyio.sleep(0.1)
                        scope.cancel()

                    tg.start_soon(killer)
                    await mcp_server._run_cli_subprocess(["fake"], [])
        finally:
            mcp_server._build_subprocess_cmd_and_env = orig_builder

    anyio.run(run_cancel_tree)
    pids = json.loads(pid_file.read_text(encoding="utf-8"))
    # 给 Windows 一点回收时间
    for _ in range(20):
        if not _pid_alive(pids["parent"]) and not _pid_alive(pids["child"]):
            break
        time.sleep(0.1)
    assert not _pid_alive(pids["parent"]), f"父子进程未被杀死: {pids}"
    assert not _pid_alive(pids["child"]), f"孙进程未被杀死: {pids}"

    # 端到端 MCP 会话取消一个长 DRT，之后同一会话继续调用 schema 正常
    from mcp.client import Client

    big_drt = tmp_path / "cancel_drt_in"
    write_spectra(big_drt, n=15)
    drt_out = tmp_path / "cancel_drt_out"

    async def run_session_cancel():
        async with Client(_server_params(), mode="legacy") as client:
            with anyio.move_on_after(0.6) as sc:                 # 子进程光导入计算库就不止 0.6 s
                await client.call_tool("ecsuite_drt", {"folder": str(big_drt), "output": str(drt_out), "no_origin": True})
            assert sc.cancelled_caught
            with anyio.fail_after(20):                           # 同一时间只算一个：没取消掉的话这里要等 DRT 跑完
                res = await client.call_tool("ecsuite_schema", {"command_name": "inspect"})
            assert res.is_error is False
            assert _parse_tool_json(res)["result"]["command"]["name"] == "inspect"

    anyio.run(run_session_cancel)
    time.sleep(1)
    assert not drt_out.exists() or not any(drt_out.rglob("*.zip")), "取消之后 DRT 还在写结果"


# ------------------------------------------------------------------ 7. 路径和命令名
def test_paths_must_be_absolute():
    """服务的当前目录由客户端决定，相对路径会读错或写错地方。"""
    _, sub_map = cli._build_parser()
    build = mcp_server._build_cli_argv
    here = str(REPO_ROOT / "a.txt")
    for name, args in [
        ("inspect", {"paths": ["a.txt"]}),
        ("fit", {"paths": [here], "output": "out"}),
        ("drt", {"folder": "eis", "output": here}),
        ("diffusion", {"extrema": "x.xlsx", "v": [0.1], "seg": [1], "n": 1, "area": 1, "conc": 1}),
        ("eis-drt", {"output": here, "part": [{"path": "a.xlsx", "initial": 0, "direction": "auto"}]}),
        ("method", {"kind": "cv", "instrument": "chi", "params": "p.json"}),
    ]:
        with pytest.raises(ValueError, match="绝对路径"):
            build(name, args, sub_map[name])
    assert mcp_server._handle_show_figure({"path": "a.png"}).is_error is True


def test_every_path_argument_is_checked():
    """命令行以后加了新的路径参数，这里会提醒把它加进 _PATH_DESTS。"""
    _, sub_map = cli._build_parser()
    found = {a.dest for sp in sub_map.values() for a in mcp_server._iter_exposed_actions(sp)
             if a.type is None and not isinstance(a, argparse._StoreTrueAction)
             and any(k in (a.help or "") for k in ("文件夹", "路径", "文件（", "CV 文件", "充放电文件"))}
    assert found - {"part", "name"} == set(mcp_server._PATH_DESTS)


def test_schema_accepts_tool_names():
    parser, sub_map = cli._build_parser()
    tools, _ = mcp_server._build_tools_registry()
    names = next(t for t in tools if t.name == "ecsuite_schema").input_schema["properties"]["command_name"]["enum"]
    assert "ecsuite_cv_map" in names and len(names) == len(sub_map)
    for n in names:
        argv = mcp_server._build_cli_argv("schema", {"command_name": n}, sub_map["schema"])
        assert parser.parse_args(argv).command_name in sub_map


@pytest.mark.skipif(sys.platform != "win32", reason="只有 Windows 有盘符")
def test_linux_style_paths_become_windows_paths(tmp_path):
    f = tmp_path / "数据 a.txt"
    drive, rest = os.path.splitdrive(str(f))
    for prefix in ("/", "/mnt/"):
        assert mcp_server._local_path("x", prefix + drive[0].lower() + rest.replace("\\", "/")) == drive[0].upper() + ":" + rest
    for bad in ("/home/u/a.txt", "a.txt", "\\a.txt", "E:a.txt"):
        with pytest.raises(ValueError):
            mcp_server._local_path("x", bad)


# ------------------------------------------------------------------ 8. 算得久的任务
def test_long_job_returns_id_then_result(tmp_path):
    from mcp.client import Client

    folder = write_spectra(tmp_path / "in", n=2)

    async def run():
        async with Client(_server_params(ECSUITE_MCP_WAIT="0.3"), mode="2026-07-28") as client:
            async def call(name, **args):
                res = await client.call_tool(name, args)
                return res.is_error, _parse_tool_json(res)

            async def finish(job_id):
                with anyio.fail_after(60):
                    while True:
                        err, d = await call("ecsuite_job", job_id=job_id)
                        if d.get("status") not in ("running", "queued"):
                            return err, d

            _, first = await call("ecsuite_drt", folder=str(folder), output=str(tmp_path / "o1"), no_origin=True)
            _, second = await call("ecsuite_drt", folder=str(folder), output=str(tmp_path / "o2"), no_origin=True)
            _, third = await call("ecsuite_drt", folder=str(folder), output=str(tmp_path / "o3"), no_origin=True)
            assert first["status"] == "running" and first["job_id"] and "ecsuite_job" in first["next"]
            assert second["status"] == third["status"] == "queued"

            err, d = await call("ecsuite_job", job_id=second["job_id"], cancel=True)   # 停掉排队的，不影响正在算的
            assert err and d["error"]["type"] == "Cancelled"
            err, d = await finish(first["job_id"])
            assert not err and d["result"]["ok_count"] == 2
            assert (await call("ecsuite_job", job_id=first["job_id"]))[1] == d         # 结果可以再取一次
            err, d = await finish(third["job_id"])
            assert not err and d["result"]["ok_count"] == 2
            assert not (tmp_path / "o2").exists()
            assert (await call("ecsuite_job", job_id="nope"))[0]

    anyio.run(run)
