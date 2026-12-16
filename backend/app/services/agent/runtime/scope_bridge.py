"""scope 框架路径桥接。"""

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[5]
SCOPE_DIR = ROOT / "scope"
WORKSPACE_ROOT = ROOT / "backend" / "uploads" / "agents"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCOPE_DIR) not in sys.path:
    sys.path.insert(0, str(SCOPE_DIR))


def tenant_root(tenant_id: str | None) -> Path:
    """公司文件根（硬边界）。平台超管无租户时落 platform。"""
    return WORKSPACE_ROOT / f"tenant_{tenant_id or 'platform'}"


def user_root(tenant_id: str | None, user_id: str) -> Path:
    return tenant_root(tenant_id) / f"user_{user_id}"


def company_dir(tenant_id: str | None) -> Path:
    """公司共享文件目录。"""
    return tenant_root(tenant_id) / "company"


def dept_dir(tenant_id: str | None, department_id: str) -> Path:
    """部门共享文件目录。"""
    return tenant_root(tenant_id) / f"dept_{department_id}"


def system_dir(tenant_id: str | None) -> Path:
    """租户内系统共享文件目录（由超管/公司管理员维护）。"""
    return tenant_root(tenant_id) / "system"


def user_workspace(params: dict) -> str:
    """确保并返回用户工作目录。参数：user_id / tenant_id。"""
    path = user_root(params.get("tenant_id"), params["user_id"]) / "workspace"
    path.mkdir(parents=True, exist_ok=True)
    return str(path)


def roundtable_workspace(params: dict) -> str:
    """圆桌单独工作区路径：tenant_{tid}/user_{id}/{圆桌名}（不自动创建）。

    参数：user_id / tenant_id / name。返回绝对路径字符串；名字做安全字符清洗防越权。
    """
    name = re.sub(r"[^0-9A-Za-z一-鿿._-]+", "_", str(params.get("name") or "")).strip("._-")[:60]
    if not name or name in (".", ".."):
        name = "roundtable"
    return str(user_root(params.get("tenant_id"), params["user_id"]) / name)


def _merge_tree(src: Path, dst: Path) -> None:
    """递归合并目录：目标缺失则移动，目标已存在则合并，冲突文件保留副本避免覆盖。"""
    import shutil

    dst.mkdir(parents=True, exist_ok=True)
    for item in list(src.iterdir()):
        target = dst / item.name
        if item.is_dir():
            if target.exists() and not target.is_dir():
                alt = dst / f"{item.name}.legacy"
                index = 1
                while alt.exists():
                    index += 1
                    alt = dst / f"{item.name}.legacy{index}"
                target = alt
            _merge_tree(item, target)
            try:
                item.rmdir()
            except OSError:
                pass
        else:
            if not target.exists():
                shutil.move(str(item), str(target))
            elif target.is_file() and target.stat().st_size == item.stat().st_size:
                item.unlink(missing_ok=True)
            else:
                alt = target.with_name(f"{target.name}.legacy")
                index = 1
                while alt.exists():
                    index += 1
                    alt = target.with_name(f"{target.name}.legacy{index}")
                shutil.move(str(item), str(alt))


def migrate_user_dirs(user_tenant: dict[str, str | None]) -> int:
    """把存量根目录 user_{id} 合并迁入 tenant_{tid}/user_{id}；无公司账号归 tenant_platform。

    可重复执行：每次启动扫描根目录残留（旧模块后续写入），按目录递归合并，不覆盖已有目标文件。
    """
    WORKSPACE_ROOT.mkdir(parents=True, exist_ok=True)
    moved = 0
    for entry in sorted(WORKSPACE_ROOT.glob("user_*")):
        if not entry.is_dir():
            continue
        uid = entry.name[len("user_"):]
        tid = user_tenant.get(uid)
        target = user_root(tid, uid)
        if target.resolve() == entry.resolve():
            continue
        try:
            _merge_tree(entry, target)
            try:
                entry.rmdir()
            except OSError:
                pass
            moved += 1
        except OSError:
            pass
    return moved
