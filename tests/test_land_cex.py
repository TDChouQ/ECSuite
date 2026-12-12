# -*- coding: utf-8 -*-
"""蓝电 .cex 读取器：合成文件的单元测试 + 与蓝电 DLL 读数的逐点对照。

对照数据（不进仓库）：
  <ECSUITE_REF>/LAND_sample/*.cex        真实测试文件
  <ECSUITE_REF>/LAND_dll_ref/<名字>.*     用蓝电 LANDCex_x64.dll（V7.4.7.6）读出的标准答案，
                                         由 dev/land_re/dll_dump.py 生成
ECSUITE_REF 默认是仓库上一级的 ref\\。缺少时对照测试跳过。
"""
import csv
import json
import os
import struct
from pathlib import Path

import numpy as np
import pytest

from ecsuite.core.cycler import CexFormatError, read_cex
from ecsuite.core.cycler.land_cex import parse_cex_bytes

REF_ROOT = Path(os.environ.get("ECSUITE_REF", Path(__file__).resolve().parents[2] / "ref"))
CEX_DIR = REF_ROOT / "LAND_sample"
DLL_DIR = REF_ROOT / "LAND_dll_ref"
OLD_DIR = REF_ROOT / "LAND" / "Samples"


# ------------------------------------------------------------------ 合成文件
def _header(fmt=4, v_range=5, i_range=5, mass=0.0015, start=1_750_000_000):
    h = bytearray(64)
    h[0:4] = b"\x10\x11\x09\x88"
    h[6] = fmt
    struct.pack_into("<HHf", h, 0x18, v_range, i_range, mass)
    struct.pack_into("<I", h, 0x30, start)
    return bytes(h)


def _block(tag=0x13):
    key = struct.pack("<HH", tag, 0x40)
    return b"\xaa\xaa\xff\xff" + key + bytes(8) + bytes(48) + b"\xbb\xbb\xff\xff" + key + bytes(8)


def _step(mode, prog, unix):
    return b"\xcd\xcc\xff\xff\x22\x00" + struct.pack("<H", 0x8000 | prog) + bytes([mode, 4, 0, 0]) \
        + struct.pack("<I", unix)


def _ctrl(kind=0x33):
    return b"\xcc\xcc\xff\xff" + bytes([kind]) + bytes(11)


def _rec(t, v, i, q=0.0, e=0.0):
    return struct.pack("<Ihhff", t, v, i, q, e)


def _synthetic():
    body = [_block()]
    body.append(_step(112, 1, 1_750_000_000))
    body += [_rec(7 + 1500 * k, 6649 - k, 0) for k in range(3)]          # 静置 3 点
    body.append(_step(117, 2, 1_750_000_045))
    body.append(_ctrl(0x23))
    body.append(_rec(4513, 5841, -189, 0.0, 0.0))                          # 新工步第一点
    body.append(_rec(6013, 5555, -189, 2.5e-7, 4.0e-7))
    body.append(_rec(5900, 5550, -189, 2.4e-7, 3.9e-7))                    # 回退 1.13 s：丢弃
    body.append(_ctrl(0x33))
    body.append(_rec(4000, 5540, -189, 2.6e-7, 4.1e-7))                    # 回退 20.13 s：保留，增量 0
    body.append(_rec(5600, 5530, -189, 3.0e-7, 4.5e-7))
    body.append(_step(118, 3, 1_750_000_100))
    body.append(_rec(5700, 5600, 189, 0.0, 0.0))
    body.append(_step(117, 2, 1_750_000_200))                               # 充电之后的放电：新一圈
    body.append(_rec(5800, 5500, -189, 0.0, 0.0))
    return _header() + b"".join(body)


def test_synthetic_layout_and_conversion():
    d = parse_cex_bytes(_synthetic())
    assert len(d) == 9                                                     # 10 个数据点丢 1 个
    assert [s.mode_name for s in d.steps] == ["静置", "倍率放电", "倍率充电", "倍率放电"]
    assert [s.cycle for s in d.steps] == [0, 0, 0, 1]
    assert [s.program_step for s in d.steps] == [1, 2, 3, 2]
    assert d.step.tolist() == [0, 0, 0, 1, 1, 1, 1, 2, 3]
    assert d.cycle.tolist() == [0, 0, 0, 0, 0, 0, 0, 0, 1]
    assert d.test_time_s.tolist() == [0.0, 15.0, 30.0, 30.0, 45.0, 45.0, 61.0, 61.0, 61.0]
    assert d.step_time_s.tolist() == [0.0, 15.0, 30.0, 0.0, 15.0, 15.0, 31.0, 0.0, 0.0]
    assert d.voltage_V[0] == float(np.float32(6649 * 10 / 32256))
    assert d.current_mA[3] == -0.05859375
    assert d.capacity_mAh[4] == float(np.float32(2.5e-7) * np.float32(1000))
    assert d.voltage_range_V == 5 and d.current_range_mA == 5
    assert abs(d.mass_g - 0.0015) < 1e-9
    assert d.steps[1].first_row == 3 and d.steps[1].last_row == 6
    assert d.warnings == []


