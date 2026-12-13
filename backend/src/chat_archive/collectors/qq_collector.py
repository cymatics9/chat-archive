"""Read-only standalone QQNT collector (SQLCipher memory key + WAL + 40800 Protobuf).

Strictly read-only with respect to official QQ.exe and Tencent Files:
- Zero DLL injection, zero QQ binary patching, zero writes to Tencent Files.
- Uses OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION) + SQLCipher
  codec_ctx salt-pointer walk to derive AES-256-CBC keys in memory only.
- Decrypts snapshot copies + committed WAL frames into chat-archive's private
  collector cache under <data_dir>/collectors/qq/<uin>/.
"""

from __future__ import annotations

import bisect
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import shutil
import sqlite3
import struct
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from xml.etree import ElementTree

import psutil
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from chat_archive.db import sha256_text
from chat_archive.message_text import QQ_SYSTEM_NOTICE, is_qq_notice_display_text
from chat_archive.models import (
    MsgType,
    NormalizedAccount,
    NormalizedConversation,
    NormalizedMediaRef,
    NormalizedMember,
    NormalizedMessage,
    NormalizedPackage,
)

_PROCESS_VM_READ = 0x0010
_PROCESS_QUERY_INFORMATION = 0x0400
_MEM_COMMIT = 0x1000
_MEM_PRIVATE = 0x20000
_PAGE_READWRITE = 0x04
_PAGE_EXECUTE_READWRITE = 0x40
_MAX_SCAN_REGION = 128 * 1024 * 1024
_DECRYPT_CHUNK_PAGES = 1024  # 4 MB per buffered read/write
_REQUIRED_QQ_DBS = {"nt_msg.db"}
_SQLITE_LOCK_BYTE_PAGE = (0x40000000 // 4096) + 1  # 262145 (1-based)
_QQ_LOCK_BYTE_PAGE = _SQLITE_LOCK_BYTE_PAGE - 1  # 262144 (shifted by 1024-byte QQNT header)
_QQNT_HEADER_SIZE = 1024
_SQLITE_PAGE_SIZE = 4096
_WAL_MAGIC_LE = 0x377F0682
_WAL_MAGIC_BE = 0x377F0683

_MD5_HEX_RE = re.compile(r"([0-9a-fA-F]{32})")


class QQCollectorError(RuntimeError):
    """Raised when the standalone QQNT collector cannot connect or extract."""


class _MemoryBasicInformation(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p),
        ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", wt.DWORD),
        ("PartitionId", wt.WORD),
        ("RegionSize", ctypes.c_size_t),
        ("State", wt.DWORD),
        ("Protect", wt.DWORD),
        ("Type", wt.DWORD),
    ]


def _get_qq_version_from_exe(exe_path: Path | None) -> str | None:
    if not exe_path:
        return None
    cfg = exe_path.parent / "versions" / "config.json"
    if cfg.is_file():
        try:
            data = json.loads(cfg.read_text(encoding="utf-8", errors="ignore"))
            if data.get("curVersion"):
                return str(data["curVersion"])
        except Exception:
            pass
    try:
        from win32api import GetFileVersionInfo  # type: ignore

        info = GetFileVersionInfo(str(exe_path), "\\")
        ms = info["FileVersionMS"]
        ls = info["FileVersionLS"]
        return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
    except Exception:
        return None


def _mask_uid(uid: str) -> str:
    s = str(uid or "").strip()
    if len(s) <= 4:
        return "***"
    return f"{s[:2]}***{s[-2:]} (len={len(s)})"


def detect_qq_runtime() -> dict[str, Any]:
    """Locate live QQ.exe process and active nt_msg.db directory without mutating anything."""
    qq_procs: list[tuple[int, int, Path | None]] = []
    for proc in psutil.process_iter(["name", "pid", "exe"]):
        if (proc.info.get("name") or "").lower() == "qq.exe":
            exe_p = Path(proc.info["exe"]) if proc.info.get("exe") else None
            try:
                threads = proc.num_threads()
            except Exception:
                threads = 0
            qq_procs.append((proc.pid, threads, exe_p))

    qq_procs.sort(key=lambda x: x[1], reverse=True)
    qq_running = len(qq_procs) > 0
    qq_version = _get_qq_version_from_exe(qq_procs[0][2]) if qq_procs else None

    target_pid: int | None = None
    nt_db_dir: Path | None = None
    for pid, _threads, _exe in qq_procs:
        try:
            p = psutil.Process(pid)
            for f in p.open_files():
                if f.path.lower().endswith("nt_msg.db"):
                    nt_db_dir = Path(f.path).parent
                    target_pid = pid
                    break
        except Exception:
            continue
        if nt_db_dir is not None:
            break

    # Fallback: pick main QQ process + newest Tencent Files account dir if open_files missed
    if nt_db_dir is None:
        docs_dir = Path.home() / "Documents" / "Tencent Files"
        if docs_dir.is_dir():
            cands = []
            for d in docs_dir.iterdir():
                msg_p = d / "nt_qq" / "nt_db" / "nt_msg.db"
                if msg_p.is_file():
                    cands.append((msg_p.stat().st_mtime, msg_p.parent))
            if cands:
                cands.sort(reverse=True)
                nt_db_dir = cands[0][1]
                if qq_procs:
                    target_pid = qq_procs[0][0]

    self_uin = ""
    nt_data_dir: Path | None = None
    if nt_db_dir is not None:
        nt_qq_dir = nt_db_dir.parent
        self_uin = nt_qq_dir.parent.name
        cand_data = nt_qq_dir / "nt_data"
        if cand_data.is_dir():
            nt_data_dir = cand_data

    candidate_pids: list[int] = []
    if target_pid is not None:
        candidate_pids.append(target_pid)
    for pid, _threads, _exe in qq_procs:
        if pid not in candidate_pids:
            candidate_pids.append(pid)

    return {
        "qq_running": qq_running,
        "qq_version": qq_version,
        "pid": target_pid,
        "candidate_pids": candidate_pids,
        "nt_db_detected": nt_db_dir is not None and (nt_db_dir / "nt_msg.db").is_file(),
        "nt_db_dir": str(nt_db_dir) if nt_db_dir else None,
        "nt_data_dir": str(nt_data_dir) if nt_data_dir else None,
        "self_uin": self_uin,
        "self_uin_masked": _mask_uid(self_uin) if self_uin else None,
    }


def _scan_rw_private_regions(pid: int) -> tuple[Any, Any, list[tuple[int, bytes]]]:
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    h_proc = k32.OpenProcess(_PROCESS_VM_READ | _PROCESS_QUERY_INFORMATION, False, pid)
    if not h_proc:
        err = ctypes.get_last_error()
        raise QQCollectorError(f"无法以只读方式读取 QQ 进程内存 (pid={pid}, winerr={err})")

    vq = k32.VirtualQueryEx
    vq.argtypes = [
        wt.HANDLE,
        ctypes.c_void_p,
        ctypes.POINTER(_MemoryBasicInformation),
        ctypes.c_size_t,
    ]
    vq.restype = ctypes.c_size_t

    rpm = k32.ReadProcessMemory
    rpm.argtypes = [
        wt.HANDLE,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    rpm.restype = wt.BOOL

    regions: list[tuple[int, bytes]] = []
    mbi = _MemoryBasicInformation()
    addr = 0
    while addr < 0x7FFFFFFFFFFF:
        if not vq(h_proc, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi)):
            break
        if (
            mbi.State == _MEM_COMMIT
            and mbi.Type == _MEM_PRIVATE
            and mbi.Protect in (_PAGE_READWRITE, _PAGE_EXECUTE_READWRITE)
            and 0 < mbi.RegionSize <= _MAX_SCAN_REGION
        ):
            buf = (ctypes.c_char * mbi.RegionSize)()
            nread = ctypes.c_size_t(0)
            if rpm(h_proc, ctypes.c_void_p(mbi.BaseAddress), buf, mbi.RegionSize, ctypes.byref(nread)):
                regions.append((int(mbi.BaseAddress), buf.raw[: nread.value]))
        addr = int(mbi.BaseAddress or 0) + int(mbi.RegionSize)
    return k32, h_proc, regions


def _rpm_exact(rpm_fn: Any, h_proc: Any, addr: int, size: int) -> bytes | None:
    if not addr or addr < 0x10000 or addr > 0x7FFFFFFFFFFF:
        return None
    buf = (ctypes.c_char * size)()
    nread = ctypes.c_size_t(0)
    if rpm_fn(h_proc, ctypes.c_void_p(addr), buf, size, ctypes.byref(nread)) and nread.value == size:
        return buf.raw
    return None


def _test_page1_key(key32: bytes, page1: bytes) -> int | None:
    if len(key32) != 32 or key32 == b"\x00" * 32:
        return None
    ct = page1[16:48]
    for reserve in (48, 80, 64):
        iv_off = _SQLITE_PAGE_SIZE - reserve
        iv = page1[iv_off : iv_off + 16]
        pt = Cipher(algorithms.AES(key32), modes.CBC(iv)).decryptor().update(ct)
        if (
            pt[0:2] == b"\x10\x00"
            and pt[2] in (1, 2)
            and pt[3] in (1, 2)
            and pt[5:8] == b"\x40\x20\x20"
        ):
            return reserve
    return None


def _read_from_regions_or_rpm(
    regions: list[tuple[int, bytes]],
    region_bases: list[int],
    rpm_fn: Any,
    h_proc: Any,
    addr: int,
    size: int,
) -> bytes | None:
    if not addr or addr < 0x10000 or addr > 0x7FFFFFFFFFFF:
        return None
    idx = bisect.bisect_right(region_bases, addr) - 1
    if idx >= 0:
        base, data = regions[idx]
        rel = addr - base
        if 0 <= rel and rel + size <= len(data):
            return data[rel : rel + size]
    return _rpm_exact(rpm_fn, h_proc, addr, size)


