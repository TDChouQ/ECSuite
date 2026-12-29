# -*- coding: utf-8 -*-
"""
ECSuite 命令行接口（供 AI 与脚本调用）。

约定：
- 仅使用标准库 argparse，不导入 PyQt5 / ecsuite.ui / main。
- 计算库在各命令函数内部延迟导入，确保 --help 与 schema 秒回。
- stdout 仅输出一个 JSON 对象；运行期间库内的 print / 日志统一重定向到 stderr。
- 所有写入目标在计算开始前检查覆盖冲突；输出路径与输入文件相同时始终拒绝。
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime as _dt
import enum
import io
import json
import math
import os
import re
import sys
import traceback
import typing
from glob import escape as glob_escape
from pathlib import Path
from typing import Any, Optional

from . import APP_NAME, __version__

# 退出码含义（同时写入 schema）
EXIT_CODES = {
    "0": "成功",
    "1": "运行错误（文件不存在、输出已存在、校验未通过、全部失败等）",
    "2": "命令行参数错误",
}

# method 参数说明（依据 protocol.py / battery.py 源码注释整理）
_METHOD_PARAM_DOCS: dict[str, dict[str, str]] = {
    "insitu": {
        "cell_type": "电池类型：cathode（正极半电池）/ anode（负极半电池）/ full（全电池）",
        "upper": "上限电位（V）",
        "lower": "下限电位（V）",
        "current": "恒流电流（A，正值；东华写入时自动换算为 mA）",
        "charge_points": "充电阶梯取点电位列表（V，严格递增）",
        "discharge_points": "放电阶梯取点电位列表（V，严格递减）",
        "do_formation": "是否执行化成循环",
        "formation_eis": "化成 EIS 模式：ocp（化成后开路测）/ cutoff（截止电位测）",
        "n_ocp_eis": "初始开路 EIS 次数",
        "f_high": "EIS 高频上限（Hz）",
        "f_low": "EIS 低频下限（Hz）",
        "amp": "EIS 交流振幅（V；辰华为半峰峰值，东华为 RMS）",
        "pts_per_decade": "每十倍频点数（东华使用）",
        "qt": "EIS 前静置/延迟时间（s）",
        "cp_time_limit": "单步恒流最大时间（s；未指定时辰华默认 100000，东华默认 720000）",
        "cp_interval": "恒流采样间隔（s）",
        "capacity_mah": "可选：电池容量（mAh），用于预估恒流时间与辰华自动拆分",
        "folder": "辰华宏脚本保存数据文件夹路径（仅 ASCII 字符）",
    },
    "cv": {
        "cell_type": "电池类型：cathode（正极半电池）/ anode（负极半电池）/ full（全电池）",
        "upper": "上限电位（V）",
        "lower": "下限电位（V）",
        "start": "可选：起始电位（V；不填按电池类型取下限或上限）",
        "end": "可选：终止电位（V；不填按电池类型取上限或下限）",
        "rates_cycles": "扫速与循环圈数列表，格式 [[扫速 V/s, 圈数], ...]",
        "from_ocp": "是否从开路电位（OCP）开始",
        "qt": "静置时间（s）",
        "sample_interval": "采样电位间隔（V）",
        "folder": "辰华宏脚本保存数据文件夹路径（仅 ASCII 字符）",
    },
    "battery": {
        "program": "程序类型：cycle（化成 + 循环）/ rate（倍率）/ gitt（GITT，仅新威）",
        "first": "首工步方向：discharge（负极半电池，先放电）/ charge（正极半电池或全电池，先充电）",
        "v_low": "下限截止电压（V）",
        "v_high": "上限截止电压（V）",
        "mass_mg": "活性物质质量（mg；新威必填，蓝电不需要）",
        "spec_cap": "标称比容量（mAh/g；新威必填，蓝电不需要）",
        "name": "新威条码或蓝电方案名",
        "record_s": "记录间隔（s）",
        "protect_low": "可选：保护电压下限（V；不填取 v_low - 0.5）",
        "protect_high": "可选：保护电压上限（V；不填取 v_high + 0.5）",
        "rest_start_s": "开始前静置时间（s）",
        "rest_s": "充放之间静置时间（s）",
        "form_rate": "化成倍率（C；split_rates=true 时为放电倍率）",
        "form_cycles": "化成圈数",
        "cycle_rate": "循环倍率（C；split_rates=true 时为放电倍率）",
        "cycle_count": "循环圈数",
        "rates": "倍率列表（C；split_rates=true 时为放电倍率）",
        "per_rate": "每个倍率的圈数",
        "back_to_first": "倍率测试最后是否回到第一个倍率",
        "gitt_form_cycles": "GITT 前的化成圈数（使用化成倍率）",
        "pulse_rate": "GITT 脉冲倍率（C）",
        "pulse_s": "GITT 脉冲时长（s）",
        "relax_s": "GITT 弛豫时长（s）",
        "gitt_both": "GITT 是否两个方向都测",
        "split_rates": "是否启用充、放电不同倍率（GITT 不适用）",
        "form_rate_chg": "split_rates=true 时的化成充电倍率（C）",
        "cycle_rate_chg": "split_rates=true 时的循环充电倍率（C）",
        "rates_chg": "split_rates=true 时的充电倍率列表（C）",
    },
}

_DRT_PARAM_DOCS: dict[str, str] = {
    "discretization": "径向基函数离散化类型",
    "data_used": "使用的数据分量",
    "induct_idx": "电感处理方式下标：0=不拟合电感，1=拟合电感，2=丢弃感抗点",
    "derivative": "正则化导数阶数",
    "param_select": "正则化参数 lambda 选择方法",
    "lambda_reg": "手动正则化参数 lambda（param_select='custom' 时使用）",
    "rbf_shape": "RBF 形状控制方式",
    "tau_grid": "基函数中心的 τ 网格：1/(2pi f)=默认；1/f=v1.10.0 及以前的旧网格（和旧结果比较时用）",
    "fwhm": "FWHM 系数或形状因子",
}

_GITT_PARAM_DOCS: dict[str, str] = {
    "max_pulse_h": "超过该时长的充放电工步不算脉冲（h）",
    "min_run": "至少多少个同方向脉冲连续出现才算滴定",
    "dEt_method": "ΔEt 取法：endpoints（脉冲首末点）/ sqrt（E-√t 线性拟合）",
    "fit_lo": "√t 拟合窗口下限（脉冲时长比例）",
    "fit_hi": "√t 拟合窗口上限（脉冲时长比例）",
    "length_mode": "扩散长度 L 给法：electrode / particle / direct",
    "density_g_cm3": "电极密度 ρ（g/cm³，electrode 模式可选）",
    "molar_mass_g_mol": "摩尔质量 M（g/mol，electrode 模式可选）",
    "molar_volume_cm3_mol": "摩尔体积 V_M（cm³/mol，electrode 模式可选）",
    "radius_um": "颗粒半径 r（µm，particle 模式）",
    "length_cm": "扩散长度 L（cm，direct 模式）",
    "kinds": "统计的脉冲方向列表，如 [\"discharge\", \"charge\"]",
    "cycles": "只统计指定圈号列表（从 1 起）；null 表示全部",
}

_COMMAND_EXAMPLES: dict[str, str] = {
    "schema": "python -m ecsuite schema fit",
    "inspect": "python -m ecsuite inspect data.xlsx",
    "cv": "python -m ecsuite cv cv_data.xlsx -o out_dir",
    "cv-kinetics": "python -m ecsuite cv-kinetics cv_data.xlsx --rates 0.1 0.2 0.5 1 --counts 3 --pick last -o out_dir",
    "cv-map": "python -m ecsuite cv-map cv_data.xlsx --rates 0.1 0.2 0.5 1 --counts 3 --pick last -o out_dir",
    "diffusion": "python -m ecsuite diffusion extrema.xlsx --v 0.0001 0.0002 --seg 1 2 --n 1 --area 1.13 --conc 0.02 -o out_dir",
    "eis-split": "python -m ecsuite eis-split insitu.xlsx -o out_dir --initial 2",
    "eis-drt": "python -m ecsuite eis-drt insitu.xlsx -o out_dir --initial 2 --set lambda_reg=0.001",
    "drt": "python -m ecsuite drt drt_input_dir -o out_dir --set induct_idx=1",
    "kk": "python -m ecsuite kk spectra.txt -o out_dir",
    "fit": "python -m ecsuite fit spectra.txt --circuit auto --check -o out_dir",
    "arrhenius": "python -m ecsuite arrhenius --t 5 15 25 35 45 --r 90 48 27 16 10 --names Rct -o out_dir",
    "cycler": "python -m ecsuite cycler cell.cex --mass-mg 1.5 --cycles 1,2,3 -o out_dir",
    "method": "python -m ecsuite method insitu --instrument chi --params params.json -o out_dir",
}

_FIRST_USE_WARNING = "首次使用请在仪器电脑上逐步核对后再启动。"
_GITT_EXCLUDED_FIELDS = {"mass_g", "area_cm2"}
_CYCLER_EXTS = {".cex", ".ndax", ".nda"}
_EIS_EXTS = {".txt", ".csv"}


# ------------------------------------------------------------------ 异常与 JSON 序列化
class _CLIError(Exception):
    def __init__(
        self,
        error_type: str,
        message: str,
        exit_code: int = 1,
        *,
        result: Any = None,
        outputs: Optional[list[str]] = None,
        warnings: Optional[list[str]] = None,
    ):
        super().__init__(message)
        self.error_type = error_type
        self.message = message
        self.exit_code = exit_code
        self.result = result
        self.outputs = list(outputs) if outputs else []
        self.warnings = list(warnings) if warnings else []


class _JsonArgumentParser(argparse.ArgumentParser):
    """把 argparse 报错转成结构化异常，由 main() 统一输出 JSON；--help 与 --version 保持默认行为。"""

    def error(self, message):
        raise _CLIError("InvalidArgs", message, exit_code=2)


def _reconfigure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _to_jsonable(obj: Any) -> Any:
    """递归转换为合法 JSON 值：NaN/±Inf → None，支持 numpy / Path / dataclass / Enum / pandas。"""
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, enum.Enum):
        return _to_jsonable(obj.value)
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, (_dt.datetime, _dt.date)):
        return obj.isoformat()
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: _to_jsonable(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, dict):
        return {str(k): _to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_to_jsonable(v) for v in obj]

    # 避免在 --help / schema 时导入 numpy 或 pandas
    mod = type(obj).__module__.split(".")[0]
    if mod == "pandas":
        type_name = type(obj).__name__
        if type_name in ("NAType", "NaTType"):
            return None
        if hasattr(obj, "to_dict"):
            if type_name == "DataFrame":
                return _to_jsonable(obj.to_dict(orient="records"))
            return _to_jsonable(obj.to_dict())
    if mod == "numpy":
        if hasattr(obj, "tolist"):
            return _to_jsonable(obj.tolist())
        if hasattr(obj, "item"):
            return _to_jsonable(obj.item())
    if isinstance(obj, complex):
        return {"real": _to_jsonable(obj.real), "imag": _to_jsonable(obj.imag)}
    if hasattr(obj, "item") and callable(obj.item):
        try:
            return _to_jsonable(obj.item())
        except Exception:
            pass
    return str(obj)


def _dump_json(payload: dict[str, Any], *, ascii_only: bool = False) -> str:
    return json.dumps(_to_jsonable(payload), ensure_ascii=ascii_only, indent=2, allow_nan=False) + "\n"


def _norm_path_key(p: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(p)))


def _require_exists(path_str: str | Path, *, expect_dir: Optional[bool] = None) -> Path:
    p = Path(path_str)
    if not p.exists():
        raise _CLIError("FileNotFound", f"找不到输入路径：{p}", exit_code=1)
    if expect_dir is True and not p.is_dir():
        raise _CLIError("InvalidInput", f"路径不是文件夹：{p}", exit_code=1)
    if expect_dir is False and not p.is_file():
        raise _CLIError("InvalidInput", f"路径不是文件：{p}", exit_code=1)
    return p


def _check_outputs_safe(
    targets: list[Path],
    input_paths: list[Path],
    *,
    overwrite: bool,
    json_file: Optional[Path] = None,
) -> None:
    input_keys = {_norm_path_key(p) for p in input_paths}
    all_targets = list(targets)
    if json_file is not None:
        all_targets.append(json_file)

    for target in all_targets:
        abs_t = Path(os.path.abspath(str(target)))
        t_key = _norm_path_key(abs_t)
        if t_key in input_keys:
            raise _CLIError(
                "OutputMatchesInput",
                f"输出路径与输入文件相同，拒绝覆盖：{abs_t}",
                exit_code=1,
            )
        if abs_t.exists() and not overwrite:
            raise _CLIError(
                "OutputExists",
                f"目标已存在，未加 --overwrite 拒绝覆盖：{abs_t}",
                exit_code=1,
            )


def _check_json_file_only(
    json_file: Optional[Path],
    input_paths: list[Path],
    *,
    overwrite: bool,
) -> None:
    if json_file is not None:
        _check_outputs_safe([], input_paths, overwrite=overwrite, json_file=json_file)


def _write_json_file(json_file: Path, text: str) -> None:
    json_file.parent.mkdir(parents=True, exist_ok=True)
    json_file.write_text(text, encoding="utf-8")


# ------------------------------------------------------------------ K=V 解析与 dataclass 校验
def _parse_kv_pairs(items: Optional[list[str]], *, option_name: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for raw in items or []:
        if "=" not in raw:
            raise _CLIError("InvalidParams", f"{option_name} 参数格式应为 K=V，收到：{raw!r}", exit_code=2)
        k, v_str = raw.split("=", 1)
        k = k.strip()
        if not k:
            raise _CLIError("InvalidParams", f"{option_name} 参数名为空：{raw!r}", exit_code=2)
        v_strip = v_str.strip()
        try:
            val = json.loads(v_strip)
        except Exception:
            val = v_str
        out[k] = val
    return out


def _resolve_type_hints(cls) -> dict[str, Any]:
    try:
        return typing.get_type_hints(cls)
    except Exception:
        return {f.name: f.type for f in dataclasses.fields(cls)}


def _is_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _check_finite_number(val: Any, name: str) -> None:
    if isinstance(val, float) and not math.isfinite(val):
        raise _CLIError("InvalidParams", f"参数 {name} 必须是有限数字，收到：{val!r}", exit_code=1)


def _coerce_field_value(name: str, val: Any, tp: Any) -> Any:
    """按 dataclass 字段类型严格校验并转换值（布尔不当数字、数字字段拒字符串等）。"""
    origin = typing.get_origin(tp)
    args = typing.get_args(tp)

    # Optional[T] / Union[T, None]
    if origin is typing.Union or (hasattr(typing, "UnionType") and isinstance(tp, type(int | str))):
        non_none = [a for a in args if a is not type(None)]
        if val is None:
            if type(None) in args:
                return None
            raise _CLIError("InvalidParams", f"参数 {name} 不能为 null。", exit_code=1)
        if len(non_none) == 1:
            return _coerce_field_value(name, val, non_none[0])

    # 处理字符串注解兜底
    if isinstance(tp, str):
        s = tp.replace(" ", "")
        if s.endswith("|None") or s.startswith("Optional["):
            if val is None:
                return None
            inner = s.replace("Optional[", "").rstrip("]").replace("|None", "")
            return _coerce_field_value(name, val, inner)
        if s in ("bool",):
            tp = bool
        elif s in ("int",):
            tp = int
        elif s in ("float",):
            tp = float
        elif s in ("str",):
            tp = str
        elif s in ("list", "list[float]"):
            tp = list[float] if "float" in s else list
        elif s in ("list[tuple[float,int]]",):
            tp = list[tuple[float, int]]
        elif s in ("tuple",):
            tp = tuple
        elif s == "CellType":
            from .core.methods.protocol import CellType
            tp = CellType

    if tp is bool:
        if not isinstance(val, bool):
            raise _CLIError("InvalidParams", f"参数 {name} 需要布尔值（true/false），收到：{val!r}", exit_code=1)
        return val

    if tp is int:
        if isinstance(val, bool) or not isinstance(val, int):
            raise _CLIError("InvalidParams", f"参数 {name} 需要整数，收到：{val!r}", exit_code=1)
        return int(val)

    if tp is float:
        if not _is_number(val):
            raise _CLIError("InvalidParams", f"参数 {name} 需要数字，收到：{val!r}", exit_code=1)
        fval = float(val)
        _check_finite_number(fval, name)
        return fval

    if tp is str:
        if not isinstance(val, str):
            raise _CLIError("InvalidParams", f"参数 {name} 需要字符串，收到：{val!r}", exit_code=1)
        return val

    if isinstance(tp, type) and issubclass(tp, enum.Enum):
        if isinstance(val, tp):
            return val
        if not isinstance(val, str):
            choices = [m.value for m in tp]
            raise _CLIError("InvalidParams", f"参数 {name} 必须是 {choices} 之一，收到：{val!r}", exit_code=1)
        try:
            return tp(val)
        except ValueError:
            choices = [m.value for m in tp]
            raise _CLIError("InvalidParams", f"参数 {name} 必须是 {choices} 之一，收到：{val!r}", exit_code=1)

    if tp is list or origin is list:
        if not isinstance(val, list):
            raise _CLIError("InvalidParams", f"参数 {name} 需要列表，收到：{val!r}", exit_code=1)
        if args:
            elem_tp = args[0]
            if elem_tp is float:
                out = []
                for idx, elem in enumerate(val):
                    if not _is_number(elem):
                        raise _CLIError(
                            "InvalidParams",
                            f"参数 {name}[{idx}] 需要数字，收到：{elem!r}",
                            exit_code=1,
                        )
                    fe = float(elem)
                    _check_finite_number(fe, f"{name}[{idx}]")
                    out.append(fe)
                return out
            if typing.get_origin(elem_tp) is tuple:
                out = []
                for idx, elem in enumerate(val):
                    if not isinstance(elem, (list, tuple)) or len(elem) != 2:
                        raise _CLIError(
                            "InvalidParams",
                            f"参数 {name}[{idx}] 需要长度为 2 的数组 [扫速, 圈数]，收到：{elem!r}",
                            exit_code=1,
                        )
                    rate, cyc = elem
                    if not _is_number(rate):
                        raise _CLIError(
                            "InvalidParams",
                            f"参数 {name}[{idx}][0]（扫速）需要数字，收到：{rate!r}",
                            exit_code=1,
                        )
                    if isinstance(cyc, bool) or not isinstance(cyc, int):
                        raise _CLIError(
                            "InvalidParams",
                            f"参数 {name}[{idx}][1]（圈数）需要整数，收到：{cyc!r}",
                            exit_code=1,
                        )
                    fr = float(rate)
                    _check_finite_number(fr, f"{name}[{idx}][0]")
                    out.append((fr, int(cyc)))
                return out
        return val

    if tp is tuple or origin is tuple:
        if not isinstance(val, (list, tuple)):
            raise _CLIError("InvalidParams", f"参数 {name} 需要数组/列表，收到：{val!r}", exit_code=1)
        return tuple(val)

    return val


def _apply_dataclass_values(
    cls,
    values: dict[str, Any],
    *,
    exclude: Optional[set[str]] = None,
    choices: Optional[dict[str, list[Any]]] = None,
    defaults_override: Optional[dict[str, Any]] = None,
    label: str = "",
):
    excl = exclude or set()
    fields = [f for f in dataclasses.fields(cls) if f.name not in excl]
    field_map = {f.name: f for f in fields}
    valid_names = list(field_map.keys())

    unknown = [k for k in values if k not in field_map]
    if unknown:
        prefix = f"{label} " if label else ""
        raise _CLIError(
            "InvalidParams",
            f"{prefix}存在未知字段：{', '.join(unknown)}。可用字段：{', '.join(valid_names)}",
            exit_code=1,
        )

    hints = _resolve_type_hints(cls)
    kwargs: dict[str, Any] = dict(defaults_override or {})
    missing: list[str] = []
    for f in fields:
        has_default = (f.default is not dataclasses.MISSING) or (f.default_factory is not dataclasses.MISSING)
        if f.name in values:
            coerced = _coerce_field_value(f.name, values[f.name], hints.get(f.name, f.type))
            if choices and f.name in choices and coerced not in choices[f.name]:
                raise _CLIError(
                    "InvalidParams",
                    f"参数 {f.name} 取值无效：{coerced!r}，可选值：{choices[f.name]}",
                    exit_code=1,
                )
            kwargs[f.name] = coerced
        elif f.name not in kwargs and not has_default:
            missing.append(f.name)

    if missing:
        prefix = f"{label} " if label else ""
        raise _CLIError(
            "InvalidParams",
            f"{prefix}缺少必填字段：{', '.join(missing)}",
            exit_code=1,
        )

    return cls(**kwargs)


def _drt_params_from_kv(kv_list: Optional[list[str]]):
    from .core import drt_options

    values = _parse_kv_pairs(kv_list, option_name="--set")
    choices = {
        "discretization": list(drt_options.DISCRETIZATIONS),
        "data_used": list(drt_options.DATA_USED),
        "induct_idx": list(range(len(drt_options.INDUCTANCE))),
        "derivative": list(drt_options.DERIVATIVES),
        "param_select": list(drt_options.LAMBDA_METHODS),
        "rbf_shape": list(drt_options.RBF_SHAPES),
        "tau_grid": list(drt_options.TAU_GRIDS),
    }
    return _apply_dataclass_values(drt_options.DRTParams, values, choices=choices, label="DRTParams")


def _gitt_settings_from_kv(kv_list: Optional[list[str]]):
    from .core.cycler.gitt import GittSettings

    values = _parse_kv_pairs(kv_list, option_name="--gitt")
    choices = {
        "dEt_method": ["endpoints", "sqrt"],
        "length_mode": ["electrode", "particle", "direct"],
    }
    gs = _apply_dataclass_values(
        GittSettings,
        values,
        exclude=_GITT_EXCLUDED_FIELDS,
        choices=choices,
        label="GittSettings",
    )
    if not isinstance(gs.kinds, tuple) or not all(k in ("discharge", "charge") for k in gs.kinds):
        raise _CLIError(
            "InvalidParams",
            f"GittSettings.kinds 元素只能是 'discharge' 或 'charge'，收到：{list(gs.kinds)!r}",
            exit_code=1,
        )
    if gs.cycles is not None:
        if not all(isinstance(c, int) and not isinstance(c, bool) and c >= 1 for c in gs.cycles):
            raise _CLIError(
                "InvalidParams",
                f"GittSettings.cycles 元素必须是正整数，收到：{list(gs.cycles)!r}",
                exit_code=1,
            )
    return gs


def _parse_select_indices(text: str) -> list[int]:
    """解析类似 '1-5,8' 的谱序号字符串。"""
    nums: list[int] = []
    seen: set[int] = set()
    parts = [p.strip() for p in re.split(r"[,，\s]+", text.strip()) if p.strip()]
    if not parts:
        raise _CLIError("InvalidSelection", f"--select 不能为空：{text!r}", exit_code=2)
    for part in parts:
        m = re.fullmatch(r"(\d+)\s*[-–~]\s*(\d+)", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a <= 0 or b <= 0 or a > b:
                raise _CLIError("InvalidSelection", f"无效的序号范围：{part!r}", exit_code=2)
            for k in range(a, b + 1):
                if k not in seen:
                    seen.add(k)
                    nums.append(k)
        elif re.fullmatch(r"\d+", part):
            k = int(part)
            if k <= 0:
                raise _CLIError("InvalidSelection", f"序号必须为正整数：{part!r}", exit_code=2)
            if k not in seen:
                seen.add(k)
                nums.append(k)
        else:
            raise _CLIError("InvalidSelection", f"无法解析序号片段：{part!r}", exit_code=2)
    return nums


def _parse_float_kv(items: Optional[list[str]], *, option_name: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for raw in items or []:
        if "=" not in raw:
            raise _CLIError("InvalidParams", f"{option_name} 格式应为 NAME=VAL，收到：{raw!r}", exit_code=2)
        name, val_s = raw.split("=", 1)
        name = name.strip()
        if not name:
            raise _CLIError("InvalidParams", f"{option_name} 参数名为空：{raw!r}", exit_code=2)
        try:
            v = float(val_s.strip())
        except ValueError:
            raise _CLIError("InvalidParams", f"{option_name} 数值无效：{raw!r}", exit_code=2)
        if not math.isfinite(v):
            raise _CLIError("InvalidParams", f"{option_name} 必须为有限数字：{raw!r}", exit_code=2)
        out[name] = v
    return out


# ------------------------------------------------------------------ schema 构建
def _type_label(tp: Any) -> str:
    if isinstance(tp, str):
        return tp
    if tp is int:
        return "int"
    if tp is float:
        return "float"
    if tp is str:
        return "str"
    if tp is bool:
        return "bool"
    origin = typing.get_origin(tp)
    args = typing.get_args(tp)
    if origin is typing.Union or (hasattr(typing, "UnionType") and isinstance(tp, type(int | str))):
        return " | ".join(_type_label(a) for a in args if a is not type(None)) + (
            " | null" if type(None) in args else ""
        )
    if origin is list:
        return f"list[{', '.join(_type_label(a) for a in args)}]" if args else "list"
    if origin is tuple:
        return f"tuple[{', '.join(_type_label(a) for a in args)}]" if args else "tuple"
    if isinstance(tp, type) and issubclass(tp, enum.Enum):
        return "enum"
    return getattr(tp, "__name__", str(tp))


def _dataclass_schema(
    cls,
    *,
    docs: dict[str, str],
    exclude: Optional[set[str]] = None,
    choices: Optional[dict[str, list[Any]]] = None,
) -> list[dict[str, Any]]:
    excl = exclude or set()
    hints = _resolve_type_hints(cls)
    out: list[dict[str, Any]] = []
    for f in dataclasses.fields(cls):
        if f.name in excl:
            continue
        tp = hints.get(f.name, f.type)
        has_default = (f.default is not dataclasses.MISSING) or (f.default_factory is not dataclasses.MISSING)
        if f.default is not dataclasses.MISSING:
            default_val = _to_jsonable(f.default)
        elif f.default_factory is not dataclasses.MISSING:
            default_val = _to_jsonable(f.default_factory())
        else:
            default_val = None

        field_choices = None
        if choices and f.name in choices:
            field_choices = _to_jsonable(choices[f.name])
        elif isinstance(tp, type) and issubclass(tp, enum.Enum):
            field_choices = [m.value for m in tp]

        out.append({
            "name": f.name,
            "type": _type_label(tp),
            "required": not has_default,
            "default": default_val,
            "choices": field_choices,
            "description": docs.get(f.name, ""),
        })
    return out


def _action_type_name(action: argparse.Action) -> str:
    if isinstance(action, (argparse._StoreTrueAction, argparse._StoreFalseAction)):
        return "bool"
    if action.type is int:
        return "int"
    if action.type is float:
        return "float"
    if action.type is str or action.type is None:
        return "str"
    return getattr(action.type, "__name__", str(action.type))


def _extract_command_schema(name: str, subparser: argparse.ArgumentParser) -> dict[str, Any]:
    args_schema: list[dict[str, Any]] = []
    for act in subparser._actions:
        if isinstance(act, (argparse._HelpAction, argparse._VersionAction)):
            continue
        if act.dest in ("quiet", "ascii", "json_file", "overwrite", "debug"):
            continue
        is_positional = not act.option_strings
        required = bool(act.required) if not is_positional else act.nargs not in ("?", "*")
        default_val = None if act.default is argparse.SUPPRESS else _to_jsonable(act.default)
        args_schema.append({
            "name": act.dest,
            "flags": list(act.option_strings),
            "positional": is_positional,
            "type": _action_type_name(act),
            "required": required,
            "default": default_val,
            "choices": list(act.choices) if act.choices is not None else None,
            "nargs": act.nargs,
            "help": act.help or "",
        })
    return {
        "name": name,
        "description": subparser.description or "",
        "example": _COMMAND_EXAMPLES.get(name, ""),
        "arguments": args_schema,
    }


def _build_full_schema(subparsers_map: dict[str, argparse.ArgumentParser]) -> dict[str, Any]:
    from .core import drt_options
    from .core.cycler.gitt import GittSettings
    from .core.eisfit.circuit import TEMPLATES
    from .core.methods.battery import BatteryParams
    from .core.methods.protocol import CVParams, InsituParams

    fit_templates = [
        {
            "key": t.key,
            "label": t.label,
            "cdc": t.cdc,
            "aliases": dict(t.aliases),
            "description": t.description,
        }
        for t in TEMPLATES.values()
        if t.key != "custom"
    ]
    drt_choices = {
        "discretization": list(drt_options.DISCRETIZATIONS),
        "data_used": list(drt_options.DATA_USED),
        "induct_idx": list(range(len(drt_options.INDUCTANCE))),
        "derivative": list(drt_options.DERIVATIVES),
        "param_select": list(drt_options.LAMBDA_METHODS),
        "rbf_shape": list(drt_options.RBF_SHAPES),
        "tau_grid": list(drt_options.TAU_GRIDS),
    }
    gitt_choices = {
        "dEt_method": ["endpoints", "sqrt"],
        "length_mode": ["electrode", "particle", "direct"],
    }
    method_choices = {
        "insitu": {"formation_eis": ["ocp", "cutoff"]},
        "battery": {"program": ["cycle", "rate", "gitt"], "first": ["discharge", "charge"]},
    }

    commands = {name: _extract_command_schema(name, sp) for name, sp in subparsers_map.items()}
    return {
        "commands": commands,
        "fit_templates": fit_templates,
        "drt_params": _dataclass_schema(drt_options.DRTParams, docs=_DRT_PARAM_DOCS, choices=drt_choices),
        "gitt_params": _dataclass_schema(
            GittSettings,
            docs=_GITT_PARAM_DOCS,
            exclude=_GITT_EXCLUDED_FIELDS,
            choices=gitt_choices,
        ),
        "method_params": {
            "insitu": _dataclass_schema(
                InsituParams, docs=_METHOD_PARAM_DOCS["insitu"], choices=method_choices["insitu"]
            ),
            "cv": _dataclass_schema(CVParams, docs=_METHOD_PARAM_DOCS["cv"]),
            "battery": _dataclass_schema(
                BatteryParams, docs=_METHOD_PARAM_DOCS["battery"], choices=method_choices["battery"]
            ),
        },
        "exit_codes": EXIT_CODES,
    }


def _cmd_schema(args, *, subparsers_map: dict[str, argparse.ArgumentParser], **_):
    full = _build_full_schema(subparsers_map)
    target = args.command_name
    if target is None:
        return full, [], []
    if target not in full["commands"]:
        valid = ", ".join(full["commands"].keys())
        raise _CLIError("InvalidArgs", f"未知命令：{target}。可用命令：{valid}", exit_code=2)
    out: dict[str, Any] = {
        "command": full["commands"][target],
        "exit_codes": full["exit_codes"],
    }
    if target == "fit":
        out["fit_templates"] = full["fit_templates"]
    elif target in ("drt", "eis-drt"):
        out["drt_params"] = full["drt_params"]
    elif target == "cycler":
        out["gitt_params"] = full["gitt_params"]
    elif target == "method":
        out["method_params"] = full["method_params"]
    return out, [], []


# ------------------------------------------------------------------ 命令实现
def _noop(*_args, **_kwargs) -> None:
    pass


def _inspect_one(path_str: str, initial_count: int) -> dict[str, Any]:
    p = Path(path_str)
    abs_p = os.path.abspath(str(p))
    if not p.exists():
        return {
            "path": abs_p,
            "type": "error",
            "error": {"type": "FileNotFound", "message": f"找不到路径：{p}"},
            "suggested_commands": [],
        }

    try:
        # 1. 文件夹
        if p.is_dir():
            from .core import chi_io, eis_split

            manifest = eis_split.read_manifest(p)
            if manifest is not None:
                items = manifest.get("items", [])
                by_group: dict[str, int] = {}
                for it in items:
                    g = str(it.get("group", "") or "")
                    by_group[g] = by_group.get(g, 0) + 1
                return {
                    "path": abs_p,
                    "type": "drt_input",
                    "count": len(items),
                    "by_group": by_group,
                    "source": manifest.get("source", ""),
                    "suggested_commands": ["drt", "fit"],
                }

            segs = chi_io.load_chi_eis_folder(p, initial_count=initial_count, log_fn=_noop)
            if segs:
                return {
                    "path": abs_p,
                    "type": "chi_eis_folder",
                    "count": len(segs),
                    "by_group": eis_split.group_counts(segs),
                    "segments": [
                        {
                            "index": int(s.index),
                            "group": s.group,
                            "voltage": float(s.voltage),
                            "name": s.sheet,
                        }
                        for s in segs
                    ],
                    "suggested_commands": ["eis-split", "eis-drt", "fit"],
                }

            recognized: list[dict[str, str]] = []
            from .core import readers
            for child in sorted(p.iterdir(), key=lambda x: x.name.lower()):
                if not child.is_file():
                    continue
                ext = child.suffix.lower()
                if ext in _CYCLER_EXTS:
                    recognized.append({"name": child.name, "kind": "cycler"})
                elif ext in (".txt", ".csv", ".xlsx", ".xls"):
                    try:
                        fmt = readers.detect_format(child)
                    except Exception:
                        fmt = "unknown"
                    if fmt != "unknown":
                        recognized.append({"name": child.name, "kind": fmt})
            return {
                "path": abs_p,
                "type": "folder",
                "recognized_files": recognized,
                "suggested_commands": ["fit"] if any(r["kind"] in ("chi", "donghua") for r in recognized) else [],
            }

        # 2. 充放电文件
        if p.suffix.lower() in _CYCLER_EXTS:
            from .core.cycler import load_cell

            cell = load_cell(p)
            return {
                "path": abs_p,
                "type": "cycler",
                "instrument": cell.info.get("仪器", cell.source),
                "source": cell.source,
                "n_cycles": int(cell.n_cycles),
                "n_points": int(len(cell)),
                "mass_mg": round(cell.mass_g * 1000.0, 6) if cell.mass_g else None,
                "mass_source": cell.mass_source,
                "nominal_mAh_g": cell.nominal_mAh_g,
                "first_direction": cell.first_direction,
                "warnings": list(cell.warnings),
                "suggested_commands": ["cycler"],
            }

        # 3. 电化学工作站文件 / 三列阻抗
        from .core import readers

        fmt = readers.detect_format(p)
        if fmt == "donghua":
            from .core import cv, eis_split

            segs = []
            try:
                segs = eis_split.collect_segments(p, initial_count=initial_count, log_fn=_noop)
            except Exception:
                segs = []
            eis_segs = [s for s in segs if eis_split.three_col_array(s) is not None]
            if eis_segs:
                return {
                    "path": abs_p,
                    "type": "donghua_eis",
                    "count": len(segs),
                    "by_group": eis_split.group_counts(segs),
                    "segments": [
                        {
                            "index": int(s.index),
                            "group": s.group,
                            "voltage": float(s.voltage),
                            "seg_num": s.seg_num,
                        }
                        for s in segs
                    ],
                    "suggested_commands": ["eis-split", "eis-drt", "fit"],
                }

            try:
                cv_segs = cv.read_donghua_cv_segments(p, log_fn=_noop)
            except Exception:
                cv_segs = []
            if cv_segs:
                return {
                    "path": abs_p,
                    "type": "donghua_cv",
                    "segments": len(cv_segs),
                    "suggested_commands": ["cv", "cv-map", "cv-kinetics"],
                }

        elif fmt == "chi":
            from .core import chi_io

            header = chi_io.parse_chi_header(p)
            tech = header.get("technique") or ""
            if tech == "A.C. Impedance":
                header, df = chi_io.read_chi_eis(p)
                return {
                    "path": abs_p,
                    "type": "chi_eis",
                    "technique": tech,
                    "n_points": int(len(df)),
                    "init_e": header.get("init_e"),
                    "high_freq": header.get("high_freq"),
                    "low_freq": header.get("low_freq"),
                    "suggested_commands": ["fit"],
                }
            if tech == "Cyclic Voltammetry":
                header, df = chi_io.read_chi_cv(p)
                return {
                    "path": abs_p,
                    "type": "chi_cv",
                    "technique": tech,
                    "scan_rate": header.get("scan_rate"),
                    "n_points": int(len(df)),
                    "segments_header": header.get("segments"),
                    "suggested_commands": ["cv", "cv-map", "cv-kinetics"],
                }
            return {
                "path": abs_p,
                "type": "chi_other",
                "technique": tech,
                "suggested_commands": [],
            }

        # 三列阻抗 txt/csv 尝试
        if p.suffix.lower() in _EIS_EXTS:
            from .core.eisfit.data import load_spectra

            try:
                specs = load_spectra(p, log=_noop)
            except Exception:
                specs = []
            if specs:
                sp = specs[0]
                return {
                    "path": abs_p,
                    "type": "three_col_eis",
                    "n_points": int(sp.freq.size),
                    "f_min": float(sp.freq.min()) if sp.freq.size else None,
                    "f_max": float(sp.freq.max()) if sp.freq.size else None,
                    "suggested_commands": ["fit"],
                }

        return {
            "path": abs_p,
            "type": "unknown",
            "suggested_commands": [],
        }
    except Exception as exc:
        return {
            "path": abs_p,
            "type": "error",
            "error": {"type": type(exc).__name__, "message": str(exc)},
            "suggested_commands": [],
        }


def _cmd_inspect(args, **_):
    items = [_inspect_one(p, args.initial) for p in args.paths]
    if all("error" in it for it in items):
        raise _CLIError(
            "InspectFailed",
            "所有输入路径均无法读取。",
            exit_code=1,
            result={"items": items},
        )
    return {"items": items}, [], []


def _cmd_cv(args, *, overwrite: bool, json_file: Optional[Path], log, **_):
    inputs = [_require_exists(p, expect_dir=False) for p in args.paths]
    out_dir = Path(os.path.abspath(args.output))

    from .core import cv, readers

    if len(inputs) == 1:
        zip_path = out_dir / f"{inputs[0].stem}.zip"
    else:
        for p in inputs:
            if readers.detect_format(p) != "chi":
                raise _CLIError(
                    "InvalidInput",
                    f"多个 CV 文件合并只支持辰华格式，非辰华文件：{p.name}",
                    exit_code=1,
                )
        base_name = inputs[0].parent.name or "CHI_CV"
        zip_path = out_dir / f"{base_name}_CV_merged.zip"

    extrema_path = out_dir / f"{zip_path.stem}_{cv.EXTREMA_NAME}"
    _check_outputs_safe([zip_path, extrema_path], inputs, overwrite=overwrite, json_file=json_file)

    make_figures = not args.no_figures
    if len(inputs) == 1:
        info = cv.export_cv_zip(inputs[0], out_dir, make_figures=make_figures, log=log)
    else:
        info = cv.export_chi_cv_multi_zip(inputs, out_dir, make_figures=make_figures, log=log)

    actual_zip = Path(info["zip_path"])
    actual_extrema = Path(cv.extract_extrema(actual_zip, out_dir))

    import pandas as pd

    ext_rows = pd.read_excel(actual_extrema).to_dict(orient="records")
    result = {
        "zip_path": str(actual_zip.resolve()),
        "extrema_path": str(actual_extrema.resolve()),
        "segments": int(info["segments"]),
        "scan_rate": info.get("scan_rate"),
        "diffusion_v": info.get("diffusion_v"),
        "diffusion_seg": info.get("diffusion_seg"),
        "file_groups": info.get("file_groups"),
        "extrema_rows": ext_rows,
    }
    return result, [str(actual_zip.resolve()), str(actual_extrema.resolve())], []


def _parse_pick(text: str):
    if text in ("last", "first"):
        return text
    if text.isdigit() and int(text) >= 1:
        return int(text)
    raise argparse.ArgumentTypeError(f"应为 last、first 或正整数：{text!r}")


def _parse_paper(text: str) -> tuple[str, ...]:
    fmts = tuple(t.strip().lower() for t in text.split(",") if t.strip())
    if not fmts or any(f not in ("pdf", "svg") for f in fmts):
        raise argparse.ArgumentTypeError(f"应为 pdf、svg 或 pdf,svg：{text!r}")
    return fmts


def _picked_loops(args, inputs, log, need_rates=True):
    """按 --rates / --counts / --pick / --segs 读取并选圈。返回 (loops, warnings)。"""
    from .core import cv_map

    loops = cv_map.load_loops(inputs, log=log)
    warnings: list[str] = []
    if all(lp.rate is not None for lp in loops):
        if args.rates or args.counts:
            raise _CLIError("InvalidArgs", "这些文件里已有扫速，不要再给 --rates / --counts。", exit_code=2)
    elif args.rates:
        warnings += cv_map.assign_rates(loops, args.rates, args.counts or [3])
    elif need_rates:
        raise _CLIError("InvalidArgs", "文件里没有扫速，需要用 --rates 按测量顺序给出（mV/s）。", exit_code=2)
    if args.segs:
        cv_map.select_segments(loops, args.segs)
    else:
        warnings += cv_map.pick(loops, args.pick)
    return loops, warnings


def _cmd_cv_kinetics(args, *, overwrite: bool, json_file: Optional[Path], log, **_):
    inputs = [_require_exists(p, expect_dir=False) for p in args.paths]
    for r in (args.ox_range, args.red_range):
        if r and r[0] == r[1]:
            raise _CLIError("InvalidArgs", "峰的电位范围要给两个不同的数。", exit_code=2)

    from .core import cv_kinetics, cv_map

    loops, warnings = _picked_loops(args, inputs, log)
    ranges = {k: tuple(v) for k, v in (("anodic", args.ox_range), ("cathodic", args.red_range)) if v}
    outputs: list[str] = []
    if args.output:
        name = inputs[0].stem if len(inputs) == 1 else (inputs[0].parent.name or "CHI_CV")
        out_dir = Path(os.path.abspath(args.output))
        _check_outputs_safe([out_dir / f"{name}_CV动力学.zip", out_dir / f"{name}_{cv_kinetics.EXTREMA_NAME}"], inputs,
                            overwrite=overwrite, json_file=json_file)
        res = cv_kinetics.export_kinetics(loops, out_dir, name, ranges, log=log)
        r = res["result"]
        outputs = [res["zip_path"], cv_kinetics.save_extrema(r, out_dir, name)]
    else:
        r = cv_kinetics.analyze(loops, ranges)
    warnings += r.notes

    def fit(f):
        return None if f is None else {"b": f.b, "b_se": f.se, "lg_a": f.a, "r2": f.r2, "n": f.n}

    lists = cv_map.diffusion_lists(loops)
    result = {
        "zip_path": outputs[0] if outputs else None,
        "extrema_path": outputs[1] if outputs else None,
        "diffusion_v": lists["v_text"],
        "diffusion_seg": lists["seg_text"],
        "rates": [float(v) for v in r.rates],
        "segs": list(r.segs),
        "b": {k: {"raw": fit(r.b_raw[k]), "baseline_corrected": fit(r.b_net[k])} for k in cv_map.KINDS},
        "peaks": {
            k: [None if p is None else {"rate": p.rate, "seg": p.seg, "e_V": p.e, "i_raw_mA": p.raw, "baseline_mA": p.base,
                                        "i_net_mA": p.net} for p in r.peaks[k]]
            for k in cv_map.KINDS
        },
        "capacitive_percent": [float(c) for c in r.cap],
        "capacitive_quality": r.quality,
    }
    return result, outputs, warnings


def _cmd_cv_map(args, *, overwrite: bool, json_file: Optional[Path], log, **_):
    inputs = [_require_exists(p, expect_dir=False) for p in args.paths]
    if not args.list and not args.output:
        raise _CLIError("InvalidArgs", "需要 -o 输出文件夹（只看各圈信息时用 --list）。", exit_code=2)

    from .core import cv_map

    loops, warnings = _picked_loops(args, inputs, log, need_rates=not args.list)
    outputs: list[str] = []
    info: dict[str, Any] = {"zip_path": None, "rates": None, "segs": None}
    lists: dict[str, Any] = {}
    if not args.list:
        cv_map.chosen(loops)
        name = inputs[0].stem if len(inputs) == 1 else (inputs[0].parent.name or "CHI_CV")
        out_dir = Path(os.path.abspath(args.output))
        _check_outputs_safe([out_dir / f"{name}_CV热图.zip"], inputs, overwrite=overwrite, json_file=json_file)
        res = cv_map.export_cv_map(loops, out_dir, name, log=log)
        info = {k: res[k] for k in ("zip_path", "rates", "segs")}
        warnings += res["notes"]
        lists = cv_map.diffusion_lists(loops)
        outputs = [res["zip_path"]]
    result = {
        **info,
        "diffusion_v": lists.get("v_text"),
        "diffusion_seg": lists.get("seg_text"),
        "loops": [
            {
                "seg": lp.seg,
                "file": lp.file,
                "rate": lp.rate,
                "loop": cv_map.loop_number(loops, lp),
                "complete": bool(lp.complete),
                "selected": bool(lp.selected),
                "e_min": float(lp.e.min()),
                "e_max": float(lp.e.max()),
                "i_max_mA": lp.i_max * 1000,
                "i_min_mA": lp.i_min * 1000,
            }
            for lp in loops
        ],
    }
    return result, outputs, warnings


def _calc_r2(x, y, slope: float, intercept: float) -> Optional[float]:
    import numpy as np

    mask = ~np.isnan(x) & ~np.isnan(y)
    if int(mask.sum()) < 2:
        return None
    xm, ym = x[mask], y[mask]
    ss_tot = float(np.sum((ym - np.mean(ym)) ** 2))
    if ss_tot == 0.0:
        return None
    ss_res = float(np.sum((ym - (slope * xm + intercept)) ** 2))
    return float(1.0 - ss_res / ss_tot)


def _cmd_diffusion(args, *, overwrite: bool, json_file: Optional[Path], **_):
    extrema_path = _require_exists(args.extrema, expect_dir=False)
    targets: list[Path] = []
    fig_path: Optional[Path] = None
    if args.output:
        out_dir = Path(os.path.abspath(args.output))
        fig_path = out_dir / f"{extrema_path.stem}_diffusion.png"
        targets.append(fig_path)
    _check_outputs_safe(targets, [extrema_path], overwrite=overwrite, json_file=json_file)

    from .core import diffusion

    v_text = " ".join(str(x) for x in args.v)
    seg_text = " ".join(str(x) for x in args.seg)
    try:
        res = diffusion.calc_diffusion(extrema_path, v_text, seg_text, str(args.n), str(args.area), str(args.conc))
    except diffusion.InputError as exc:
        raise _CLIError("InvalidInput", str(exc), exit_code=1)

    pos_r2 = _calc_r2(res.sqrt_v, res.pos_ips, res.pos.slope, res.pos.intercept) if res.pos.ok else None
    neg_r2 = _calc_r2(res.sqrt_v, res.neg_ips, res.neg.slope, res.neg.intercept) if res.neg.ok else None

    outputs: list[str] = []
    if fig_path is not None:
        fig_path.parent.mkdir(parents=True, exist_ok=True)
        diffusion.save_fit_figure(res, fig_path)
        outputs.append(str(fig_path.resolve()))

    result = {
        "anodic": {
            "ok": res.pos.ok,
            "slope": res.pos.slope,
            "intercept": res.pos.intercept,
            "D": res.pos.D,
            "r2": pos_r2,
        },
        "cathodic": {
            "ok": res.neg.ok,
            "slope": res.neg.slope,
            "intercept": res.neg.intercept,
            "D": res.neg.D,
            "r2": neg_r2,
        },
        "sqrt_v": res.sqrt_v,
        "pos_ips": res.pos_ips,
        "neg_ips": res.neg_ips,
        "figure_path": outputs[0] if outputs else None,
    }
    return result, outputs, []


def _parse_eis_sources(args):
    """校验 INPUT / --part，返回 (main_path, inputs, opts, is_chi)。"""
    from .core import eis_split, pipeline

    if args.input and args.part:
        raise _CLIError("InvalidArgs", "使用 --part 时不能同时指定位置参数 INPUT。", exit_code=2)
    if not args.input and not args.part:
        raise _CLIError("InvalidArgs", "请指定 INPUT，或至少提供一个 --part PATH INITIAL DIRECTION。", exit_code=2)

    sources = []
    inputs: list[Path] = []
    if args.part:
        for p_str, init_s, direction in args.part:
            p = _require_exists(p_str)
            try:
                init_n = int(init_s)
            except ValueError:
                raise _CLIError("InvalidArgs", f"--part 的 INITIAL 必须是整数，收到：{init_s!r}", exit_code=2)
            if init_n < 0:
                raise _CLIError("InvalidArgs", f"--part 的 INITIAL 不能为负数，收到：{init_n}", exit_code=2)
            if direction not in eis_split.DIRECTIONS:
                raise _CLIError(
                    "InvalidArgs",
                    f"--part 的 DIRECTION 必须是 {list(eis_split.DIRECTIONS)} 之一，收到：{direction!r}",
                    exit_code=2,
                )
            inputs.append(p)
            sources.append(eis_split.SplitSource(path=str(p), initial_count=init_n, direction=direction))
        dir_flags = [p.is_dir() for p in inputs]
        if any(dir_flags) and not all(dir_flags):
            raise _CLIError("InvalidInput", "--part 必须全部是东华数据文件或全部是辰华 EIS 文件夹。", exit_code=1)
        is_chi = dir_flags[0]
        main_path = inputs[0]
    else:
        main_path = _require_exists(args.input)
        inputs.append(main_path)
        is_chi = main_path.is_dir()

    if args.fmin is not None and (not math.isfinite(args.fmin) or args.fmin <= 0):
        raise _CLIError("InvalidArgs", f"--fmin 必须为大于 0 的有限数字，收到：{args.fmin}", exit_code=2)

    opts = pipeline.SplitOptions(
        only_three=bool(getattr(args, "only_three", False)),
        initial_count=args.initial,
        zim_sign=args.zim_sign,
        drt_use_freq_min=args.fmin is not None,
        freq_threshold=float(args.fmin) if args.fmin is not None else 0.1,
        sources=sources,
    )
    return main_path, inputs, opts, is_chi


def _cmd_eis_split(args, *, overwrite: bool, json_file: Optional[Path], log, **_):
    main_path, inputs, opts, is_chi = _parse_eis_sources(args)
    out_dir = Path(os.path.abspath(args.output))

    from .core import eis_split, pipeline

    base = pipeline.result_base(main_path, opts)
    zip_path = out_dir / f"{base}_eis_txt.zip"
    drt_dir = Path(pipeline.default_drt_input_dir(main_path, out_dir, opts))
    _check_outputs_safe([zip_path, drt_dir], inputs, overwrite=overwrite, json_file=json_file)

    if overwrite and drt_dir.exists() and not (drt_dir / eis_split.MANIFEST_NAME).is_file():
        if any(drt_dir.iterdir()):
            raise _CLIError(
                "OutputExists",
                f"文件夹已存在且不是本程序生成的（缺少 {eis_split.MANIFEST_NAME}），请先移走或更换输出目录：{drt_dir}",
                exit_code=1,
            )

    if is_chi:
        info = pipeline.chi_folder_to_drt_input(main_path, out_dir, opts, log=log)
    else:
        info = pipeline.split_to_drt_input(main_path, out_dir, opts, log=log)

    seg_items = []
    for seg in info["segments"]:
        arr = eis_split.three_col_array(seg)
        seg_items.append({
            "index": int(seg.index),
            "group": seg.group,
            "voltage": float(seg.voltage),
            "n_points": int(len(arr)) if arr is not None else 0,
            "fname": seg.fname,
            "sheet": seg.sheet,
        })

    out_zip = str(Path(info["zip_path"]).resolve())
    out_drt = str(Path(info["drt_dir"]).resolve())
    result = {
        "zip_path": out_zip,
        "drt_dir": out_drt,
        "count": int(info["count"]),
        "by_group": info["by_group"],
        "skipped": int(info["skipped"]),
        "zim_sign": info["zim_sign"],
        "segments": seg_items,
    }
    return result, [out_zip, out_drt], []


def _cmd_eis_drt(args, *, overwrite: bool, json_file: Optional[Path], log, **_):
    main_path, inputs, opts, is_chi = _parse_eis_sources(args)
    drt_params = _drt_params_from_kv(args.set)
    out_dir = Path(os.path.abspath(args.output))

    from .core import pipeline

    zip_path = Path(pipeline.default_pipeline_zip(main_path, out_dir, opts))
    _check_outputs_safe([zip_path], inputs, overwrite=overwrite, json_file=json_file)

    origin = not args.no_origin
    if is_chi:
        res = pipeline.run_chi_folder_and_drt(main_path, str(zip_path), opts, drt_params, log=log, origin=origin)
    else:
        res = pipeline.run_split_and_drt(main_path, str(zip_path), opts, drt_params, log=log, origin=origin)

    failed_list = [{"file": f, "error": err} for f, err in res["failed"]]
    warnings = [f"DRT 失败：{f} — {err}" for f, err in res["failed"]]
    out_zip = str(Path(res["zip_path"]).resolve())
    result = {
        "zip_path": out_zip,
        "count": int(res["count"]),
        "ok_count": len(res["ok"]),
        "failed_count": len(failed_list),
        "ok": list(res["ok"]),
        "failed": failed_list,
        "by_group": res["by_group"],
    }
    return result, [out_zip], warnings


def _cmd_drt(args, *, overwrite: bool, json_file: Optional[Path], log, **_):
    folder = _require_exists(args.folder, expect_dir=True)
    drt_params = _drt_params_from_kv(args.set)
    out_dir = Path(os.path.abspath(args.output))

    from .core import drt_files

    has_manifest = (folder / drt_files.MANIFEST_NAME).is_file()
    recursive = bool(args.recursive or has_manifest)
    insitu_summary = bool(has_manifest)
    zip_name = Path(drt_files.default_zip_path(str(folder))).name
    zip_path = out_dir / zip_name
    _check_outputs_safe([zip_path], [folder], overwrite=overwrite, json_file=json_file)

    from .core import drt_core

    res = drt_core.process_folder(
        str(folder),
        str(zip_path),
        drt_params,
        log=log,
        recursive=recursive,
        insitu_summary=insitu_summary,
        origin=not args.no_origin,
    )
    failed_list = [{"file": f, "error": err} for f, err in res["failed"]]
    warnings = [f"DRT 失败：{f} — {err}" for f, err in res["failed"]]
    out_zip = str(Path(res["zip_path"]).resolve())
    result = {
        "zip_path": out_zip,
        "ok_count": len(res["ok"]),
        "failed_count": len(failed_list),
        "ok": list(res["ok"]),
        "failed": failed_list,
        "recursive": recursive,
        "insitu_summary": insitu_summary,
    }
    return result, [out_zip], warnings


def _build_fit_resistances(res) -> dict[str, dict[str, Any]]:
    """按电阻所在弧（而非硬编码第 1 个弧）取 f_c 与 C_eff；无别名的电阻用参数名作 key。"""
    arc_idx_by_r: dict[str, int] = {}
    for k, arc in enumerate(res.circuit.arcs, start=1):
        arc_idx_by_r[arc.resistor.param_names[0]] = k
    aliases = res.aliases or {}
    out: dict[str, dict[str, Any]] = {}
    for elem in res.circuit.elements:
        if elem.symbol != "R":
            continue
        pname = elem.param_names[0]
        key = aliases.get(pname, pname)
        arc_k = arc_idx_by_r.get(pname)
        out[key] = {
            "param": pname,
            "value": res.params.get(pname),
            "stderr_pct": res.stderr_pct.get(pname),
            "f_c": res.derived.get(f"f_c{arc_k}") if arc_k is not None else None,
            "C_eff": res.derived.get(f"C_eff{arc_k}") if arc_k is not None else None,
        }
    return out


def _load_selected(args, inputs, log):
    """读入阻抗谱，按 --select 挑选。"""
    from .core.eisfit.data import load_spectra

    spectra = load_spectra([str(p) for p in inputs], log=log, zim_sign=args.zim_sign, initial_count=args.initial)
    if args.select is None:
        return spectra
    wanted = _parse_select_indices(args.select)
    avail = {sp.index for sp in spectra}
    missing = [k for k in wanted if k not in avail]
    if missing:
        raise _CLIError(
            "InvalidSelection",
            f"--select 中以下序号不存在：{missing}。可选序号范围：{sorted(avail)}",
            exit_code=1,
        )
    return [sp for sp in spectra if sp.index in set(wanted)]


def _source_name(inputs) -> str:
    """来源名规则与 ui/pages/fit_page.py 一致。"""
    if len(inputs) == 1:
        return inputs[0].name if inputs[0].is_dir() else inputs[0].stem
    return inputs[0].parent.name or "EIS"


def _kk_json(r) -> dict[str, Any]:
    if r is None or isinstance(r, str):
        return {"level": None, "message": r or "没有检验"}
    return {
        "level": r.level,
        "message": r.describe(),
        "max_strict_pct": r.max_strict,
        "max_relaxed_pct": r.max_relaxed,
        "flagged_freqs": [float(x) for x in r.flagged_freqs()],
    }


def _cmd_kk(args, *, overwrite: bool, json_file: Optional[Path], log, **_):
    inputs = [_require_exists(p) for p in args.paths]
    if not (math.isfinite(args.limit) and args.limit > 0):
        raise _CLIError("InvalidArgs", f"--limit 必须大于 0：{args.limit}", exit_code=2)
    out_dir = Path(os.path.abspath(args.output)) / f"{_source_name(inputs)}_KK" if args.output else None
    targets = [out_dir / n for n in ("数据核对.xlsx", "KK_overview.png")] if out_dir else []
    _check_outputs_safe(targets, inputs, overwrite=overwrite, json_file=json_file)

    from .core import eis_check, eis_crosscheck

    spectra = _load_selected(args, inputs, log)
    res = eis_check.check_spectra(spectra, args.limit, log=log)
    outputs = [str(Path(p).resolve()) for p in eis_crosscheck.write_check(out_dir, spectra, res)] if out_dir else []
    levels: dict[str, int] = {}
    items = []
    for sp, r in zip(spectra, res):
        j = _kk_json(r)
        levels[j["level"] or "没有检验"] = levels.get(j["level"] or "没有检验", 0) + 1
        items.append({"index": int(sp.index), "name": sp.name, "group": sp.group, "voltage": sp.voltage, **j})
    warnings = [f"第 {it['index']} 条谱 {it['level'] or '没有检验'}：{it['message']}"
                for it in items if it["level"] != eis_check.OK]
    return {"limit_pct": args.limit, "levels": levels, "spectra": items}, outputs, warnings


def _cmd_arrhenius(args, *, overwrite: bool, json_file: Optional[Path], **_):
    from .core import arrhenius

    out = Path(os.path.abspath(args.output)) / "活化能.xlsx" if args.output else None
    _check_outputs_safe([out, out.with_suffix(".png")] if out else [], [], overwrite=overwrite, json_file=json_file)
    results = []
    for k, r in enumerate(args.r, 1):
        name = args.names[k - 1] if args.names and k <= len(args.names) else (f"R{k}" if len(args.r) > 1 else "R")
        try:
            results.append(arrhenius.fit_arrhenius(args.t, r, name, args.form))
        except ValueError as exc:
            raise _CLIError("InvalidInput", str(exc), exit_code=1)
    outputs = []
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        outputs = [str(Path(p).resolve()) for p in arrhenius.export(str(out), results)]
    result = {
        "form": args.form,
        "results": [
            {"name": q.name, "Ea_kJ_mol": q.ea, "stderr_kJ_mol": q.ea_se, "ci95_kJ_mol": q.ea_ci95,
             "ln_A": q.ln_a, "r2": q.r2, "n": len(q.t_c)}
            for q in results
        ],
    }
    return result, outputs, [f"{q.name}：{w}" for q in results for w in q.warnings]


def _cmd_fit(args, *, overwrite: bool, json_file: Optional[Path], log, **_):
    inputs = [_require_exists(p) for p in args.paths]

    from .core.eisfit.circuit import CDCParseError, TEMPLATES, parse_cdc

    valid_tpl_keys = [k for k, t in TEMPLATES.items() if t.cdc]
    circuit_arg = args.circuit.strip()
    if circuit_arg == "auto":
        allowed_param_names = set(parse_cdc(TEMPLATES["single_wo"].cdc).param_names) & set(
            parse_cdc(TEMPLATES["double_wo"].cdc).param_names
        )
        circuit_label = TEMPLATES["auto"].label
    elif circuit_arg in TEMPLATES and TEMPLATES[circuit_arg].cdc:
        circ_obj = parse_cdc(TEMPLATES[circuit_arg].cdc)
        allowed_param_names = set(circ_obj.param_names)
        circuit_label = TEMPLATES[circuit_arg].label
    else:
        try:
            circ_obj = parse_cdc(circuit_arg)
        except CDCParseError as exc:
            raise _CLIError(
                "InvalidCircuit",
                f"无效的电路 {circuit_arg!r}：{exc}。可用模板 key：auto, {', '.join(valid_tpl_keys)}",
                exit_code=1,
            )
        allowed_param_names = set(circ_obj.param_names)
        circuit_label = circ_obj.normalized_cdc

    fixed_map = _parse_float_kv(args.fix, option_name="--fix")
    init_map = _parse_float_kv(args.init, option_name="--init")
    for opt_label, pmap in (("--fix", fixed_map), ("--init", init_map)):
        bad = [k for k in pmap if k not in allowed_param_names]
        if bad:
            scope = "auto 模式（single_wo / double_wo 共有参数）" if circuit_arg == "auto" else f"电路 {circuit_arg}"
            raise _CLIError(
                "InvalidParams",
                f"{opt_label} 含不支持的参数名：{', '.join(bad)}。{scope} 可用参数：{', '.join(sorted(allowed_param_names))}",
                exit_code=1,
            )

    fmin, fmax = args.fmin, args.fmax
    if fmin is not None and (not math.isfinite(fmin) or fmin <= 0):
        raise _CLIError("InvalidArgs", f"--fmin 必须大于 0：{fmin}", exit_code=2)
    if fmax is not None and (not math.isfinite(fmax) or fmax <= 0):
        raise _CLIError("InvalidArgs", f"--fmax 必须大于 0：{fmax}", exit_code=2)
    if fmin is not None and fmax is not None and fmin >= fmax:
        raise _CLIError("InvalidArgs", f"--fmin（{fmin}）必须小于 --fmax（{fmax}）。", exit_code=2)
    f_range = (fmin, fmax) if (fmin is not None or fmax is not None) else None

    excl_map = {"auto": None, "yes": True, "no": False}
    exclude_inductive = excl_map[args.exclude_inductive]

    src_name = _source_name(inputs)

    out_zip: Optional[Path] = None
    if args.output:
        out_dir = Path(os.path.abspath(args.output))
        out_zip = out_dir / f"{src_name}_EIS拟合.zip"
    _check_outputs_safe([out_zip] if out_zip else [], inputs, overwrite=overwrite, json_file=json_file)

    from .core.eisfit.batch import FitSettings, run_batch

    spectra = _load_selected(args, inputs, log)

    overrides = None
    if fixed_map or init_map:
        ov_entry: dict[str, Any] = {}
        if fixed_map:
            ov_entry["fixed"] = fixed_map
        if init_map:
            ov_entry["init"] = init_map
        overrides = {i: dict(ov_entry) for i in range(len(spectra))}

    settings = FitSettings(
        weighting=args.weighting,
        f_range=f_range,
        exclude_inductive=exclude_inductive,
        zim_sign=args.zim_sign,
        circuit_label=circuit_label,
    )
    results = run_batch(spectra, circuit_arg, settings=settings, overrides=overrides, log=log)

    check = None
    if args.check:
        from .core import eis_check, eis_crosscheck

        kk = eis_check.check_spectra(spectra, log=log)
        cmp = eis_crosscheck.compare_with_drt(spectra, results, log=log)
        check = dict(spectra=spectra, kk=kk, cmp=cmp)

    items = []
    status_counts = {"成功": 0, "警告": 0, "失败": 0}
    for sp, res in zip(spectra, results):
        status_counts[res.status] = status_counts.get(res.status, 0) + 1
        params_out = {
            pname: {
                "value": res.params.get(pname),
                "stderr": res.stderr.get(pname),
                "stderr_pct": res.stderr_pct.get(pname),
                "fixed": pname in res.fixed,
            }
            for pname in res.circuit.param_names
        }
        items.append({
            "index": int(sp.index),
            "name": sp.name,
            "group": sp.group,
            "voltage": sp.voltage,
            "status": res.status,
            "template": res.template_key,
            "circuit": res.circuit.normalized_cdc,
            "rms_pct": res.rms_pct,
            "chi2": res.chi2,
            "aicc": res.aicc,
            "n_used": int(res.n_used),
            "resistances": _build_fit_resistances(res),
            "params": params_out,
            "warnings": list(res.warnings),
            "notes": list(res.notes),
        })
        if check:
            i = len(items) - 1
            items[-1]["kk"] = _kk_json(check["kk"][i])
            items[-1]["drt_compare"] = check["cmp"].tables.get(i, [])

    outputs: list[str] = []
    if out_zip is not None:
        from .core.eisfit.export import export_results

        exported = export_results(
            spectra,
            results,
            out_zip,
            settings=settings,
            origin=not args.no_origin,
            log=log,
            source_name=src_name,
            check=check,
        )
        outputs.append(str(Path(exported).resolve()))

    payload = {
        "zip_path": outputs[0] if outputs else None,
        "source_name": src_name,
        "status_counts": status_counts,
        "spectra": items,
    }
    if status_counts.get("失败", 0) == len(results) and results:
        raise _CLIError(
            "AllFitsFailed",
            "所有阻抗谱拟合均失败。",
            exit_code=1,
            result=payload,
            outputs=outputs,
        )
    n_warn = sum(1 for it in items if it["warnings"] or it["status"] != "成功")
    warnings = []
    if check:
        warnings += check["cmp"].jump_texts(spectra)
        n_bad = sum(1 for it in items if it["kk"]["level"] != "未发现问题")
        n_off = sum(1 for it in items if any(row["说明"].startswith("相差超过") for row in it["drt_compare"]))
        if n_bad:
            warnings.append(f"{n_bad} 条谱没有通过 KK 检验或没有检验，看 result.spectra[].kk。")
        if n_off:
            warnings.append(f"{n_off} 条谱里有弧的电阻和 DRT 峰面积相差较大，看 result.spectra[].drt_compare。")
    if n_warn:
        warnings.append(
            f"{len(items)} 条谱里有 {n_warn} 条带警告或拟合失败，逐条看 result.spectra[].status 和 result.spectra[].warnings。"
        )
    return payload, outputs, warnings


def _summarize_gitt(gitt_df, note: str) -> Optional[dict[str, Any]]:
    if gitt_df is None:
        return None
    import numpy as np

    by_direction: dict[str, dict[str, Any]] = {}
    for direction in dict.fromkeys(str(x) for x in gitt_df["方向"]):
        sub = gitt_df[gitt_df["方向"] == direction]
        d_vals = sub["D (cm²/s)"].to_numpy(dtype=float)
        valid = d_vals[np.isfinite(d_vals)]
        by_direction[direction] = {
            "count": int(len(sub)),
            "valid_D_count": int(len(valid)),
            "D_median": float(np.median(valid)) if len(valid) else None,
            "D_min": float(np.min(valid)) if len(valid) else None,
            "D_max": float(np.max(valid)) if len(valid) else None,
        }
    return {
        "n_pulses": int(len(gitt_df)),
        "note": note,
        "by_direction": by_direction,
    }


def _cmd_cycler(args, *, overwrite: bool, json_file: Optional[Path], log, **_):
    inputs = [_require_exists(p, expect_dir=False) for p in args.paths]
    masses_mg: Optional[list[float]] = None
    if args.mass_mg is not None:
        if len(args.mass_mg) == 1:
            masses_mg = [args.mass_mg[0]] * len(inputs)
        elif len(args.mass_mg) == len(inputs):
            masses_mg = list(args.mass_mg)
        else:
            raise _CLIError(
                "InvalidArgs",
                f"--mass-mg 个数（{len(args.mass_mg)}）必须为 1 或与文件数（{len(inputs)}）一致。",
                exit_code=2,
            )
        if any(not math.isfinite(m) or m <= 0 for m in masses_mg):
            raise _CLIError("InvalidArgs", "--mass-mg 必须全部大于 0。", exit_code=2)

    if args.area is not None and (not math.isfinite(args.area) or args.area <= 0):
        raise _CLIError("InvalidArgs", "--area 必须大于 0。", exit_code=2)
    if args.nominal is not None and (not math.isfinite(args.nominal) or args.nominal <= 0):
        raise _CLIError("InvalidArgs", "--nominal 必须大于 0。", exit_code=2)
    if args.retention_ref < 1:
        raise _CLIError("InvalidArgs", "--retention-ref 必须 >= 1。", exit_code=2)

    gitt_settings = _gitt_settings_from_kv(args.gitt)

    out_zip: Optional[Path] = None
    if args.output:
        out_dir = Path(os.path.abspath(args.output))
        out_zip = out_dir / f"充放电分析_{_dt.datetime.now():%Y%m%d_%H%M}.zip"
    _check_outputs_safe([out_zip] if out_zip else [], inputs, overwrite=overwrite, json_file=json_file)

    from .core.cycler import load_cell
    from .core.cycler.analysis import CellSettings
    from .core.cycler.export import dqdv_unit_text, export_cycler, rate_table, summary_table
    from .core.cycler.project import AnalysisOptions, analyze

    opts = AnalysisOptions(
        cycles_text=args.cycles,
        heat_cycles_text=args.track_cycles,
        gitt=gitt_settings,
    )

    cell_results = []
    file_items = []
    for idx, p in enumerate(inputs):
        cell = load_cell(p)
        cs = CellSettings.from_cell(cell)
        if masses_mg is not None:
            new_mass_g = masses_mg[idx] / 1000.0
            if cell.mass_g is None or abs(new_mass_g - cell.mass_g) > 1e-12:
                cell.mass_source = "manual"
            cs.mass_g = new_mass_g
        if args.area is not None:
            cs.area_cm2 = float(args.area)
        if args.nominal is not None:
            cs.nominal_mAh_g = float(args.nominal)
        cs.ce_mode = args.ce_mode
        cs.retention_ref = int(args.retention_ref)

        r = analyze(cell, cs, opts)
        cell_results.append(r)

        warns = list(cell.warnings) + list(r.summary.attrs.get("notes", [])) + list(r.cycle_notes)
        item: dict[str, Any] = {
            "path": str(p.resolve()),
            "name": r.name,
            "mass_source": cell.mass_source,
            "overview": r.overview,
            "cap_unit": r.cap_unit,
            "dqdv_unit": dqdv_unit_text(r),
            "rate": {
                "is_rate_test": bool(r.rate.is_rate_test),
                "note": r.rate.note,
                "segments": rate_table(r).to_dict(orient="records"),
            },
            "peak_ref": int(r.peak_ref),
            "peak_windows": [
                {
                    "name": w.name,
                    "kind": w.kind,
                    "lo": w.lo,
                    "hi": w.hi,
                    "ref_v": w.ref_v,
                    "ref_h": w.ref_h,
                }
                for w in r.peak_windows
            ],
            "gitt": _summarize_gitt(r.gitt, r.gitt_note),
            "warnings": warns,
        }
        if args.per_cycle:
            item["per_cycle"] = summary_table(r).to_dict(orient="records")
        file_items.append(item)

    outputs: list[str] = []
    if out_zip is not None:
        exported = export_cycler(
            cell_results,
            out_zip,
            opts,
            origin=not args.no_origin,
            log=log,
            title=out_zip.stem,
        )
        outputs.append(str(Path(exported).resolve()))

    result = {
        "zip_path": outputs[0] if outputs else None,
        "files": file_items,
    }
    warnings = [f"{it['name']}：{w}" for it in file_items for w in it["warnings"]]
    return result, outputs, warnings


def _format_method_steps(steps, params, instrument: str, n_split: int) -> list[dict[str, Any]]:
    from .core.methods.protocol import fmt_num

    rows: list[dict[str, Any]] = []
    for idx, st in enumerate(steps, start=1):
        if st.kind == "eis":
            kind_txt = "开路EIS" if st.target is None else "EIS"
            volt_txt = "OCP" if st.target is None else f"{fmt_num(st.target)} V"
            desc = f"{fmt_num(params.f_high)}→{fmt_num(params.f_low)} Hz, 振幅 {fmt_num(params.amp * 1000)} mV"
            if params.qt:
                desc += f", 静置 {fmt_num(params.qt)} s"
        elif st.kind == "cp":
            kind_txt = "恒流充电" if st.direction == "C" else "恒流放电"
            volt_txt = f"{fmt_num(st.target)} V"
            cmp_sym = "≥" if st.direction == "C" else "≤"
            phase_tag = "化成 · " if st.phase == "formation" else ""
            desc = f"{phase_tag}{fmt_num(params.current * 1000)} mA，截止 {cmp_sym} {fmt_num(st.target)} V"
            if instrument == "chi" and n_split > 1:
                desc += f"（拆成 {n_split} 段）"
        elif st.kind == "lsv":
            kind_txt = "LSV"
            volt_txt = f"OCP → {fmt_num(st.target)} V"
            rate_mv = fmt_num(st.extra["v"] * 1000)
            desc = (
                f"预扫描至起始电位，扫速 {rate_mv} mV/s"
                if instrument == "chi"
                else f"随首个 CV 从开路起扫至 {fmt_num(st.target)} V"
            )
        else:
            kind_txt = "CV"
            volt_txt = f"{fmt_num(st.extra['el'])}–{fmt_num(st.extra['eh'])} V"
            rate_mv = fmt_num(st.extra["v"] * 1000)
            cyc = st.extra["cycles"]
            desc = f"扫速 {rate_mv} mV/s，{cyc} 圈"
            if instrument == "chi":
                desc += f"（cl={st.extra['cl']}）"
        rows.append({
            "step": idx,
            "kind": kind_txt,
            "voltage": volt_txt,
            "filename": st.filename if instrument == "chi" else "",
            "description": desc,
        })
    return rows


def _cmd_method(args, *, overwrite: bool, json_file: Optional[Path], **_):
    kind = args.kind
    instrument = args.instrument
    valid_inst = ("chi", "donghua") if kind in ("insitu", "cv") else ("neware", "land")
    if instrument not in valid_inst:
        raise _CLIError(
            "InvalidArgs",
            f"method {kind} 只支持仪器 {', '.join(valid_inst)}，收到：{instrument!r}",
            exit_code=2,
        )

    if not args.dry_run and not args.output:
        raise _CLIError("InvalidArgs", "非 --dry-run 模式必须指定 -o DIR。", exit_code=2)

    if args.name is not None:
        if not args.name.strip() or Path(args.name).is_absolute() or args.name != Path(args.name).name:
            raise _CLIError("InvalidArgs", f"--name 必须是纯文件名，收到：{args.name!r}", exit_code=2)

    inputs: list[Path] = []
    values: dict[str, Any] = {}
    if args.params:
        pfile = _require_exists(args.params, expect_dir=False)
        inputs.append(pfile)
        try:
            loaded = json.loads(pfile.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            raise _CLIError("InvalidParams", f"无法解析参数文件 {pfile.name}：{exc}", exit_code=1)
        if not isinstance(loaded, dict):
            raise _CLIError("InvalidParams", f"参数文件 {pfile.name} 顶层必须是 JSON 对象。", exit_code=1)
        values.update(loaded)

    values.update(_parse_kv_pairs(args.set, option_name="--set"))

    hints: list[str] = []
    warnings: list[str] = []
    estimated_hours: Optional[float] = None
    init_eis_cnt: Optional[int] = None
    summary_text = ""

    if kind == "battery":
        from .core.methods import battery

        p = _apply_dataclass_values(
            battery.BatteryParams,
            values,
            choices={"program": list(battery.PROGRAMS.keys()), "first": ["discharge", "charge"]},
            label="BatteryParams",
        )
        try:
            prog = battery.generate(p, instrument)
        except battery.SpecError as exc:
            raise _CLIError("InvalidParams", str(exc), exit_code=1)

        tag = {"cycle": "化成循环", "rate": "倍率", "gitt": "GITT"}[p.program]
        base = f"{p.name.strip()}_{tag}" if p.name.strip() else tag
        for ch in '\\/:*?"<>|':
            base = base.replace(ch, "_")
        default_name = base + prog.ext
        data = prog.data
        steps_preview = [
            {"step": r[0], "kind": r[1], "amount": r[2], "end": r[3], "note": r[4]}
            for r in prog.rows
        ]
        hints.extend(prog.warnings)
        estimated_hours = prog.hours
        summary_text = prog.summary
    else:
        from .core.methods import chi_macro, donghua_xml, protocol

        is_chi = instrument == "chi"
        ext = ".mcr" if is_chi else ".xml"
        if kind == "insitu":
            cp_default = (
                protocol.CHI_DEFAULT_CP_TIME_LIMIT if is_chi else protocol.DONGHUA_DEFAULT_CP_TIME_LIMIT
            )
            p = _apply_dataclass_values(
                protocol.InsituParams,
                values,
                choices={"formation_eis": ["ocp", "cutoff"]},
                defaults_override={"cp_time_limit": cp_default},
                label="InsituParams",
            )
            errors = chi_macro.validate_chi_insitu(p) if is_chi else protocol.validate_insitu(p)
            if errors:
                raise _CLIError("InvalidParams", "\n".join(errors), exit_code=1)
            steps = protocol.build_insitu_steps(p)
            data = (
                chi_macro.render_insitu(steps, p).encode("ascii")
                if is_chi
                else donghua_xml.render_insitu_xml(steps, p)
            )
            n_split = protocol.cp_split_count(p) if is_chi else 1
            steps_preview = _format_method_steps(steps, p, instrument, n_split)
            hints.extend(protocol.insitu_warnings(p))
            init_eis_cnt = int(protocol.initial_eis_count(p))
            if p.capacity_mah is not None:
                estimated_hours = protocol.estimate_max_cp_time(p.capacity_mah, p.current) / 3600.0
            n_eis = sum(1 for s in steps if s.kind == "eis")
            n_cp = sum(1 for s in steps if s.kind == "cp")
            summary_text = f"共 {len(steps)} 步（{n_eis} 次 EIS，{n_cp} 次恒流）；初始段数={init_eis_cnt}"
        else:
            p = _apply_dataclass_values(protocol.CVParams, values, label="CVParams")
            errors = chi_macro.validate_chi_cv(p) if is_chi else protocol.validate_cv(p)
            if errors:
                raise _CLIError("InvalidParams", "\n".join(errors), exit_code=1)
            steps = protocol.build_cv_steps(p)
            data = (
                chi_macro.render_cv(steps, p).encode("ascii")
                if is_chi
                else donghua_xml.render_cv_xml(steps, p)
            )
            steps_preview = _format_method_steps(steps, p, instrument, 1)
            n_cv = sum(1 for s in steps if s.kind == "cv")
            summary_text = f"共 {len(steps)} 步（{n_cv} 个扫速）"

        default_name = f"{kind}_{p.cell_type.value}{ext}"

    warnings.extend(hints)
    warnings.append(_FIRST_USE_WARNING)

    outputs: list[str] = []
    out_file: Optional[str] = None
    if args.dry_run:
        _check_json_file_only(json_file, inputs, overwrite=overwrite)
    else:
        out_dir = Path(os.path.abspath(args.output))
        dest = out_dir / (args.name if args.name else default_name)
        _check_outputs_safe([dest], inputs, overwrite=overwrite, json_file=json_file)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        out_file = str(dest.resolve())
        outputs.append(out_file)

    result: dict[str, Any] = {
        "kind": kind,
        "instrument": instrument,
        "dry_run": bool(args.dry_run),
        "default_filename": default_name,
        "file": out_file,
        "summary": summary_text,
        "steps": steps_preview,
        "hints": hints,
        "estimated_hours": estimated_hours,
    }
    if kind == "insitu":
        result["initial_eis_count"] = init_eis_cnt
    return result, outputs, warnings


# ------------------------------------------------------------------ 解析器构造与入口
def _build_parser() -> tuple[_JsonArgumentParser, dict[str, argparse.ArgumentParser]]:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--quiet", action="store_true", default=argparse.SUPPRESS, help="不输出日志到 stderr")
    common.add_argument("--ascii", action="store_true", default=argparse.SUPPRESS, help="JSON 使用 \\uXXXX 转义")
    common.add_argument("--json-file", default=argparse.SUPPRESS, help="将同一份 JSON 另存为 UTF-8 文件")
    common.add_argument("--overwrite", action="store_true", default=argparse.SUPPRESS, help="允许覆盖已有输出")
    common.add_argument("--debug", action="store_true", default=argparse.SUPPRESS, help="失败时在 stderr 打印 traceback")

    parser = _JsonArgumentParser(
        prog="ecsuite",
        description="ECSuite 电化学与电池数据处理命令行工具（stdout 输出 JSON）",
        epilog="MCP 服务：运行 `ecsuite mcp` 启动 stdio MCP 服务（见 docs/mcp.md）。",
        parents=[common],
    )
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")

    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    sub_map: dict[str, argparse.ArgumentParser] = {}

    def add_cmd(name: str, desc: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=desc, description=desc, parents=[common])
        sub_map[name] = p
        return p

    p_schema = add_cmd("schema", "输出机器可读的命令与参数结构说明")
    p_schema.add_argument("command_name", nargs="?", default=None, help="可选：只输出指定命令的说明")

    p_inspect = add_cmd("inspect", "只读检查输入文件或文件夹的类型与基本信息")
    p_inspect.add_argument("paths", nargs="+", help="要检查的文件或文件夹路径")
    p_inspect.add_argument("--initial", type=int, default=2, help="原位 EIS 的初始段数（默认 2）")

    p_cv = add_cmd("cv", "CV 分段并导出 ZIP 与极值表")
    p_cv.add_argument("paths", nargs="+", help="CV 文件（多文件合并仅支持辰华）")
    p_cv.add_argument("-o", "--output", required=True, help="输出文件夹")
    p_cv.add_argument("--no-figures", action="store_true", help="不生成各段 CV 图")

    p_map = add_cmd("cv-map", "不同扫速 CV：每个扫速选一圈，导出热图（PNG、Excel、Origin 脚本）")
    p_map.add_argument("paths", nargs="+", help="一个东华 CV 文件，或一个 / 多个辰华 CV 文件")
    p_map.add_argument("-o", "--output", default=None, help="输出文件夹（--list 时不需要）")
    p_map.add_argument("--list", action="store_true", help="只返回各圈信息，不写文件")

    p_kin = add_cmd("cv-kinetics", "不同扫速 CV：峰电流扣基线、b 值、电容贡献（至少 3 个扫速）")
    p_kin.add_argument("paths", nargs="+", help="一个东华 CV 文件，或一个 / 多个辰华 CV 文件")
    p_kin.add_argument("-o", "--output", default=None, help="输出文件夹（不给时只返回结果，不写文件）")
    p_kin.add_argument("--ox-range", nargs=2, type=float, default=None, metavar=("LOW", "HIGH"), help="氧化峰所在的电位范围（V），默认自动")
    p_kin.add_argument("--red-range", nargs=2, type=float, default=None, metavar=("LOW", "HIGH"), help="还原峰所在的电位范围（V），默认自动")
    for p in (p_map, p_kin):
        p.add_argument("--rates", nargs="+", type=float, default=None,
                       help="扫速列表（mV/s，按测量顺序）；东华必填，辰华从文件读取")
        p.add_argument("--counts", nargs="+", type=int, default=None, help="每个扫速的圈数：一个数，或和 --rates 一样多（默认 3）")
        p.add_argument("--pick", type=_parse_pick, default="last", help="每个扫速选哪一圈：last（默认）/ first / 第几圈")
        p.add_argument("--segs", nargs="+", type=int, default=None, help="直接指定 Segment 编号（给了就不看 --pick）")

    p_diff = add_cmd("diffusion", "由 CV 极值表计算 Randles-Ševčík 扩散系数")
    p_diff.add_argument("extrema", help="segment_extrema.xlsx 路径")
    p_diff.add_argument("--v", nargs="+", type=float, required=True, help="扫速列表（V/s）")
    p_diff.add_argument("--seg", nargs="+", type=int, required=True, help="对应的 Segment 序号列表")
    p_diff.add_argument("--n", type=float, required=True, help="电子转移数 n")
    p_diff.add_argument("--area", type=float, required=True, help="电极面积 A（cm²）")
    p_diff.add_argument("--conc", type=float, required=True, help="活性物质浓度 C（mol/cm³）")
    p_diff.add_argument("-o", "--output", default=None, help="可选：保存拟合图 PNG 的输出文件夹")

    def add_eis_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("input", nargs="?", default=None, help="东华数据文件或辰华 EIS 文件夹（与 --part 互斥）")
        p.add_argument("-o", "--output", required=True, help="输出文件夹")
        p.add_argument("--initial", type=int, default=2, help="初始段数（默认 2）")
        p.add_argument("--zim-sign", choices=("auto", "keep", "flip"), default="auto", help="虚部符号处理")
        p.add_argument("--fmin", type=float, default=None, help="送进 DRT 的最低频率（Hz）")
        p.add_argument(
            "--part",
            nargs=3,
            action="append",
            metavar=("PATH", "INITIAL", "DIRECTION"),
            help="分次测量合并（按测量先后重复指定；DIRECTION 为 auto/charge/discharge/initial）",
        )

    p_eis_split = add_cmd("eis-split", "原位 EIS 分段并导出分段 ZIP 与 DRT 输入文件夹")
    add_eis_common(p_eis_split)
    p_eis_split.add_argument("--only-three", action="store_true", help="分段 ZIP 内只保留三列数据")

    p_eis_drt = add_cmd("eis-drt", "原位 EIS 分段并一键执行 DRT")
    add_eis_common(p_eis_drt)
    p_eis_drt.add_argument("--set", action="append", metavar="K=V", help="覆盖 DRTParams 字段（可重复）")
    p_eis_drt.add_argument("--no-origin", action="store_true", help="不输出 Origin 脚本")

    p_drt = add_cmd("drt", "对 EIS 文件夹执行批量 DRT 分析")
    p_drt.add_argument("folder", help="EIS 输入文件夹")
    p_drt.add_argument("-o", "--output", required=True, help="输出文件夹")
    p_drt.add_argument("--set", action="append", metavar="K=V", help="覆盖 DRTParams 字段（可重复）")
    p_drt.add_argument("--no-origin", action="store_true", help="不输出 Origin 脚本")
    p_drt.add_argument("--recursive", action="store_true", help="递归处理子文件夹")

    p_kk = add_cmd("kk", "Kramers-Kronig 检验：检查阻抗数据自身是否一致（只标记，不删点）")
    p_kk.add_argument("paths", nargs="+", help="EIS 文件或文件夹")
    p_kk.add_argument("-o", "--output", default=None, help="可选：输出文件夹（Excel 和总览图写进其中的 <来源名>_KK）")
    p_kk.add_argument("--limit", type=float, default=2.0, help="残差限值，百分数（默认 2，经验值）")

    p_fit = add_cmd("fit", "等效电路批量拟合")
    p_fit.add_argument("paths", nargs="+", help="EIS 文件或文件夹")
    p_fit.add_argument("-o", "--output", default=None, help="可选：导出结果 ZIP 的输出文件夹")
    p_fit.add_argument("--circuit", default="auto", help="auto / 模板 key / CDC 字符串")
    p_fit.add_argument("--weighting", choices=("modulus", "proportional", "unit"), default="modulus", help="加权方式")
    p_fit.add_argument("--fmin", type=float, default=None, help="拟合最低频率（Hz）")
    p_fit.add_argument("--fmax", type=float, default=None, help="拟合最高频率（Hz）")
    p_fit.add_argument(
        "--exclude-inductive",
        choices=("auto", "yes", "no"),
        default="auto",
        help="是否排除高频感抗点（Z'' > 0）",
    )
    for p in (p_kk, p_fit):
        p.add_argument("--zim-sign", choices=("auto", "keep", "flip"), default="auto", help="虚部符号处理")
        p.add_argument("--initial", type=int, default=2, help="东华原位 EIS 初始段数（默认 2）")
        p.add_argument("--select", default=None, help="只处理指定序号，如 1-5,8")
    p_fit.add_argument("--check", action="store_true", help="同时做 KK 检验，并把弧电阻和 DRT 峰面积对照")
    p_fit.add_argument("--fix", action="append", metavar="NAME=VAL", help="固定参数（可重复）")
    p_fit.add_argument("--init", action="append", metavar="NAME=VAL", help="设置初值（可重复）")
    p_fit.add_argument("--no-origin", action="store_true", help="不输出 Origin 脚本")

    p_arr = add_cmd("arrhenius", "由不同温度下的电阻求表观活化能（至少 3 个温度）")
    p_arr.add_argument("--t", nargs="+", type=float, required=True, help="温度列表（°C）")
    p_arr.add_argument("--r", nargs="+", type=float, action="append", required=True,
                       help="和温度一一对应的电阻；多个电阻时重复 --r")
    p_arr.add_argument("--names", nargs="+", default=None, help="各组电阻的名称，如 Rsei Rct")
    p_arr.add_argument("--form", choices=("1/R", "T/R"), default="1/R", help="ln(1/R) 或 ln(T/R) 对 1/T，默认 1/R")
    p_arr.add_argument("-o", "--output", default=None, help="可选：输出文件夹（活化能.xlsx 和 .png）")

    p_cyc = add_cmd("cycler", "蓝电/新威充放电数据分析")
    p_cyc.add_argument("paths", nargs="+", help="充放电文件（.cex/.ndax/.nda）")
    p_cyc.add_argument("-o", "--output", default=None, help="可选：导出分析结果 ZIP 的输出文件夹")
    p_cyc.add_argument("--mass-mg", nargs="+", type=float, default=None, help="活性物质质量（mg，1 个或与文件一一对应）")
    p_cyc.add_argument("--area", type=float, default=None, help="电极面积（cm²）")
    p_cyc.add_argument("--nominal", type=float, default=None, help="标称比容量（mAh/g）")
    p_cyc.add_argument(
        "--ce-mode",
        choices=("auto", "discharge_first", "charge_first"),
        default="auto",
        help="库仑效率方向",
    )
    p_cyc.add_argument("--retention-ref", type=int, default=1, help="容量保持率参考圈（从 1 起）")
    p_cyc.add_argument("--cycles", default="1,2,3", help="充放电曲线与 dQ/dV 圈号，如 1,2,3")
    p_cyc.add_argument("--track-cycles", default="", help="热图与峰位追踪圈号（空为全部完整圈）")
    p_cyc.add_argument("--gitt", action="append", metavar="K=V", help="覆盖 GittSettings 字段（可重复）")
    p_cyc.add_argument("--per-cycle", action="store_true", help="在 JSON 中返回逐圈汇总表")
    p_cyc.add_argument("--no-origin", action="store_true", help="不输出 Origin 脚本")

    p_method = add_cmd("method", "生成仪器方法或测试程序")
    p_method.add_argument("kind", choices=("insitu", "cv", "battery"), help="方法类别")
    p_method.add_argument("-o", "--output", default=None, help="输出文件夹（--dry-run 时可省略）")
    p_method.add_argument(
        "--instrument",
        required=True,
        choices=("chi", "donghua", "neware", "land"),
        help="目标仪器（insitu/cv: chi|donghua；battery: neware|land）",
    )
    p_method.add_argument("--params", default=None, help="JSON 参数文件路径")
    p_method.add_argument("--set", action="append", metavar="K=V", help="覆盖参数字段（可重复）")
    p_method.add_argument("--dry-run", action="store_true", help="只校验与预览，不写文件")
    p_method.add_argument("--name", default=None, help="指定输出文件名")

    for name in ("cv-map", "cv-kinetics", "eis-drt", "drt", "kk", "fit", "arrhenius", "cycler"):
        sub_map[name].add_argument("--paper", type=_parse_paper, default=(), metavar="FMT",
                                   help="每张图再存一份论文图（8.5 / 17 cm 宽）：pdf、svg 或 pdf,svg；文件名带“_论文图”")

    return parser, sub_map


_HANDLERS = {
    "schema": _cmd_schema,
    "inspect": _cmd_inspect,
    "cv": _cmd_cv,
    "cv-map": _cmd_cv_map,
    "cv-kinetics": _cmd_cv_kinetics,
    "diffusion": _cmd_diffusion,
    "eis-split": _cmd_eis_split,
    "eis-drt": _cmd_eis_drt,
    "drt": _cmd_drt,
    "kk": _cmd_kk,
    "fit": _cmd_fit,
    "arrhenius": _cmd_arrhenius,
    "cycler": _cmd_cycler,
    "method": _cmd_method,
}


def main(argv: Optional[list[str]] = None) -> int:
    _reconfigure_stdio()
    raw_argv = list(argv) if argv is not None else sys.argv[1:]
    if raw_argv in (["mcp", "-h"], ["mcp", "--help"]):
        sys.stdout.write(
            "用法：ecsuite mcp\n"
            "启动 stdio MCP 服务，把 ECSuite 命令行命令暴露为 MCP 工具。\n"
            "说明见 docs/mcp.md。需要安装 mcp>=2.4。\n"
        )
        sys.stdout.flush()
        return 0
    if raw_argv == ["mcp"]:
        try:
            from . import mcp_server
        except ModuleNotFoundError as exc:
            if exc.name and (exc.name == "mcp" or exc.name.startswith("mcp.")):
                sys.stderr.write("未安装 mcp 包，请运行：pip install \"mcp>=2.4\"\n")
                sys.stderr.flush()
                return 1
            raise
        return mcp_server.main()

    os.environ["MPLBACKEND"] = "Agg"

    orig_stdout = sys.stdout
    orig_stderr = sys.stderr

    parser, sub_map = _build_parser()
    command_name: Optional[str] = None
    quiet = False
    ascii_only = False
    debug = False
    json_file: Optional[Path] = None
    overwrite = False

    def emit(payload: dict[str, Any], *, write_file: bool = True) -> None:
        text = _dump_json(payload, ascii_only=ascii_only)
        if write_file and json_file is not None:
            try:
                _write_json_file(json_file, text)
            except Exception as exc:
                payload = {**payload, "warnings": [*payload["warnings"], f"写入 --json-file 失败：{exc}"]}
                text = _dump_json(payload, ascii_only=ascii_only)
        orig_stdout.write(text)
        orig_stdout.flush()

    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        # --help / --version 保持 argparse 默认行为
        return int(exc.code) if isinstance(exc.code, int) else 0
    except _CLIError as exc:
        # 尽可能从原始 argv 里读取 --ascii / --debug
        raw_argv = list(argv) if argv is not None else sys.argv[1:]
        ascii_only = "--ascii" in raw_argv
        debug = "--debug" in raw_argv
        if debug:
            traceback.print_exc(file=orig_stderr)
        emit(
            {
                "ok": False,
                "command": command_name,
                "version": __version__,
                "error": {"type": exc.error_type, "message": exc.message},
                "outputs": [],
                "warnings": [],
            },
            write_file=False,
        )
        return exc.exit_code

    command_name = getattr(args, "command", None)
    quiet = bool(getattr(args, "quiet", False))
    ascii_only = bool(getattr(args, "ascii", False))
    debug = bool(getattr(args, "debug", False))
    overwrite = bool(getattr(args, "overwrite", False))
    jf_raw = getattr(args, "json_file", None)
    json_file = Path(os.path.abspath(jf_raw)) if jf_raw else None

    def log_fn(msg: Any) -> None:
        if not quiet:
            orig_stderr.write(f"{msg}\n")
            orig_stderr.flush()

    redirect_target = io.StringIO() if quiet else orig_stderr
    handler = _HANDLERS[command_name]
    try:
        # 在执行任何参数校验/计算之前，先确保不会静默覆盖已有 --json-file
        if json_file is not None:
            raw_inputs = [Path(p) for p in (getattr(args, "paths", None) or [])]
            for attr in ("input", "extrema", "folder", "params"):
                v = getattr(args, attr, None)
                if v:
                    raw_inputs.append(Path(v))
            for part in getattr(args, "part", None) or []:
                if part:
                    raw_inputs.append(Path(part[0]))
            _check_json_file_only(json_file, raw_inputs, overwrite=overwrite)

        paper = getattr(args, "paper", ())
        if paper:
            from .core import figio

            figio.set_paper_formats(paper)
        with contextlib.redirect_stdout(redirect_target):
            result, outputs, warnings = handler(
                args,
                overwrite=overwrite,
                json_file=json_file,
                log=log_fn,
                subparsers_map=sub_map,
            )
    except _CLIError as exc:
        if debug:
            traceback.print_exc(file=orig_stderr)
        payload: dict[str, Any] = {
            "ok": False,
            "command": command_name,
            "version": __version__,
            "error": {"type": exc.error_type, "message": exc.message},
            "outputs": exc.outputs,
            "warnings": exc.warnings,
        }
        if exc.result is not None:
            payload["result"] = exc.result
        write_jf = exc.error_type not in ("OutputExists", "OutputMatchesInput")
        emit(payload, write_file=write_jf)
        return exc.exit_code
    except Exception as exc:
        if debug:
            traceback.print_exc(file=orig_stderr)
        emit(
            {
                "ok": False,
                "command": command_name,
                "version": __version__,
                "error": {"type": type(exc).__name__, "message": str(exc)},
                "outputs": [],
                "warnings": [],
            },
            write_file=True,
        )
        return 1

    if getattr(args, "paper", ()):                        # 直接写在文件夹里的图，论文图也列出来（ZIP 里的不用）
        extra = [str(q) for o in outputs if str(o).lower().endswith(".png")
                 for q in sorted(Path(o).parent.glob(f"{glob_escape(Path(o).stem)}_论文图*")) if str(q) not in outputs]
        outputs = [*outputs, *extra]

    emit(
        {
            "ok": True,
            "command": command_name,
            "version": __version__,
            "outputs": outputs,
            "warnings": warnings,
            "result": result,
        },
        write_file=True,
    )
    return 0
