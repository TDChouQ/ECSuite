# -*- coding: utf-8 -*-
"""
ECSuite stdio MCP 服务（基于官方 mcp 2.x 低层 Server）。

设计原则：
- 工具定义从 cli._build_parser() 自动生成，命令行加参数后工具自动同步。
- 每次工具调用开一个独立子进程执行命令行（可取消、隔离全局状态与内存），同一时间只运行一个。
- stdout 仅输出 MCP 协议内容，日志全部走 stderr。
- 仅在用户显式运行 `ecsuite mcp` 时延迟导入，不影响 `import ecsuite.cli` 或界面版。
"""
from __future__ import annotations

import argparse
import base64
import copy
import ctypes
import io
import json
import logging
import math
import os
import re
import secrets
import subprocess
import sys
import threading
import zipfile
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import anyio
import anyio.abc
import mcp.server.stdio
import mcp.types as types
from mcp.server.lowlevel import Server

from . import APP_NAME, __version__, cli

logger = logging.getLogger(__name__)

# 工具返回 JSON 字符上限（紧凑格式）
MAX_JSON_CHARS = 60_000

# 工具名前缀：不同软件的工具常常排在同一个列表里，不加前缀会重名、也看不出是谁的
PREFIX = "ecsuite_"

# 一次调用最多等多久（秒）。有些客户端单次调用超过约 1 分钟就断开，算得久的先返回 job_id
WAIT_SECONDS = float(os.environ.get("ECSUITE_MCP_WAIT", "45"))
MAX_FINISHED_JOBS = 20

# 命令行说明之外，AI 单看工具列表时还需要知道的
_NOTES = {
    "inspect": "处理数据前先用它看文件是什么数据、能做什么。东华、辰华的 CV / EIS，蓝电 .cex，新威 .ndax / .nda",
    "schema": "查某个工具的全部参数：DRT / GITT / 测试方法的 set 字段、EIS 电路模板",
    "eis-drt": "原位 EIS 一步做到 DRT",
    "fit": "每条谱都要看 status 和 warnings；不给 output 时只返回结果",
    "cycler": "循环、倍率、dQ/dV、GITT；不给 output 时只返回结果",
    "method": "辰华、东华、新威、蓝电；首次使用要在仪器电脑上逐步核对",
}

# 隐藏的通用选项（由服务内部控制或 MCP 不需要暴露）
_HIDDEN_DESTS = frozenset({"quiet", "ascii", "json_file", "debug", "help"})

# 确实不写文件的只读工具
_READONLY_TOOLS = frozenset({"schema", "inspect", "show_figure", "job"})

# 给模型看的服务说明（控制在 10 行以内）
SERVER_INSTRUCTIONS = "\n".join([
    "ECSuite 处理电化学工作站（东华、辰华）和电池测试仪（蓝电、新威）的数据。",
    "1. 先用 ecsuite_inspect 看数据是什么，不确定参数时用 ecsuite_schema。",
    "2. 路径用绝对路径；输出放到新建的文件夹里。",
    "3. 不改原始数据；只有用户明确同意覆盖时，才把 overwrite 设为 true。",
    "4. 结果里的 warnings 要如实告诉用户；EIS 拟合要逐条看各谱的 status 和 warnings。",
    "5. 算得久时会先返回 job_id，用 ecsuite_job 取结果，不要重复提交。",
    "6. 生成的测试方法首次使用前，要在仪器电脑上逐步核对。",
    "7. 导出的图（PNG，或 ZIP 里的 PNG）用 ecsuite_show_figure 看。",
])

# 值是文件或文件夹路径的参数
_PATH_DESTS = frozenset({"paths", "input", "folder", "extrema", "params", "output"})

_DIRECTIONS = ("auto", "charge", "discharge", "initial")
_PAPER_CHOICES = ("pdf", "svg", "pdf,svg")
_OVERWRITE_DESC = "只有用户同意覆盖时才设为 true。"

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)

# Windows Job Object 支持（用于取消/断开时连同子进程一起结束）
if sys.platform == "win32":
    try:
        import win32api
        import win32con
        import win32job
    except ImportError:
        win32api = win32con = win32job = None
else:
    win32api = win32con = win32job = None

_CREATE_NO_WINDOW = 0x08000000
_CREATE_SUSPENDED = 0x00000004


# ------------------------------------------------------------------ Schema 生成
def _is_kv_action(act: argparse.Action) -> bool:
    return isinstance(act, argparse._AppendAction) and isinstance(act.metavar, str) and "=" in act.metavar


def _is_part_action(act: argparse.Action) -> bool:
    return (
        isinstance(act, argparse._AppendAction)
        and act.nargs == 3
        and act.dest == "part"
    )


def _is_paper_action(act: argparse.Action) -> bool:
    return act.type is cli._parse_paper or act.dest == "paper"


def _is_pick_action(act: argparse.Action) -> bool:
    return act.type is cli._parse_pick or act.dest == "pick"


