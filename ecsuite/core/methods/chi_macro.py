# -*- coding: utf-8 -*-
"""
辰华（CHI660E / CHI604E 系列）宏脚本生成器（.mcr，ASCII，CRLF，以 end\\r\\n 结尾）。

参数量程依据 CHI660E 官方宏命令参考表与软件检查规则：
- 电位 ei/eh/el/ef：[-10, +10] V
- EIS：fh [0.001, 100000] Hz，fl [0.0001, 10000] Hz，amp [0.001, 0.4] V（半峰峰值），qt [0, 100000] s
- CP：ic/ia [0, 0.25] A，tc/ta [0.05, 100000] s，si [0.0025, 32] s，cl [1, 1000000]，
      且每个恒流步要求 eh - el >= 0.02 V
- CV：v [1e-6, 2e4] V/s，cl [1, 10000]，si [0.001, 0.064] V，qt [0, 100000] s，
      且 eh - el >= 0.01 V
- LSV：v [1e-6, 2e4] V/s，qt [0, 100000] s

恒流自动拆分说明（M1）：
当填写了电池容量且预估单程恒流时间（capacity_mah * 3.6 / current）超过 cp_time_limit 时，
每个恒流步会拆写成 n = ceil(t_est / cp_time_limit) 个连续相同的恒流块（第 2 段起文件名加 _2、_3 后缀），
均设为 prioe（电位优先）。起始电位已越过截止电位的后续分段预期会立即结束（首次使用需在实机上确认）。
"""
import math

from .protocol import (
    CVParams,
    InsituParams,
    Step,
    cp_split_count,
    fmt_num,
    validate_cv,
    validate_insitu,
)

# CHI660E 宏参数允许范围（闭区间）
CHI_E_RANGE = (-10.0, 10.0)
CHI_QT_RANGE = (0.0, 100000.0)

CHI_IMP_FH_RANGE = (0.001, 100000.0)
CHI_IMP_FL_RANGE = (0.0001, 10000.0)
CHI_IMP_AMP_RANGE = (0.001, 0.4)

CHI_CP_I_RANGE = (0.0, 0.25)
CHI_CP_T_RANGE = (0.05, 100000.0)
CHI_CP_SI_RANGE = (0.0025, 32.0)
CHI_CP_MIN_SPAN_V = 0.02

CHI_CV_V_RANGE = (1e-6, 2e4)
CHI_CV_CL_RANGE = (1, 10000)
CHI_CV_SI_RANGE = (0.001, 0.064)
CHI_CV_MIN_SPAN_V = 0.01


def _check_range(errors: list[str], name: str, val: float, lo: float, hi: float, unit: str = ""):
    if not math.isfinite(val):
        return
    if val < lo or val > hi:
        u = f" {unit}" if unit else ""
        errors.append(f"CHI 参数 {name} = {fmt_num(val)}{u} 超出允许范围 [{fmt_num(lo)}, {fmt_num(hi)}]{u}。")


def _check_folder_ascii(errors: list[str], folder: str):
    if not folder or not folder.strip():
        errors.append("CHI 宏脚本必须指定保存路径（folder）。")
        return
    try:
        folder.encode("ascii")
    except UnicodeEncodeError:
        errors.append(f"CHI 宏脚本保存路径只能包含 ASCII 字符（不能含中文）：{folder}")