def _find_sqlcipher_key_for_db(
    rpm_fn: Any,
    h_proc: Any,
    regions: list[tuple[int, bytes]],
    db_path: Path,
) -> tuple[bytes, int] | None:
    with db_path.open("rb") as fp:
        raw = fp.read(_QQNT_HEADER_SIZE + _SQLITE_PAGE_SIZE)
    if len(raw) < _QQNT_HEADER_SIZE + _SQLITE_PAGE_SIZE:
        return None
    salt = raw[_QQNT_HEADER_SIZE : _QQNT_HEADER_SIZE + 16]
    page1 = raw[_QQNT_HEADER_SIZE : _QQNT_HEADER_SIZE + _SQLITE_PAGE_SIZE]

    regions_sorted = sorted(regions, key=lambda item: item[0])
    region_bases = [b for b, _ in regions_sorted]

    salt_addrs: list[int] = []
    for base, data in regions_sorted:
        idx = data.find(salt)
        while idx != -1:
            salt_addrs.append(base + idx)
            idx = data.find(salt, idx + 1)
    if not salt_addrs:
        return None

    ptr_hits: list[int] = []
    for sa in salt_addrs:
        needle = struct.pack("<Q", sa)
        for base, data in regions_sorted:
            idx = data.find(needle)
            while idx != -1:
                ptr_hits.append(base + idx)
                idx = data.find(needle, idx + 1)

    visited: set[int] = set()
    queue: list[tuple[int, int]] = [(a, 0) for a in (ptr_hits + salt_addrs)]
    while queue:
        cur, depth = queue.pop(0)
        ca = cur & ~7
        if ca in visited or len(visited) > 2400:
            continue
        visited.add(ca)
        mem = _read_from_regions_or_rpm(regions_sorted, region_bases, rpm_fn, h_proc, ca - 256, 768)
        if not mem:
            continue
        for off in range(0, len(mem) - 32 + 1, 8):
            cand = mem[off : off + 32]
            res = _test_page1_key(cand, page1)
            if res is not None:
                return cand, res
        if depth < 2:
            for off in range(0, len(mem) - 8 + 1, 8):
                ptr = struct.unpack_from("<Q", mem, off)[0]
                if 0x10000 <= ptr <= 0x7FFFFFFFFFFF and (ptr & 7) == 0 and (ptr & ~7) not in visited:
                    queue.append((ptr, depth + 1))
    return None


def _decrypt_page(
    page: bytes,
    key32: bytes,
    reserve: int,
    is_page1: bool,
    *,
    aes_alg: Any | None = None,
    pad: bytes | None = None,
) -> bytes:
    alg = aes_alg if aes_alg is not None else algorithms.AES(key32)
    zero_pad = pad if pad is not None else (b"\x00" * reserve)
    iv_off = _SQLITE_PAGE_SIZE - reserve
    iv = page[iv_off : iv_off + 16]
    dec = Cipher(alg, modes.CBC(iv)).decryptor()
    if is_page1:
        pt = dec.update(page[16:iv_off]) + dec.finalize()
        out = bytearray(b"SQLite format 3\x00" + pt + zero_pad)
        # Switch journal flags (1 -> rollback) so standard SQLite reads cleanly without -wal
        out[18] = 1
        out[19] = 1
        return bytes(out)
    ct = page[0:iv_off]
    pt = dec.update(ct) + dec.finalize()
    return pt + zero_pad


def _verify_decrypted_sqlite(db_file: Path, expected_name: str = "") -> bool:
    """Fast structural sanity check on SQLite header & sqlite_master without instantiating
    Tencent's custom FTS virtual tables (e.g. pinyin_letter tokenizer).
    """
    try:
        with db_file.open("rb") as fp:
            hdr = fp.read(16)
        if hdr != b"SQLite format 3\x00":
            return False
    except OSError:
        return False

    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(db_file))
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        table_names = {str(r[0]) for r in rows}
        if not table_names:
            return False
        if expected_name == "nt_msg.db" and not (table_names & {"c2c_msg_table", "group_msg_table"}):
            return False
        if expected_name == "nt_msg.db":
            # Probe one real B-tree leaf read on whichever message table exists.
            for tbl in ("group_msg_table", "c2c_msg_table"):
                if tbl in table_names:
                    conn.execute(f'SELECT 1 FROM "{tbl}" LIMIT 1').fetchone()
                    break
        return True
    except sqlite3.Error:
        return False
    finally:
        if conn is not None:
            conn.close()


def _replace_with_retry(tmp_path: Path, dst_path: Path, retries: int = 6) -> None:
    last_err: OSError | None = None
    for attempt in range(retries):
        try:
            os.replace(tmp_path, dst_path)
            return
        except PermissionError as exc:
            last_err = exc
            time.sleep(0.15 * (attempt + 1))
    if last_err is not None:
        raise last_err


def _read_sqlite_varint(buf: bytes | memoryview, pos: int) -> tuple[int, int]:
    """Read a standard 1-9 byte SQLite big-endian varint."""
    val = 0
    for i in range(8):
        b = buf[pos]
        pos += 1
        val = (val << 7) | (b & 0x7F)
        if not (b & 0x80):
            return val, pos
    b = buf[pos]
    pos += 1
    return (val << 8) | b, pos