def _scalar_schema(act: argparse.Action) -> dict[str, Any]:
    if act.type is int:
        s: dict[str, Any] = {"type": "integer"}
    elif act.type is float:
        s = {"type": "number"}
    else:
        s = {"type": "string"}
    if act.choices is not None:
        s["enum"] = list(act.choices)
    return s


def _action_to_property(act: argparse.Action) -> dict[str, Any]:
    """把单个 argparse.Action 转成 JSON Schema 属性定义。"""
    desc = act.help or ""

    if act.dest == "overwrite":
        return {"type": "boolean", "default": False, "description": _OVERWRITE_DESC}

    if _is_paper_action(act):
        return {
            "type": "string",
            "enum": list(_PAPER_CHOICES),
            "description": desc or "每张图额外导出的论文图格式：pdf、svg 或 pdf,svg",
        }

    if _is_pick_action(act):
        return {
            "anyOf": [
                {"type": "integer", "minimum": 1},
                {"type": "string", "enum": ["last", "first"]},
            ],
            "default": "last",
            "description": desc or "每个扫速选哪一圈：last / first / 正整数",
        }

    if _is_part_action(act):
        return {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "数据文件或文件夹绝对路径"},
                    "initial": {"type": "integer", "minimum": 0, "description": "初始段数"},
                    "direction": {
                        "type": "string",
                        "enum": list(_DIRECTIONS),
                        "description": "测量方向",
                    },
                },
                "required": ["path", "initial", "direction"],
                "additionalProperties": False,
            },
            "description": desc,
        }

    if _is_kv_action(act):
        if act.metavar == "NAME=VAL":
            schema: dict[str, Any] = {"type": "object", "additionalProperties": {"type": "number"}}
            hint = '（JSON 对象，如 {"R1": 3.0}）'
        else:
            schema = {"type": "object", "additionalProperties": True}
            hint = '（JSON 对象，如 {"rates": [0.1, 0.5]}）'
        schema["description"] = f"{desc}{hint}" if desc else hint
        return schema

    if isinstance(act, (argparse._StoreTrueAction, argparse._StoreFalseAction)):
        prop: dict[str, Any] = {"type": "boolean"}
        if act.default is not argparse.SUPPRESS and act.default is not None:
            prop["default"] = bool(act.default)
        if desc:
            prop["description"] = desc
        return prop

    if isinstance(act, argparse._AppendAction) and act.nargs == "+":
        prop = {
            "type": "array",
            "minItems": 1,
            "items": {"type": "array", "minItems": 1, "items": _scalar_schema(act)},
        }
        if desc:
            prop["description"] = desc
        return prop

    if isinstance(act, argparse._AppendAction) and isinstance(act.nargs, int):
        prop = {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "array",
                "minItems": act.nargs,
                "maxItems": act.nargs,
                "items": _scalar_schema(act),
            },
        }
        if desc:
            prop["description"] = desc
        return prop

    if act.nargs == "+":
        prop = {"type": "array", "minItems": 1, "items": _scalar_schema(act)}
    elif act.nargs == "*":
        prop = {"type": "array", "items": _scalar_schema(act)}
    elif isinstance(act.nargs, int):
        prop = {
            "type": "array",
            "minItems": act.nargs,
            "maxItems": act.nargs,
            "items": _scalar_schema(act),
        }
    else:
        prop = _scalar_schema(act)

    if act.default is not argparse.SUPPRESS and act.default is not None:
        prop["default"] = cli._to_jsonable(act.default)
    if desc:
        prop["description"] = desc
    return prop


def _iter_exposed_actions(sp: argparse.ArgumentParser) -> list[argparse.Action]:
    out: list[argparse.Action] = []
    for act in sp._actions:
        if isinstance(act, (argparse._HelpAction, argparse._VersionAction)):
            continue
        if act.dest in _HIDDEN_DESTS:
            continue
        out.append(act)
    return out


def _annotations_for(tool_name: str) -> types.ToolAnnotations:
    if tool_name.removeprefix(PREFIX) in _READONLY_TOOLS:
        return types.ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            open_world_hint=False,
        )
    return types.ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        open_world_hint=False,
    )


def _build_show_figure_tool() -> types.Tool:
    return types.Tool(
        name=PREFIX + "show_figure",
        description="ECSuite：读取本机 PNG 图片或 ZIP 中的 PNG 图片并返回图片内容（只读，不写文件）。若 path 指向 .zip 且未给 member，则返回 ZIP 内的 PNG 清单。",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "已存在的 .png 或 .zip 文件绝对路径"},
                "member": {"type": "string", "description": "当 path 为 .zip 时指定其中的 PNG 成员名；省略则返回清单"},
                "max_width": {
                    "type": "integer",
                    "minimum": 200,
                    "maximum": 2000,
                    "default": 1200,
                    "description": "最大宽度像素（默认 1200，范围 200～2000，按比例缩小）",
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        annotations=_annotations_for("show_figure"),
    )


