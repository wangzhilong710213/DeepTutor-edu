"""一次性/按需清理无主班级 KB（目录 + kb_config 条目）。

孤儿判定：knowledge_bases 根下 ``kb_*`` 前缀的目录/条目，其 kb_id 不在
``Class`` 表任何一行的 kb_id 集合中（即班级已被删除、或从未真正建班，
但 KB 残留）。

背景：08-14/08-17 时代的建班/删班曾留下 5 个这样的孤儿（级联删除代码
08-19 才随教育扩展移植）。后续若再出现，可重复执行本脚本。

用法::

    python scripts/cleanup_orphan_class_kbs.py --dry-run   # 只列出
    python scripts/cleanup_orphan_class_kbs.py             # 直接删除

幂等：二跑孤儿列表为空。live 集在扫描前一次性取自 Class 表，杜绝
边扫边删的竞态窗口。
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser(description="清理无主班级 KB（目录 + kb_config 条目）")
    ap.add_argument("--dry-run", action="store_true", help="只列出将清理项，不删除")
    args = ap.parse_args()

    from deeptutor.edu.db import EduDB
    from deeptutor.knowledge.manager import KnowledgeBaseManager
    from deeptutor.multi_user import paths as mu_paths

    # 1) live 集：Class 表全部 kb_id（扫描前一次性取，防竞态）
    edu_db = EduDB()
    live = {
        record.kb_id
        for class_id in edu_db.list_class_ids()
        if (record := edu_db.get_class(class_id)) is not None
    }
    print(f"live class kb_ids: {sorted(live)}")

    # 2) 候选根：admin 根 + 每个用户工作区
    roots: list[Path] = [mu_paths.ADMIN_WORKSPACE_ROOT / "knowledge_bases"]
    if mu_paths.USERS_ROOT.is_dir():
        roots += [
            d / "knowledge_bases"
            for d in sorted(mu_paths.USERS_ROOT.iterdir())
            if d.is_dir()
        ]

    orphans: list[tuple[Path, str]] = []
    skipped = 0
    for kb_root in roots:
        if not kb_root.is_dir():
            continue
        mgr = KnowledgeBaseManager(base_dir=str(kb_root))
        names = {str(n) for n in mgr.config.get("knowledge_bases", {})} | {
            p.name for p in kb_root.glob("kb_*") if p.is_dir()
        }
        for name in sorted(names):
            if name in live or not name.startswith("kb_"):
                skipped += 1  # live 班级或非班级 KB，不动
                continue
            orphans.append((kb_root, name))

    print(f"orphans: {len(orphans)}, skipped(live/非kb_): {skipped}")
    if not orphans:
        return 0

    for kb_root, name in orphans:
        print(f"{'[DRY-RUN] ' if args.dry_run else ''}orphan: {kb_root / name}")
        if args.dry_run:
            continue
        # 3) 直接删除目录（用户确认：不留备份，可回滚性由 git 外的
        #    data/ 定期备份承担；目录仅为空壳或历史测试残留）
        src = kb_root / name
        if src.is_dir():
            shutil.rmtree(src, ignore_errors=True)
        # 4) 幂等清 kb_config 条目（目录已删 → 走 "missing on disk" 分支）
        try:
            KnowledgeBaseManager(base_dir=str(kb_root)).delete_knowledge_base(
                name, confirm=True
            )
        except ValueError:
            pass  # 条目也不存在

    print("done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