def test_rejects_other_files():
    with pytest.raises(CexFormatError, match="不是蓝电"):
        parse_cex_bytes(b"PK\x03\x04" + bytes(100))
    with pytest.raises(CexFormatError, match="较早版本"):
        parse_cex_bytes(_header(fmt=1) + _step(112, 1, 0) + _rec(0, 1, 0))
    with pytest.raises(CexFormatError, match="没有工步"):
        parse_cex_bytes(_header() + _rec(0, 1, 0))


def test_truncated_file_keeps_complete_part():
    buf = _synthetic()
    d = parse_cex_bytes(buf + b"\xaa\xaa\xff\xff\x13\x00\x40\x00" + bytes(40))
    assert len(d) == 9
    assert any("没有结束标记" in w for w in d.warnings)


def test_read_cex_does_not_touch_file(tmp_path):
    p = tmp_path / "a.cex"
    p.write_bytes(_synthetic())
    before = (p.read_bytes(), p.stat().st_mtime_ns)
    read_cex(p)
    assert (p.read_bytes(), p.stat().st_mtime_ns) == before


# ------------------------------------------------------------------ 与蓝电 DLL 逐点对照
def _dll_cases():
    if not DLL_DIR.is_dir():
        return []
    return sorted(p for p in CEX_DIR.glob("*.cex") if (DLL_DIR / (p.stem + ".rec.csv")).is_file())


def _load_ref(stem):
    with open(DLL_DIR / (stem + ".rec.csv"), encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    with open(DLL_DIR / (stem + ".step.csv"), encoding="utf-8") as f:
        steps = list(csv.DictReader(f))
    meta = json.loads((DLL_DIR / (stem + ".meta.json")).read_text(encoding="utf-8"))
    col = {k: np.array([float(r[k]) for r in rows]) for k in
           ("16386", "16387", "16388", "16389", "16392", "16393")}
    col["step"] = np.array([int(r["step"]) for r in rows])
    col["cycle"] = np.array([int(r["cycle"]) for r in rows])
    return col, steps, meta


@pytest.mark.parametrize("path", _dll_cases() or [pytest.param(None, marks=pytest.mark.skip(
    reason=f"缺少蓝电 DLL 对照数据（{DLL_DIR}），跳过"))], ids=lambda p: p.stem if p else "none")
def test_identical_to_land_dll(path):
    ref, steps, meta = _load_ref(path.stem)
    d = read_cex(path)
    assert len(d) == len(ref["16386"]) == meta["nrec"]
    # 电压、电流、容量、能量逐位一致（DLL 单位：V、mA、mAh、mWh）
    assert np.array_equal(d.voltage_V, ref["16392"])
    assert np.array_equal(d.current_mA, ref["16388"])
    assert np.array_equal(d.capacity_mAh, ref["16389"])
    assert np.array_equal(d.energy_mWh, ref["16393"])
    # 时间：只有双精度舍入差
    assert np.max(np.abs(d.test_time_s - ref["16386"])) < 1e-6
    assert np.max(np.abs(d.step_time_s - ref["16387"])) < 1e-6
    # 工步、循环
    assert np.array_equal(d.step, ref["step"])
    assert np.array_equal(d.cycle, ref["cycle"])
    assert [s.mode for s in d.steps] == [int(s["8194"]) for s in steps]
    assert d.mass_g == pytest.approx(meta["mass_g"], rel=0, abs=0)
    assert d.warnings == []


def test_old_format_samples_are_rejected_clearly():
    files = sorted(OLD_DIR.rglob("*.cex")) if OLD_DIR.is_dir() else []
    if not files:
        pytest.skip(f"缺少蓝电自带样例（{OLD_DIR}），跳过")
    for p in files:
        with pytest.raises(CexFormatError, match="较早版本"):
            read_cex(p)