def validate_chi_insitu(p: InsituParams) -> list[str]:
    """执行通用校验 + CHI660E 原位 EIS / CP 量程及 High E / Low E 间距检查，返回中文错误列表。"""
    errors = validate_insitu(p)
    _check_folder_ascii(errors, p.folder)

    # 若通用校验已发现非有限数，直接返回，避免后续运算报错
    if not all(
        math.isfinite(x)
        for x in (p.upper, p.lower, p.current, p.cp_time_limit, p.cp_interval, p.f_high, p.f_low, p.amp, p.qt)
    ):
        return errors

    _check_range(errors, "上限电位 eh", p.upper, *CHI_E_RANGE, "V")
    _check_range(errors, "下限电位 el", p.lower, *CHI_E_RANGE, "V")
    _check_range(errors, "恒流电流 ic/ia", p.current, *CHI_CP_I_RANGE, "A")
    _check_range(errors, "恒流时间上限 tc/ta", p.cp_time_limit, *CHI_CP_T_RANGE, "s")
    _check_range(errors, "恒流采样间隔 si", p.cp_interval, *CHI_CP_SI_RANGE, "s")
    _check_range(errors, "高频 fh", p.f_high, *CHI_IMP_FH_RANGE, "Hz")
    _check_range(errors, "低频 fl", p.f_low, *CHI_IMP_FL_RANGE, "Hz")
    _check_range(errors, "交流振幅 amp", p.amp, *CHI_IMP_AMP_RANGE, "V")
    _check_range(errors, "静置时间 qt", p.qt, *CHI_QT_RANGE, "s")

    # S2: CHI 恒流要求 eh - el >= 0.02 V
    eps = 1e-9
    if p.do_formation and p.upper > p.lower and (p.upper - p.lower) < CHI_CP_MIN_SPAN_V - eps:
        errors.append(
            f"化成电位窗口（上限 {fmt_num(p.upper)} V 与下限 {fmt_num(p.lower)} V）相距不足 0.02 V"
            f"（辰华恒流要求 High E 与 Low E 至少相差 0.02 V）。"
        )
    for v in p.charge_points:
        if math.isfinite(v) and (v - p.lower) < CHI_CP_MIN_SPAN_V - eps:
            errors.append(
                f"充电阶梯点 {fmt_num(v)} V 与下限 {fmt_num(p.lower)} V 相距不足 0.02 V"
                f"（辰华恒流要求 High E 与 Low E 至少相差 0.02 V）。"
            )
    for v in p.discharge_points:
        if math.isfinite(v) and (p.upper - v) < CHI_CP_MIN_SPAN_V - eps:
            errors.append(
                f"放电阶梯点 {fmt_num(v)} V 与上限 {fmt_num(p.upper)} V 相距不足 0.02 V"
                f"（辰华恒流要求 High E 与 Low E 至少相差 0.02 V）。"
            )
    return errors


def validate_chi_cv(p: CVParams) -> list[str]:
    """执行通用校验 + CHI660E CV / LSV 量程及电位窗口宽度检查，返回中文错误列表。"""
    errors = validate_cv(p)
    _check_folder_ascii(errors, p.folder)

    if not all(
        math.isfinite(x) for x in (p.upper, p.lower, p.start, p.end, p.sample_interval, p.qt)
    ):
        return errors

    _check_range(errors, "上限电位 eh", p.upper, *CHI_E_RANGE, "V")
    _check_range(errors, "下限电位 el", p.lower, *CHI_E_RANGE, "V")
    _check_range(errors, "起始电位 ei", p.start, *CHI_E_RANGE, "V")
    _check_range(errors, "终止电位 ef", p.end, *CHI_E_RANGE, "V")
    _check_range(errors, "采样间隔 si", p.sample_interval, *CHI_CV_SI_RANGE, "V")
    _check_range(errors, "静置时间 qt", p.qt, *CHI_QT_RANGE, "s")

    # A6: CHI CV 要求 High E - Low E >= 0.01 V
    if p.upper > p.lower and (p.upper - p.lower) < CHI_CV_MIN_SPAN_V - 1e-9:
        errors.append(
            f"CHI CV 上限 {fmt_num(p.upper)} V 与下限 {fmt_num(p.lower)} V 相距不足 0.01 V"
            f"（辰华 CV 要求 High E 与 Low E 至少相差 0.01 V）。"
        )

    for idx, (rate, cycles) in enumerate(p.rates_cycles, start=1):
        _check_range(errors, f"第 {idx} 组扫速 v", rate, *CHI_CV_V_RANGE, "V/s")
        cl = 2 * cycles
        if cl < CHI_CV_CL_RANGE[0] or cl > CHI_CV_CL_RANGE[1]:
            errors.append(
                f"CHI 参数第 {idx} 组段数 cl = {cl} 超出允许范围 [{CHI_CV_CL_RANGE[0]}, {CHI_CV_CL_RANGE[1]}]。"
            )
    return errors


def _join_crlf(lines: list[str]) -> str:
    text = "\r\n".join(lines) + "\r\n"
    text.encode("ascii")
    return text