def _local_payload_size(payload_len: int, usable: int, is_table_leaf: bool) -> int:
    max_local = (usable - 35) if is_table_leaf else (((usable - 12) * 64 // 255) - 23)
    if payload_len <= max_local:
        return payload_len
    min_local = ((usable - 12) * 32 // 255) - 23
    k = min_local + ((payload_len - min_local) % (usable - 4))
    return k if k <= max_local else min_local


def _relocate_qq_lock_byte_page(db_file: Path, total_pages: int) -> int:
    """Relocate real SQLite data stored at page 262145 into QQNT's unused lock-byte slot 262144.

    Because QQNT prepends a 1024-byte header before SQLite page 1, the 1 GiB lock-byte
    falls inside page 262144 (left all-zero by QQNT), while page 262145 holds live data.
    After stripping the 1024-byte header, standard SQLite treats page 262145 as its
    PENDING_BYTE_PAGE and raises SQLITE_CORRUPT unless page 262145 is moved to 262144
    and all structural pointers referencing 262145 are updated to 262144.
    """
    if total_pages < _SQLITE_LOCK_BYTE_PAGE:
        return 0
    old_pg = _SQLITE_LOCK_BYTE_PAGE
    new_pg = _QQ_LOCK_BYTE_PAGE
    psize = _SQLITE_PAGE_SIZE

    with db_file.open("r+b") as fp:
        fp.seek(0)
        p1 = fp.read(psize)
        if len(p1) < 100 or p1[:16] != b"SQLite format 3\x00":
            return 0
        usable = psize - p1[20]
        if usable < 512 or usable > psize:
            usable = psize

        # Move decrypted page 262145 -> 262144 and zero out 262145 for standard SQLite.
        fp.seek((old_pg - 1) * psize)
        p_old = fp.read(psize)
        fp.seek((new_pg - 1) * psize)
        fp.write(p_old)
        fp.seek((old_pg - 1) * psize)
        fp.write(b"\x00" * psize)

        patched = 0

        def read_page(pno: int) -> bytes:
            fp.seek((pno - 1) * psize)
            return fp.read(psize)

        def write_u32(pno: int, off: int, val: int) -> None:
            nonlocal patched
            fp.seek((pno - 1) * psize + off)
            fp.write(struct.pack(">I", val))
            patched += 1

        # 1) Patch freelist trunk & leaf pointers if 262145 is on the freelist.
        trunk = struct.unpack_from(">I", p1, 32)[0]
        if trunk == old_pg:
            write_u32(1, 32, new_pg)
            trunk = new_pg
        seen_trunks: set[int] = set()
        while 1 <= trunk <= total_pages and trunk not in seen_trunks:
            seen_trunks.add(trunk)
            tpg = read_page(trunk)
            next_trunk, leaf_cnt = struct.unpack_from(">II", tpg, 0)
            if next_trunk == old_pg:
                write_u32(trunk, 0, new_pg)
                next_trunk = new_pg
            max_leaves = min(leaf_cnt, (usable - 8) // 4)
            for idx in range(max_leaves):
                off = 8 + idx * 4
                if struct.unpack_from(">I", tpg, off)[0] == old_pg:
                    write_u32(trunk, off, new_pg)
            trunk = next_trunk

        # 2) Walk all B-tree interior pages from sqlite_master rootpages (fast: only interior pages).
        roots: list[int] = [1]
        fp.flush()

    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(db_file))
        for (rp,) in conn.execute("SELECT DISTINCT rootpage FROM sqlite_master WHERE rootpage > 0").fetchall():
            r_int = int(rp or 0)
            if 1 <= r_int <= total_pages and r_int not in roots:
                roots.append(r_int)
    except sqlite3.Error:
        pass
    finally:
        if conn is not None:
            conn.close()

    with db_file.open("r+b") as fp:
        def read_page2(pno: int) -> bytes:
            fp.seek((pno - 1) * psize)
            return fp.read(psize)

        def write_u32_2(pno: int, off: int, val: int) -> None:
            nonlocal patched
            fp.seek((pno - 1) * psize + off)
            fp.write(struct.pack(">I", val))
            patched += 1

        leaf_pages: list[int] = []
        visited_bt: set[int] = set()
        stack = list(roots)
        while stack:
            pno = stack.pop()
            if pno in visited_bt or not (1 <= pno <= total_pages):
                continue
            visited_bt.add(pno)
            pg = read_page2(pno)
            bh = 100 if pno == 1 else 0
            ptype = pg[bh]
            if ptype not in (0x02, 0x05, 0x0A, 0x0D):
                continue
            cell_cnt = struct.unpack_from(">H", pg, bh + 3)[0]
            if ptype in (0x02, 0x05):
                rm = struct.unpack_from(">I", pg, bh + 8)[0]
                if rm == old_pg:
                    write_u32_2(pno, bh + 8, new_pg)
                    rm = new_pg
                if 1 <= rm <= total_pages:
                    stack.append(rm)
                ptr_base = bh + 12
                if ptr_base + cell_cnt * 2 <= usable:
                    for i in range(cell_cnt):
                        coff = struct.unpack_from(">H", pg, ptr_base + i * 2)[0]
                        if coff + 4 <= usable:
                            child = struct.unpack_from(">I", pg, coff)[0]
                            if child == old_pg:
                                write_u32_2(pno, coff, new_pg)
                                child = new_pg
                            if 1 <= child <= total_pages:
                                stack.append(child)
                if ptype == 0x02:
                    leaf_pages.append(pno)
            else:
                leaf_pages.append(pno)

        # 3) Only if 262145 wasn't a B-tree node or freelist entry, check overflow chains on leaf/index pages.
        if patched == 0:
            visited_ov: set[int] = set()
            for pno in leaf_pages:
                pg = read_page2(pno)
                bh = 100 if pno == 1 else 0
                ptype = pg[bh]
                cell_cnt = struct.unpack_from(">H", pg, bh + 3)[0]
                ptr_base = bh + (12 if ptype == 0x02 else 8)
                if ptr_base + cell_cnt * 2 > usable:
                    continue
                for i in range(cell_cnt):
                    coff = struct.unpack_from(">H", pg, ptr_base + i * 2)[0]
                    if coff >= usable:
                        continue
                    pos = coff + (4 if ptype == 0x02 else 0)
                    if pos >= usable:
                        continue
                    payload_len, pos = _read_sqlite_varint(pg, pos)
                    if ptype == 0x0D:
                        if pos >= usable:
                            continue
                        _, pos = _read_sqlite_varint(pg, pos)
                    local_len = _local_payload_size(payload_len, usable, is_table_leaf=(ptype == 0x0D))
                    if payload_len > local_len:
                        ov_off = pos + local_len
                        if ov_off + 4 <= usable:
                            ov_pg = struct.unpack_from(">I", pg, ov_off)[0]
                            if ov_pg == old_pg:
                                write_u32_2(pno, ov_off, new_pg)
                                break
                            while 1 <= ov_pg <= total_pages and ov_pg not in visited_ov:
                                visited_ov.add(ov_pg)
                                opg = read_page2(ov_pg)
                                nxt = struct.unpack_from(">I", opg, 0)[0]
                                if nxt == old_pg:
                                    write_u32_2(ov_pg, 0, new_pg)
                                    break
                                ov_pg = nxt
                if patched > 0:
                    break

    return patched


def _decrypt_qq_db_with_wal(src_db: Path, key32: bytes, reserve: int, dst_db: Path) -> dict[str, Any]:
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    aes_alg = algorithms.AES(key32)
    zero_pad = b"\x00" * reserve
    chunk_bytes = _SQLITE_PAGE_SIZE * _DECRYPT_CHUNK_PAGES
    zero_page = b"\x00" * _SQLITE_PAGE_SIZE

    for attempt in range(2):
        tmp_db = dst_db.with_name(f"{dst_db.name}.{uuid.uuid4().hex[:8]}.tmp")
        pages = 0
        wal_frames_applied = 0
        qq_lock_page_zero = False
        try:
            with src_db.open("rb") as fin, tmp_db.open("wb") as fout:
                fin.seek(_QQNT_HEADER_SIZE)
                while True:
                    buf = fin.read(chunk_bytes)
                    if not buf:
                        break
                    full_len = (len(buf) // _SQLITE_PAGE_SIZE) * _SQLITE_PAGE_SIZE
                    if full_len == 0:
                        break
                    mv = memoryview(buf)
                    out_parts: list[bytes] = []
                    for off in range(0, full_len, _SQLITE_PAGE_SIZE):
                        pages += 1
                        raw_pg = mv[off : off + _SQLITE_PAGE_SIZE]
                        if pages == _QQ_LOCK_BYTE_PAGE and raw_pg == zero_page:
                            qq_lock_page_zero = True
                            out_parts.append(zero_page)
                            continue
                        out_parts.append(
                            _decrypt_page(
                                raw_pg,
                                key32,
                                reserve,
                                is_page1=(pages == 1),
                                aes_alg=aes_alg,
                                pad=zero_pad,
                            )
                        )
                    fout.write(b"".join(out_parts))

            wal_path = Path(str(src_db) + "-wal")
            if wal_path.is_file() and wal_path.stat().st_size >= 32 + 24 + _SQLITE_PAGE_SIZE:
                wb = wal_path.read_bytes()
                if len(wb) >= 32 + 24 + _SQLITE_PAGE_SIZE:
                    magic, _fmt, psz, _ckpt, ws1, ws2 = struct.unpack_from(">IIIIII", wb, 0)
                    if magic in (_WAL_MAGIC_LE, _WAL_MAGIC_BE) and psz == _SQLITE_PAGE_SIZE:
                        tx_frames: list[tuple[int, bytes]] = []
                        committed: dict[int, bytes] = {}
                        pos = 32
                        while pos + 24 + _SQLITE_PAGE_SIZE <= len(wb):
                            pgno, db_sz, fs1, fs2, _c1, _c2 = struct.unpack_from(">IIIIII", wb, pos)
                            if fs1 != ws1 or fs2 != ws2 or pgno == 0:
                                break
                            fpage = wb[pos + 24 : pos + 24 + _SQLITE_PAGE_SIZE]
                            tx_frames.append((pgno, fpage))
                            if db_sz > 0:
                                for pno, fp in tx_frames:
                                    committed[pno] = fp
                                tx_frames = []
                            pos += 24 + _SQLITE_PAGE_SIZE
                        if committed:
                            with tmp_db.open("r+b") as fupd:
                                for pno, fp in committed.items():
                                    if pno == _QQ_LOCK_BYTE_PAGE and fp == zero_page:
                                        continue
                                    fupd.seek((pno - 1) * _SQLITE_PAGE_SIZE)
                                    fupd.write(
                                        _decrypt_page(
                                            fp,
                                            key32,
                                            reserve,
                                            is_page1=(pno == 1),
                                            aes_alg=aes_alg,
                                            pad=zero_pad,
                                        )
                                    )
                                    wal_frames_applied += 1
                                    if pno > pages:
                                        pages = pno

            lock_page_relocated = 0
            if pages >= _SQLITE_LOCK_BYTE_PAGE and qq_lock_page_zero:
                lock_page_relocated = _relocate_qq_lock_byte_page(tmp_db, pages)

            if pages > 0 and not _verify_decrypted_sqlite(tmp_db, expected_name=src_db.name):
                if attempt == 0:
                    tmp_db.unlink(missing_ok=True)
                    time.sleep(0.35)
                    continue
                raise QQCollectorError(f"{src_db.name} 正在被 QQ 写入导致快照校验未通过，请稍等片刻后重试")

            _replace_with_retry(tmp_db, dst_db)
            return {
                "pages": pages,
                "wal_frames_applied": wal_frames_applied,
                "lock_page_relocated": lock_page_relocated,
            }
        except Exception:
            tmp_db.unlink(missing_ok=True)
            raise
    raise QQCollectorError(f"{src_db.name} 解密失败，请重试")


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    val = 0
    shift = 0
    n = len(buf)
    while pos < n:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    return val, pos


def parse_protobuf_wire(blob: bytes) -> list[tuple[int, int, Any]]:
    """Minimal zero-dependency Protobuf wire-format parser returning (field_num, wire_type, val)."""
    fields: list[tuple[int, int, Any]] = []
    pos = 0
    n = len(blob)
    while pos < n:
        tag, pos = _read_varint(blob, pos)
        fnum = tag >> 3
        wtype = tag & 7
        if fnum == 0:
            break
        if wtype == 0:
            val, pos = _read_varint(blob, pos)
            fields.append((fnum, 0, val))
        elif wtype == 1:
            if pos + 8 > n:
                break
            fields.append((fnum, 1, blob[pos : pos + 8]))
            pos += 8
        elif wtype == 2:
            ln, pos = _read_varint(blob, pos)
            if ln < 0 or pos + ln > n:
                break
            fields.append((fnum, 2, blob[pos : pos + ln]))
            pos += ln
        elif wtype == 5:
            if pos + 4 > n:
                break
            fields.append((fnum, 5, blob[pos : pos + 4]))
            pos += 4
        else:
            break
    return fields


def _fields_to_map(fields: list[tuple[int, int, Any]]) -> dict[int, list[tuple[int, Any]]]:
    out: dict[int, list[tuple[int, Any]]] = {}
    for fnum, wtype, val in fields:
        out.setdefault(fnum, []).append((wtype, val))
    return out


def _first_int(fmap: dict[int, list[tuple[int, Any]]], key: int) -> int | None:
    for wtype, val in fmap.get(key, ()):
        if wtype == 0 and isinstance(val, int):
            return val
    return None


def _first_bytes(fmap: dict[int, list[tuple[int, Any]]], key: int) -> bytes | None:
    for wtype, val in fmap.get(key, ()):
        if wtype == 2 and isinstance(val, bytes):
            return val
    return None


def _first_str(fmap: dict[int, list[tuple[int, Any]]], key: int) -> str:
    b = _first_bytes(fmap, key)
    if not b:
        return ""
    return b.decode("utf-8", errors="replace").replace("\x00", "")


@dataclass(slots=True)
class DecodedQQMessage:
    msg_type: MsgType
    content_text: str
    reply_to_external_id: str | None
    mentions: list[dict[str, Any]]
    recalled: bool
    media_hints: list[dict[str, Any]] = field(default_factory=list)
    authored_text: str = ""


def _pic_rank(path: Path) -> int:
    s = str(path).lower()
    name = path.name.lower()
    if "\\ori\\" in s or "/ori/" in s:
        return 0
    if "_0." in name:
        return 1
    if "_720." in name:
        return 2
    if "_198." in name:
        return 3
    if "\\thumb\\" in s or "/thumb/" in s:
        return 4
    return 2


class QQMediaIndex:
    """Read-only index over Tencent Files/<uin>/nt_qq/nt_data for resolving media hints."""

    def __init__(self, nt_data_dir: Path | None) -> None:
        self.nt_data_dir = nt_data_dir
        self._pic_by_md5: dict[str, Path] = {}
        self._by_name: dict[str, Path] = {}
        self._built = False

    def build(self, progress_cb: Callable[..., None] | None = None) -> None:
        if self._built:
            return
        self._built = True
        if self.nt_data_dir is None or not self.nt_data_dir.is_dir():
            return

        scanned = 0

        def _walk_files(root_dir: Path):
            stack = [str(root_dir)]
            while stack:
                cur_dir = stack.pop()
                try:
                    with os.scandir(cur_dir) as it:
                        for entry in it:
                            try:
                                if entry.is_dir(follow_symlinks=False):
                                    stack.append(entry.path)
                                elif entry.is_file(follow_symlinks=False):
                                    yield entry.name, entry.path
                            except OSError:
                                continue
                except OSError:
                    continue

        if progress_cb is not None:
            progress_cb("media_index", 0, 0, "索引本地媒体目录…")

        pic_dir = self.nt_data_dir / "Pic"
        if pic_dir.is_dir():
            for name, full_path in _walk_files(pic_dir):
                scanned += 1
                p = Path(full_path)
                lname = name.lower()
                self._by_name.setdefault(lname, p)
                m = _MD5_HEX_RE.search(p.stem)
                if m:
                    md5_hex = m.group(1).lower()
                    cur = self._pic_by_md5.get(md5_hex)
                    if cur is None or _pic_rank(p) < _pic_rank(cur):
                        self._pic_by_md5[md5_hex] = p
                if progress_cb is not None and scanned % 2000 == 0:
                    progress_cb("media_index", scanned, 0, f"索引本地媒体 · 已扫 {scanned:,} 个文件")

        for sub in ("Video", "Ptt", "File", "Emoji"):
            sd = self.nt_data_dir / sub
            if not sd.is_dir():
                continue
            for name, full_path in _walk_files(sd):
                scanned += 1
                self._by_name.setdefault(name.lower(), Path(full_path))
                if progress_cb is not None and scanned % 2000 == 0:
                    progress_cb("media_index", scanned, 0, f"索引本地媒体 · 已扫 {scanned:,} 个文件")

        if progress_cb is not None:
            progress_cb("media_index", scanned, scanned, f"媒体索引就绪 · 共 {scanned:,} 个文件")

    def resolve(self, hint: dict[str, Any]) -> Path | None:
        self.build()
        for k in ("local_path", "filepath", "ntos_path"):
            raw = str(hint.get(k) or "").strip()
            if raw:
                p = Path(raw)
                if p.is_file():
                    return p
                if self.nt_data_dir and not p.is_absolute():
                    rel_p = self.nt_data_dir / raw
                    if rel_p.is_file():
                        return rel_p
        md5_hex = str(hint.get("md5_hex") or "").strip().lower()
        if md5_hex and md5_hex in self._pic_by_md5:
            return self._pic_by_md5[md5_hex]
        fname = str(hint.get("filename") or "").strip().lower()
        if fname:
            if fname in self._by_name:
                return self._by_name[fname]
            m = _MD5_HEX_RE.search(fname)
            if m and m.group(1).lower() in self._pic_by_md5:
                return self._pic_by_md5[m.group(1).lower()]
        return None


def _render_qq_gray_tip(seg: dict[int, list[tuple[int, Any]]]) -> str:
    template = _first_bytes(seg, 48214)
    if template and len(template) <= 8192 and b"<!" not in template and b"<?" not in template:
        try:
            root = ElementTree.fromstring(template.decode("utf-8"))
        except (UnicodeError, ElementTree.ParseError):
            root = None
        if root is not None and root.tag == "gtip":
            participants: dict[str, str] = {}
            for wire, raw_participant in seg.get(48210, ()):
                if wire == 2 and isinstance(raw_participant, bytes):
                    participant = _fields_to_map(parse_protobuf_wire(raw_participant))
                    uid = _first_str(participant, 1005)
                    name = _first_str(participant, 1006)
                    if uid and is_qq_notice_display_text(name):
                        participants[uid] = name

            parts: list[str] = []
            has_literal = False
            for node in root:
                if node.tag == "nor":
                    literal = node.get("txt", "")
                    if is_qq_notice_display_text(literal):
                        parts.append(literal)
                        has_literal = True
                elif node.tag == "qq":
                    parts.append(participants.get(node.get("uin", ""), "某成员"))
                else:
                    break
            else:
                if has_literal:
                    return "".join(parts).strip()

    for field_num in (80900, 45101, 47413):
        raw_text = _first_bytes(seg, field_num)
        if raw_text:
            text = raw_text.decode("utf-8", errors="replace")
            if is_qq_notice_display_text(text):
                return text.strip()
    return ""


def decode_qq_40800(
    blob: bytes | None,
    *,
    msg_type_outer: int | None = None,
    recalled_flag: bool = False,
) -> DecodedQQMessage:
    """Decode QQNT nt_msg.db 40800 Protobuf payload into normalized text, mentions, reply, and media hints."""
    if not blob:
        return DecodedQQMessage(
            msg_type="system" if recalled_flag else "other",
            content_text="[消息已撤回]" if recalled_flag else "",
            reply_to_external_id=None,
            mentions=[],
            recalled=recalled_flag,
        )

    outer_fields = parse_protobuf_wire(blob)
    segments: list[dict[int, list[tuple[int, Any]]]] = []
    for fnum, wtype, val in outer_fields:
        if fnum == 40800 and wtype == 2 and isinstance(val, bytes):
            segments.append(_fields_to_map(parse_protobuf_wire(val)))

    if not segments:
        segments.append(_fields_to_map(outer_fields))

    text_parts: list[str] = []
    authored: list[str] = []
    media_hints: list[dict[str, Any]] = []
    mentions: list[dict[str, Any]] = []
    reply_to_id: str | None = None
    has_image = False
    has_video = False
    has_voice = False
    has_file = False
    has_sticker = False
    has_link = False
    has_forward = False
    has_system = False
    has_text = False
    recalled = recalled_flag

    for seg in segments:
        ct = _first_int(seg, 45002)
        if ct == 1:  # T_Text
            txt = _first_str(seg, 45101)
            at_type = _first_int(seg, 45103) or 0
            target_uid = _first_str(seg, 45105)
            if at_type != 0 or target_uid:
                mentions.append({"uid": target_uid, "name": txt.lstrip("@").strip()})
            elif txt:
                authored.append(txt)
            if txt:
                text_parts.append(txt)
                has_text = True
        elif ct == 2:  # T_Image
            has_image = True
            md5_raw = _first_bytes(seg, 45406)
            md5_hex = md5_raw.hex() if md5_raw and len(md5_raw) == 16 else ""
            fname = _first_str(seg, 45402)
            if not md5_hex and fname:
                m = _MD5_HEX_RE.search(fname)
                if m:
                    md5_hex = m.group(1).lower()
            media_hints.append(
                {
                    "media_type": "image",
                    "filename": fname,
                    "filepath": _first_str(seg, 45403),
                    "local_path": _first_str(seg, 45812),
                    "ntos_path": _first_str(seg, 45814),
                    "md5_hex": md5_hex,
                    "file_size": int(_first_int(seg, 45405) or 0),
                }
            )
            text_parts.append("[图片]")
        elif ct == 3:  # T_File
            has_file = True
            fname = _first_str(seg, 45402)
            media_hints.append(
                {
                    "media_type": "file",
                    "filename": fname,
                    "filepath": _first_str(seg, 45403),
                    "local_path": _first_str(seg, 45812),
                    "ntos_path": _first_str(seg, 45814),
                    "md5_hex": (_first_bytes(seg, 45406) or b"").hex(),
                    "file_size": int(_first_int(seg, 45405) or 0),
                }
            )
            text_parts.append(f"[文件: {fname}]" if fname else "[文件]")
        elif ct == 4:  # T_Ptt
            has_voice = True
            fname = _first_str(seg, 45402)
            media_hints.append(
                {
                    "media_type": "voice",
                    "filename": fname,
                    "filepath": _first_str(seg, 45403),
                    "local_path": _first_str(seg, 45812),
                    "ntos_path": _first_str(seg, 45814),
                    "md5_hex": (_first_bytes(seg, 45406) or b"").hex(),
                    "file_size": int(_first_int(seg, 45405) or 0),
                }
            )
            text_parts.append("[语音]")
        elif ct == 5:  # T_Video
            has_video = True
            fname = _first_str(seg, 45402)
            media_hints.append(
                {
                    "media_type": "video",
                    "filename": fname,
                    "filepath": _first_str(seg, 45403),
                    "local_path": _first_str(seg, 45812),
                    "ntos_path": _first_str(seg, 45814),
                    "md5_hex": (_first_bytes(seg, 45406) or b"").hex(),
                    "file_size": int(_first_int(seg, 45405) or 0),
                }
            )
            text_parts.append("[视频]")
        elif ct == 6:  # T_QQFace
            has_sticker = True
            label = _first_str(seg, 47602).strip()
            text_parts.append(label if label else "[表情]")
        elif ct == 7:  # T_ReplyBlock
            rid = _first_int(seg, 47401)
            rseq = _first_int(seg, 47402)
            if not reply_to_id:
                if rid:
                    reply_to_id = str(rid)
                elif rseq:
                    reply_to_id = str(rseq)
        elif ct == 8:  # T_GrayTip / System
            has_system = True
            sys_txt = _render_qq_gray_tip(seg)
            if "撤回了一条消息" in sys_txt:
                recalled = True
            text_parts.append(sys_txt or ("[消息已撤回]" if recalled else QQ_SYSTEM_NOTICE))
        elif ct == 9:  # T_RedBag
            text_parts.append("[红包]")
        elif ct == 10:  # T_Ark
            has_link = True
            ark_raw = _first_str(seg, 47901) or _first_str(seg, 45101)
            prompt = ""
            if ark_raw.lstrip().startswith("{"):
                try:
                    ark = json.loads(ark_raw)
                    prompt = str(
                        ark.get("prompt")
                        or (ark.get("meta") or {}).get("detail_1", {}).get("desc")
                        or ""
                    ).strip()
                except Exception:
                    prompt = ""
            text_parts.append(prompt if prompt else "[卡片消息]")
        elif ct == 11:  # T_MarketFace
            has_sticker = True
            label = _first_str(seg, 45923) or _first_str(seg, 45101)
            text_parts.append(label if label else "[商城表情]")
        elif ct == 14:  # T_Markdown
            has_link = True
            txt = _first_str(seg, 45101)
            text_parts.append(txt or "[Markdown消息]")
        elif ct == 16:  # LegacyForward
            has_forward = True
            text_parts.append("[合并转发]")
        elif ct == 21:  # Call record
            desc = _first_str(seg, 48153)
            text_parts.append(f"[通话] {desc}".strip() if desc else "[通话]")
        else:
            fallback_txt = _first_str(seg, 45101)
            if fallback_txt:
                text_parts.append(fallback_txt)

    if msg_type_outer == 11 and not has_forward:
        has_forward = True
    if not text_parts:
        if has_forward:
            text_parts.append("[合并转发]")
        elif recalled:
            text_parts.append("[消息已撤回]")

    joined = "".join(
        part if (i == 0 or not part or part.startswith((" ", "\n")) or text_parts[i - 1].endswith((" ", "\n"))) else f" {part}"
        for i, part in enumerate(text_parts)
    ).strip()

    # Classify MsgType consistently with QCE & ChatLab normalization
    msg_type: MsgType = "text"
    non_empty_text = bool(_first_str(segments[0], 45101)) if segments else False
    if has_system and not has_text:
        msg_type = "system"
    elif has_forward and not non_empty_text:
        msg_type = "forward"
    elif has_video:
        msg_type = "video"
    elif has_voice:
        msg_type = "voice"
    elif has_file:
        msg_type = "file"
    elif has_image and (joined in ("[图片]", "") or all(p == "[图片]" for p in text_parts)):
        msg_type = "image"
    elif has_sticker and all(p.startswith("[") for p in text_parts):
        msg_type = "sticker"
    elif has_link and not non_empty_text:
        msg_type = "link"
    elif recalled and not joined:
        msg_type = "system"
    elif not text_parts and not media_hints:
        msg_type = "other"

    return DecodedQQMessage(
        msg_type=msg_type,
        content_text=joined,
        reply_to_external_id=reply_to_id,
        mentions=mentions,
        recalled=recalled,
        media_hints=media_hints,
        authored_text=" ".join(authored).strip(),
    )


class QQCollectorService:
    """Stateful read-only QQNT collector bound to a chat-archive data_dir."""

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir = Path(data_dir).resolve()
        self.cache_root = self.data_dir / "collectors" / "qq"
        self.cache_root.mkdir(parents=True, exist_ok=True)
        self._last_info: dict[str, Any] = {}
        self._media_index_cache: dict[str, QQMediaIndex] = {}
        self._connect_lock = threading.Lock()

    def _account_cache_dir(self, self_uin: str) -> Path:
        safe = re.sub(r"[^0-9A-Za-z_-]", "_", self_uin) or "default"
        d = self.cache_root / safe
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _source_signature(self, src_db: Path) -> dict[str, int]:
        wal = Path(str(src_db) + "-wal")
        st = src_db.stat()
        wst = wal.stat() if wal.is_file() else None
        return {
            "db_size": int(st.st_size),
            "db_mtime_ns": int(st.st_mtime_ns),
            "wal_size": int(wst.st_size) if wst else 0,
            "wal_mtime_ns": int(wst.st_mtime_ns) if wst else 0,
        }

    def snapshot_status(self, rt: dict[str, Any] | None = None) -> dict[str, Any]:
        """Compare file metadata only. A cached catalogue is not proof of freshness."""
        rt = rt if rt is not None else detect_qq_runtime()
        owner = str(rt.get("self_uin") or "")
        result: dict[str, Any] = {"snapshot_state": "unavailable", "snapshot_at_ms": None}
        if not owner or not rt.get("nt_db_dir"):
            return result
        folder = self._account_cache_dir(owner)
        try:
            if not (folder / "nt_msg.db").is_file():
                return result
            meta = json.loads((folder / "cache_meta.json").read_text(encoding="utf-8"))
            if not isinstance(meta, dict) or str(meta.get("self_uin") or "") != owner:
                return result
            saved = meta["dbs"]["nt_msg.db"]
            if not isinstance(saved, dict) or not saved:
                return result
            result["snapshot_at_ms"] = int(meta["updated_at"])
            current = self._source_signature(Path(rt["nt_db_dir"]) / "nt_msg.db")
            result["snapshot_state"] = "current" if saved == current else "stale"
        except (OSError, ValueError, TypeError, KeyError):
            pass
        return result

    def detect_status(self) -> dict[str, Any]:
        rt = detect_qq_runtime()
        self_uin = rt.get("self_uin") or ""
        connected = False
        if self_uin:
            cdir = self._account_cache_dir(self_uin)
            connected = (cdir / "nt_msg.db").is_file() and (cdir / "cache_meta.json").is_file()
        return {
            "platform": "qq",
            "available": bool(rt["nt_db_detected"]),
            "client_running": bool(rt["qq_running"]),
            "client_version": rt["qq_version"],
            "connected": connected,
            **self.snapshot_status(rt),
            "self_uin_masked": rt["self_uin_masked"],
            "self_name": self._last_info.get("self_name") or "",
            "private_count": int(self._last_info.get("private_count") or 0),
            "group_count": int(self._last_info.get("group_count") or 0),
        }

    def _harvest_keys(
        self,
        candidate_pids: list[int],
        targets: list[tuple[str, Path, Path, dict[str, int]]],
    ) -> dict[str, tuple[bytes, int]]:
        """Extract all SQLCipher keys while the process memory snapshot is fresh (<1s),
        never interleaving slow multi-GB disk decryption with memory pointer walks.
        """
        found_keys: dict[str, tuple[bytes, int]] = {}
        remaining = list(targets)
        for attempt in range(2):
            if not remaining:
                break
            if attempt > 0:
                time.sleep(0.4)
            for pid in candidate_pids:
                if not remaining:
                    break
                try:
                    k32, h_proc, regions = _scan_rw_private_regions(int(pid))
                except QQCollectorError:
                    continue
                rpm = k32.ReadProcessMemory
                try:
                    still_missing: list[tuple[str, Path, Path, dict[str, int]]] = []
                    for item in remaining:
                        name, src_db, _, _ = item
                        res = _find_sqlcipher_key_for_db(rpm, h_proc, regions, src_db)
                        if res is not None:
                            found_keys[name] = res
                        else:
                            still_missing.append(item)
                    remaining = still_missing
                finally:
                    k32.CloseHandle(h_proc)
                    regions.clear()
        return found_keys

    def connect(self, force_refresh: bool = False) -> dict[str, Any]:
        with self._connect_lock:
            return self._connect_locked(force_refresh=force_refresh)

    def _connect_locked(self, force_refresh: bool = False) -> dict[str, Any]:
        rt = detect_qq_runtime()
        if not rt["nt_db_detected"] or not rt["nt_db_dir"]:
            raise QQCollectorError("未检测到本机 QQNT 数据目录（请先启动并登录电脑版 QQ）")
        src_dir = Path(rt["nt_db_dir"])
        self_uin = rt["self_uin"] or "qq_owner"
        cdir = self._account_cache_dir(self_uin)
        # Clean any stale temp files left by an interrupted previous run.
        for orphan in cdir.glob("*.tmp"):
            orphan.unlink(missing_ok=True)
        meta_file = cdir / "cache_meta.json"
        meta: dict[str, Any] = {}
        if meta_file.is_file():
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
            except Exception:
                meta = {}

        needed_dbs = ["nt_msg.db", "profile_info.db", "group_info.db", "rich_media.db"]
        stale_dbs: list[tuple[str, Path, Path, dict[str, int]]] = []
        for name in needed_dbs:
            src_db = src_dir / name
            if not src_db.is_file():
                continue
            dst_db = cdir / name
            sig = self._source_signature(src_db)
            if force_refresh or not dst_db.is_file() or meta.get("dbs", {}).get(name) != sig:
                stale_dbs.append((name, src_db, dst_db, sig))

        refreshed_names: list[str] = []
        warnings: list[str] = []
        if stale_dbs:
            if not rt["qq_running"] or not rt["pid"]:
                raise QQCollectorError("需要从运行中的 QQ 读取数据库密钥：请先启动并登录电脑版 QQ，然后重试连接")
            candidate_pids = list(rt.get("candidate_pids") or [int(rt["pid"])])
            keys_map = self._harvest_keys(candidate_pids, stale_dbs)

            # Fail fast only when the core message DB key cannot be located.
            for name, _src_db, _dst_db, _sig in stale_dbs:
                if name in _REQUIRED_QQ_DBS and name not in keys_map:
                    raise QQCollectorError(
                        f"未能从当前 QQ 进程定位 {name} 的内存密钥，请确认 QQ 已完全登录并打开主面板后重试"
                    )

            meta["self_uin"] = self_uin
            meta["nt_db_dir"] = str(src_dir)
            meta["nt_data_dir"] = rt.get("nt_data_dir") or ""

            # Decrypt smaller auxiliary DBs first, then nt_msg.db, persisting meta incrementally.
            ordered_stale = sorted(stale_dbs, key=lambda x: (x[0] == "nt_msg.db", x[1].stat().st_size))
            for name, src_db, dst_db, sig in ordered_stale:
                found = keys_map.get(name)
                if found is None:
                    # Auxiliary DB temporarily unloaded/unopened by QQ (e.g. right after phone migration).
                    if dst_db.is_file():
                        warnings.append(f"{name} 暂时未能刷新，已沿用上次缓存")
                    else:
                        warnings.append(f"{name} 尚未被 QQ 打开，本次跳过")
                    continue
                key32, reserve = found
                dec_res = _decrypt_qq_db_with_wal(src_db, key32, reserve, dst_db)
                meta.setdefault("dbs", {})[name] = sig
                meta.setdefault("stats", {})[name] = dec_res
                meta["updated_at"] = int(time.time() * 1000)
                meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                refreshed_names.append(name)

        identity = self._resolve_self_identity(cdir, self_uin)
        sessions = self.list_sessions(cache_dir=cdir, self_uin=self_uin)
        priv_cnt = sum(1 for s in sessions if s["chat_type"] == "private")
        grp_cnt = sum(1 for s in sessions if s["chat_type"] == "group")
        info = {
            "platform": "qq",
            "connected": True,
            "client_running": bool(rt["qq_running"]),
            "client_version": rt["qq_version"],
            "self_uin": self_uin,
            "self_uin_masked": _mask_uid(self_uin),
            "self_nt_uid": identity["self_nt_uid"],
            "self_name": identity["self_name"],
            "private_count": priv_cnt,
            "group_count": grp_cnt,
            "cache_dir": str(cdir),
            "nt_data_dir": rt.get("nt_data_dir") or meta.get("nt_data_dir") or "",
            "refreshed_dbs": refreshed_names,
            "warnings": warnings,
        }
        self._last_info = info
        return info

    def _active_cache_dir(self) -> tuple[Path, str, Path | None]:
        rt = detect_qq_runtime()
        self_uin = rt.get("self_uin") or self._last_info.get("self_uin") or ""
        if self_uin:
            cdir = self._account_cache_dir(self_uin)
            if (cdir / "nt_msg.db").is_file():
                nt_data = Path(rt["nt_data_dir"]) if rt.get("nt_data_dir") else None
                if nt_data is None and (cdir / "cache_meta.json").is_file():
                    meta = json.loads((cdir / "cache_meta.json").read_text(encoding="utf-8"))
                    if meta.get("nt_data_dir"):
                        nt_data = Path(meta["nt_data_dir"])
                return cdir, self_uin, nt_data
        # Check any already-cached dir
        for cand in sorted(self.cache_root.iterdir()):
            if cand.is_dir() and (cand / "nt_msg.db").is_file() and (cand / "cache_meta.json").is_file():
                meta = json.loads((cand / "cache_meta.json").read_text(encoding="utf-8"))
                nt_data = Path(meta["nt_data_dir"]) if meta.get("nt_data_dir") else None
                return cand, str(meta.get("self_uin") or cand.name), nt_data
        raise QQCollectorError("QQ 尚未连接，请先点击「连接 QQ」")

    def _resolve_self_identity(self, cdir: Path, self_uin: str) -> dict[str, str]:
        self_nt_uid = ""
        self_name = self_uin
        prof_db = cdir / "profile_info.db"
        if prof_db.is_file():
            pconn = sqlite3.connect(str(prof_db))
            try:
                row = None
                if self_uin.isdigit():
                    row = pconn.execute(
                        'SELECT "1000", "20002", "20009" FROM profile_info_v6 WHERE "1002" = ? LIMIT 1',
                        (int(self_uin),),
                    ).fetchone()
                if row:
                    self_nt_uid = str(row[0] or "")
                    self_name = str(row[2] or row[1] or self_uin)
            except Exception:
                pass
            finally:
                pconn.close()
        if not self_nt_uid and (cdir / "nt_msg.db").is_file():
            mconn = sqlite3.connect(str(cdir / "nt_msg.db"))
            try:
                row = mconn.execute(
                    'SELECT "40020", "40093" FROM c2c_msg_table WHERE "40013" IN (1, 2) AND "40020" != \'\' LIMIT 1'
                ).fetchone()
                if row:
                    self_nt_uid = str(row[0] or "")
                    if not self_name or self_name == self_uin:
                        self_name = str(row[1] or self_uin)
            finally:
                mconn.close()
        return {"self_uin": self_uin, "self_nt_uid": self_nt_uid, "self_name": self_name}

    @staticmethod
    def _load_incoming_peer_nicknames(
        mconn: sqlite3.Connection,
        *,
        peer_uid: str | None = None,
        self_nt_uid: str = "",
    ) -> dict[str, str]:
        """Resolve latest trusted incoming sender nickname (40093) per peer_uid when profile cache lacks one."""
        from chat_archive.contacts import is_fallback_identifier_title

        where = [
            '"40013" NOT IN (1, 2)',
            '"40021" IS NOT NULL',
            '"40021" != \'\'',
            '"40093" IS NOT NULL',
            'TRIM("40093") != \'\'',
        ]
        params: list[Any] = []
        if peer_uid is not None:
            where.append('"40021" = ?')
            params.append(str(peer_uid))

        sql = f"""
            SELECT "40021", "40020", "40030", "40033", "40093"
            FROM c2c_msg_table
            WHERE {" AND ".join(where)}
            ORDER BY CASE WHEN "40050" > 0 THEN 1 ELSE 0 END DESC, "40050" DESC, "40001" DESC
        """
        resolved: dict[str, str] = {}
        try:
            rows = mconn.execute(sql, params).fetchall()
        except Exception:
            return resolved

        for col_40021, col_40020, col_40030, _col_40033, col_40093 in rows:
            puid = str(col_40021 or "").strip()
            if not puid or puid in resolved:
                continue
            s_uid = str(col_40020 or "").strip()
            if not s_uid or s_uid != puid:
                continue
            if self_nt_uid and s_uid == self_nt_uid:
                continue
            puin = str(col_40030 or "").strip()
            cand = str(col_40093 or "").strip()
            if is_fallback_identifier_title(cand, puid, puin, "qq"):
                continue
            resolved[puid] = cand
        return resolved

    def list_sessions(
        self,
        query: str = "",
        chat_type: str = "all",
        *,
        cache_dir: Path | None = None,
        self_uin: str | None = None,
    ) -> list[dict[str, Any]]:
        if cache_dir is None:
            cache_dir, self_uin, _ = self._active_cache_dir()
        assert self_uin is not None
        msg_db = cache_dir / "nt_msg.db"
        if not msg_db.is_file():
            raise QQCollectorError("QQ 消息数据库缓存不存在，请先点击连接")

        profiles_by_uid: dict[str, dict[str, str]] = {}
        profiles_by_uin: dict[str, dict[str, str]] = {}
        prof_db = cache_dir / "profile_info.db"
        if prof_db.is_file():
            pconn = sqlite3.connect(str(prof_db))
            try:
                for uid, uin, nick, remark in pconn.execute(
                    'SELECT "1000", "1002", "20002", "20009" FROM profile_info_v6'
                ).fetchall():
                    info = {
                        "nt_uid": str(uid or ""),
                        "uin": str(uin or ""),
                        "nickname": str(nick or ""),
                        "remark": str(remark or ""),
                    }
                    if info["nt_uid"]:
                        profiles_by_uid[info["nt_uid"]] = info
                    if info["uin"]:
                        profiles_by_uin[info["uin"]] = info
            except Exception:
                pass
            finally:
                pconn.close()

        groups_meta: dict[str, dict[str, Any]] = {}
        grp_db = cache_dir / "group_info.db"
        if grp_db.is_file():
            gconn = sqlite3.connect(str(grp_db))
            try:
                for gcode, gname, gremark, mcnt in gconn.execute(
                    'SELECT "60001", "60007", "60026", "60006" FROM group_detail_info_ver1'
                ).fetchall():
                    groups_meta[str(gcode)] = {
                        "name": str(gname or ""),
                        "remark": str(gremark or ""),
                        "member_count": int(mcnt or 0),
                    }
            except Exception:
                pass
            finally:
                gconn.close()

        items: list[dict[str, Any]] = []
        identity = self._resolve_self_identity(cache_dir, self_uin)
        self_nt_uid = identity.get("self_nt_uid", "")
        mconn = sqlite3.connect(str(msg_db))
        try:
            if chat_type in ("all", "private"):
                from chat_archive.contacts import is_fallback_identifier_title

                incoming_nicks = self._load_incoming_peer_nicknames(mconn, self_nt_uid=self_nt_uid)
                rows = mconn.execute(
                    """
                    SELECT "40021" AS peer_uid, MAX("40030") AS peer_uin,
                           COUNT(*) AS cnt,
                           MIN(CASE WHEN "40050" > 0 THEN "40050" ELSE NULL END) AS min_ts,
                           MAX(CASE WHEN "40050" > 0 THEN "40050" ELSE NULL END) AS max_ts
                    FROM c2c_msg_table
                    WHERE "40021" IS NOT NULL AND "40021" != ''
                    GROUP BY "40021"
                    """
                ).fetchall()
                for peer_uid, peer_uin, cnt, min_ts, max_ts in rows:
                    puid = str(peer_uid or "").strip()
                    if not puid:
                        continue
                    puin = str(peer_uin or "").strip()
                    prof = profiles_by_uid.get(puid) or profiles_by_uin.get(puin) or {}
                    effective_puin = puin or prof.get("uin") or ""
                    raw_rem = str(prof.get("remark") or "").strip()
                    raw_nick = str(prof.get("nickname") or "").strip()
                    effective_rem = "" if is_fallback_identifier_title(raw_rem, puid, effective_puin, "qq") else raw_rem
                    effective_nick = "" if is_fallback_identifier_title(raw_nick, puid, effective_puin, "qq") else raw_nick
                    if not effective_nick:
                        effective_nick = incoming_nicks.get(puid, "")
                    title = effective_rem or effective_nick or effective_puin or puid
                    items.append(
                        {
                            "platform": "qq",
                            "external_chat_id": puid,
                            "peer_uin": effective_puin,
                            "chat_type": "private",
                            "title": title,
                            "nickname": effective_nick,
                            "remark": effective_rem,
                            "message_count": int(cnt or 0),
                            "first_time_ms": int(min_ts or 0) * 1000 if int(min_ts or 0) > 0 else 0,
                            "last_time_ms": int(max_ts or 0) * 1000 if int(max_ts or 0) > 0 else 0,
                            "member_count": 2,
                        }
                    )

            if chat_type in ("all", "group"):
                rows = mconn.execute(
                    """
                    SELECT COALESCE(NULLIF("40021", ''), CAST("40030" AS TEXT)) AS gid,
                           MAX("40030") AS gcode,
                           COUNT(*) AS cnt,
                           MIN(CASE WHEN "40050" > 0 THEN "40050" ELSE NULL END) AS min_ts,
                           MAX(CASE WHEN "40050" > 0 THEN "40050" ELSE NULL END) AS max_ts
                    FROM group_msg_table
                    WHERE COALESCE(NULLIF("40021", ''), CAST("40030" AS TEXT)) != ''
                    GROUP BY gid
                    """
                ).fetchall()
                for gid, gcode, cnt, min_ts, max_ts in rows:
                    gid_s = str(gid or "").strip()
                    if not gid_s or gid_s == "0":
                        continue
                    gm = groups_meta.get(gid_s) or groups_meta.get(str(gcode or "")) or {}
                    title = gm.get("remark") or gm.get("name") or f"群 {gid_s}"
                    items.append(
                        {
                            "platform": "qq",
                            "external_chat_id": gid_s,
                            "peer_uin": str(gcode or gid_s),
                            "chat_type": "group",
                            "title": title,
                            "nickname": gm.get("name") or "",
                            "remark": gm.get("remark") or "",
                            "message_count": int(cnt or 0),
                            "first_time_ms": int(min_ts or 0) * 1000 if int(min_ts or 0) > 0 else 0,
                            "last_time_ms": int(max_ts or 0) * 1000 if int(max_ts or 0) > 0 else 0,
                            "member_count": int(gm.get("member_count") or 0),
                        }
                    )
        finally:
            mconn.close()

        q = query.strip().lower()
        if q:
            items = [
                it
                for it in items
                if q in it["title"].lower()
                or q in it["external_chat_id"].lower()
                or q in it["peer_uin"].lower()
                or q in it["nickname"].lower()
                or q in it["remark"].lower()
            ]
        items.sort(key=lambda x: (x["last_time_ms"], x["message_count"]), reverse=True)
        return items

    def _get_media_index(
        self,
        nt_data_dir: Path | None,
        *,
        force_refresh: bool = False,
        progress_cb: Callable[..., None] | None = None,
    ) -> QQMediaIndex:
        key = str(nt_data_dir) if nt_data_dir else ""
        if force_refresh or key not in self._media_index_cache:
            idx = QQMediaIndex(nt_data_dir)
            idx.build(progress_cb=progress_cb)
            self._media_index_cache[key] = idx
        return self._media_index_cache[key]

    def refresh_media_index(self, nt_data_dir: Path | None = None) -> QQMediaIndex | None:
        """Force re-scan of Tencent Files/<uin>/nt_qq/nt_data on disk."""
        target_dir = nt_data_dir
        if target_dir is None:
            try:
                _cdir, _uin, detected_nt_data = self._active_cache_dir()
                target_dir = detected_nt_data
            except QQCollectorError:
                rt = detect_qq_runtime()
                if rt.get("nt_data_dir"):
                    target_dir = Path(str(rt["nt_data_dir"]))
        if target_dir is None or not target_dir.is_dir():
            return None
        return self._get_media_index(target_dir, force_refresh=True)

    def resolve_media_hint(
        self,
        hint: dict[str, Any],
        *,
        force_refresh_index: bool = False,
        nt_data_dir_override: Path | None = None,
    ) -> tuple[Path | None, str | None]:
        """Resolve one QQ media_hint against local disk cache, returning (path, failure_reason)."""
        nt_dir = nt_data_dir_override
        if nt_dir is None:
            try:
                _cdir, _uin, active_nt = self._active_cache_dir()
                nt_dir = active_nt
            except QQCollectorError:
                rt = detect_qq_runtime()
                if rt.get("nt_data_dir"):
                    nt_dir = Path(str(rt["nt_data_dir"]))
        if nt_dir is None or not nt_dir.is_dir():
            return None, "QQ_NT_DATA_DIR_UNAVAILABLE"
        idx = self._get_media_index(nt_dir, force_refresh=force_refresh_index)
        resolved = idx.resolve(hint)
        if resolved is not None and resolved.is_file():
            return resolved, None
        return None, "QQ_LOCAL_MEDIA_NOT_CACHED"

    def get_contact_profiles(self) -> list[dict[str, str]]:
        """Return contact profiles keyed by peer nt_uid & uin for safe DB backfill."""
        from chat_archive.contacts import is_fallback_identifier_title

        cdir, self_uin, _nt = self._active_cache_dir()
        identity = self._resolve_self_identity(cdir, self_uin)
        self_nt_uid = identity.get("self_nt_uid", "")
        profiles: list[dict[str, str]] = []
        uid_to_uin: dict[str, str] = {}
        incoming_nicks: dict[str, str] = {}
        seen_uids: set[str] = set()
        msg_db = cdir / "nt_msg.db"
        if msg_db.is_file():
            mconn = sqlite3.connect(str(msg_db))
            try:
                for puid, puin in mconn.execute(
                    'SELECT "40021", MAX("40030") FROM c2c_msg_table WHERE "40021" IS NOT NULL AND "40021" != \'\' GROUP BY "40021"'
                ).fetchall():
                    if puid:
                        uid_to_uin[str(puid)] = str(puin or "")
                incoming_nicks = self._load_incoming_peer_nicknames(mconn, self_nt_uid=self_nt_uid)
            except Exception:
                pass
            finally:
                mconn.close()
        prof_db = cdir / "profile_info.db"
        if prof_db.is_file():
            pconn = sqlite3.connect(str(prof_db))
            try:
                for uid, uin, nick, remark in pconn.execute(
                    'SELECT "1000", "1002", "20002", "20009" FROM profile_info_v6'
                ).fetchall():
                    uid_s = str(uid or "").strip()
                    uin_s = str(uin or "").strip() or uid_to_uin.get(uid_s, "")
                    if not uid_s and not uin_s:
                        continue
                    nick_s = str(nick or "").strip()
                    rem_s = str(remark or "").strip()
                    if is_fallback_identifier_title(nick_s, uid_s, uin_s, "qq"):
                        nick_s = ""
                    if not nick_s and uid_s in incoming_nicks:
                        nick_s = incoming_nicks[uid_s]
                    if uid_s:
                        seen_uids.add(uid_s)
                    profiles.append(
                        {
                            "external_chat_id": uid_s or uin_s,
                            "peer_uin": uin_s,
                            "nickname": nick_s,
                            "remark": rem_s,
                        }
                    )
            except Exception:
                pass
            finally:
                pconn.close()
        for uid_s, nick_s in incoming_nicks.items():
            if uid_s not in seen_uids and nick_s:
                profiles.append(
                    {
                        "external_chat_id": uid_s,
                        "peer_uin": uid_to_uin.get(uid_s, ""),
                        "nickname": nick_s,
                        "remark": "",
                    }
                )
        grp_db = cdir / "group_info.db"
        if grp_db.is_file():
            gconn = sqlite3.connect(str(grp_db))
            try:
                for gcode, gname, gremark in gconn.execute(
                    'SELECT "60001", "60007", "60026" FROM group_detail_info_ver1'
                ).fetchall():
                    gs = str(gcode or "").strip()
                    if not gs:
                        continue
                    profiles.append(
                        {
                            "external_chat_id": gs,
                            "peer_uin": gs,
                            "nickname": str(gname or "").strip(),
                            "remark": str(gremark or "").strip(),
                        }
                    )
            except Exception:
                pass
            finally:
                gconn.close()
        return profiles

    def build_normalized_package(
        self,
        external_chat_id: str,
        chat_type: str,
        *,
        start_ms: int | None = None,
        end_ms: int | None = None,
        include_media: bool = True,
        media_types: list[str] | None = None,
        title_hint: str | None = None,
        limit: int | None = None,
        progress_cb: Callable[..., None] | None = None,
    ) -> NormalizedPackage:
        cdir, self_uin, nt_data_dir = self._active_cache_dir()
        identity = self._resolve_self_identity(cdir, self_uin)
        self_name = identity["self_name"]
        media_idx = self._get_media_index(nt_data_dir, progress_cb=progress_cb) if include_media else None
        allowed_media = {m.strip().lower() for m in media_types} if media_types else {"image", "video", "voice", "file"}

        # Load member profiles & group metadata
        profiles_by_uid: dict[str, dict[str, str]] = {}
        prof_db = cdir / "profile_info.db"
        if prof_db.is_file():
            pconn = sqlite3.connect(str(prof_db))
            try:
                for uid, uin, nick, remark in pconn.execute(
                    'SELECT "1000", "1002", "20002", "20009" FROM profile_info_v6'
                ).fetchall():
                    if uid:
                        profiles_by_uid[str(uid)] = {
                            "uin": str(uin or ""),
                            "nickname": str(nick or ""),
                            "remark": str(remark or ""),
                        }
            except Exception:
                pass
            finally:
                pconn.close()

        is_group = chat_type == "group"
        group_title = title_hint or ""
        group_member_count = 0
        group_cards: dict[str, dict[str, str]] = {}
        if is_group and (cdir / "group_info.db").is_file():
            gconn = sqlite3.connect(str(cdir / "group_info.db"))
            try:
                if external_chat_id.isdigit():
                    g_row = gconn.execute(
                        'SELECT "60007", "60026", "60006" FROM group_detail_info_ver1 WHERE "60001" = ? LIMIT 1',
                        (int(external_chat_id),),
                    ).fetchone()
                    if g_row:
                        group_title = str(g_row[1] or g_row[0] or group_title or external_chat_id)
                        group_member_count = int(g_row[2] or 0)
                    for uid, uin, card, nick, is_admin in gconn.execute(
                        'SELECT "1000", "1002", "64003", "20002", "64010" FROM group_member3 WHERE "60001" = ?',
                        (int(external_chat_id),),
                    ).fetchall():
                        if uid:
                            group_cards[str(uid)] = {
                                "uin": str(uin or ""),
                                "card": str(card or ""),
                                "nickname": str(nick or ""),
                                "role": "admin" if is_admin == 1 else "member",
                            }
            except Exception:
                pass
            finally:
                gconn.close()

        tbl = "group_msg_table" if is_group else "c2c_msg_table"
        where_parts = ['("40021" = ? OR CAST("40030" AS TEXT) = ?)' if is_group else '"40021" = ?']
        params: list[Any] = [external_chat_id, external_chat_id] if is_group else [external_chat_id]
        if start_ms is not None:
            where_parts.append('"40050" >= ?')
            params.append(int(start_ms) // 1000)
        if end_ms is not None:
            where_parts.append('"40050" <= ?')
            params.append(int(end_ms) // 1000)

        order_limit = ""
        if limit is not None and limit > 0:
            order_limit = f" ORDER BY \"40050\" DESC, \"40001\" DESC LIMIT {int(limit)}"
        else:
            order_limit = ' ORDER BY "40050" ASC, "40001" ASC'

        sql = f"""
            SELECT "40001", "40003", "40011", "40013", "40020", "40021",
                   "40030", "40033", "40050", "40090", "40093", "40800"
            FROM "{tbl}"
            WHERE {" AND ".join(where_parts)}
            {order_limit}
        """
        mconn = sqlite3.connect(str(cdir / "nt_msg.db"))
        try:
            raw_rows = mconn.execute(sql, params).fetchall()
        finally:
            mconn.close()

        if limit is not None and limit > 0:
            raw_rows.reverse()

        member_map: dict[str, NormalizedMember] = {
            self_uin: NormalizedMember(platform="qq", external_uid=self_uin, display_name=self_name)
        }
        messages: list[NormalizedMessage] = []
        ts_values: list[int] = []
        declared_media_count = 0
        total_raw = len(raw_rows)
        if progress_cb is not None:
            progress_cb("decode", 0, total_raw, f"解析消息 0 / {total_raw:,}")

        for idx0, row in enumerate(raw_rows):
            msg_id_num, msg_seq, m11, m13, s_uid, _peer_col, _peer_uin, s_uin, ts_sec, card_90, nick_93, blob = row
            ext_id = str(msg_id_num)
            ts_ms = int(ts_sec or 0) * 1000
            ts_values.append(ts_ms)
            sender_uid = str(s_uid or s_uin or "").strip() or (self_uin if m13 in (1, 2) else external_chat_id)
            gm = group_cards.get(sender_uid) or {}
            prof = profiles_by_uid.get(sender_uid) or {}
            display_name = (
                gm.get("card")
                or str(card_90 or "").strip()
                or prof.get("remark")
                or prof.get("nickname")
                or gm.get("nickname")
                or str(nick_93 or "").strip()
                or (self_name if m13 in (1, 2) else str(s_uin or sender_uid))
            )
            member_map[sender_uid] = NormalizedMember(
                platform="qq",
                external_uid=sender_uid,
                display_name=prof.get("nickname") or gm.get("nickname") or display_name,
                remark_name=prof.get("remark") or gm.get("card") or None,
                role=gm.get("role") or "member",
            )

            decoded = decode_qq_40800(
                blob,
                msg_type_outer=int(m11) if m11 is not None else None,
                recalled_flag=(int(m11 or 0) == 17 and int(m13 or 0) == 3),
            )

            media_refs: list[NormalizedMediaRef] = []
            if include_media and decoded.media_hints:
                for r_idx, hint in enumerate(decoded.media_hints):
                    mkind = str(hint.get("media_type") or "image").lower()
                    if mkind not in allowed_media:
                        continue
                    declared_media_count += 1
                    resolved_path = media_idx.resolve(hint) if media_idx is not None else None
                    source_key = (
                        str(resolved_path.resolve())
                        if resolved_path is not None
                        else f"qq://{self_uin}/{ext_id}/{r_idx}/{hint.get('md5_hex') or hint.get('filename') or 'missing'}"
                    )
                    media_refs.append(
                        NormalizedMediaRef(
                            source_record_index=idx0,
                            resource_index=r_idx,
                            media_type=mkind,
                            source_path=str(resolved_path.resolve()) if resolved_path is not None else None,
                            expected_present=resolved_path is not None,
                            error_code=None if resolved_path is not None else "QQ_LOCAL_MEDIA_NOT_CACHED",
                            expected_sha256=None,
                            file_size=int(hint.get("file_size") or 0),
                            source_key=source_key,
                        )
                    )

            payload_meta = {
                "msg_id": ext_id,
                "seq": int(msg_seq or 0),
                "msg_type_raw": int(m11 or 0),
                "direction": int(m13 or 0),
                "is_self": bool(m13 in (1, 2)),
                "sender_uid": sender_uid,
                "sender_uin": str(s_uin or ""),
                "timestamp_ms": ts_ms,
                "msg_type": decoded.msg_type,
                "content_text": decoded.content_text,
                "media_hints": decoded.media_hints,
            }
            payload_json = json.dumps(payload_meta, ensure_ascii=False, sort_keys=True)
            # Authored spans are derived metadata. Preserve the original source fingerprint
            # so upgrading an existing archive cannot create false edit events.
            source_hash = sha256_text(payload_json)
            if decoded.msg_type == "text" and decoded.authored_text != decoded.content_text:
                payload_meta["authored_text"] = decoded.authored_text
                payload_json = json.dumps(payload_meta, ensure_ascii=False, sort_keys=True)
            messages.append(
                NormalizedMessage(
                    source_record_index=idx0,
                    external_msg_id=ext_id,
                    id_stability="stable",
                    sender_uid=sender_uid,
                    sender_name_snapshot=display_name,
                    timestamp_ms=ts_ms,
                    msg_type="system" if m11 == 19 and decoded.content_text.startswith("[通话]") else decoded.msg_type,
                    content_text=decoded.content_text,
                    reply_to_external_id=decoded.reply_to_external_id,
                    mentions=decoded.mentions,
                    status="recalled" if decoded.recalled else "active",
                    content_hash=source_hash,
                    raw_payload_json=payload_json,
                    media_refs=media_refs,
                )
            )
            if progress_cb is not None and ((idx0 + 1) % 500 == 0 or (idx0 + 1) == total_raw):
                progress_cb("decode", idx0 + 1, total_raw, f"解析消息 {idx0 + 1:,} / {total_raw:,}")

        peer_remark = ""
        peer_nickname = ""
        peer_uin_val = ""
        if not is_group:
            from chat_archive.contacts import is_fallback_identifier_title

            self_nt_uid = identity.get("self_nt_uid", "")
            peer_prof = profiles_by_uid.get(external_chat_id) or {}
            raw_rem = str(peer_prof.get("remark") or "").strip()
            raw_nick = str(peer_prof.get("nickname") or "").strip()
            peer_uin_val = peer_prof.get("uin") or ""
            if not peer_uin_val and raw_rows:
                # raw_rows col 6 is 40030 (peer uin)
                for rr in raw_rows:
                    if rr[6]:
                        peer_uin_val = str(rr[6])
                        break

            peer_remark = "" if is_fallback_identifier_title(raw_rem, external_chat_id, peer_uin_val, "qq") else raw_rem
            peer_nickname = "" if is_fallback_identifier_title(raw_nick, external_chat_id, peer_uin_val, "qq") else raw_nick
            if not peer_nickname:
                # Scan newest-first incoming raw_rows with stable peer UID match before querying nt_msg.db
                for rr in reversed(raw_rows):
                    m13_val = int(rr[3] or 0)
                    s_uid_val = str(rr[4] or "").strip()
                    nick_cand = str(rr[10] or "").strip()
                    if m13_val in (1, 2):
                        continue
                    if not s_uid_val or s_uid_val != external_chat_id:
                        continue
                    if self_nt_uid and s_uid_val == self_nt_uid:
                        continue
                    if not is_fallback_identifier_title(nick_cand, external_chat_id, peer_uin_val, "qq"):
                        peer_nickname = nick_cand
                        break
            if not peer_nickname and (cdir / "nt_msg.db").is_file():
                mconn2 = sqlite3.connect(str(cdir / "nt_msg.db"))
                try:
                    peer_nickname = self._load_incoming_peer_nicknames(
                        mconn2, peer_uid=external_chat_id, self_nt_uid=self_nt_uid
                    ).get(external_chat_id, "")
                finally:
                    mconn2.close()

            hint_val = str(title_hint or "").strip()
            trusted_hint = "" if is_fallback_identifier_title(hint_val, external_chat_id, peer_uin_val, "qq") else hint_val
            title = peer_remark or peer_nickname or trusted_hint or peer_uin_val or external_chat_id
            existing_mem = member_map.get(external_chat_id)
            if existing_mem is None:
                member_map[external_chat_id] = NormalizedMember(
                    platform="qq",
                    external_uid=external_chat_id,
                    display_name=peer_nickname or peer_uin_val or title,
                    remark_name=peer_remark or None,
                )
            else:
                if peer_nickname and is_fallback_identifier_title(existing_mem.display_name, external_chat_id, peer_uin_val, "qq"):
                    existing_mem.display_name = peer_nickname
                if peer_remark and not existing_mem.remark_name:
                    existing_mem.remark_name = peer_remark
            member_count = max(2, len(member_map))
        else:
            peer_uin_val = external_chat_id
            title = group_title or title_hint or f"群 {external_chat_id}"
            member_count = max(group_member_count, len(member_map))

        valid_ts = [t for t in ts_values if t > 0]
        win_start = start_ms if (start_ms is not None and start_ms > 0) else (min(valid_ts) if valid_ts else None)
        win_end = end_ms if (end_ms is not None and end_ms > 0) else (max(valid_ts) if valid_ts else None)
        source_uri = f"qq://direct/{self_uin}/{'group' if is_group else 'private'}/{external_chat_id}"
        pkg_sha = sha256_text(
            f"{source_uri}|{win_start}|{win_end}|{len(messages)}|{messages[0].external_msg_id if messages else ''}|{messages[-1].external_msg_id if messages else ''}"
        )

        return NormalizedPackage(
            source_type="qq_direct",
            source_uri=source_uri,
            package_sha256=pkg_sha,
            account=NormalizedAccount(platform="qq", external_uid=self_uin, nickname=self_name),
            conversation=NormalizedConversation(
                platform="qq",
                external_chat_id=external_chat_id,
                chat_type="group" if is_group else "private",
                title=title,
                member_count=member_count,
                contact_remark=peer_remark,
                contact_nickname=peer_nickname,
                peer_uin=peer_uin_val,
            ),
            members=list(member_map.values()),
            messages=messages,
            window_start_ms=win_start,
            window_end_ms=win_end,
            orphan_files=[],
            declared_media_count=declared_media_count,
        )
