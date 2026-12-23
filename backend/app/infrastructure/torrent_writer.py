"""纯 Python 的 BitTorrent 种子生成与改写。

支持 v1 / v2 / hybrid；只处理字节与哈希，不做任何路径外写入。
改写 `info.source` 或 `announce` 时不再重算 pieces（A 路上传用）。
"""

from __future__ import annotations

import contextlib
import hashlib
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BLOCK_SIZE = 16384
_KIB = 1024
_MIB = 1024 * 1024
_GIB = 1024 * 1024 * 1024
_READ_CHUNK = 8 * _MIB
_LARGE_FILE_HINT_BYTES = 64 * _MIB


class TorrentWriteError(RuntimeError):
    def __init__(self, message: str, *, code: str = "TORRENT_BUILD_IO_ERROR") -> None:
        super().__init__(message)
        self.code = code


def bencode(value: object) -> bytes:
    if isinstance(value, bool):
        raise TorrentWriteError("bencode 不支持布尔值")
    if isinstance(value, int):
        return f"i{value}e".encode("ascii")
    if isinstance(value, bytes):
        return str(len(value)).encode("ascii") + b":" + value
    if isinstance(value, str):
        raw = value.encode("utf-8")
        return str(len(raw)).encode("ascii") + b":" + raw
    if isinstance(value, list | tuple):
        return b"l" + b"".join(bencode(item) for item in value) + b"e"
    if isinstance(value, dict):
        items: list[tuple[bytes, object]] = []
        for key, item in value.items():
            raw_key = key.encode("utf-8") if isinstance(key, str) else key
            if not isinstance(raw_key, bytes):
                raise TorrentWriteError("bencode 字典键必须是 bytes 或 str")
            items.append((raw_key, item))
        items.sort(key=lambda pair: pair[0])
        return b"d" + b"".join(bencode(k) + bencode(v) for k, v in items) + b"e"
    raise TorrentWriteError(f"bencode 不支持的类型：{type(value).__name__}")


def bdecode(data: bytes, *, max_depth: int = 64) -> object:
    value, offset = _decode_at(data, 0, 0, max_depth)
    if offset != len(data):
        raise TorrentWriteError("bencode 末尾存在多余数据")
    return value


def _decode_at(data: bytes, offset: int, depth: int, max_depth: int) -> tuple[object, int]:
    if depth > max_depth:
        raise TorrentWriteError("bencode 嵌套过深")
    if offset >= len(data):
        raise TorrentWriteError("bencode 数据不完整")
    marker = data[offset : offset + 1]
    if marker == b"i":
        end = data.find(b"e", offset + 1)
        if end < 0:
            raise TorrentWriteError("bencode 整数未闭合")
        raw = data[offset + 1 : end]
        if not raw or raw in (b"-0", b""):
            raise TorrentWriteError("bencode 整数格式非法")
        try:
            return int(raw), end + 1
        except ValueError as exc:
            raise TorrentWriteError("bencode 整数格式非法") from exc
    if marker == b"l":
        cursor = offset + 1
        items: list[object] = []
        while cursor < len(data) and data[cursor : cursor + 1] != b"e":
            item, cursor = _decode_at(data, cursor, depth + 1, max_depth)
            items.append(item)
        if cursor >= len(data):
            raise TorrentWriteError("bencode 列表未闭合")
        return items, cursor + 1
    if marker == b"d":
        cursor = offset + 1
        result: dict[bytes, object] = {}
        while cursor < len(data) and data[cursor : cursor + 1] != b"e":
            key, cursor = _decode_at(data, cursor, depth + 1, max_depth)
            if not isinstance(key, bytes):
                raise TorrentWriteError("bencode 字典键非 bytes")
            value, cursor = _decode_at(data, cursor, depth + 1, max_depth)
            result[key] = value
        if cursor >= len(data):
            raise TorrentWriteError("bencode 字典未闭合")
        return result, cursor + 1
    colon = data.find(b":", offset)
    if colon < 0 or colon - offset > 12:
        raise TorrentWriteError("bencode 字节串长度非法")
    try:
        length = int(data[offset:colon])
    except ValueError as exc:
        raise TorrentWriteError("bencode 字节串长度非法") from exc
    if length < 0:
        raise TorrentWriteError("bencode 字节串长度非法")
    start = colon + 1
    end = start + length
    if end > len(data):
        raise TorrentWriteError("bencode 字节串越界")
    return data[start:end], end