def render_insitu(steps: list[Step], p: InsituParams) -> str:
    """将原位 EIS 步骤列表渲染为 CHI 宏脚本文本（ASCII，CRLF，以 end\\r\\n 结尾）。"""
    errors = validate_chi_insitu(p)
    if errors:
        raise ValueError("无法生成 CHI 原位 EIS 宏：\n" + "\n".join(f"- {e}" for e in errors))

    n_split = cp_split_count(p)
    lines: list[str] = [
        f"folder: {p.folder}",
        "fileoverride",
        "",
    ]

    for step in steps:
        if step.kind == "eis":
            lines.append("tech=imp")
            if step.target is None:
                lines.append("eio")
            else:
                lines.append(f"ei={fmt_num(step.target)}")
            lines.extend([
                f"fh={fmt_num(p.f_high)}",
                f"fl={fmt_num(p.f_low)}",
                f"amp={fmt_num(p.amp)}",
                "impautosens",
                f"qt={fmt_num(p.qt)}",
                "run",
                f"save={step.filename}",
                f"tsave={step.filename}",
                "",
            ])
        elif step.kind == "cp":
            eh = step.extra["eh"]
            el = step.extra["el"]
            pn = step.extra["pn"]
            curr_s = fmt_num(p.current)
            tl_s = fmt_num(p.cp_time_limit)
            for k in range(1, n_split + 1):
                fname = step.filename if k == 1 else f"{step.filename}_{k}"
                lines.extend([
                    "tech=cp",
                    f"ic={curr_s}",
                    f"ia={curr_s}",
                    f"eh={fmt_num(eh)}",
                    f"el={fmt_num(el)}",
                    f"pn={pn}",
                    f"tc={tl_s}",
                    f"ta={tl_s}",
                    f"si={fmt_num(p.cp_interval)}",
                    "cl=1",
                    "prioe",
                    "run",
                    f"save={fname}",
                    f"tsave={fname}",
                    "",
                ])
        else:
            raise ValueError(f"CHI 原位 EIS 宏不支持的步骤类型：{step.kind!r}")

    lines.append("end")
    return _join_crlf(lines)


def render_cv(steps: list[Step], p: CVParams) -> str:
    """将多扫速 CV 步骤列表渲染为 CHI 宏脚本文本（ASCII，CRLF，以 end\\r\\n 结尾）。"""
    errors = validate_chi_cv(p)
    if errors:
        raise ValueError("无法生成 CHI CV 宏：\n" + "\n".join(f"- {e}" for e in errors))

    lines: list[str] = [
        f"folder: {p.folder}",
        "fileoverride",
        "",
    ]

    first_cv = True
    for step in steps:
        if step.kind == "lsv":
            lines.extend([
                "tech=lsv",
                "eio",
                f"ef={fmt_num(step.extra['ef'])}",
                f"v={fmt_num(step.extra['v'])}",
                "autosens",
                f"qt={fmt_num(step.extra['qt'])}",
                "run",
                f"save={step.filename}",
                f"tsave={step.filename}",
                "",
            ])
        elif step.kind == "cv":
            if first_cv:
                lines.extend([
                    "tech=cv",
                    f"ei={fmt_num(step.extra['ei'])}",
                    f"eh={fmt_num(step.extra['eh'])}",
                    f"el={fmt_num(step.extra['el'])}",
                    f"ef={fmt_num(step.extra['ef'])}",
                    f"pn={step.extra['pn']}",
                    f"v={fmt_num(step.extra['v'])}",
                    f"cl={step.extra['cl']}",
                    f"si={fmt_num(step.extra['si'])}",
                    "autosens",
                    f"qt={fmt_num(step.extra['qt'])}",
                    "run",
                    f"save={step.filename}",
                    f"tsave={step.filename}",
                    "",
                ])
                first_cv = False
            else:
                lines.extend([
                    f"v={fmt_num(step.extra['v'])}",
                    f"cl={step.extra['cl']}",
                    "run",
                    f"save={step.filename}",
                    f"tsave={step.filename}",
                    "",
                ])
        else:
            raise ValueError(f"CHI CV 宏不支持的步骤类型：{step.kind!r}")

    lines.append("end")
    return _join_crlf(lines)
