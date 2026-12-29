# -*- coding: utf-8 -*-
"""
阻抗数据的 Kramers–Kronig（KK）检验（无界面依赖）。

原理：线性、稳定、不随时间变化的体系，阻抗谱一定能用“串联电阻 + 一串 RC + 电感 + 电容”很好地拟合。
RC 的时间常数事先固定好，只解一次线性最小二乘，不需要初值，也不涉及等效电路选得对不对
（Boukamp, J. Electrochem. Soc. 142 (1995) 1885；Schönleber 等, Electrochim. Acta 131 (2014) 20）。
拟合残差大，说明这条谱自身前后不一致：噪声、跳点，或者测量过程中电池状态变了。

每条谱算两遍：
    严格：时间常数只取测量范围内的，每个数量级 3 个；
    放宽：再向低频多取 1 个数量级，容许低频没测完整的扩散尾。
两遍都超限的点说明数据本身有问题；只有严格的一遍超限，可能是低频没测完整，也可能是缓慢漂移，KK 检验分不开。
本模块只标记，不删点。

每个数量级 3 个是用合成谱试出来的：2 个时理想谱的残差就有 0.7%；3 个时理想谱约 0.1%，
单个点偏 5% 时残差在 3% 以上且正好落在那个点上。
对漂移不灵敏：按“低频点测得慢，漂移大多发生在低频”模拟，测一条谱期间电阻增大 20% 时残差 2.3%～3.3%（严格），
能标出来；增大 10% 时只有 1.2%～1.7%，标不出来。所以“未发现问题”不等于没有漂移。
"""
from __future__ import annotations

import os
from dataclasses import dataclass

import numpy as np

RC_PER_DECADE = 3
EXTRA_DECADES = 1.0
DEFAULT_LIMIT = 2.0            # %，经验值

OK, CAREFUL, BAD = "未发现问题", "低频要小心", "残差偏大"
LEVEL_NOTES = {
    OK: "残差都在限值以内。10% 左右的缓慢变化查不出来，要确认稳定，请在同一状态下重复测一条谱对比。",
    CAREFUL: "可能是低频没有测完整，也可能是测量时电池在缓慢变化，KK 检验分不开。",
    BAD: "数据自身前后不一致：可能是噪声大、有跳点，或测量过程中电池状态变了。",
}


@dataclass
class KKResult:
    freq: np.ndarray
    strict: np.ndarray            # (N, 2)：实部、虚部残差，占 |Z| 的百分比
    relaxed: np.ndarray           # 同上，时间常数向低频多取 1 个数量级
    limit: float

    @property
    def flags(self) -> np.ndarray:
        """每个点：0 没问题，1 只有严格的一遍超限，2 两遍都超限。"""
        s = np.abs(self.strict).max(axis=1) > self.limit
        r = np.abs(self.relaxed).max(axis=1) > self.limit
        return np.where(r, 2, np.where(s, 1, 0))

    @property
    def level(self) -> str:
        fl = self.flags
        return BAD if (fl == 2).any() else CAREFUL if (fl == 1).any() else OK

    @property
    def max_strict(self) -> float:
        return float(np.abs(self.strict).max())

    @property
    def max_relaxed(self) -> float:
        return float(np.abs(self.relaxed).max())

    def flagged_freqs(self) -> np.ndarray:
        return self.freq[self.flags > 0]

    def describe(self) -> str:
        """一句话说明。"""
        if self.level == OK:
            return f"最大残差 {self.max_strict:.2g}%，没有超过 {self.limit:g}%。"
        fl = self.flags
        bad = self.freq[fl == (2 if self.level == BAD else 1)]
        rng = f"{bad.min():.3g} Hz" if len(bad) == 1 else f"{bad.min():.3g}～{bad.max():.3g} Hz"
        return f"{len(bad)} 个点残差超过 {self.limit:g}%（{rng}，最大 {self.max_strict:.2g}%）。{LEVEL_NOTES[self.level]}"