def _merkle_root(hashes: list[bytes]) -> bytes:
    if not hashes:
        return b"\x00" * 32
    target = 1
    while target < len(hashes):
        target <<= 1
    level = list(hashes) + [b"\x00" * 32] * (target - len(hashes))
    while len(level) > 1:
        level = [
            hashlib.sha256(level[index] + level[index + 1]).digest()
            for index in range(0, len(level), 2)
        ]
    return level[0]


def default_piece_length(total_bytes: int) -> int:
    if total_bytes <= 32 * _MIB:
        return 16 * _KIB
    if total_bytes <= 256 * _MIB:
        return 64 * _KIB
    if total_bytes <= _GIB:
        return 256 * _KIB
    if total_bytes <= 8 * _GIB:
        return _MIB
    if total_bytes <= 32 * _GIB:
        return 4 * _MIB
    return 8 * _MIB


def info_hashes(torrent_bytes: bytes) -> tuple[str | None, str | None]:
    decoded = bdecode(torrent_bytes)
    if not isinstance(decoded, dict):
        raise TorrentWriteError("种子不是字典结构")
    info = decoded.get(b"info")
    if not isinstance(info, dict):
        raise TorrentWriteError("种子缺少 info 字典")
    encoded = bencode(info)
    has_v1 = b"pieces" in info
    v1: str | None = hashlib.sha1(encoded).hexdigest() if has_v1 else None
    v2: str | None = hashlib.sha256(encoded).hexdigest() if info.get(b"meta version") == 2 else None
    return v1, v2


@dataclass(frozen=True, slots=True)
class TorrentSummary:
    name: str
    files: tuple[tuple[str, int], ...]
    total_bytes: int
    infohash_v1: str | None
    infohash_v2: str | None
    announce: str | None


def summarize_torrent(torrent_bytes: bytes) -> TorrentSummary:
    decoded = bdecode(torrent_bytes)
    if not isinstance(decoded, dict):
        raise TorrentWriteError("种子不是字典结构")
    info = decoded.get(b"info")
    if not isinstance(info, dict):
        raise TorrentWriteError("种子缺少 info 字典")
    raw_name = info.get(b"name")
    if not isinstance(raw_name, bytes):
        raise TorrentWriteError("种子缺少 name")
    name = raw_name.decode("utf-8", errors="replace")
    files: list[tuple[str, int]] = []
    raw_files = info.get(b"files")
    if isinstance(raw_files, list):
        for entry in raw_files:
            if not isinstance(entry, dict):
                continue
            length = entry.get(b"length")
            raw_path = entry.get(b"path")
            if not isinstance(length, int) or not isinstance(raw_path, list):
                continue
            if entry.get(b"attr") == b"p":
                continue
            parts = [
                segment.decode("utf-8", errors="replace")
                for segment in raw_path
                if isinstance(segment, bytes)
            ]
            files.append(("/".join(parts), length))
    elif isinstance(info.get(b"file tree"), dict):
        files.extend(_walk_file_tree(info[b"file tree"], ()))
    else:
        length = info.get(b"length")
        if isinstance(length, int):
            files.append((name, length))
    total = sum(length for _, length in files)
    v1, v2 = info_hashes(torrent_bytes)
    raw_announce = decoded.get(b"announce")
    announce = (
        raw_announce.decode("utf-8", errors="replace") if isinstance(raw_announce, bytes) else None
    )
    return TorrentSummary(name, tuple(files), total, v1, v2, announce)