def _build_job_tool() -> types.Tool:
    return types.Tool(
        name=PREFIX + "job",
        description=f"查询还没算完的 ECSuite 任务：最多等 {WAIT_SECONDS:.0f} 秒，算完返回结果，没算完返回进度。cancel 为 true 时停止它。",
        input_schema={
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "description": "其他 ecsuite 工具返回的 job_id"},
                "cancel": {"type": "boolean", "default": False, "description": "停止这个任务；已经写出的文件会留下"},
            },
            "required": ["job_id"],
            "additionalProperties": False,
        },
        annotations=_annotations_for("job"),
    )


def _build_tools_registry() -> tuple[list[types.Tool], dict[str, tuple[str, argparse.ArgumentParser]]]:
    """从 cli._build_parser() 自动构建 MCP 工具列表与映射。"""
    _, sub_map = cli._build_parser()
    tools: list[types.Tool] = []
    cmd_map: dict[str, tuple[str, argparse.ArgumentParser]] = {}

    for cmd_name, sp in sub_map.items():
        tool_name = PREFIX + cmd_name.replace("-", "_")
        props: dict[str, Any] = {}
        required: list[str] = []
        for act in _iter_exposed_actions(sp):
            props[act.dest] = _action_to_property(act)
            if act.dest == "command_name":
                props[act.dest]["enum"] = [PREFIX + name.replace("-", "_") for name in sub_map]
            is_pos = not act.option_strings
            is_req = bool(act.required) if not is_pos else act.nargs not in ("?", "*")
            if is_req:
                required.append(act.dest)

        schema: dict[str, Any] = {
            "type": "object",
            "properties": props,
            "additionalProperties": False,
        }
        if required:
            schema["required"] = required

        tools.append(
            types.Tool(
                name=tool_name,
                description="ECSuite：" + "。".join(x for x in (sp.description, _NOTES.get(cmd_name)) if x) + "。",
                input_schema=schema,
                annotations=_annotations_for(tool_name),
            )
        )
        cmd_map[tool_name] = (cmd_name, sp)

    tools += [_build_show_figure_tool(), _build_job_tool()]
    return tools, cmd_map