def _residual(freq, z, extra):
    w = 2 * np.pi * freq
    a = np.abs(z)
    m = int(round(RC_PER_DECADE * (np.log10(freq.max() / freq.min()) + extra))) + 1
    tau = np.logspace(np.log10(1 / w.max()), np.log10(1 / w.min()) + extra, m)
    A = np.column_stack([np.ones(len(w), complex), 1 / (1 + 1j * w[:, None] * tau[None, :]), 1j * w, 1 / (1j * w)])
    B = np.vstack([A.real / a[:, None], A.imag / a[:, None]])
    scale = np.linalg.norm(B, axis=0)                      # 各列量级差很多，先归一化
    x = np.linalg.lstsq(B / scale, np.r_[z.real / a, z.imag / a], rcond=1e-10)[0] / scale
    r = (A @ x - z) / a * 100
    return np.column_stack([r.real, r.imag])


def kk_check(freq, z, limit: float = DEFAULT_LIMIT) -> KKResult:
    """对一条谱做 KK 检验。freq / Hz，z 为复阻抗（容抗部分虚部为负）。数据不合要求时抛 ValueError。"""
    freq, z = np.asarray(freq, float).ravel(), np.asarray(z, complex).ravel()
    if not (np.isfinite(limit) and limit > 0):
        raise ValueError("残差限值要大于 0。")
    if len(freq) != len(z) or not (np.isfinite(freq).all() and np.isfinite(z).all()):
        raise ValueError("频率和阻抗的点数不一致，或含有无效数值。")
    if (freq <= 0).any() or (np.abs(z) == 0).any():
        raise ValueError("频率要大于 0，阻抗不能为 0。")
    decades = np.log10(freq.max() / freq.min())
    if decades < 2:
        raise ValueError("频率范围不到 2 个数量级，KK 检验没有意义。")
    # 未知数和数据点差不多多时什么谱都能拟合好，检验失去意义
    need = int(np.ceil(1.3 * (RC_PER_DECADE * (decades + EXTRA_DECADES) + 4)))
    if len(np.unique(freq)) < need:
        raise ValueError(f"频率点太少：这个频率范围至少要 {need} 个点，现在 {len(np.unique(freq))} 个。")
    return KKResult(freq, _residual(freq, z, 0.0), _residual(freq, z, EXTRA_DECADES), float(limit))


def check_spectra(spectra, limit: float = DEFAULT_LIMIT, log=lambda *_: None, progress=None, should_stop=None):
    """逐条检验。返回和 spectra 等长的列表，元素是 KKResult；做不了的是说明原因的字符串；中途停止时后面的是 None。"""
    out = []
    for i, s in enumerate(spectra, 1):
        if should_stop and should_stop():
            log("已停止 KK 检验。")
            break
        try:
            r = kk_check(s.freq, s.z, limit)
            log(f"[{i}/{len(spectra)}] {s.name}：{r.level}。{r.describe()}")
        except ValueError as e:
            r = str(e)
            log(f"[{i}/{len(spectra)}] {s.name}：没有检验，{e}")
        out.append(r)
        if progress:
            progress(i, len(spectra))
    return out + [None] * (len(spectra) - len(out))


def summary_rows(spectra, results) -> list[dict]:
    rows = []
    for i, (s, r) in enumerate(zip(spectra, results), 1):
        row = {"序号": s.index or i, "名称": s.name, "分组": s.group, "电位 (V)": s.voltage}
        if isinstance(r, KKResult):
            fl = r.flags
            row.update({"结果": r.level, "最大残差 严格 (%)": r.max_strict, "最大残差 放宽 (%)": r.max_relaxed,
                        "两遍都超限的点数": int((fl == 2).sum()), "只有严格超限的点数": int((fl == 1).sum()),
                        "总点数": len(fl), "说明": r.describe()})
        else:
            row.update({"结果": "没有检验", "说明": r or "中途停止"})
        rows.append(row)
    return rows


def frames(spectra, results):
    """导出用的三张表：汇总、逐点残差、说明。"""
    import pandas as pd
    pts = []
    for i, (s, r) in enumerate(zip(spectra, results), 1):
        if isinstance(r, KKResult):
            pts.append(pd.DataFrame({
                "序号": s.index or i, "名称": s.name, "频率 (Hz)": r.freq,
                "实部残差 严格 (%)": r.strict[:, 0], "虚部残差 严格 (%)": r.strict[:, 1],
                "实部残差 放宽 (%)": r.relaxed[:, 0], "虚部残差 放宽 (%)": r.relaxed[:, 1],
                "标记": [("", "只有严格超限", "两遍都超限")[k] for k in r.flags]}))
    limit = next((r.limit for r in results if isinstance(r, KKResult)), DEFAULT_LIMIT)
    notes = [["残差", "(拟合值 − 测量值) / |Z| × 100%"], ["残差限值 (%)", limit],
             ["每个数量级的 RC 个数", RC_PER_DECADE],
             ["严格", "时间常数只取测量范围内的"], ["放宽", f"再向低频多取 {EXTRA_DECADES:g} 个数量级"],
             [CAREFUL, "只有严格的一遍超限。" + LEVEL_NOTES[CAREFUL]], [BAD, "两遍都超限。" + LEVEL_NOTES[BAD]],
             [OK, LEVEL_NOTES[OK]],
             ["注意", "KK 检验只能发现数据自身不一致，不能证明数据一定可靠；限值 2% 是经验值。标记的点没有删除。"]]
    return {"KK汇总": pd.DataFrame(summary_rows(spectra, results)),
            "KK残差": pd.concat(pts, ignore_index=True) if pts else pd.DataFrame({"说明": ["没有可用的结果"]}),
            "KK说明": pd.DataFrame(notes, columns=["项目", "内容"])}


def draw_residual(ax, r: KKResult, colors=("#2563EB", "#DC2626")):
    """在 ax 上画一条谱的残差（严格的一遍为实线，放宽的为虚线）。"""
    o = np.argsort(r.freq)
    for k, lab in enumerate(("实部", "虚部")):
        ax.semilogx(r.freq[o], r.strict[o, k], "-o", ms=3, lw=1.2, color=colors[k], label=f"{lab}（严格）")
        ax.semilogx(r.freq[o], r.relaxed[o, k], "--", lw=1, color=colors[k], alpha=.7, label=f"{lab}（放宽）")
    for y in (-r.limit, r.limit):
        ax.axhline(y, color="#9CA3AF", lw=.8, ls=":")
    m = max(1.3 * r.limit, 1.1 * r.max_strict)
    ax.set_ylim(-m, m)
    ax.set_xlabel("频率 (Hz)")
    ax.set_ylabel("KK 残差 (%)")


def save_overview(path, spectra, results):
    """总览图：横轴频率、纵轴谱序号，颜色是严格一遍的残差大小，超限的点画圈。"""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from .figio import savefig
    from matplotlib.figure import Figure
    from .eisfit.export import apply_cjk_font
    fig = Figure(figsize=(7, 5), dpi=150)
    FigureCanvasAgg(fig)
    ax = fig.add_subplot(111)
    sc = None
    limit = DEFAULT_LIMIT
    for i, (s, r) in enumerate(zip(spectra, results), 1):
        if not isinstance(r, KKResult):
            continue
        limit = r.limit
        y = np.full(len(r.freq), s.index or i)
        sc = ax.scatter(r.freq, y, c=np.abs(r.strict).max(axis=1), cmap="viridis", vmin=0, vmax=2 * r.limit, s=14)
        for k, c in ((1, "#F59E0B"), (2, "#DC2626")):
            ax.scatter(r.freq[r.flags == k], y[r.flags == k], s=46, facecolors="none", edgecolors=c, linewidths=1)
    ax.set_xscale("log")
    ax.set_xlabel("频率 (Hz)")
    ax.set_ylabel("谱序号")
    ax.set_title(f"KK 残差（限值 {limit:g}%；红圈：两遍都超限，橙圈：只有严格超限）", fontsize=10)
    if sc is not None:
        fig.colorbar(sc, ax=ax, label="残差 (%)")
    apply_cjk_font(fig)
    fig.tight_layout()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    savefig(fig, path)