def _walk_file_tree(node: object, prefix: tuple[str, ...]) -> list[tuple[str, int]]:
    if not isinstance(node, dict):
        return []
    found: list[tuple[str, int]] = []
    for raw_key, child in node.items():
        if not isinstance(raw_key, bytes) or not isinstance(child, dict):
            continue
        name = raw_key.decode("utf-8", errors="replace")
        leaf = child.get(b"")
        if isinstance(leaf, dict):
            length = leaf.get(b"length")
            if isinstance(length, int):
                path = "/".join(prefix + (name,))
                if length > 0:
                    found.append((path, length))
            continue
        found.extend(_walk_file_tree(child, prefix + (name,)))
    return found


def rewrite_torrent_bytes(
    torrent_bytes: bytes,
    *,
    announce: str | None = None,
    info_source: str | None = None,
) -> bytes:
    """只改 announce（可清 announce-list）与 info.source，不重算 piece。"""
    decoded = bdecode(torrent_bytes)
    if not isinstance(decoded, dict):
        raise TorrentWriteError("种子不是字典结构")
    info = decoded.get(b"info")
    if not isinstance(info, dict):
        raise TorrentWriteError("种子缺少 info 字典")
    if announce is None and info_source is None:
        return torrent_bytes
    new_info = dict(info)
    if info_source is not None:
        new_info[b"source"] = info_source.encode("utf-8")
    new_top = dict(decoded)
    new_top[b"info"] = new_info
    if announce is not None:
        new_top[b"announce"] = announce.encode("utf-8")
        new_top.pop(b"announce-list", None)
    return bencode(new_top)


@dataclass(frozen=True, slots=True)
class TorrentBuildResult:
    torrent_bytes: bytes
    infohash_v1: str | None
    infohash_v2: str | None
    piece_length: int
    piece_count: int
    total_bytes: int
    file_count: int


ProgressCallback = Callable[[int, int], None]
CheckpointCallback = Callable[[dict[str, Any]], None]


def _checkpoint_bytes(value: bytes) -> str:
    return f"b:{value.hex()}"


