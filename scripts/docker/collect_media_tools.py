#!/usr/bin/env python3
"""把 ffmpeg / ffprobe / mediainfo 及其共享库收集到独立目录（容器多阶段构建用）。

从三个二进制出发递归解析 `ldd`，按运行时 loader 需要的 SONAME 把库复制到
`<out>/lib/<soname>`，二进制复制到 `<out>/bin/<tool>`；基础镜像已有的同版本库
不再复制（运行时走默认库路径）。构建阶段用 `LD_LIBRARY_PATH=<out>/lib` 跑一次
自检，确认 zscale / libplacebo 滤镜与三个工具可用。
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

TOOLS = ("ffmpeg", "ffprobe", "mediainfo")
_LDD_LINE = re.compile(r"^\s*(\S+)\s*=>\s*(\S+)")
_LDD_ABS = re.compile(r"^\s*(/\S+)")


class CollectError(RuntimeError):
    pass


def _run(
    args: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, cwd=cwd, env=env, check=False)


def _ldd(binary: Path) -> list[tuple[str, Path]]:
    """返回 (loader 需要的名字, 真实路径) 列表。不存在的依赖直接报错。"""
    proc = _run(["ldd", str(binary)])
    output = proc.stdout + proc.stderr
    if proc.returncode != 0 and not output.strip():
        raise CollectError(f"ldd 失败：{binary}")
    deps: list[tuple[str, Path]] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("linux-vdso"):
            continue
        match = _LDD_LINE.match(raw_line)
        if match:
            needed, target = match.group(1), match.group(2)
            if target == "not found":
                raise CollectError(f"{binary} 缺少依赖：{needed}")
            if target.startswith("/"):
                deps.append((needed, Path(target)))
            continue
        abs_match = _LDD_ABS.match(raw_line)
        if abs_match:
            target = abs_match.group(1)
            name = Path(target).name
            if name.startswith(("ld-musl", "ld-linux")):
                # 动态 loader 随基础镜像提供，不随工具目录复制
                continue
            deps.append((name, Path(target)))
    return deps


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_base_manifest(path: Path | None) -> dict[str, str]:
    if path is None:
        return {}
    manifest: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        digest, sep, file_path = line.partition("  ")
        if sep and digest and file_path:
            manifest[file_path.strip()] = digest.strip()
    return manifest


def collect(out_dir: Path, base_manifest: dict[str, str] | None = None) -> None:
    bin_dir = out_dir / "bin"
    lib_dir = out_dir / "lib"
    for sub in (bin_dir, lib_dir):
        if sub.exists():
            shutil.rmtree(sub)
        sub.mkdir(parents=True)

    manifest = base_manifest or {}
    copied_names: set[str] = set()
    real_to_name: dict[Path, str] = {}
    pending: list[Path] = []
    total_bytes = 0
    skipped_base_bytes = 0
    skipped_base_count = 0

    for tool in TOOLS:
        resolved = shutil.which(tool)
        if not resolved:
            raise CollectError(f"未找到工具：{tool}")
        source = Path(resolved).resolve()
        target = bin_dir / tool
        shutil.copy2(source, target)
        target.chmod(0o755)
        total_bytes += target.stat().st_size
        pending.append(source)

    visited_real: set[Path] = set()
    while pending:
        current = pending.pop()
        for needed, target_path in _ldd(current):
            real = target_path.resolve()
            if not real.is_file():
                raise CollectError(f"依赖不存在：{target_path}")
            if real in visited_real:
                continue
            visited_real.add(real)
            pending.append(real)
            expected_digest = manifest.get(str(real))
            if expected_digest is not None and _sha256(real) == expected_digest:
                # 基础镜像里已有同一文件（版本未变），运行时默认库路径即可找到
                skipped_base_count += 1
                skipped_base_bytes += real.stat().st_size
                continue
            if needed in copied_names:
                continue
            copied_names.add(needed)
            destination = lib_dir / needed
            existing_name = real_to_name.get(real)
            if existing_name is not None:
                destination.symlink_to(existing_name)
                continue
            real_to_name[real] = needed
            shutil.copy2(real, destination)
            destination.chmod(0o644)
            total_bytes += destination.stat().st_size

    print(
        f"collected {len(TOOLS)} binaries, {len(list(lib_dir.iterdir()))} libraries, "
        f"{total_bytes / 1024 / 1024:.1f} MiB -> {out_dir} "
        f"(base image reused {skipped_base_count} libs / "
        f"{skipped_base_bytes / 1024 / 1024:.1f} MiB)",
        flush=True,
    )

    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = str(lib_dir)
    filters = _run([str(bin_dir / "ffmpeg"), "-hide_banner", "-filters"], env=env)
    if filters.returncode != 0:
        raise CollectError(f"ffmpeg 自检失败：{filters.stderr[:300]}")
    for required in (" zscale ", "libplacebo"):
        if required not in filters.stdout:
            raise CollectError(f"ffmpeg 缺少必要滤镜：{required.strip()}")
    for tool in ("ffprobe", "mediainfo"):
        args = [str(bin_dir / tool)]
        args.append("--Version" if tool == "mediainfo" else "-version")
        proc = _run(args, env=env)
        if proc.returncode != 0:
            raise CollectError(f"{tool} 自检失败：{proc.stderr[:300]}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out_dir", type=Path, help="收集输出目录")
    parser.add_argument(
        "--base-manifest",
        type=Path,
        default=None,
        help="基础镜像 /lib /usr/lib 的 sha256sum 清单（相同文件不重复复制）",
    )
    args = parser.parse_args(argv)
    try:
        collect(args.out_dir, _load_base_manifest(args.base_manifest))
    except CollectError as exc:
        print(f"collect_media_tools: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
