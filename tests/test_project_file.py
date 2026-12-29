# -*- coding: utf-8 -*-
"""ecsuite.core.project_file 单元测试：读写、文件登记与哈希、搬家、变动、错误与原子写入。"""
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from ecsuite.core import project_file as pf


def test_no_pyqt5_import():
    """project_file 是纯 Python 模块，导入时不能引入 PyQt5。"""
    repo = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ecsuite.core.project_file; "
        "assert not any(m.startswith('PyQt5') for m in sys.modules)"
    )
    res = subprocess.run([sys.executable, "-c", code], cwd=str(repo), capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_save_load_resave_identical_except_saved_at(tmp_path):
    """存 → 读 → 再存，除 saved_at 外内容完全相同。"""
    data_file = tmp_path / "data" / "cell1.txt"
    data_file.parent.mkdir(parents=True)
    data_file.write_text("1000\t2.5\t-1.2\n", encoding="utf-8")

    data_dir = tmp_path / "eis_dir"
    data_dir.mkdir()
    (data_dir / "a.txt").write_text("100\t1.0\t-0.5\n", encoding="utf-8")
    (data_dir / "b.txt").write_text("10\t2.0\t-0.8\n", encoding="utf-8")

    proj1 = tmp_path / "work.ecsproj"
    reg1 = pf.FileRegistry(proj1)
    f1 = reg1.register(data_file)
    f1_dup = reg1.register(data_file)
    assert f1 == f1_dup == "f1"
    f2 = reg1.register(data_dir)
    assert f2 == "f2"

    doc1 = pf.build_project(
        proj1,
        domain="ec",
        instrument="donghua",
        battery_instrument="land",
        page="fit",
        cycler_view="cycling",
        files=reg1.files,
        pages={
            "fit": {
                "sources": [f1, f2],
                "mass_exact": 0.001234567891234567,
                "nan_val": float("nan"),
                "inf_val": float("inf"),
                "np_val": np.float64(3.141592653589793),
            }
        },
        saved_at="2026-12-29T01:00:00",
    )
    pf.save_project(proj1, doc1)

    loaded = pf.load_project(proj1)
    assert loaded["pages"]["fit"]["nan_val"] is None
    assert loaded["pages"]["fit"]["inf_val"] is None
    assert loaded["pages"]["fit"]["mass_exact"] == 0.001234567891234567
    assert loaded["pages"]["fit"]["np_val"] == 3.141592653589793

    proj2 = tmp_path / "work_copy.ecsproj"
    reg2 = pf.FileRegistry(proj2)
    res = pf.resolve_files(loaded, proj1)
    assert not res.missing and not res.changed
    g1 = reg2.register(res.paths["f1"])
    g2 = reg2.register(res.paths["f2"])
    doc2 = pf.build_project(
        proj2,
        domain=loaded["domain"],
        instrument=loaded["instrument"],
        battery_instrument=loaded["battery_instrument"],
        page=loaded["page"],
        cycler_view=loaded["cycler_view"],
        files=reg2.files,
        pages={
            "fit": {
                "sources": [g1, g2],
                "mass_exact": loaded["pages"]["fit"]["mass_exact"],
                "nan_val": loaded["pages"]["fit"]["nan_val"],
                "inf_val": loaded["pages"]["fit"]["inf_val"],
                "np_val": loaded["pages"]["fit"]["np_val"],
            }
        },
        saved_at="2026-12-29T02:30:00",
    )
    pf.save_project(proj2, doc2)

    d1 = pf.load_project(proj1)
    d2 = pf.load_project(proj2)
    assert d1["saved_at"] != d2["saved_at"]
    d1.pop("saved_at")
    d2.pop("saved_at")
    assert d1 == d2


def test_changed_missing_and_relocated_folder(tmp_path):
    """改 1 字节 → 变了；移走 → 找不到；整个文件夹搬家 → 用 rel 找到。"""
    proj_dir = tmp_path / "exp_a"
    proj_dir.mkdir()
    f = proj_dir / "sample.txt"
    f.write_bytes(b"hello world 12345")
    d = proj_dir / "sub"
    d.mkdir()
    (d / "s1.txt").write_bytes(b"abcdef")

    proj = proj_dir / "a.ecsproj"
    reg = pf.FileRegistry(proj)
    reg.register(f)
    reg.register(d)
    pf.save_project(
        proj,
        pf.build_project(
            proj, domain="ec", instrument="donghua", battery_instrument="land",
            page="fit", cycler_view="cycling", files=reg.files, pages={},
        ),
    )

    # 1) 改 1 个字节（大小相同，内容变了）
    f.write_bytes(b"hello world 12346")
    r_chg = pf.resolve_files(pf.load_project(proj), proj)
    assert not r_chg.missing
    assert len(r_chg.changed) == 1 and r_chg.changed[0]["id"] == "f1"

    # 恢复原内容后验证正常
    f.write_bytes(b"hello world 12345")
    r_ok = pf.resolve_files(pf.load_project(proj), proj)
    assert not r_ok.missing and not r_ok.changed

    # 2) 移走文件 → 找不到；给 extra_dirs → 按文件名找回
    moved_dir = tmp_path / "elsewhere"
    moved_dir.mkdir()
    shutil.move(str(f), str(moved_dir / f.name))
    r_miss = pf.resolve_files(pf.load_project(proj), proj)
    assert len(r_miss.missing) == 1 and r_miss.missing[0]["id"] == "f1"

    r_found_extra = pf.resolve_files(pf.load_project(proj), proj, extra_dirs=[moved_dir])
    assert not r_found_extra.missing and not r_found_extra.changed
    assert Path(r_found_extra.paths["f1"]) == moved_dir / f.name

    # 移回原位，再测试整个文件夹搬家（用 rel 找到）
    shutil.move(str(moved_dir / f.name), str(f))
    new_dir = tmp_path / "exp_b_moved"
    shutil.move(str(proj_dir), str(new_dir))
    moved_proj = new_dir / "a.ecsproj"
    r_rel = pf.resolve_files(pf.load_project(moved_proj), moved_proj)
    assert not r_rel.missing and not r_rel.changed
    assert Path(r_rel.paths["f1"]) == new_dir / "sample.txt"
    assert Path(r_rel.paths["f2"]) == new_dir / "sub"
    assert set(r_rel.relocated.keys()) == {"f1", "f2"}


def test_dir_over_hash_limit_records_size_only(tmp_path, monkeypatch):
    """文件夹顶层文件数超过上限时，只记 size 并注明 hashed=False。"""
    monkeypatch.setattr(pf, "MAX_DIR_HASH_FILES", 3)
    folder = tmp_path / "many"
    folder.mkdir()
    for i in range(4):
        (folder / f"f{i}.txt").write_text(f"val={i}\n", encoding="utf-8")

    proj = tmp_path / "p.ecsproj"
    reg = pf.FileRegistry(proj)
    fid = reg.register(folder, kind="dir")
    meta = reg.files[fid]
    assert meta["hashed"] is False
    assert all(isinstance(v, int) for v in meta["entries"].values())

    doc = pf.build_project(
        proj, domain="ec", instrument="donghua", battery_instrument="land",
        page="drt", cycler_view="cycling", files=reg.files, pages={},
    )
    pf.save_project(proj, doc)

    # 改变其中一个文件的大小 → 仍能检测到变了
    (folder / "f0.txt").write_text("val=0_longer\n", encoding="utf-8")
    res = pf.resolve_files(pf.load_project(proj), proj)
    assert len(res.changed) == 1 and "大小" in res.changed[0]["reason"]


def test_invalid_project_files_raise_chinese_project_error(tmp_path):
    """坏 JSON、别的格式、更高版本号 → ProjectError 且消息为中文。"""
    bad_json = tmp_path / "bad.ecsproj"
    bad_json.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(pf.ProjectError) as e1:
        pf.load_project(bad_json)
    assert "损坏" in str(e1.value) or "解析" in str(e1.value)

    wrong_fmt = tmp_path / "other.ecsproj"
    wrong_fmt.write_text(json.dumps({"format": "other-app", "format_version": 1}), encoding="utf-8")
    with pytest.raises(pf.ProjectError) as e2:
        pf.load_project(wrong_fmt)
    assert "ECSuite" in str(e2.value)

    newer = tmp_path / "future.ecsproj"
    newer.write_text(json.dumps({"format": pf.FORMAT, "format_version": pf.FORMAT_VERSION + 5}), encoding="utf-8")
    with pytest.raises(pf.ProjectError) as e3:
        pf.load_project(newer)
    assert "版本" in str(e3.value) and "升级" in str(e3.value)

    # 未知键忽略
    ok_extra = tmp_path / "extra.ecsproj"
    ok_extra.write_text(
        json.dumps({"format": pf.FORMAT, "format_version": 1, "unknown_future_key": [1, 2, 3]}),
        encoding="utf-8",
    )
    loaded = pf.load_project(ok_extra)
    assert loaded["format"] == pf.FORMAT


def test_atomic_save_preserves_original_on_failure(tmp_path, monkeypatch):
    """保存中途失败（例如 os.replace 报错），原工程文件完整保留且不残留临时文件。"""
    proj = tmp_path / "keep.ecsproj"
    orig_doc = pf.build_project(
        proj, domain="ec", instrument="donghua", battery_instrument="land",
        page="fit", cycler_view="cycling", files={}, pages={"fit": {"source_name": "orig"}},
    )
    pf.save_project(proj, orig_doc)
    orig_bytes = proj.read_bytes()

    def boom(src, dst):
        raise OSError("磁盘已满")

    monkeypatch.setattr(os, "replace", boom)
    new_doc = pf.build_project(
        proj, domain="battery", instrument="chi", battery_instrument="neware",
        page="cycler", cycler_view="gitt", files={}, pages={},
    )
    with pytest.raises(OSError):
        pf.save_project(proj, new_doc)

    assert proj.read_bytes() == orig_bytes
    leftovers = [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []
