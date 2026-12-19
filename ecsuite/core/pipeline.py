# -*- coding: utf-8 -*-
"""
一键流程：原位 EIS Excel → 分段 → DRT → 一个总压缩包。

总压缩包结构：
    <Excel名>_EIS分段+DRT/
        01_EIS分段/     与“开始拆分并导出 ZIP”得到的内容相同（已解开）
        02_DRT输入/     送进 DRT 的三列数据（按 initial / charge / discharge 分文件夹）
        03_DRT/         DRT 结果：data_out、figures、summary（原位汇总）、parameters.txt
"""
import os
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from . import eis_split


@dataclass
class SplitOptions:
    only_three: bool = False
    initial_count: int = 2
    freq_threshold: float = 0.1
    enable_freq_filter: bool = True
    enable_no_freq_neg_zim: bool = True
    # DRT 联动
    drt_use_freq_min: bool = False     # DRT 输入只保留 f >= freq_threshold
    zim_sign: str = "auto"             # auto / keep / flip
    # 分几次测的数据（eis_split.SplitSource 列表，按测量先后）。非空时按它合并，忽略 initial_count；
    # 各函数的路径参数传第一份的路径，只用来给结果命名。
    sources: list = field(default_factory=list)


def _base(path):
    p = Path(path)
    return p.name if p.is_dir() else p.stem


def result_base(path, opts=None):
    """
    结果文件的名字前缀：一份数据用它自己的名字；合并几份时把名字连起来，如“放电+充电_合并2份”，
    这样换掉其中一份再做，不会盖掉上一次的结果。名字太长时只留第一份和最后一份。
    """
    src = opts.sources if opts is not None else []
    if len(src) < 2:
        return _base(path)
    names = [_base(s.path) for s in src]
    if len("+".join(names)) > 60:
        names = [names[0][:30], names[-1][:30]]
    return f"{'+'.join(names)}_合并{len(src)}份"


def source_name(path, opts=None):
    """写进清单的数据来源。"""
    if opts is not None and opts.sources:
        return " + ".join(Path(s.path).name for s in opts.sources)
    return Path(path).name


def load_segments(path, opts: SplitOptions, log=print, is_chi=False):
    """按选项读取分段：一份数据，或按顺序合并几份。"""
    if opts.sources:
        return eis_split.collect_sources(opts.sources, is_chi=is_chi, log_fn=log)
    if is_chi:
        from . import chi_io
        return chi_io.load_chi_eis_folder(Path(path), initial_count=opts.initial_count, log_fn=log)
    return eis_split.collect_segments(path, opts.initial_count, log)


def default_pipeline_zip(excel_path, out_dir=None, opts=None):
    p = Path(excel_path)
    out_dir = Path(out_dir) if out_dir else p.parent
    return str(out_dir / f"{result_base(p, opts)}_EIS分段+DRT.zip")


def default_drt_input_dir(excel_path, out_dir=None, opts=None):
    p = Path(excel_path)
    out_dir = Path(out_dir) if out_dir else p.parent
    return str(out_dir / f"{result_base(p, opts)}_DRT输入")


def split_to_drt_input(excel_path, out_dir, opts: SplitOptions, log=print, segments=None):
    """
    分段并写出 DRT 输入文件夹（<输出文件夹>/<Excel名>_DRT输入/），同时照常导出分段 ZIP。
    segments 传入时直接复用（不重新读 Excel、不再导出 ZIP）。
    返回 dict(drt_dir, zip_path, count, by_group, skipped, zim_sign, segments)。
    """
    excel_path, out_dir = Path(excel_path), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = None
    if segments is None:
        segments = load_segments(excel_path, opts, log)
        if not segments:
            raise ValueError("未导出任何文件（可能未识别到 Segment 或数据为空）。")
        zip_path = out_dir / f"{result_base(excel_path, opts)}_eis_txt.zip"
        eis_split.write_split_zip(segments, zip_path, log, opts.only_three, opts.freq_threshold,
                                  opts.enable_freq_filter, opts.enable_no_freq_neg_zim)
        log(f"分段压缩包：{zip_path}")

    drt_dir = Path(default_drt_input_dir(excel_path, out_dir, opts))
    if drt_dir.exists():                       # 只清理本程序上次生成的同名文件夹
        if (drt_dir / eis_split.MANIFEST_NAME).is_file():
            shutil.rmtree(drt_dir)
        elif any(drt_dir.iterdir()):
            raise FileExistsError(f"文件夹已存在且不是本程序生成的，请先移走或换一个输出文件夹：{drt_dir}")
    info = eis_split.export_for_drt(
        segments, drt_dir,
        freq_min=opts.freq_threshold if opts.drt_use_freq_min else None,
        zim_sign=opts.zim_sign, source_name=source_name(excel_path, opts), log_fn=log)
    return dict(drt_dir=str(drt_dir), zip_path=str(zip_path) if zip_path else None,
                segments=segments, **{k: info[k] for k in ("count", "by_group", "skipped", "zim_sign")})


