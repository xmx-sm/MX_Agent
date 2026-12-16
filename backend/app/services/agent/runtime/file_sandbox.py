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
    ) -> None:
        super().__init__(workdir=workdir)
        self._workdir = os.path.abspath(workdir)
        self._read_roots = [str(r) for r in read_roots if str(r).strip()]
        self._write_roots = [str(r) for r in write_roots if str(r).strip()]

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
            if target == base or target.startswith(base + os.sep):
                return True
        return False

    def _require(self, path: Any, kind: str) -> str:
        """校验路径并返回绝对路径；越界时抛 PathAccessDenied。"""
        full = self._full_path(path)
        if not self._allowed(full, kind):
            action = "写入" if kind == "write" else "读取"
            raise PathAccessDenied(
                f"路径不在授权目录内，禁止{action}：{path}"
            )
        return full

    # ── 读取类接口 ─────────────────────────────────────────────
    async def read_file(self, path: str) -> bytes:
        return await super().read_file(self._require(path, "read"))

    async def read_stream(self, path: str, chunk_size: int = _DEFAULT_CHUNK):
        full = self._require(path, "read")
        async for chunk in super().read_stream(full, chunk_size=chunk_size):
            yield chunk

    async def file_exists(self, path: str) -> bool:
        if not self._allowed(path, "read"):
            return False
        return await super().file_exists(self._full_path(path))

    async def is_dir(self, path: str) -> bool:
        if not self._allowed(path, "read"):
            return False
        return await super().is_dir(self._full_path(path))

    async def list_dir(self, path: str, *, recursive: bool = False) -> list[str]:
        return await super().list_dir(
            self._require(path, "read"), recursive=recursive
        )

    async def scandir(self, path: str):
        return await super().scandir(self._require(path, "read"))

    async def stat(self, path: str):
        if not self._allowed(path, "read"):
            return None
        return await super().stat(self._full_path(path))

    async def stat_mtime(self, path: str) -> float | None:
        if not self._allowed(path, "read"):
            return None
        return await super().stat_mtime(self._full_path(path))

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
            raise PathAccessDenied(f"工作目录不在授权目录内：{cwd}")
        base_args = [a for a in args if a.startswith("--base-dir=")]
        if base_args:
            base_dir = base_args[0].split("=", 1)[1]
            self._require(base_dir, "read")
        elif "--" in args:
            index = args.index("--")
            if index + 1 >= len(args):
                raise PathAccessDenied("命令缺少搜索路径")
            self._require(args[index + 1], "read")
        else:
            raise PathAccessDenied("不允许通过文件工具执行未授权命令")
        return await super().exec_shell(
            args, cwd=cwd or self._workdir, timeout=timeout
        )