# ------------------------------------------------------------------ 参数转 CLI argv
def _is_int_strict(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_num_strict(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _local_path(name: str, val: str) -> str:
    """检查是绝对路径；AI 在 Linux 环境里看到的 /e/dir、/mnt/e/dir 换成 E:\\dir。

    服务的当前目录由客户端决定（可能是系统文件夹），相对路径会读错或写错地方，所以不接受。
    """
    if sys.platform == "win32":
        m = re.match(r"/(?:mnt/)?([A-Za-z])(/.*)?$", val, re.S)
        if m and os.path.isdir(f"{m[1]}:\\"):
            return f"{m[1].upper()}:" + (m[2] or "/").replace("/", "\\")
        ok = bool(os.path.splitdrive(val)[0]) and os.path.isabs(val)
    else:
        ok = os.path.isabs(val)
    if not ok:
        raise ValueError(f"参数 {name} 要用绝对路径，收到：{val!r}")
    return val


def _format_scalar(val: Any, act: argparse.Action, *, for_nargs: bool = False) -> str:
    if act.type is int:
        if not _is_int_strict(val):
            raise ValueError(f"参数 {act.dest} 需要整数，收到：{val!r}")
        return str(val)
    if act.type is float:
        if not _is_num_strict(val):
            raise ValueError(f"参数 {act.dest} 需要数字，收到：{val!r}")
        fval = float(val)
        if not math.isfinite(fval):
            raise ValueError(f"参数 {act.dest} 必须是有限数字，收到：{val!r}")
        s = repr(fval)
        # Python 3.12 argparse 的负数正则不认科学计数法（如 -1e-3），加前导空格可绕开且 float() 原样解析
        if for_nargs and s.startswith("-") and ("e" in s or "E" in s):
            return " " + s
        return s
    if not isinstance(val, str):
        raise ValueError(f"参数 {act.dest} 需要字符串，收到：{val!r}")
    if act.choices is not None and val not in act.choices:
        raise ValueError(f"参数 {act.dest} 取值无效：{val!r}，可选值：{list(act.choices)}")
    if act.dest in _PATH_DESTS:
        return _local_path(act.dest, val)
    return val


def _build_cli_argv(cmd_name: str, arguments: dict[str, Any], sp: argparse.ArgumentParser) -> list[str]:
    """将工具参数字典转换为安全传给子进程的命令行参数列表。"""
    actions = _iter_exposed_actions(sp)
    action_map = {act.dest: act for act in actions}

    unknown = [k for k in arguments if k not in action_map]
    if unknown:
        raise ValueError(f"未知参数：{', '.join(unknown)}")

    opt_tokens: list[str] = []
    pos_tokens: list[str] = []

    for act in actions:
        is_pos = not act.option_strings
        if act.dest not in arguments or arguments[act.dest] is None:
            is_req = bool(act.required) if not is_pos else act.nargs not in ("?", "*")
            if is_req:
                raise ValueError(f"缺少必填参数：{act.dest}")
            continue

        val = arguments[act.dest]
        if is_pos:
            if act.nargs in ("+", "*"):
                if not isinstance(val, list):
                    raise ValueError(f"参数 {act.dest} 需要数组")
                if act.nargs == "+" and len(val) == 0:
                    raise ValueError(f"参数 {act.dest} 至少需要 1 项")
                pos_tokens.extend(_format_scalar(x, act) for x in val)
            else:
                token = _format_scalar(val, act)
                pos_tokens.append(token.removeprefix(PREFIX).replace("_", "-") if act.dest == "command_name" else token)
            continue

        flag = max(act.option_strings, key=len)

        if act.dest == "overwrite" or isinstance(act, argparse._StoreTrueAction):
            if not isinstance(val, bool):
                raise ValueError(f"参数 {act.dest} 需要布尔值，收到：{val!r}")
            if val:
                opt_tokens.append(flag)
            continue

        if isinstance(act, argparse._StoreFalseAction):
            if not isinstance(val, bool):
                raise ValueError(f"参数 {act.dest} 需要布尔值，收到：{val!r}")
            if not val:
                opt_tokens.append(flag)
            continue

        if _is_paper_action(act):
            if not isinstance(val, str) or val not in _PAPER_CHOICES:
                raise ValueError(f"参数 {act.dest} 必须是 {_PAPER_CHOICES} 之一，收到：{val!r}")
            opt_tokens.append(f"{flag}={val}")
            continue

        if _is_pick_action(act):
            if not ((_is_int_strict(val) and val >= 1) or val in ("last", "first")):
                raise ValueError(f"参数 {act.dest} 必须是 last、first 或正整数，收到：{val!r}")
            opt_tokens.append(f"{flag}={val}")
            continue

        if _is_part_action(act):
            if not isinstance(val, list) or not val:
                raise ValueError("参数 part 需要非空对象数组")
            for idx, item in enumerate(val):
                if not isinstance(item, dict):
                    raise ValueError(f"part[{idx}] 必须是对象 {{path, initial, direction}}")
                extra = set(item.keys()) - {"path", "initial", "direction"}
                if extra:
                    raise ValueError(f"part[{idx}] 含未知字段：{', '.join(sorted(extra))}")
                for rk in ("path", "initial", "direction"):
                    if rk not in item:
                        raise ValueError(f"part[{idx}] 缺少字段：{rk}")
                p_str = item["path"]
                init_n = item["initial"]
                direction = item["direction"]
                if not isinstance(p_str, str) or not p_str:
                    raise ValueError(f"part[{idx}].path 必须是非空字符串")
                if not _is_int_strict(init_n) or init_n < 0:
                    raise ValueError(f"part[{idx}].initial 必须是非负整数")
                if direction not in _DIRECTIONS:
                    raise ValueError(f"part[{idx}].direction 必须是 {_DIRECTIONS} 之一")
                p_str = _local_path(f"part[{idx}].path", p_str)
                opt_tokens.extend([flag, p_str, str(init_n), direction])
            continue

        if _is_kv_action(act):
            if not isinstance(val, dict):
                raise ValueError(f"参数 {act.dest} 需要 JSON 对象")
            for k, v in val.items():
                if not isinstance(k, str) or not k or "=" in k or "\n" in k or "\r" in k:
                    raise ValueError(f"参数 {act.dest} 的键无效：{k!r}")
                if act.metavar == "NAME=VAL":
                    if not _is_num_strict(v) or not math.isfinite(float(v)):
                        raise ValueError(f"参数 {act.dest}.{k} 必须是有限数字，收到：{v!r}")
                    encoded = repr(float(v))
                else:
                    try:
                        encoded = json.dumps(v, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                    except (TypeError, ValueError) as exc:
                        raise ValueError(f"参数 {act.dest}.{k} 无法序列化为 JSON：{exc}") from exc
                opt_tokens.append(f"{flag}={k}={encoded}")
            continue

        if isinstance(act, argparse._AppendAction) and (act.nargs == "+" or isinstance(act.nargs, int)):
            if not isinstance(val, list) or not val:
                raise ValueError(f"参数 {act.dest} 需要非空二维数组")
            for idx, group in enumerate(val):
                if not isinstance(group, list):
                    raise ValueError(f"参数 {act.dest}[{idx}] 必须是数组")
                if act.nargs == "+" and len(group) == 0:
                    raise ValueError(f"参数 {act.dest}[{idx}] 至少需要 1 项")
                if isinstance(act.nargs, int) and len(group) != act.nargs:
                    raise ValueError(f"参数 {act.dest}[{idx}] 必须恰好 {act.nargs} 项")
                opt_tokens.append(flag)
                opt_tokens.extend(_format_scalar(x, act, for_nargs=True) for x in group)
            continue

        if act.nargs in ("+", "*") or isinstance(act.nargs, int):
            if not isinstance(val, list):
                raise ValueError(f"参数 {act.dest} 需要数组")
            if act.nargs == "+" and len(val) == 0:
                raise ValueError(f"参数 {act.dest} 至少需要 1 项")
            if isinstance(act.nargs, int) and len(val) != act.nargs:
                raise ValueError(f"参数 {act.dest} 必须恰好 {act.nargs} 项")
            opt_tokens.append(flag)
            opt_tokens.extend(_format_scalar(x, act, for_nargs=True) for x in val)
            continue

        # 单值选项使用 --flag=value，避免以 - 开头的值被当成选项
        opt_tokens.append(f"{flag}={_format_scalar(val, act)}")

    argv = [cmd_name, *opt_tokens, "--ascii"]
    if pos_tokens:
        # 只在确有位置参数时添加 `--`（Python 3.12 argparse 对无位置参数子命令的尾随 `--` 会报错）
        argv.append("--")
        argv.extend(pos_tokens)
    return argv


# ------------------------------------------------------------------ 子进程管理（含 Job Object 清理）
def _build_subprocess_cmd_and_env(cli_argv: list[str]) -> tuple[list[str], dict[str, str]]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["MPLBACKEND"] = "Agg"

    if getattr(sys, "frozen", False):
        return [sys.executable, *cli_argv], env

    old_py = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{_REPO_ROOT}{os.pathsep}{old_py}" if old_py else _REPO_ROOT
    return [sys.executable, "-m", "ecsuite", *cli_argv], env


def _create_win_job() -> Any:
    if sys.platform != "win32" or not win32api or not win32job:
        return None
    job = None
    try:
        job = win32job.CreateJobObject(None, "")
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        return job
    except Exception:
        if job is not None:
            with suppress(Exception):
                win32api.CloseHandle(job)
        return None


def _assign_win_job(pid: int, job: Any) -> bool:
    if job is None or sys.platform != "win32" or not win32api or not win32con or not win32job:
        return False
    try:
        hproc = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, pid)
        try:
            win32job.AssignProcessToJobObject(job, hproc)
        finally:
            win32api.CloseHandle(hproc)
        return True
    except Exception:
        return False


def _close_win_job(job: Any) -> None:
    if job is not None and win32api:
        with suppress(Exception):
            win32api.CloseHandle(job)


def _terminate_tree_sync(pid: int, job: Any, proc: Any) -> None:
    """结束本服务启动的子进程及其全部后代进程。"""
    if sys.platform == "win32":
        if job is not None and win32job:
            try:
                with suppress(Exception):
                    win32job.TerminateJobObject(job, 1)
            finally:
                _close_win_job(job)
        else:
            with suppress(Exception):
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(pid)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=_CREATE_NO_WINDOW,
                    timeout=5,
                )
    with suppress(OSError, ProcessLookupError):
        proc.kill()


def _spawn_popen(cmd: list[str], env: dict[str, str]) -> tuple[subprocess.Popen[bytes], Any]:
    """启动子进程；Windows 下挂进一个 Job，服务退出或取消时它和它的后代一起结束。

    先暂停着启动，挂进 Job 以后再放行：否则电脑忙的时候它会抢先生出下一级进程，那个进程不在 Job 里，取消时杀不掉。
    """
    job = _create_win_job()
    flags = _CREATE_NO_WINDOW if sys.platform == "win32" else 0
    if job is not None:
        flags |= _CREATE_SUSPENDED
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            creationflags=flags,
            bufsize=0,
        )
    except Exception:
        _close_win_job(job)
        raise
    if job is not None:
        if not _assign_win_job(proc.pid, job):
            _close_win_job(job)
            job = None
        if status := ctypes.windll.ntdll.NtResumeProcess(ctypes.c_void_p(int(proc._handle))):
            _terminate_tree_sync(proc.pid, job, proc)
            raise OSError(f"子进程没能启动（0x{status & 0xFFFFFFFF:08X}）")
    return proc, job