def chi_folder_to_drt_input(folder, out_dir, opts: SplitOptions, log=print, segments=None):
    """
    读取 CHI 原位 EIS 文件夹，导出分段 ZIP（<文件夹名>_eis_txt.zip）与
    DRT 输入文件夹（<文件夹名>_DRT输入/）。
    segments 传入时直接复用（不重新读文件夹、不再重写 ZIP）。
    返回 dict(drt_dir, zip_path, count, by_group, skipped, zim_sign, segments)。
    """
    folder, out_dir = Path(folder), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = None
    if segments is None:
        segments = load_segments(folder, opts, log, is_chi=True)
        if not segments:
            raise ValueError("未在文件夹中找到有效的 CHI 交流阻抗（A.C. Impedance）数据文件。")

        zip_path = out_dir / f"{result_base(folder, opts)}_eis_txt.zip"
        eis_split.write_split_zip(
            segments, zip_path, log, opts.only_three, opts.freq_threshold,
            opts.enable_freq_filter, opts.enable_no_freq_neg_zim,
        )
        log(f"分段压缩包：{zip_path}")

    drt_dir = Path(default_drt_input_dir(folder, out_dir, opts))
    if drt_dir.exists():                       # 只清理本程序上次生成的同名文件夹
        if (drt_dir / eis_split.MANIFEST_NAME).is_file():
            shutil.rmtree(drt_dir)
        elif any(drt_dir.iterdir()):
            raise FileExistsError(f"文件夹已存在且不是本程序生成的，请先移走或换一个输出文件夹：{drt_dir}")
    info = eis_split.export_for_drt(
        segments, drt_dir,
        freq_min=opts.freq_threshold if opts.drt_use_freq_min else None,
        zim_sign=opts.zim_sign, source_name=source_name(folder, opts), log_fn=log,
    )
    return dict(
        drt_dir=str(drt_dir),
        zip_path=str(zip_path) if zip_path else None,
        segments=segments,
        **{k: info[k] for k in ("count", "by_group", "skipped", "zim_sign")},
    )


