#!/usr/bin/env python3
"""服务器保留期自动清理：默认清理超过 48 小时的交付目录、任务中间目录与 ReelMimic 工程目录。

安全约束：
- 只清理 out / jobs / reelmimic/projects 直属子目录，且绝不跟随符号链接；
- 按子树内最新 mtime 判断，只要目录里还有近 48h 写入的文件就跳过（正在制作的任务绝不会被删）；
- 单次扫描条目数封顶，异常时按“跳过删除”保守处理；
- 同时清理 7 天以上的旧日志，并把超大日志截尾，防止磁盘被日志吃满。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import time
from pathlib import Path


def latest_mtime(root: Path, budget: int = 20000) -> float:
    newest = 0.0
    count = 0
    try:
        newest = root.stat().st_mtime
        stack = [root]
        while stack:
            cur = stack.pop()
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        st = entry.stat(follow_symlinks=False)
                        if st.st_mtime > newest:
                            newest = st.st_mtime
                        count += 1
                        if count > budget:
                            # 超大目录保守视为活跃，不删除
                            return time.time()
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                    except OSError:
                        continue
    except OSError:
        return time.time()
    return newest


def dir_size(root: Path) -> int:
    total = 0
    for dp, dn, fn in os.walk(root, followlinks=False):
        for f in fn:
            try:
                fp = Path(dp) / f
                if not fp.is_symlink():
                    total += fp.stat().st_size
            except OSError:
                pass
    return total


def clean_children(base: Path, cutoff: float, name_filter, stats: dict, label: str, remove_by: int) -> None:
    if not base.is_dir():
        return
    base_real = base.resolve()
    for child in sorted(base.iterdir()):
        try:
            if child.is_symlink() or not child.is_dir():
                continue
            if child.resolve().parent != base_real:
                continue
            if not name_filter(child.name):
                continue
            if latest_mtime(child) >= cutoff:
                continue
            sz = dir_size(child)
            shutil.rmtree(child)
            stats["removed_dirs"] += 1
            stats["freed_bytes"] += sz
            stats["by_group"][label] = stats["by_group"].get(label, 0) + 1
        except Exception as e:
            stats["errors"].append(f"{label}/{child.name}: {e}")


def clean_old_logs(log_dir: Path, log_cutoff: float, stats: dict) -> None:
    if not log_dir.is_dir():
        return
    for p in log_dir.rglob("*"):
        try:
            if p.is_symlink() or not p.is_file():
                continue
            st = p.stat()
            if st.st_mtime < log_cutoff and p.suffix in (".log", ".txt", ".md"):
                p.unlink()
                stats["removed_logs"] += 1
            elif p.name.endswith(".log") and st.st_size > 50 * 1024 * 1024:
                # 超过 50MB 的日志只保留末尾 10MB
                with p.open("rb") as f:
                    f.seek(-10 * 1024 * 1024, os.SEEK_END)
                    tail = f.read()
                with p.open("wb") as f:
                    f.write(tail)
        except Exception:
            pass


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="/opt/yingshihouqi/zongkong/config.json")
    ap.add_argument("--hours", type=float, default=48.0, help="保留小时数，默认 48")
    args = ap.parse_args()

    zk_root = Path(args.config).resolve().parent
    now = time.time()
    cutoff = now - args.hours * 3600
    log_cutoff = now - 7 * 86400

    stats = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "hours": args.hours,
             "removed_dirs": 0, "removed_logs": 0, "freed_bytes": 0, "by_group": {}, "errors": []}

    # 同时读主控 out_root（若 config.json 显式指定了 out_root 也一起覆盖）
    out_bases = [zk_root / "out"]
    try:
        raw_cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
        oroot = raw_cfg.get("out_root")
        if oroot and Path(oroot).is_absolute() and Path(oroot).is_dir() and Path(oroot) not in out_bases:
            out_bases.append(Path(oroot))
    except Exception:
        pass

    for ob in out_bases:
        clean_children(ob, cutoff, lambda n: n.startswith("zk-"), stats, "out", args.hours)
    clean_children(zk_root / "jobs", cutoff, lambda n: n.startswith("zk-"), stats, "jobs", args.hours)
    clean_children(zk_root / "reelmimic" / "projects", cutoff, lambda n: not n.startswith("."), stats, "reelmimic_projects", args.hours)
    clean_old_logs(zk_root / "logs", log_cutoff, stats)

    stats["freed_mb"] = round(stats.pop("freed_bytes") / (1024 * 1024), 1)
    line = json.dumps(stats, ensure_ascii=False)
    print(line, flush=True)
    # 追加到 cleanup.log 并做简单体积上限（>5MB 滚动为 .old）
    log_file = zk_root / "logs" / "cleanup.log"
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        if log_file.exists() and log_file.stat().st_size > 5 * 1024 * 1024:
            log_file.replace(log_file.with_suffix(".log.old"))
        with log_file.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


if __name__ == "__main__":
    main()