async def _run_cli_subprocess(cli_argv: list[str], log: list[str]) -> tuple[int, str]:
    """运行命令行子进程，返回退出码和 stdout；stderr 的每一行加进 log。被取消时结束子进程和它的后代。"""
    cmd, env = _build_subprocess_cmd_and_env(cli_argv)
    proc, job = _spawn_popen(cmd, env)
    out = bytearray()

    def _read_stdout() -> None:
        with suppress(OSError, ValueError):
            while chunk := proc.stdout.read(65536):
                out.extend(chunk)

    def _read_stderr() -> None:
        with suppress(OSError, ValueError):
            for raw in iter(proc.stderr.readline, b""):
                if text := raw.decode("utf-8", errors="replace").strip():
                    log.append(text)

    # 两个管道同时读，写满一个也不会卡住
    readers = [threading.Thread(target=f, daemon=True) for f in (_read_stdout, _read_stderr)]
    for t in readers:
        t.start()
    completed = False
    try:
        while proc.poll() is None or any(t.is_alive() for t in readers):
            await anyio.sleep(0.05)
        completed = True
    finally:
        if completed:
            _close_win_job(job)
        else:
            _terminate_tree_sync(proc.pid, job, proc)
            with suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=2)
        for t in readers:
            t.join(timeout=0.5)
        for pipe in (proc.stdout, proc.stderr):
            with suppress(OSError, ValueError):
                pipe.close()
    return proc.returncode, out.decode("utf-8", errors="replace")