def run_chi_folder_and_drt(folder, out_zip, opts: SplitOptions, drt_params,
                           log=print, progress=None, should_stop=None, drt_core=None, include_raw=False,
                           origin=False):
    """
    一键“CHI 文件夹导入 + DRT”。接口与 run_split_and_drt 对称。
    """
    if drt_core is None:
        from . import drt_core
    folder = Path(folder)
    root_name = f"{result_base(folder, opts)}_EIS分段+DRT"
    tmp = tempfile.mkdtemp(prefix="ecsuite_")
    try:
        work = Path(tmp) / root_name
        split_dir, in_dir, drt_dir = work / "01_EIS分段", work / "02_DRT输入", work / "03_DRT"
        split_dir.mkdir(parents=True); drt_dir.mkdir()

        # ---- 阶段 1：导入 CHI 文件夹
        log("【1/2】读取辰华（CHI）原位 EIS 文件夹")
        if progress: progress(0, 1)
        segments = load_segments(folder, opts, log, is_chi=True)
        if not segments:
            raise ValueError("未在文件夹中找到有效的 CHI 交流阻抗（A.C. Impedance）数据文件。")
        split_zip = Path(tmp) / "split.zip"
        eis_split.write_split_zip(segments, split_zip, lambda *_: None, opts.only_three,
                                  opts.freq_threshold, opts.enable_freq_filter,
                                  opts.enable_no_freq_neg_zim)
        with zipfile.ZipFile(split_zip) as zf:
            zf.extractall(split_dir)
        split_zip.unlink()
        info = eis_split.export_for_drt(
            segments, in_dir,
            freq_min=opts.freq_threshold if opts.drt_use_freq_min else None,
            zim_sign=opts.zim_sign, source_name=source_name(folder, opts), log_fn=log)
        total = info["count"] + 1
        if progress: progress(1, total)
        if should_stop and should_stop():
            raise InterruptedError("已取消。")

        # ---- 阶段 2：DRT
        log("")
        log("【2/2】DRT 计算")
        res = drt_core.run_batch(
            str(in_dir), str(drt_dir), drt_params, exts=(".txt",), include_raw=include_raw, log=log,
            progress=(lambda d, t: progress(1 + d, total)) if progress else None,
            should_stop=should_stop, recursive=True, insitu_summary=True, origin=origin)

        drt_core.zip_dir(tmp, str(out_zip))
        log(f"完成：导入 {len(segments)} 段，DRT 成功 {len(res['ok'])} 个，失败 {len(res['failed'])} 个，"
            f"用时 {res['seconds']:.1f} s")
        log(f"压缩包：{out_zip}")
        return dict(zip_path=str(out_zip), count=info["count"], ok=res["ok"], failed=res["failed"],
                    stopped=res["stopped"], by_group=info["by_group"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_split_and_drt(excel_path, out_zip, opts: SplitOptions, drt_params,
                      log=print, progress=None, should_stop=None, drt_core=None, include_raw=False,
                      origin=False):
    """
    一键“分段 + DRT”。progress(done, total) 覆盖两个阶段（分段算 1 步，其余每条谱 1 步）。
    返回 dict(zip_path, count, ok, failed, stopped, by_group)。
    """
    if drt_core is None:
        from . import drt_core
    excel_path = Path(excel_path)
    root_name = f"{result_base(excel_path, opts)}_EIS分段+DRT"
    tmp = tempfile.mkdtemp(prefix="ecsuite_")
    try:
        work = Path(tmp) / root_name
        split_dir, in_dir, drt_dir = work / "01_EIS分段", work / "02_DRT输入", work / "03_DRT"
        split_dir.mkdir(parents=True); drt_dir.mkdir()

        # ---- 阶段 1：分段
        log("【1/2】原位 EIS 分段")
        if progress: progress(0, 1)
        segments = load_segments(excel_path, opts, log)
        if not segments:
            raise ValueError("未识别到任何有效数据段（可能没有 Segment 标记或数据为空）。")
        split_zip = Path(tmp) / "split.zip"
        eis_split.write_split_zip(segments, split_zip, lambda *_: None, opts.only_three,
                                  opts.freq_threshold, opts.enable_freq_filter,
                                  opts.enable_no_freq_neg_zim)
        with zipfile.ZipFile(split_zip) as zf:
            zf.extractall(split_dir)
        split_zip.unlink()
        info = eis_split.export_for_drt(
            segments, in_dir,
            freq_min=opts.freq_threshold if opts.drt_use_freq_min else None,
            zim_sign=opts.zim_sign, source_name=source_name(excel_path, opts), log_fn=log)
        total = info["count"] + 1
        if progress: progress(1, total)
        if should_stop and should_stop():
            raise InterruptedError("已取消。")

        # ---- 阶段 2：DRT
        log("")
        log("【2/2】DRT 计算")
        res = drt_core.run_batch(
            str(in_dir), str(drt_dir), drt_params, exts=(".txt",), include_raw=include_raw, log=log,
            progress=(lambda d, t: progress(1 + d, total)) if progress else None,
            should_stop=should_stop, recursive=True, insitu_summary=True, origin=origin)

        drt_core.zip_dir(tmp, str(out_zip))
        log(f"完成：分段 {len(segments)} 段，DRT 成功 {len(res['ok'])} 个，失败 {len(res['failed'])} 个，"
            f"用时 {res['seconds']:.1f} s")
        log(f"压缩包：{out_zip}")
        return dict(zip_path=str(out_zip), count=info["count"], ok=res["ok"], failed=res["failed"],
                    stopped=res["stopped"], by_group=info["by_group"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
