# -*- coding: utf-8 -*-
"""
等效电路批量拟合（无界面依赖）。

按 Spec 第 5.1 节实现：
- run_batch(spectra, circuit, settings=None, overrides=None, log=print, progress=None, should_stop=None)
  - 同一分组内按测量顺序将上一条非失败结果作为下一条谱的 warm_start（第 0 号起点）
  - 支持每条谱独立的 overrides（手动分界 / 初值 / 固定参数 / 覆盖电路与权重等）
  - 支持随时停止（should_stop），返回已完成的结果列表
  - 回调签名与 FuncWorker 一致：log(msg), progress(done, total), should_stop() -> bool
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Optional, Union

from .circuit import Circuit, Spectrum
from .fit import FitResult, fit_spectrum


@dataclass
class FitSettings:
    """批量拟合与导出共享的通用拟合设置。"""

    weighting: str = "modulus"
    f_range: Optional[tuple[Optional[float], Optional[float]]] = None
    exclude_inductive: Optional[bool] = None
    zim_sign: str = "auto"
    circuit_label: str = ""


def _read_setting(settings: Union[FitSettings, Mapping[str, Any], None], key: str, default: Any = None) -> Any:
    if settings is None:
        return default
    if isinstance(settings, Mapping):
        return settings.get(key, default)
    return getattr(settings, key, default)


def _lookup_override(
    overrides: Optional[Mapping[Any, Mapping[str, Any]]],
    pos: int,
    spec: Spectrum,
) -> Mapping[str, Any]:
    """按 0-based 列表下标或谱图名称查找单条谱的覆盖配置。"""
    if not overrides:
        return {}
    if pos in overrides:
        return overrides[pos]
    if spec.name in overrides:
        return overrides[spec.name]
    return {}


def run_batch(
    spectra: Sequence[Spectrum],
    circuit: Union[Circuit, str],
    settings: Optional[Union[FitSettings, Mapping[str, Any]]] = None,
    overrides: Optional[Mapping[Any, Mapping[str, Any]]] = None,
    log: Callable[[str], Any] = print,
    progress: Optional[Callable[[int, int], Any]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> list[FitResult]:
    """
    批量拟合一组阻抗谱（Spec 5.1）。

    参数：
    - spectra：按测量顺序排列的 Spectrum 序列
    - circuit：默认电路（Circuit 实例、模板 key 含 "auto" 或 CDC 字符串）
    - settings：通用拟合设置（FitSettings 或 dict，支持 weighting / f_range / exclude_inductive）
    - overrides：单条谱覆盖配置字典，key 为 0-based 位置下标或 spectrum.name，
      value 为字典，可含 splits / init / fixed / circuit / weighting / f_range / exclude_inductive
    - log：日志回调
    - progress：进度回调 progress(done, total)
    - should_stop：停止判定回调 should_stop() -> bool；触发时停止并返回已完成结果
    """
    total = len(spectra)
    if progress is not None:
        progress(0, total)
    if total == 0:
        return []

    default_weighting = str(_read_setting(settings, "weighting", "modulus"))
    default_f_range = _read_setting(settings, "f_range", None)
    default_excl = _read_setting(settings, "exclude_inductive", None)

    results: list[FitResult] = []
    last_by_group: dict[str, FitResult] = {}

    for pos, spec in enumerate(spectra):
        if should_stop is not None and should_stop():
            log(f"已取消批量拟合，保留已完成的 {len(results)}/{total} 条结果。")
            break

        ov = _lookup_override(overrides, pos, spec)
        circ_arg = ov.get("circuit", circuit)
        weighting = ov.get("weighting", default_weighting)
        f_range = ov.get("f_range", default_f_range)
        excl = ov.get("exclude_inductive", default_excl)
        init = ov.get("init", None)
        fixed = ov.get("fixed", None)
        splits = ov.get("splits", None)

        grp = spec.group or ""
        # 若用户未手动覆盖 init，则同组按测量顺序使用上一条非失败拟合结果作暖启动
        if "warm_start" in ov:
            ws = ov["warm_start"]
        elif init is not None:
            ws = None
        else:
            ws = last_by_group.get(grp)

        res = fit_spectrum(
            spec,
            circ_arg,
            init=init,
            fixed=fixed,
            weighting=weighting,
            f_range=f_range,
            exclude_inductive=excl,
            splits=splits,
            warm_start=ws,
        )
        results.append(res)

        if res.status != "失败":
            last_by_group[grp] = res

        label = spec.name
        ws_tag = "（暖启动）" if ws is not None else ""
        log(
            f"[{pos + 1}/{total}] {label}{ws_tag} | {res.circuit.normalized_cdc} | "
            f"{res.status} | χ²={res.chi2:.3g}"
        )
        if progress is not None:
            progress(pos + 1, total)

    return results