# ------------------------------------------------------------------ JSON 序列化与截短
def _compact_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _json_size(obj: Any) -> int:
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


def _collect_lists(obj: Any, path: str, out: list[tuple[str, list[Any]]]) -> None:
    if isinstance(obj, list):
        if obj:
            out.append((path, obj))
        for i, item in enumerate(obj):
            if isinstance(item, (dict, list)):
                _collect_lists(item, f"{path}[{i}]", out)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                _collect_lists(v, f"{path}.{k}" if path else str(k), out)


def _collect_long_strings(obj: Any, path: str, out: list[tuple[str, dict[str, Any] | list[Any], Any]]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            child_path = f"{path}.{k}" if path else str(k)
            if isinstance(v, str) and len(v) > 200:
                out.append((child_path, obj, k))
            elif isinstance(v, (dict, list)):
                _collect_long_strings(v, child_path, out)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            child_path = f"{path}[{i}]"
            if isinstance(v, str) and len(v) > 200:
                out.append((child_path, obj, i))
            elif isinstance(v, (dict, list)):
                _collect_long_strings(v, child_path, out)


def _truncate_payload(
    payload: dict[str, Any],
    *,
    output_arg: Optional[str] = None,
    limit: int = MAX_JSON_CHARS,
) -> str:
    """超过 limit 字符时截短 result 中的长列表（保留前部），不截 error 和 warnings。"""
    text = _compact_json(payload)
    if len(text) <= limit:
        return text

    original_chars = len(text)
    data = copy.deepcopy(payload)
    outputs = data.get("outputs") or []
    if outputs:
        where_full = f"完整结果请查看导出文件：{', '.join(str(p) for p in outputs)}"
    elif output_arg:
        where_full = f"完整结果请查看输出目录：{output_arg}"
    else:
        where_full = "本次未写出文件；如需完整结果，请传入 output 参数导出，或缩小范围（如 select、cycles、去掉 per_cycle）。"

    truncated_map: dict[str, dict[str, Any]] = {}

    def _update_marker() -> None:
        data["truncated"] = {
            "limit_chars": limit,
            "original_chars": original_chars,
            "fields": list(truncated_map.values()),
            "where_full": where_full,
        }

    # 先迭代截短 result 里的长列表
    if "result" in data and data["result"] is not None:
        for _ in range(200):
            _update_marker()
            cur = _compact_json(data)
            if len(cur) <= limit:
                return cur

            candidates: list[tuple[str, list[Any]]] = []
            _collect_lists(data["result"], "result", candidates)
            if not candidates:
                break
            # 按序列化体积挑最大的列表优先截短
            target_path, target_list = max(candidates, key=lambda pair: _json_size(pair[1]))
            cur_len = len(target_list)
            if cur_len <= 0:
                break
            orig_len = truncated_map.get(target_path, {}).get("original_length", cur_len)
            keep = cur_len // 2 if cur_len > 1 else 0
            del target_list[keep:]
            truncated_map[target_path] = {
                "path": target_path,
                "original_length": orig_len,
                "kept_length": keep,
            }

        # 如果还有超长字符串（仅限 result 内），再缩短
        for _ in range(100):
            _update_marker()
            cur = _compact_json(data)
            if len(cur) <= limit:
                return cur
            str_cands: list[tuple[str, dict[str, Any] | list[Any], Any]] = []
            _collect_long_strings(data["result"], "result", str_cands)
            if not str_cands:
                break
            s_path, parent, key = max(str_cands, key=lambda t: len(t[1][t[2]]))
            s_val = parent[key]
            orig_len = truncated_map.get(s_path, {}).get("original_length", len(s_val))
            keep = max(100, len(s_val) // 2)
            if keep >= len(s_val):
                break
            parent[key] = s_val[:keep] + "…"
            truncated_map[s_path] = {
                "path": s_path,
                "original_length": orig_len,
                "kept_length": keep,
            }

    _update_marker()
    cur = _compact_json(data)
    if len(cur) <= limit:
        return cur

    # 极端兜底：保留 error / warnings，置空 result
    data["result"] = None
    data["truncated"] = {
        "limit_chars": limit,
        "original_chars": original_chars,
        "fields": list(truncated_map.values()),
        "note": "result 体积过大已省略，完整结果见 where_full。",
        "where_full": where_full,
    }
    return _compact_json(data)


# ------------------------------------------------------------------ show_figure 工具
def _error_result(error_type: str, message: str) -> types.CallToolResult:
    payload = {
        "ok": False,
        "error": {"type": error_type, "message": message},
    }
    return types.CallToolResult(
        is_error=True,
        content=[types.TextContent(type="text", text=_compact_json(payload))],
    )


def _handle_show_figure(arguments: dict[str, Any]) -> types.CallToolResult:
    allowed = {"path", "member", "max_width"}
    extra = set(arguments.keys()) - allowed
    if extra:
        return _error_result("InvalidArgs", f"未知参数：{', '.join(sorted(extra))}")

    path_str = arguments.get("path")
    if not isinstance(path_str, str) or not path_str:
        return _error_result("InvalidArgs", "参数 path 必须是非空字符串。")

    member = arguments.get("member")
    if member is not None and (not isinstance(member, str) or not member):
        return _error_result("InvalidArgs", "参数 member 必须是非空字符串。")

    max_width = arguments.get("max_width", 1200)
    if not _is_int_strict(max_width) or not (200 <= max_width <= 2000):
        return _error_result("InvalidArgs", f"参数 max_width 必须是 200～2000 的整数，收到：{max_width!r}")

    try:
        p = Path(_local_path("path", path_str))
    except ValueError as exc:
        return _error_result("InvalidArgs", str(exc))
    if not p.exists() or not p.is_file():
        return _error_result("FileNotFound", f"找不到文件：{p}")

    suffix = p.suffix.lower()
    if suffix == ".zip":
        try:
            with zipfile.ZipFile(p, "r") as zf:
                png_members = [
                    info.filename
                    for info in zf.infolist()
                    if not info.is_dir() and info.filename.lower().endswith(".png")
                ]
                if member is None:
                    payload = {
                        "ok": True,
                        "path": str(p),
                        "count": len(png_members),
                        "png_members": png_members,
                    }
                    return types.CallToolResult(
                        is_error=False,
                        content=[types.TextContent(type="text", text=_compact_json(payload))],
                    )
                norm_target = member.replace("\\", "/")
                matched = next((m for m in png_members if m == member or m.replace("\\", "/") == norm_target), None)
                if matched is None:
                    return _error_result(
                        "FileNotFound",
                        f"ZIP 中找不到 PNG 成员：{member}。可用成员：{png_members}",
                    )
                raw = zf.read(matched)
                label = f"{p.name}:{matched}"
        except zipfile.BadZipFile:
            return _error_result("InvalidInput", f"不是合法的 ZIP 文件：{p}")
    elif suffix == ".png":
        if member is not None:
            return _error_result("InvalidArgs", "只有 path 为 .zip 时才能传 member 参数。")
        raw = p.read_bytes()
        label = p.name
    else:
        return _error_result("InvalidInput", f"show_figure 只支持 .png 或 .zip 文件，收到：{p.name}")

    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as img:
            if img.format != "PNG":
                return _error_result("InvalidInput", f"文件内容不是有效的 PNG 图片：{label}")
            img.load()
            if img.width > max_width:
                new_h = max(1, round(img.height * (max_width / img.width)))
                out_img = img.resize((max_width, new_h), Image.Resampling.LANCZOS)
            else:
                out_img = img.copy()
            buf = io.BytesIO()
            out_img.save(buf, format="PNG")
            w, h = out_img.size
    except Exception as exc:
        return _error_result("InvalidInput", f"无法读取 PNG 图片 {label}：{exc}")

    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return types.CallToolResult(
        is_error=False,
        content=[
            types.ImageContent(type="image", data=b64, mime_type="image/png"),
            types.TextContent(type="text", text=f"{label} ({w}x{h} px)"),
        ],
    )


# ------------------------------------------------------------------ 任务
@dataclass(eq=False)
class _Job:
    """一次命令行调用。请求返回以后它还可以继续算。"""

    command: str
    argv: list[str]
    output: Optional[str]
    id: str = field(default_factory=lambda: secrets.token_hex(4))
    log: list[str] = field(default_factory=list)
    started: Optional[float] = None                        # 还在排队时是 None
    scope: anyio.CancelScope = field(default_factory=anyio.CancelScope)
    done: anyio.Event = field(default_factory=anyio.Event)
    result: Optional[types.CallToolResult] = None

    async def run(self, lock: anyio.Lock) -> None:
        try:
            with self.scope:
                async with lock:                           # 同一时间只算一个
                    self.started = anyio.current_time()
                    rc, text = await _run_cli_subprocess(self.argv, self.log)
                    self.result = _command_result(rc, text, self.log, self.output)
        except Exception as exc:                           # 只影响这一次，不让整个服务停掉
            logger.exception("运行 %s 出错", self.command)
            self.result = _error_result(type(exc).__name__, str(exc))
        finally:
            if self.result is None:
                self.result = _error_result("Cancelled", "任务已停止。已经写出的文件会留下。")
            self.done.set()

    def running(self) -> types.CallToolResult:
        elapsed = 0.0 if self.started is None else anyio.current_time() - self.started
        payload = {
            "ok": True,
            "status": "running" if self.started is not None else "queued",
            "command": self.command,
            "job_id": self.id,
            "elapsed_s": round(elapsed),
            "log": self.log[-5:],
            "next": f"还没算完。用 {PREFIX}job 加这个 job_id 取结果，不要重复提交。",
        }
        return types.CallToolResult(is_error=False, content=[types.TextContent(type="text", text=_compact_json(payload))])


def _command_result(rc: int, stdout_text: str, log: list[str], output: Optional[str]) -> types.CallToolResult:
    try:
        payload = json.loads(stdout_text)
        if not isinstance(payload, dict):
            raise ValueError
    except ValueError:
        tail = "\n".join(log[-20:]) or stdout_text.strip()[:500]
        return _error_result("SubprocessError", f"命令行没有返回结果（退出码 {rc}）。\n{tail}".rstrip())
    return types.CallToolResult(
        is_error=not payload.get("ok"),
        content=[types.TextContent(type="text", text=_truncate_payload(payload, output_arg=output))],
    )


# ------------------------------------------------------------------ Server 组装与入口
def create_server(background: anyio.abc.TaskGroup) -> Server:
    """background：任务在这里面跑，请求返回以后也不会停；服务退出时一起取消。"""
    tools, cmd_map = _build_tools_registry()
    lock = anyio.Lock()
    jobs: dict[str, _Job] = {}

    async def _wait(ctx: Any, job: _Job) -> types.CallToolResult:
        """等任务算完，最多 WAIT_SECONDS；期间把新的日志行作为进度发给客户端。"""
        wants_progress = (ctx.meta or {}).get("progress_token") is not None
        sent = 0
        with anyio.move_on_after(WAIT_SECONDS):
            while not job.done.is_set():
                if wants_progress and len(job.log) > sent:
                    sent = len(job.log)
                    await ctx.session.report_progress(progress=float(sent), message=job.log[sent - 1])
                with anyio.move_on_after(0.2):
                    await job.done.wait()
        if not job.done.is_set():
            return job.running()
        return job.result

    async def _submit(ctx: Any, name: str, arguments: dict[str, Any]) -> types.CallToolResult:
        cmd_name, subparser = cmd_map[name]
        try:
            argv = _build_cli_argv(cmd_name, arguments, subparser)
        except ValueError as exc:
            return _error_result("InvalidArgs", str(exc))
        output = arguments.get("output")
        job = _Job(cmd_name, argv, output if isinstance(output, str) else None)
        finished = [k for k, j in jobs.items() if j.done.is_set()]
        for k in finished[: max(0, len(finished) - MAX_FINISHED_JOBS)]:
            del jobs[k]
        jobs[job.id] = job
        background.start_soon(job.run, lock)
        try:
            return await _wait(ctx, job)
        except anyio.get_cancelled_exc_class():            # 客户端在等的时候取消了这次调用
            job.scope.cancel()
            raise

    async def _query(ctx: Any, arguments: dict[str, Any]) -> types.CallToolResult:
        job_id, cancel = arguments.get("job_id"), arguments.get("cancel", False)
        if set(arguments) - {"job_id", "cancel"} or not isinstance(job_id, str) or not isinstance(cancel, bool):
            return _error_result("InvalidArgs", "参数只有 job_id（字符串）和 cancel（布尔值）。")
        job = jobs.get(job_id)
        if job is None:
            return _error_result("UnknownJob", f"没有这个任务：{job_id}。服务重启后以前的任务不再保留，可以看输出文件夹里有没有结果。")
        if cancel:
            job.scope.cancel()
            await job.done.wait()
        return await _wait(ctx, job)

    async def on_list_tools(ctx: Any, params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(tools=tools)

    async def on_call_tool(ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        arguments = dict(params.arguments or {})
        if params.name == PREFIX + "show_figure":
            return await anyio.to_thread.run_sync(_handle_show_figure, arguments)
        if params.name == PREFIX + "job":
            return await _query(ctx, arguments)
        if params.name not in cmd_map:
            return _error_result("UnknownTool", f"未知工具：{params.name}")
        return await _submit(ctx, params.name, arguments)

    return Server(
        name=APP_NAME.lower(),
        version=__version__,
        instructions=SERVER_INSTRUCTIONS,
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
    )


async def _serve_stdio() -> int:
    async with anyio.create_task_group() as background:
        server = create_server(background)
        async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())
        background.cancel_scope.cancel()                   # 客户端断开：停掉还在算的
    return 0


def main() -> int:
    """启动 stdio MCP 服务；日志仅写 stderr。"""
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    return anyio.run(_serve_stdio)