def _checkpoint_encode(value: object) -> object:
    if isinstance(value, bytes):
        return {"__bytes__": value.hex()}
    if isinstance(value, dict):
        return {
            (_checkpoint_bytes(key) if isinstance(key, bytes) else str(key)): _checkpoint_encode(
                item
            )
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [_checkpoint_encode(item) for item in value]
    return value


def _checkpoint_decode(value: object) -> object:
    if isinstance(value, dict):
        if set(value) == {"__bytes__"} and isinstance(value["__bytes__"], str):
            return bytes.fromhex(value["__bytes__"])
        decoded: dict[object, object] = {}
        for key, item in value.items():
            name = str(key)
            real_key = bytes.fromhex(name[2:]) if name.startswith("b:") else name
            decoded[real_key] = _checkpoint_decode(item)
        return decoded
    if isinstance(value, list):
        return [_checkpoint_decode(item) for item in value]
    return value


def _checkpoint_v1_files(files: list[dict[bytes, object]]) -> list[dict[str, object]]:
    encoded: list[dict[str, object]] = []
    for entry in files:
        length = entry.get(b"length")
        raw_path = entry.get(b"path")
        attr = entry.get(b"attr")
        encoded.append(
            {
                "length": int(length) if isinstance(length, int) else 0,
                "path": [
                    part.decode("utf-8", errors="replace")
                    for part in raw_path
                    if isinstance(part, bytes)
                ]
                if isinstance(raw_path, list)
                else [],
                "attr": attr.decode("ascii") if isinstance(attr, bytes) else "",
            }
        )
    return encoded


def _restore_v1_files(encoded: object) -> list[dict[bytes, object]]:
    if not isinstance(encoded, list):
        return []
    restored: list[dict[bytes, object]] = []
    for entry in encoded:
        if not isinstance(entry, dict):
            continue
        length = entry.get("length")
        path = entry.get("path")
        attr = entry.get("attr")
        restored.append(
            {
                b"length": int(length) if isinstance(length, int) else 0,
                b"path": [str(part).encode("utf-8") for part in path]
                if isinstance(path, list)
                else [],
                **({b"attr": b"p"} if attr == "p" else {}),
            }
        )
    return restored


def build_torrent(
    root: Path,
    relative_files: Sequence[str],
    *,
    fmt: str = "v1",
    source: str | None = None,
    announce: str | None = None,
    piece_length: int | None = None,
    private: bool = True,
    progress: ProgressCallback | None = None,
    checkpoint: dict[str, Any] | None = None,
    checkpoint_callback: CheckpointCallback | None = None,
) -> TorrentBuildResult:
    """按目录/文件清单生成 v1、v2 或 hybrid 种子。"""
    normalized_format = fmt.strip().lower()
    if normalized_format not in {"v1", "v2", "hybrid"}:
        raise TorrentWriteError(f"不支持的种子格式：{fmt}")
    if not relative_files:
        raise TorrentWriteError("文件清单为空")
    root = root.resolve()
    if not root.is_dir():
        raise TorrentWriteError("种子根目录不存在")
    entries: list[tuple[str, Path, int]] = []
    for raw_relative in sorted(dict.fromkeys(relative_files)):
        relative = raw_relative.replace("\\", "/").strip("/")
        if not relative or ".." in relative.split("/"):
            raise TorrentWriteError(f"非法相对路径：{raw_relative}")
        path = (root / relative).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise TorrentWriteError(f"文件不存在或越界：{raw_relative}")
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise TorrentWriteError(
                f"无法读取文件状态：{raw_relative}（{exc}）", code="TORRENT_BUILD_IO_ERROR"
            ) from exc
        entries.append((relative, path, size))
    total_real = sum(size for _, _, size in entries)
    if total_real < 0:
        raise TorrentWriteError("文件大小非法")
    piece_len = piece_length or default_piece_length(total_real)
    if piece_len < 16 * _KIB or piece_len % BLOCK_SIZE != 0:
        raise TorrentWriteError("piece length 必须是不小于 16KiB 的 16KiB 倍数")
    multi_file = not (len(entries) == 1 and entries[0][0] == root.name)
    name = root.name
    want_v1 = normalized_format in {"v1", "hybrid"}
    want_v2 = normalized_format in {"v2", "hybrid"}
    blocks_per_piece = piece_len // BLOCK_SIZE
    signature = {
        "root": str(root),
        "files": [relative for relative, _, _ in entries],
        "sizes": [size for _, _, size in entries],
        "fmt": normalized_format,
        "piece_length": piece_len,
        "source": source,
        "private": private,
    }

    v1_buffer = bytearray()
    v1_pieces: list[bytes] = []
    v1_files: list[dict[bytes, object]] = []
    v2_tree: dict[bytes, object] = {}
    piece_layers: dict[bytes, bytes] = {}
    single_file_root: bytes | None = None
    completed_files = 0
    processed = 0
    if isinstance(checkpoint, dict) and checkpoint.get("signature") == signature:
        state = checkpoint.get("state")
        if isinstance(state, dict):
            completed_files = max(0, int(state.get("completed_files", 0)))
            completed_files = min(completed_files, len(entries))
            processed = sum(size for _, _, size in entries[:completed_files])
            raw_pieces = state.get("v1_pieces")
            if isinstance(raw_pieces, list):
                v1_pieces = [bytes.fromhex(str(item)) for item in raw_pieces]
            raw_buffer = state.get("v1_buffer")
            if isinstance(raw_buffer, str):
                v1_buffer = bytearray(bytes.fromhex(raw_buffer))
            v1_files = _restore_v1_files(state.get("v1_files"))
            raw_tree = state.get("v2_tree")
            if isinstance(raw_tree, dict):
                decoded_tree = _checkpoint_decode(raw_tree)
                if isinstance(decoded_tree, dict):
                    v2_tree = decoded_tree
            raw_layers = state.get("piece_layers")
            if isinstance(raw_layers, dict):
                for raw_root, raw_layer in raw_layers.items():
                    if isinstance(raw_root, str) and isinstance(raw_layer, str):
                        piece_layers[
                            bytes.fromhex(raw_root[2:] if raw_root.startswith("b:") else raw_root)
                        ] = bytes.fromhex(raw_layer)
            raw_single = state.get("single_file_root")
            if isinstance(raw_single, str):
                single_file_root = bytes.fromhex(
                    raw_single[2:] if raw_single.startswith("b:") else raw_single
                )

    def write_checkpoint() -> None:
        if checkpoint_callback is None:
            return
        checkpoint_callback(
            {
                "signature": signature,
                "state": {
                    "completed_files": completed_files,
                    "v1_pieces": [item.hex() for item in v1_pieces],
                    "v1_buffer": bytes(v1_buffer).hex(),
                    "v1_files": _checkpoint_v1_files(v1_files),
                    "v2_tree": _checkpoint_encode(v2_tree),
                    "piece_layers": {
                        _checkpoint_bytes(root): layer.hex() for root, layer in piece_layers.items()
                    },
                    "single_file_root": _checkpoint_bytes(single_file_root)
                    if single_file_root is not None
                    else None,
                },
            }
        )

    def flush_v1(force: bool = False) -> None:
        while len(v1_buffer) >= piece_len or (force and v1_buffer):
            chunk = bytes(v1_buffer[:piece_len])
            del v1_buffer[:piece_len]
            v1_pieces.append(hashlib.sha1(chunk).digest())

    def feed_v1(chunk: bytes) -> None:
        v1_buffer.extend(chunk)
        flush_v1()

    for file_index in range(completed_files, len(entries)):
        relative, path, size = entries[file_index]
        parts = relative.split("/")
        file_blocks: list[bytes] = []
        piece_blocks: list[bytes] = []
        layer_hashes = bytearray()
        bytes_written = 0
        remaining = size
        try:
            with path.open("rb") as handle:
                if size >= _LARGE_FILE_HINT_BYTES and hasattr(os, "posix_fadvise"):
                    with contextlib.suppress(OSError):
                        os.posix_fadvise(handle.fileno(), 0, 0, os.POSIX_FADV_SEQUENTIAL)
                while remaining > 0:
                    chunk = handle.read(min(_READ_CHUNK, remaining))
                    if not chunk:
                        raise TorrentWriteError(
                            f"文件在读取期间被截断：{relative}",
                            code="TORRENT_BUILD_SOURCE_CHANGED",
                        )
                    remaining -= len(chunk)
                    bytes_written += len(chunk)
                    processed += len(chunk)
                    if want_v1:
                        feed_v1(chunk)
                    if want_v2:
                        view = memoryview(chunk)
                        for offset in range(0, len(chunk), BLOCK_SIZE):
                            block = bytes(view[offset : offset + BLOCK_SIZE])
                            digest = hashlib.sha256(block).digest()
                            file_blocks.append(digest)
                            piece_blocks.append(digest)
                            if len(piece_blocks) == blocks_per_piece:
                                layer_hashes.extend(_merkle_root(piece_blocks))
                                piece_blocks.clear()
                    if progress is not None:
                        progress(processed, total_real)
        except TorrentWriteError:
            raise
        except OSError as exc:
            raise TorrentWriteError(
                f"读取文件失败：{relative}（{exc}）", code="TORRENT_BUILD_IO_ERROR"
            ) from exc
        if bytes_written != size:
            raise TorrentWriteError(
                f"文件大小与扫描时不一致：{relative}", code="TORRENT_BUILD_SOURCE_CHANGED"
            )
        completed_files = file_index + 1
        if want_v2:
            if piece_blocks:
                layer_hashes.extend(_merkle_root(piece_blocks))
                piece_blocks.clear()
            file_root = _merkle_root(file_blocks)
            leaf: dict[bytes, object] = {b"length": size}
            if file_blocks:
                leaf[b"pieces root"] = file_root
            if size > piece_len:
                piece_layers[file_root] = bytes(layer_hashes)
            if len(entries) == 1 and not multi_file:
                single_file_root = file_root
            else:
                node: dict[bytes, object] = {}
                cursor = node
                for directory in parts[:-1]:
                    child = cursor.get(directory.encode("utf-8"))
                    if not isinstance(child, dict):
                        child = {}
                        cursor[directory.encode("utf-8")] = child
                    cursor = child
                cursor[parts[-1].encode("utf-8")] = {b"": leaf}
                for key, value in node.items():
                    existing = v2_tree.setdefault(key, {})
                    if isinstance(existing, dict) and isinstance(value, dict):
                        _deep_merge(existing, value)
        if want_v1:
            v1_files.append(
                {
                    b"length": size,
                    b"path": [part.encode("utf-8") for part in parts],
                }
            )
            if normalized_format == "hybrid" and len(entries) > 1 and file_index < len(entries) - 1:
                pad_length = (piece_len - (size % piece_len)) % piece_len
                if pad_length:
                    v1_files.append(
                        {
                            b"length": pad_length,
                            b"path": [b".pad", str(pad_length).encode("ascii")],
                            b"attr": b"p",
                        }
                    )
                    if want_v1:
                        v1_buffer.extend(b"\x00" * pad_length)
                        flush_v1()
        write_checkpoint()

    if want_v1:
        flush_v1(force=True)
        if len(v1_buffer) > 0:  # pragma: no cover - force 已处理全部
            raise TorrentWriteError("pieces 缓冲未清空")

    info: dict[bytes, object] = {
        b"name": name.encode("utf-8"),
        b"piece length": piece_len,
    }
    if private:
        info[b"private"] = 1
    if source is not None and source.strip():
        info[b"source"] = source.strip().encode("utf-8")

    if want_v1 and want_v2:
        if multi_file:
            info[b"files"] = v1_files
            info[b"meta version"] = 2
            info[b"file tree"] = v2_tree
            info[b"pieces"] = b"".join(v1_pieces)
        else:
            only_size = entries[0][2]
            info[b"length"] = only_size
            info[b"meta version"] = 2
            info[b"pieces"] = b"".join(v1_pieces)
            if single_file_root is not None:
                info[b"pieces root"] = single_file_root
    elif want_v1:
        if multi_file:
            info[b"files"] = v1_files
        else:
            info[b"length"] = entries[0][2]
        info[b"pieces"] = b"".join(v1_pieces)
    else:
        info[b"meta version"] = 2
        if multi_file:
            info[b"file tree"] = v2_tree
        else:
            info[b"length"] = entries[0][2]
            if single_file_root is not None:
                info[b"pieces root"] = single_file_root

    top: dict[bytes, object] = {b"info": info}
    if announce:
        top[b"announce"] = announce.encode("utf-8")
    if want_v2 and piece_layers:
        piece_layers = dict(sorted(piece_layers.items(), key=lambda pair: pair[0]))
        top[b"piece layers"] = piece_layers
    payload = bencode(top)
    v1, v2 = info_hashes(payload)
    return TorrentBuildResult(
        torrent_bytes=payload,
        infohash_v1=v1,
        infohash_v2=v2,
        piece_length=piece_len,
        piece_count=len(v1_pieces) if want_v1 else len([key for key in piece_layers.values()]),
        total_bytes=total_real,
        file_count=len(entries),
    )


def _deep_merge(target: dict[bytes, object], source: dict[bytes, object]) -> None:
    for key, value in source.items():
        existing = target.get(key)
        if isinstance(existing, dict) and isinstance(value, dict):
            _deep_merge(existing, value)
        else:
            target[key] = value
