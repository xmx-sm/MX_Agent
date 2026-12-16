"""Agent 本地文件工具沙箱后端。

AgentScope 的 LocalBackend 只负责本地读写，不限制绝对路径；若直接挂到
Read / Glob / Grep 上，模型可读取任意服务器文件或他人目录。本模块在
LocalBackend 之上按授权根做真实路径校验（防 .. 与符号链接逃逸）。
"""

from __future__ import annotations

import os
from typing import Any

from agentscope.tool import LocalBackend

_DEFAULT_CHUNK = 1024 * 1024


class PathAccessDenied(PermissionError):
    """路径不在 Agent 授权目录范围内。"""


def _real(path: Any) -> str:
    return os.path.realpath(os.path.abspath(os.fspath(path)))


class GuardedLocalBackend(LocalBackend):
    """限制读写目录的 LocalBackend 子类。"""

    def __init__(
        self,
        workdir: str,
        read_roots: list[str],
        write_roots: list[str],
        folders: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(workdir=workdir)
        self._workdir = os.path.abspath(workdir)
        self._read_roots = [str(r) for r in read_roots if str(r).strip()]
        self._write_roots = [str(r) for r in write_roots if str(r).strip()]
        self._folders = list(folders or [])

    def allowed_folders_text(self) -> str:
        """格式化当前可访问文件夹清单，供越权提示引导模型停止尝试。"""
        accessible = [
            item for item in self._folders
            if item.get("readable") or item.get("writable")
        ]
        if not accessible:
            return "无（当前没有可访问的文件夹，请停止尝试文件操作）"
        return "；".join(
            f"{item.get('label') or item.get('key')}"
            f"({item.get('access_label') or item.get('access')})：{item.get('path')}"
            for item in accessible
        )

    def denial_message(self, path: Any, kind: str) -> str:
        """构造明确的越权提示，包含可访问文件夹清单。"""
        action = "写入" if kind == "write" else "读取"
        return (
            f"越权：禁止{action}该文件夹或路径（{path}）。"
            f"当前可访问的文件夹：{self.allowed_folders_text()}。"
            "请只在以上可访问文件夹内操作，不要继续尝试其他目录。"
        )

    def _full_path(self, path: Any) -> str:
        """把相对路径按工作区解析成绝对路径字符串。"""
        if path is None or not str(path).strip():
            raise PathAccessDenied("缺少文件路径")
        raw = os.fspath(path)
        if not os.path.isabs(raw):
            raw = os.path.join(self._workdir, raw)
        return os.path.abspath(raw)

    def _allowed(self, path: Any, kind: str) -> bool:
        """判断路径真实位置是否在授权根内。"""
        try:
            full = self._full_path(path)
        except (PathAccessDenied, OSError, TypeError, ValueError):
            return False
        target = _real(full)
        roots = self._write_roots if kind == "write" else self._read_roots
        for root in roots:
            try:
                base = _real(root)
            except OSError:
                continue
            prefix = base if base.endswith(os.sep) else base + os.sep
            if target == base or target.startswith(prefix):
                return True
        return False

    def _require(self, path: Any, kind: str) -> str:
        """校验路径并返回绝对路径；越界时抛带可访问清单的 PathAccessDenied。"""
        try:
            full = self._full_path(path)
        except PathAccessDenied:
            raise PathAccessDenied(self.denial_message(path, kind)) from None
        if not self._allowed(full, kind):
            raise PathAccessDenied(self.denial_message(path, kind))
        return full

    # ── 读取类接口 ─────────────────────────────────────────────
    async def read_file(self, path: str) -> bytes:
        return await super().read_file(self._require(path, "read"))

    async def read_stream(self, path: str, chunk_size: int = _DEFAULT_CHUNK):
        full = self._require(path, "read")
        async for chunk in super().read_stream(full, chunk_size=chunk_size):
            yield chunk

    async def file_exists(self, path: str) -> bool:
        full = self._require(path, "read")
        return await super().file_exists(full)

    async def is_dir(self, path: str) -> bool:
        full = self._require(path, "read")
        return await super().is_dir(full)

    async def list_dir(self, path: str, *, recursive: bool = False) -> list[str]:
        return await super().list_dir(
            self._require(path, "read"), recursive=recursive
        )

    async def scandir(self, path: str):
        return await super().scandir(self._require(path, "read"))

    async def stat(self, path: str):
        full = self._require(path, "read")
        return await super().stat(full)

    async def stat_mtime(self, path: str) -> float | None:
        full = self._require(path, "read")
        return await super().stat_mtime(full)

    # ── 写入类接口 ─────────────────────────────────────────────
    async def write_file(self, path: str, data: bytes) -> None:
        await super().write_file(self._require(path, "write"), data)

    async def write_stream(self, path: str, stream) -> None:
        await super().write_stream(self._require(path, "write"), stream)

    async def delete_path(self, path: str) -> None:
        await super().delete_path(self._require(path, "write"))

    # ── 命令执行（仅允许 Glob / Grep 的内部实现）────────────────
    async def exec_shell(
        self,
        command: list[str],
        *,
        cwd: str | None = None,
        timeout: float | None = None,
    ):
        """仅放行 Glob / Grep 发起的受限子进程，并校验其搜索根目录。"""
        args = [str(item) for item in command]
        if cwd is not None and not self._allowed(cwd, "read"):
            raise PathAccessDenied(self.denial_message(cwd, "read"))
        base_args = [a for a in args if a.startswith("--base-dir=")]
        if base_args:
            base_dir = base_args[0].split("=", 1)[1]
            self._require(base_dir, "read")
        elif "--" in args:
            index = args.index("--")
            if index + 1 >= len(args):
                raise PathAccessDenied(self.denial_message("<missing>", "read"))
            self._require(args[index + 1], "read")
        else:
            raise PathAccessDenied(
                "越权：不允许通过文件工具执行未授权命令。"
                f"当前可访问的文件夹：{self.allowed_folders_text()}。"
                "请只在以上可访问文件夹内操作，不要继续尝试其他目录。"
            )
        return await super().exec_shell(
            args, cwd=cwd or self._workdir, timeout=timeout
        )
