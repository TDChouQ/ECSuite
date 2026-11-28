# -*- coding: utf-8 -*-
"""DRT 输入文件的查找（轻量模块，不导入计算库，界面可以直接用）。"""
import os

MANIFEST_NAME = "drt_manifest.json"      # 与 eis_split.MANIFEST_NAME 一致


def list_input_files(folder, exts=(".txt", ".csv"), recursive=False, subdirs=None):
    """
    返回数据文件的相对路径列表（用 / 分隔，已排序）。
    recursive=False 时只看文件夹本身（与原版一致）；
    recursive=True 时包含子文件夹，subdirs 可限定一级子文件夹名。
    """
    exts = tuple(e.lower() for e in exts)
    if not folder or not os.path.isdir(folder):
        return []
    has_manifest = os.path.isfile(os.path.join(folder, MANIFEST_NAME))
    skip = {"summary.csv"} if has_manifest else set()

    def ok(name):
        return name.lower().endswith(exts) and name not in skip

    if not recursive:
        return sorted(f for f in os.listdir(folder)
                      if os.path.isfile(os.path.join(folder, f)) and ok(f))

    wanted = None if subdirs is None else set(subdirs)
    out = []
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames.sort()
        rel_dir = os.path.relpath(dirpath, folder).replace("\\", "/")
        rel_dir = "" if rel_dir == "." else rel_dir
        top = rel_dir.split("/")[0]
        if wanted is not None and top not in wanted:
            continue                       # 限定了子文件夹时，根目录和其他子文件夹都不处理
        for f in sorted(filenames):
            if ok(f) and not (rel_dir == "" and f in skip):
                out.append(f"{rel_dir}/{f}" if rel_dir else f)
    return out


def default_zip_path(input_dir):
    input_dir = os.path.abspath(input_dir)
    name = os.path.basename(input_dir.rstrip("\\/")) or "data"
    return os.path.join(os.path.dirname(input_dir), f"{name}_DRT结果.zip")
