# -*- coding: utf-8 -*-
"""
等效电路拟合的电路引擎（无界面依赖）。

包含：
- Spectrum：单条阻抗谱数据模型（频率从高到低，物理符号复数）
- 各基本元件的阻抗计算函数（与 ZView 公式一致，容抗虚部为负）
- parse_cdc()：Boukamp 交替括号 + [...] 显式串联 CDC 解析器
- Circuit：电路对象（参数名、单位、阻抗计算、规范化 CDC、弧结构、元件树信息）
- TEMPLATES：锂电常用固定等效电路模板
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Optional, Union

import numpy as np

# 优化参数默认上下界（Spec 1.2）
POS_LOWER: float = 1e-15
POS_UPPER: float = 1e12
EXP_LOWER: float = 0.3
EXP_UPPER: float = 1.0


class CDCParseError(ValueError):
    """电路描述字符串（CDC）解析错误。"""


@dataclass
class Spectrum:
    """
    单条电化学阻抗谱。

    约定：
    - freq：频率数组（Hz），自动按从高到低排序
    - z：复数阻抗（Ω），采用物理符号（容抗虚部为负，感抗虚部为正）
    """

    name: str
    freq: np.ndarray
    z: np.ndarray
    index: int = 0
    group: str = ""
    voltage: float = float("nan")
    source: str = ""

    def __post_init__(self) -> None:
        freq_arr = np.asarray(self.freq, dtype=float).ravel()
        z_arr = np.asarray(self.z, dtype=np.complex128).ravel()
        if freq_arr.size != z_arr.size:
            raise ValueError(
                f"频率数组长度（{freq_arr.size}）与阻抗数组长度（{z_arr.size}）不一致。"
            )
        if freq_arr.size > 1 and not np.all(freq_arr[:-1] >= freq_arr[1:]):
            order = np.argsort(freq_arr)[::-1]
            freq_arr = freq_arr[order]
            z_arr = z_arr[order]
        self.freq = freq_arr
        self.z = z_arr


# ------------------------------------------------------------------ 元件阻抗公式
def z_resistor(omega: np.ndarray, r: float) -> np.ndarray:
    """电阻 R：Z = R。"""
    w = np.asarray(omega, dtype=float)
    return np.full(w.shape, complex(float(r), 0.0), dtype=np.complex128)


def z_capacitor(omega: np.ndarray, c: float) -> np.ndarray:
    """理想电容 C：Z = 1 / (jωC)。"""
    w = np.asarray(omega, dtype=float)
    return 1.0 / (1j * w * float(c))


def z_inductor(omega: np.ndarray, l: float) -> np.ndarray:
    """电感 L：Z = jωL。"""
    w = np.asarray(omega, dtype=float)
    return 1j * w * float(l)


def z_cpe(omega: np.ndarray, t: float, p: float) -> np.ndarray:
    """常相位元件 Q（CPE）：Z = 1 / (T · (jω)^P)。"""
    w = np.asarray(omega, dtype=float)
    return 1.0 / (float(t) * np.power(1j * w, float(p)))


def z_warburg(omega: np.ndarray, sigma: float) -> np.ndarray:
    """半无限 Warburg 元件 W：Z = σ·√2 / √(jω) = σ(1 − j) / √ω。"""
    w = np.asarray(omega, dtype=float)
    return float(sigma) * (1.0 - 1j) / np.sqrt(w)


def z_warburg_open(omega: np.ndarray, r: float, t: float, p: float) -> np.ndarray:
    """
    有限长度开路/反射扩散元件 Wo（ZView 定义）：
        Z = R · coth((jωT)^P) / (jωT)^P = R / ((jωT)^P · tanh((jωT)^P))

    数值稳定处理：
    - Re(x) > 25 时 tanh(x) ≈ 1（截断误差 < 4e-22）
    - |x| < 1e-4 时用洛朗级数 coth(x)/x = 1/x² + 1/3 - x²/45 + 2x⁴/945
    """
    w = np.asarray(omega, dtype=float)
    x = np.power(1j * w * float(t), float(p)).astype(np.complex128)
    abs_x = np.abs(x)
    out = np.empty(x.shape, dtype=np.complex128)

    small = abs_x < 1e-4
    large = (~small) & (x.real > 25.0)
    mid = (~small) & (~large)

    if np.any(small):
        xs = x[small]
        xs2 = xs * xs
        xs2_safe = np.where(np.abs(xs2) < 1e-300, 1e-300 + 0.0j, xs2)
        out[small] = float(r) * (1.0 / xs2_safe + 1.0 / 3.0 - xs2 / 45.0 + 2.0 * (xs2 * xs2) / 945.0)

    if np.any(large):
        out[large] = float(r) / x[large]

    if np.any(mid):
        xm = x[mid]
        denom = xm * np.tanh(xm)
        denom = np.where(np.abs(denom) < 1e-300, 1e-300 + 0.0j, denom)
        out[mid] = float(r) / denom

    return out


def z_warburg_short(omega: np.ndarray, r: float, t: float, p: float) -> np.ndarray:
    """
    有限长度短路/透射扩散元件 Ws（ZView 定义）：
        Z = R · tanh((jωT)^P) / (jωT)^P

    数值稳定处理：
    - Re(x) > 25 时 tanh(x) ≈ 1
    - |x| < 1e-4 时用泰勒级数 tanh(x)/x = 1 - x²/3 + 2x⁴/15 - 17x⁶/315
    """
    w = np.asarray(omega, dtype=float)
    x = np.power(1j * w * float(t), float(p)).astype(np.complex128)
    abs_x = np.abs(x)
    out = np.empty(x.shape, dtype=np.complex128)

    small = abs_x < 1e-4
    large = (~small) & (x.real > 25.0)
    mid = (~small) & (~large)

    if np.any(small):
        xs2 = x[small] * x[small]
        out[small] = float(r) * (
            1.0 - xs2 / 3.0 + (2.0 / 15.0) * (xs2 * xs2) - (17.0 / 315.0) * (xs2 * xs2 * xs2)
        )

    if np.any(large):
        out[large] = float(r) / x[large]

    if np.any(mid):
        xm = x[mid]
        out[mid] = float(r) * np.tanh(xm) / xm

    return out


# 元件规格表：symbol -> (显示前缀, [(后缀, 单位, 是否对数空间), ...])
_ELEMENT_SPECS: dict[str, tuple[str, tuple[tuple[str, str, bool], ...]]] = {
    "R": ("R", (("", "Ω", True),)),
    "C": ("C", (("", "F", True),)),
    "L": ("L", (("", "H", True),)),
    "Q": ("CPE", (("-T", "F·s^(P−1)", True), ("-P", "无量纲", False))),
    "W": ("W", (("-σ", "Ω·s^−0.5", True),)),
    "Wo": ("Wo", (("-R", "Ω", True), ("-T", "s", True), ("-P", "无量纲", False))),
    "Ws": ("Ws", (("-R", "Ω", True), ("-T", "s", True), ("-P", "无量纲", False))),
}


# ------------------------------------------------------------------ AST 与电路结构
@dataclass(frozen=True)
class ElementInfo:
    """电路中单个元件的元信息（类型、编号、参数映射及在树中的位置）。"""

    symbol: str                       # 规范元件符号：R / C / L / Q / W / Wo / Ws
    index: int                        # 同类元件 1-based 序号
    name: str                         # 元件显示名，如 R1、CPE1、Wo1
    param_names: tuple[str, ...]      # 参数名列表
    param_indices: tuple[int, ...]    # 在扁平参数向量中的下标
    units: tuple[str, ...]            # 各参数单位
    is_log: tuple[bool, ...]          # 各参数是否在对数空间优化
    path: tuple[int, ...]             # 在电路树中的路径（每层子节点下标）


@dataclass(frozen=True)
class ElementNode:
    """电路树叶节点。"""

    element: ElementInfo


@dataclass(frozen=True)
class SeriesNode:
    """串联组合节点。"""

    children: tuple["CircuitNode", ...]


@dataclass(frozen=True)
class ParallelNode:
    """并联组合节点。"""

    children: tuple["CircuitNode", ...]


CircuitNode = Union[ElementNode, SeriesNode, ParallelNode]


@dataclass(frozen=True)
class ArcInfo:
    """顶层串联中识别出的一个半圆弧结构（电容性元件 Q/C 与含 R 支路并联）。"""

    index: int                           # 弧序号（0-based，高频到低频）
    node_index: int                      # 在顶层串联子节点中的下标
    capacitive: ElementInfo              # Q 或 C 元件
    resistor: ElementInfo                # 另一支路的 R 元件
    diffusion: Optional[ElementInfo] = None  # 若 R 支路串联了 W/Wo/Ws 则记录在此


class Circuit:
    """解析后的等效电路模型。"""

    def __init__(
        self,
        raw_cdc: str,
        root: SeriesNode,
        elements: tuple[ElementInfo, ...],
    ) -> None:
        self.raw_cdc: str = raw_cdc
        self.root: SeriesNode = root
        self.elements: tuple[ElementInfo, ...] = elements

        param_names: list[str] = []
        units: list[str] = []
        is_log: list[bool] = []
        lower: list[float] = []
        upper: list[float] = []
        for elem in elements:
            for pname, unit, log_flag in zip(elem.param_names, elem.units, elem.is_log):
                param_names.append(pname)
                units.append(unit)
                is_log.append(log_flag)
                if log_flag:
                    lower.append(POS_LOWER)
                    upper.append(POS_UPPER)
                else:
                    lower.append(EXP_LOWER)
                    upper.append(EXP_UPPER)

        self.param_names: list[str] = param_names
        self.units: list[str] = units
        self.is_log_param: tuple[bool, ...] = tuple(is_log)
        self.lower_bounds: np.ndarray = np.asarray(lower, dtype=float)
        self.upper_bounds: np.ndarray = np.asarray(upper, dtype=float)
        self._param_index_map: dict[str, int] = {n: i for i, n in enumerate(param_names)}

        self.normalized_cdc: str = _format_node(root, parent_is_series=True, is_root=True)
        self.arcs: list[ArcInfo] = _extract_arcs(root)
        self.series_resistor: Optional[ElementInfo] = _find_series_resistor(root)
        self.inductors: tuple[ElementInfo, ...] = tuple(e for e in elements if e.symbol == "L")
        self.diffusions: tuple[ElementInfo, ...] = tuple(
            e for e in elements if e.symbol in ("W", "Wo", "Ws")
        )

    @property
    def n_params(self) -> int:
        return len(self.param_names)

    @property
    def has_inductor(self) -> bool:
        return len(self.inductors) > 0

    @property
    def has_diffusion(self) -> bool:
        return len(self.diffusions) > 0

    def params_to_array(
        self, params: Union[Mapping[str, float], Sequence[float], np.ndarray]
    ) -> np.ndarray:
        """将参数字典或序列转换为与 param_names 顺序一致的浮点数组。"""
        if isinstance(params, Mapping):
            missing = [n for n in self.param_names if n not in params]
            if missing:
                raise ValueError(f"缺少电路参数：{', '.join(missing)}。")
            return np.asarray([float(params[n]) for n in self.param_names], dtype=float)
        arr = np.asarray(params, dtype=float).ravel()
        if arr.size != self.n_params:
            raise ValueError(
                f"参数个数不匹配：电路 {self.normalized_cdc} 需要 {self.n_params} 个参数，"
                f"实际提供了 {arr.size} 个。"
            )
        return arr

    def impedance(
        self,
        freq: Union[np.ndarray, Sequence[float], float],
        params: Union[Mapping[str, float], Sequence[float], np.ndarray],
    ) -> np.ndarray:
        """计算给定频率（Hz）与参数下的复数阻抗（Ω，物理符号）。"""
        freq_arr = np.asarray(freq, dtype=float)
        omega = 2.0 * np.pi * freq_arr
        p_vec = self.params_to_array(params)
        return _eval_node(self.root, omega, p_vec)

    def __repr__(self) -> str:
        return f"Circuit({self.normalized_cdc!r}, params={self.param_names})"


def _eval_element(elem: ElementInfo, omega: np.ndarray, p_vec: np.ndarray) -> np.ndarray:
    idx = elem.param_indices
    sym = elem.symbol
    if sym == "R":
        return z_resistor(omega, p_vec[idx[0]])
    if sym == "C":
        return z_capacitor(omega, p_vec[idx[0]])
    if sym == "L":
        return z_inductor(omega, p_vec[idx[0]])
    if sym == "Q":
        return z_cpe(omega, p_vec[idx[0]], p_vec[idx[1]])
    if sym == "W":
        return z_warburg(omega, p_vec[idx[0]])
    if sym == "Wo":
        return z_warburg_open(omega, p_vec[idx[0]], p_vec[idx[1]], p_vec[idx[2]])
    if sym == "Ws":
        return z_warburg_short(omega, p_vec[idx[0]], p_vec[idx[1]], p_vec[idx[2]])
    raise ValueError(f"不支持的元件类型：{sym}")


def _eval_node(node: CircuitNode, omega: np.ndarray, p_vec: np.ndarray) -> np.ndarray:
    if isinstance(node, ElementNode):
        return _eval_element(node.element, omega, p_vec)
    if isinstance(node, SeriesNode):
        total = np.zeros(omega.shape, dtype=np.complex128)
        for child in node.children:
            total = total + _eval_node(child, omega, p_vec)
        return total
    if isinstance(node, ParallelNode):
        admittance = np.zeros(omega.shape, dtype=np.complex128)
        for child in node.children:
            z_child = _eval_node(child, omega, p_vec)
            z_safe = np.where(np.abs(z_child) < 1e-300, 1e-300 + 0.0j, z_child)
            admittance = admittance + 1.0 / z_safe
        y_safe = np.where(np.abs(admittance) < 1e-300, 1e-300 + 0.0j, admittance)
        return 1.0 / y_safe
    raise TypeError(f"未知的电路节点类型：{type(node)!r}")


def _format_node(node: CircuitNode, *, parent_is_series: bool, is_root: bool = False) -> str:
    if isinstance(node, ElementNode):
        return node.element.symbol
    if isinstance(node, SeriesNode):
        inner = "".join(_format_node(ch, parent_is_series=True) for ch in node.children)
        if is_root or parent_is_series:
            return inner
        return f"({inner})"
    if isinstance(node, ParallelNode):
        inner = "".join(_format_node(ch, parent_is_series=False) for ch in node.children)
        return f"({inner})"
    raise TypeError(f"未知的电路节点类型：{type(node)!r}")


def _collect_elements_in_subtree(node: CircuitNode) -> list[ElementInfo]:
    if isinstance(node, ElementNode):
        return [node.element]
    res: list[ElementInfo] = []
    for ch in node.children:
        res.extend(_collect_elements_in_subtree(ch))
    return res


def _find_direct_element(node: CircuitNode, symbols: tuple[str, ...]) -> Optional[ElementInfo]:
    if isinstance(node, ElementNode) and node.element.symbol in symbols:
        return node.element
    if isinstance(node, SeriesNode):
        for ch in node.children:
            if isinstance(ch, ElementNode) and ch.element.symbol in symbols:
                return ch.element
    return None


def _find_series_resistor(root: SeriesNode) -> Optional[ElementInfo]:
    """返回顶层串联中的第一个直接电阻元件（Rs）。"""
    for ch in root.children:
        if isinstance(ch, ElementNode) and ch.element.symbol == "R":
            return ch.element
    return None


def _extract_arcs(root: SeriesNode) -> list[ArcInfo]:
    """
    按 Spec 2.2 提取电路中的弧：
    顶层串联里每个含电容性元件（Q 或 C）、且另一支路含 R 的并联组算一个弧，
    按在 CDC 里出现的顺序对应从高频到低频。
    """
    arcs: list[ArcInfo] = []
    for node_idx, child in enumerate(root.children):
        if not isinstance(child, ParallelNode):
            continue
        cap_branch_idx: Optional[int] = None
        cap_elem: Optional[ElementInfo] = None

        # 优先寻找直接为 Q/C 的支路
        for bi, branch in enumerate(child.children):
            if isinstance(branch, ElementNode) and branch.element.symbol in ("Q", "C"):
                cap_branch_idx = bi
                cap_elem = branch.element
                break
        # 次选包含 Q/C 的支路
        if cap_elem is None:
            for bi, branch in enumerate(child.children):
                found = _find_direct_element(branch, ("Q", "C"))
                if found is not None:
                    cap_branch_idx = bi
                    cap_elem = found
                    break
        if cap_elem is None or cap_branch_idx is None:
            continue

        # 在另一支路寻找 R
        r_elem: Optional[ElementInfo] = None
        r_branch: Optional[CircuitNode] = None
        # 优先直接为 R 或顶层串联含 R 的支路
        for bi, branch in enumerate(child.children):
            if bi == cap_branch_idx:
                continue
            found = _find_direct_element(branch, ("R",))
            if found is not None:
                r_elem = found
                r_branch = branch
                break
        # 次选子树中含 R 的支路
        if r_elem is None:
            for bi, branch in enumerate(child.children):
                if bi == cap_branch_idx:
                    continue
                sub_elems = _collect_elements_in_subtree(branch)
                for e in sub_elems:
                    if e.symbol == "R":
                        r_elem = e
                        r_branch = branch
                        break
                if r_elem is not None:
                    break

        if r_elem is None or r_branch is None:
            continue

        diff_elem = _find_direct_element(r_branch, ("W", "Wo", "Ws"))
        arcs.append(
            ArcInfo(
                index=len(arcs),
                node_index=node_idx,
                capacitive=cap_elem,
                resistor=r_elem,
                diffusion=diff_elem,
            )
        )
    return arcs


# ------------------------------------------------------------------ CDC 词法与语法解析
@dataclass(frozen=True)
class _Token:
    kind: str    # "ELEM" | "LPAREN" | "RPAREN" | "LBRACK" | "RBRACK"
    value: str
    pos: int     # 1-based 原始字符位置


def _tokenize_cdc(text: str) -> list[_Token]:
    if not isinstance(text, str):
        raise CDCParseError("电路描述必须是字符串。")
    tokens: list[_Token] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        pos = i + 1  # 1-based 字符位置
        if ch == "(":
            tokens.append(_Token("LPAREN", "(", pos))
            i += 1
            continue
        if ch == ")":
            tokens.append(_Token("RPAREN", ")", pos))
            i += 1
            continue
        if ch == "[":
            tokens.append(_Token("LBRACK", "[", pos))
            i += 1
            continue
        if ch == "]":
            tokens.append(_Token("RBRACK", "]", pos))
            i += 1
            continue

        # 优先匹配多字符元件符号：CPE, Wo, Ws
        if text.startswith("CPE", i):
            if i + 3 < n and text[i + 3].islower():
                bad = _read_bad_word(text, i)
                raise CDCParseError(f"第 {pos} 个字符：未知元件 {bad}")
            tokens.append(_Token("ELEM", "Q", pos))
            i += 3
            continue
        if text.startswith("Wo", i):
            if i + 2 < n and text[i + 2].islower():
                bad = _read_bad_word(text, i)
                raise CDCParseError(f"第 {pos} 个字符：未知元件 {bad}")
            tokens.append(_Token("ELEM", "Wo", pos))
            i += 2
            continue
        if text.startswith("Ws", i):
            if i + 2 < n and text[i + 2].islower():
                bad = _read_bad_word(text, i)
                raise CDCParseError(f"第 {pos} 个字符：未知元件 {bad}")
            tokens.append(_Token("ELEM", "Ws", pos))
            i += 2
            continue

        # 单字符元件符号：R, C, L, Q, W
        if ch in ("R", "C", "L", "Q", "W"):
            if i + 1 < n and text[i + 1].islower():
                bad = _read_bad_word(text, i)
                raise CDCParseError(f"第 {pos} 个字符：未知元件 {bad}")
            tokens.append(_Token("ELEM", ch, pos))
            i += 1
            continue

        bad = _read_bad_word(text, i)
        raise CDCParseError(f"第 {pos} 个字符：未知元件 {bad}")

    return tokens


def _read_bad_word(text: str, start: int) -> str:
    """读取出错位置的非合法片段用于错误提示。"""
    ch = text[start]
    if not ch.isalpha():
        return ch
    end = start + 1
    while end < len(text) and text[end].islower():
        end += 1
    return text[start:end]


@dataclass
class _RawElem:
    symbol: str
    pos: int


@dataclass
class _RawSeries:
    children: list["_RawNode"]
    pos: int


@dataclass
class _RawParallel:
    children: list["_RawNode"]
    pos: int


_RawNode = Union[_RawElem, _RawSeries, _RawParallel]


def _parse_group(
    tokens: list[_Token],
    idx: int,
    *,
    is_series: bool,
    closing_kind: Optional[str],
    open_pos: int,
) -> tuple[list[_RawNode], int]:
    children: list[_RawNode] = []
    n = len(tokens)
    while idx < n:
        tok = tokens[idx]
        if tok.kind == "ELEM":
            children.append(_RawElem(tok.value, tok.pos))
            idx += 1
        elif tok.kind == "LPAREN":
            # (...) 与外层串联/并联交替
            inner_is_series = not is_series
            sub_children, idx = _parse_group(
                tokens,
                idx + 1,
                is_series=inner_is_series,
                closing_kind="RPAREN",
                open_pos=tok.pos,
            )
            if not sub_children:
                raise CDCParseError(f"第 {tok.pos} 个字符：括号内不能为空")
            if inner_is_series:
                children.append(_RawSeries(sub_children, tok.pos))
            else:
                children.append(_RawParallel(sub_children, tok.pos))
        elif tok.kind == "LBRACK":
            # [...] 显式表示串联
            sub_children, idx = _parse_group(
                tokens,
                idx + 1,
                is_series=True,
                closing_kind="RBRACK",
                open_pos=tok.pos,
            )
            if not sub_children:
                raise CDCParseError(f"第 {tok.pos} 个字符：方括号内不能为空")
            children.append(_RawSeries(sub_children, tok.pos))
        elif tok.kind in ("RPAREN", "RBRACK"):
            if closing_kind is None:
                raise CDCParseError(f"第 {tok.pos} 个字符：括号不匹配，多余的 '{tok.value}'")
            if tok.kind != closing_kind:
                expected = ")" if closing_kind == "RPAREN" else "]"
                raise CDCParseError(
                    f"第 {tok.pos} 个字符：括号不匹配，期望 '{expected}' 但遇到 '{tok.value}'"
                )
            return children, idx + 1
        else:  # pragma: no cover
            raise CDCParseError(f"第 {tok.pos} 个字符：无法识别的符号 '{tok.value}'")

    if closing_kind is not None:
        expected = ")" if closing_kind == "RPAREN" else "]"
        raise CDCParseError(f"第 {open_pos} 个字符：括号不匹配，缺少 '{expected}'")

    return children, idx


def _normalize_raw(node: _RawNode) -> _RawNode:
    """规范化原始语法树：展平嵌套串联/并联、检查并联组至少两个分支。"""
    if isinstance(node, _RawElem):
        return node
    if isinstance(node, _RawSeries):
        flat: list[_RawNode] = []
        for ch in node.children:
            norm_ch = _normalize_raw(ch)
            if isinstance(norm_ch, _RawSeries):
                flat.extend(norm_ch.children)
            else:
                flat.append(norm_ch)
        if len(flat) == 1:
            return flat[0]
        return _RawSeries(flat, node.pos)
    if isinstance(node, _RawParallel):
        flat = []
        for ch in node.children:
            norm_ch = _normalize_raw(ch)
            if isinstance(norm_ch, _RawParallel):
                flat.extend(norm_ch.children)
            else:
                flat.append(norm_ch)
        if len(flat) < 2:
            raise CDCParseError(f"第 {node.pos} 个字符：并联组里至少要有两个元件")
        return _RawParallel(flat, node.pos)
    raise TypeError(f"未知节点：{type(node)!r}")


def _finalize_tree(
    raw_root: _RawSeries,
) -> tuple[SeriesNode, tuple[ElementInfo, ...]]:
    """按出现顺序为同类元件编号并构建不可变 AST。"""
    counts: dict[str, int] = {}
    elements: list[ElementInfo] = []
    next_param_idx = 0

    def build(node: _RawNode, path: tuple[int, ...]) -> CircuitNode:
        nonlocal next_param_idx
        if isinstance(node, _RawElem):
            sym = node.symbol
            counts[sym] = counts.get(sym, 0) + 1
            num = counts[sym]
            prefix, param_defs = _ELEMENT_SPECS[sym]
            elem_name = f"{prefix}{num}"
            p_names: list[str] = []
            p_indices: list[int] = []
            p_units: list[str] = []
            p_logs: list[bool] = []
            for suffix, unit, log_flag in param_defs:
                p_names.append(f"{elem_name}{suffix}")
                p_indices.append(next_param_idx)
                p_units.append(unit)
                p_logs.append(log_flag)
                next_param_idx += 1
            info = ElementInfo(
                symbol=sym,
                index=num,
                name=elem_name,
                param_names=tuple(p_names),
                param_indices=tuple(p_indices),
                units=tuple(p_units),
                is_log=tuple(p_logs),
                path=path,
            )
            elements.append(info)
            return ElementNode(info)

        if isinstance(node, _RawSeries):
            built = tuple(build(ch, path + (i,)) for i, ch in enumerate(node.children))
            return SeriesNode(built)

        if isinstance(node, _RawParallel):
            built = tuple(build(ch, path + (i,)) for i, ch in enumerate(node.children))
            return ParallelNode(built)

        raise TypeError(f"未知节点：{type(node)!r}")

    built_root = build(raw_root, ())
    if not isinstance(built_root, SeriesNode):
        built_root = SeriesNode((built_root,))
    return built_root, tuple(elements)


def parse_cdc(text: str) -> Circuit:
    """
    解析等效电路描述字符串（CDC），返回 Circuit 对象。

    语法规则（Spec 1.2）：
    - 顶层为串联
    - (...) 与外层串联/并联交替（Boukamp 写法），如 R(Q(RW)) = R + [Q || (R + W)]
    - [...] 表示显式串联，如 R(Q[RW]) 与 R(Q(RW)) 等价
    - 元件符号区分大小写：R、C、L、Q（及别名 CPE）、W、Wo、Ws；忽略空白字符
    """
    tokens = _tokenize_cdc(text)
    if not tokens:
        raise CDCParseError("电路描述不能为空。")
    top_children, _ = _parse_group(
        tokens, 0, is_series=True, closing_kind=None, open_pos=1
    )
    if not top_children:
        raise CDCParseError("电路描述不能为空。")

    raw_root = _RawSeries(top_children, 1)
    norm = _normalize_raw(raw_root)
    if not isinstance(norm, _RawSeries):
        norm = _RawSeries([norm], 1)

    root, elements = _finalize_tree(norm)
    return Circuit(raw_cdc=text, root=root, elements=elements)


# ------------------------------------------------------------------ 锂电常用固定模板（Spec 1.3）
@dataclass(frozen=True)
class CircuitTemplate:
    """预置等效电路模板定义。"""

    key: str
    label: str
    cdc: str
    aliases: dict[str, str]
    description: str


TEMPLATES: dict[str, CircuitTemplate] = {
    "auto": CircuitTemplate(
        key="auto",
        label="自动识别（单弧 / 双弧 + 有限扩散）",
        cdc="",
        aliases={},
        description="单弧 + 有限扩散 R(Q(RWo)) 与双弧 + 有限扩散 R(QR)(Q(RWo)) 都拟合一遍，按 AICc 选更合适的"
                    "（重叠在一起的两个弧也能分出来）。手动设了分界点时按分界点个数决定。",
    ),
    "single_arc": CircuitTemplate(
        key="single_arc",
        label="单弧 R(QR)",
        cdc="R(QR)",
        aliases={"R1": "Rs", "R2": "Rct"},
        description="单一电荷转移半圆，无低频扩散尾，适用于简单界面反应或高频局部拟合。",
    ),
    "randles_w": CircuitTemplate(
        key="randles_w",
        label="单弧 + Warburg（Randles）R(Q(RW))",
        cdc="R(Q(RW))",
        aliases={"R1": "Rs", "R2": "Rct"},
        description="经典 Randles 模型（电荷转移 + 半无限扩散 45° 尾），适用于单界面控制的半电池或液相扩散体系。",
    ),
    "single_wo": CircuitTemplate(
        key="single_wo",
        label="单弧 + 有限扩散 R(Q(RWo))",
        cdc="R(Q(RWo))",
        aliases={"R1": "Rs", "R2": "Rct"},
        description="单电荷转移半圆 + 有限长度固相反射扩散，常见于无明显 SEI 弧的锂电正/负极半电池。",
    ),
    "double_w": CircuitTemplate(
        key="double_w",
        label="双弧 + Warburg R(QR)(Q(RW))",
        cdc="R(QR)(Q(RW))",
        aliases={"R1": "Rs", "R2": "Rsei", "R3": "Rct"},
        description="界面膜（SEI/CEI）半圆 + 电荷转移半圆 + 半无限扩散尾，适用于双界面过程电极。",
    ),
    "double_wo": CircuitTemplate(
        key="double_wo",
        label="双弧 + 有限扩散 R(QR)(Q(RWo))",
        cdc="R(QR)(Q(RWo))",
        aliases={"R1": "Rs", "R2": "Rsei", "R3": "Rct"},
        description="SEI 膜 + 电荷转移 + 固相有限扩散，常见于循环后的锂电负极或正极半电池。",
    ),
    "double_wo_l": CircuitTemplate(
        key="double_wo_l",
        label="带电感：LR(QR)(Q(RWo))",
        cdc="LR(QR)(Q(RWo))",
        aliases={"R1": "Rs", "R2": "Rsei", "R3": "Rct"},
        description="含高频引线/卷绕电感的双弧 + 有限扩散模型，适用于高频端出现明显感抗尾（Z'' > 0）的谱图。",
    ),
    "triple_w": CircuitTemplate(
        key="triple_w",
        label="三弧 + Warburg R(QR)(QR)(Q(RW))",
        cdc="R(QR)(QR)(Q(RW))",
        aliases={"R1": "Rs", "R2": "R_HF", "R3": "R_MF", "R4": "Rct"},
        description="三个界面弛豫过程（如接触阻抗 + 界面膜 + 电荷转移）+ 扩散尾，适用于全电池或复杂多界面体系。",
    ),
    "custom": CircuitTemplate(
        key="custom",
        label="自定义…",
        cdc="",
        aliases={},
        description="自定义等效电路描述字符串（CDC），支持 R、C、L、Q/CPE、W、Wo、Ws 及 () / [] 组合。",
    ),
}
