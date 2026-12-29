# -*- coding: utf-8 -*-
"""把 KK 检验、DRT 峰分析和等效电路拟合放在一起核对（无界面依赖）。需要 DRT 时才导入 pyDRTtools。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from . import drt_peaks, eis_check


@dataclass
class DRTCompare:
    items: list = field(default_factory=list)      # 每条谱的峰：dict(index, name, group, voltage, peaks)
    tables: dict = field(default_factory=dict)     # {spectra 里的位置: compare_with_fit 的结果}
    jumps: list = field(default_factory=list)      # naming_jumps 的结果，其中的谱是 spectra 里的位置

    def jump_texts(self, spectra) -> list[str]:
        num = lambda pos: spectra[pos].index or pos + 1
        return [f"第 {'、'.join(str(num(p)) for p in v)} 条谱：叫 {name} 的弧和其他谱里的 {main} 是同一个峰（{peak}），"
                f"画趋势前请把名称对调或改用 DRT 的 {peak}。" for peak, main, name, v in self.jumps]


def compare_with_drt(spectra, results, params=None, log=lambda *_: None, progress=None, should_stop=None) -> DRTCompare:
    """
    对每条已经拟合成功的谱算 DRT，和拟合出的弧电阻对照。results 和 spectra 等长，没拟合的为 None。
    DRT 用全部测量点（拟合时排除的点也算在内）；params 默认是 DRT 页的默认参数。
    """
    from . import drt_core
    from .drt_options import DRTParams
    params = params or DRTParams()
    out, rng = DRTCompare(), {}
    todo = [(i, s, r) for i, (s, r) in enumerate(zip(spectra, results)) if r is not None and r.status != "失败"]
    for k, (i, s, r) in enumerate(todo, 1):
        if should_stop and should_stop():
            log("已停止和 DRT 对照，保留已完成的部分。")
            break
        try:
            e = drt_core.run_spectrum(s.freq, s.z.real, s.z.imag, params)
        except Exception as ex:
            log(f"[{k}/{len(todo)}] {s.name}：没有算出 DRT，{ex}")
            continue
        rng[i] = (float(e.freq.min()), float(e.freq.max()))
        peaks = drt_peaks.find_drt_peaks(e.out_tau_vec, e.gamma, *rng[i])
        out.items.append(dict(pos=i, index=s.index or i + 1, name=s.name, group=s.group, voltage=s.voltage, peaks=peaks))
        log(f"[{k}/{len(todo)}] {s.name}：{len(peaks)} 个峰")
        if progress:
            progress(k, len(todo))
    drt_peaks.track_peaks([it["peaks"] for it in out.items])
    for it in out.items:
        i = it["pos"]
        out.tables[i] = drt_peaks.compare_with_fit(it["peaks"], results[i], *rng[i])
    out.jumps = drt_peaks.naming_jumps(out.tables)
    for t in out.jump_texts(spectra):
        log("⚠ " + t)
    return out


def compare_frame(spectra, cmp: DRTCompare):
    import pandas as pd
    return pd.DataFrame([{"序号": spectra[i].index or i + 1, "名称": spectra[i].name, "分组": spectra[i].group,
                          "电位 (V)": spectra[i].voltage, **row} for i, rows in cmp.tables.items() for row in rows])


def write_check(folder, spectra, kk=None, cmp: DRTCompare | None = None) -> list[str]:
    """把核对结果写进 folder：数据核对.xlsx、KK_overview.png、DRT_peaks.png。没有内容时不写。"""
    import pandas as pd
    sheets = {}
    has_kk = kk is not None and any(r is not None for r in kk)
    if cmp is not None and cmp.tables:
        sheets["拟合和DRT对照"] = compare_frame(spectra, cmp)
        texts = cmp.jump_texts(spectra) or ["没有发现名称跳变。"]
        sheets["名称跳变"] = pd.DataFrame({"提醒": texts})
        sheets.update({f"DRT{k}": v for k, v in drt_peaks.frames(cmp.items).items()})
    if has_kk:
        sheets.update(eis_check.frames(spectra, kk))
    if not sheets:
        return []
    os.makedirs(folder, exist_ok=True)
    out = [os.path.join(folder, "数据核对.xlsx")]
    with pd.ExcelWriter(out[0]) as xw:
        for name, df in sheets.items():
            df.to_excel(xw, sheet_name=name, index=False)
    if has_kk and any(isinstance(r, eis_check.KKResult) for r in kk):
        out.append(os.path.join(folder, "KK_overview.png"))
        eis_check.save_overview(out[-1], spectra, kk)
    if cmp is not None and cmp.items:
        p = os.path.join(folder, "DRT_peaks.png")
        if drt_peaks.save_trend(p, cmp.items):
            out.append(p)
    return out
