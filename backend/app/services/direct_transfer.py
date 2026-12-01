import os
import stat
import time
import uuid
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, List, Optional, Callable, Set, Tuple

from .hasher import (
    compute_file_hash,
    compute_multipoint_fingerprint,
    compute_quick_fingerprint,
    build_deterministic_temp_path,
    stream_copy_resilient,
)


def _norm_abs(p: Path) -> str:
    return os.path.abspath(str(p))


class DirectTransferPlanner:
    """
    通用文件直传规划器：
    - 遍历指定的源文件或源文件夹（支持任意格式）；
    - 提前发现多源映射同一目标冲突，自动改名保留；
    - 遇到同名不同内容默认改名保留两份，绝不先删旧文件；
    - 严禁静默吞掉权限/读取错误：所有扫描异常均标记为 ERROR 明细显式报告。
    """
    def __init__(
        self,
        sources: List[str],
        target_dir: str,
        conflict_mode: str = "SKIP_IDENTICAL",  # SKIP_IDENTICAL, OVERWRITE, RENAME
        preserve_structure: bool = True
    ):
        self.sources = [s.strip() for s in sources if s and s.strip()]
        self.target_dir = Path(target_dir.strip())
        self.conflict_mode = conflict_mode
        self.preserve_structure = preserve_structure

    def plan(self) -> Dict[str, Any]:
        if not self.sources:
            raise ValueError("未指定任何源文件或源文件夹")
        if not str(self.target_dir).strip():
            raise ValueError("未指定目标 NAS 目录")

        items: List[Dict[str, Any]] = []
        item_id = 1
        target_path_registry: Dict[str, str] = {}

        for src_str in self.sources:
            src_path = Path(src_str)
            if not src_path.exists():
                raise FileNotFoundError(f"源路径不存在: {src_str}")

            if src_path.is_file():
                rel_path = src_path.name
                item = self._safe_create_item(item_id, src_path, rel_path, target_path_registry)
                items.append(item)
                item_id += 1
            elif src_path.is_dir():
                base_dir = src_path
                base_prefix = base_dir.name if base_dir.name else (base_dir.drive.rstrip(":\\") or "Root")

                def _on_walk_error(os_err: OSError):
                    nonlocal item_id
                    err_path = getattr(os_err, "filename", str(base_dir))
                    items.append({
                        "id": item_id,
                        "source_path": str(err_path),
                        "relative_path": os.path.basename(str(err_path)) or str(err_path),
                        "target_path": _norm_abs(self.target_dir / "_unreadable"),
                        "file_name": os.path.basename(str(err_path)) or str(err_path),
                        "file_size": 0,
                        "formatted_size": "0 B",
                        "exists_in_target": False,
                        "action": "ERROR",
                        "note": f"目录无法访问或读取失败: {os_err}"
                    })
                    item_id += 1

                for root, dirs, files in os.walk(base_dir, onerror=_on_walk_error):
                    dirs[:] = [
                        d for d in dirs
                        if d.lower() not in {"$recycle.bin", "system volume information"}
                    ]
                    for f in files:
                        if f.startswith("~$") or f.lower() in ("desktop.ini", "thumbs.db", ".ds_store"):
                            continue
                        file_path = Path(root) / f
                        if self.preserve_structure:
                            rel_path = str(Path(base_prefix) / file_path.relative_to(base_dir))
                        else:
                            rel_path = file_path.name

                        item = self._safe_create_item(item_id, file_path, rel_path, target_path_registry)
                        items.append(item)
                        item_id += 1

        total_files = len(items)
        total_bytes = sum(it["file_size"] for it in items)
        skip_count = sum(1 for it in items if it["action"] == "SKIP_IDENTICAL")
        error_count = sum(1 for it in items if it["action"] == "ERROR")
        conflict_count = sum(1 for it in items if it["action"] in ("RESOLVE_CONFLICT", "RENAME"))
        copy_count = sum(1 for it in items if it["action"] in ("COPY", "RESOLVE_CONFLICT", "RENAME", "OVERWRITE"))
        copy_bytes = sum(it["file_size"] for it in items if it["action"] in ("COPY", "RESOLVE_CONFLICT", "RENAME", "OVERWRITE"))

        plan_id = f"plan_{uuid.uuid4().hex[:10]}"

        return {
            "plan_id": plan_id,
            "created_at": datetime.now().isoformat(),
            "target_dir": _norm_abs(self.target_dir),
            "conflict_mode": self.conflict_mode,
            "preserve_structure": self.preserve_structure,
            "total_files": total_files,
            "total_bytes": total_bytes,
            "formatted_total_size": self._format_size(total_bytes),
            "copy_files": copy_count,
            "copy_bytes": copy_bytes,
            "formatted_copy_size": self._format_size(copy_bytes),
            "skip_files": skip_count,
            "conflict_files": conflict_count,
            "error_files": error_count,
            "items": items
        }

    def _safe_create_item(
        self,
        item_id: int,
        src_file: Path,
        rel_path: str,
        target_path_registry: Dict[str, str]
    ) -> Dict[str, Any]:
        try:
            return self._create_item(item_id, src_file, rel_path, target_path_registry)
        except (PermissionError, OSError) as err:
            return {
                "id": item_id,
                "source_path": _norm_abs(src_file),
                "relative_path": rel_path.replace("\\", "/"),
                "target_path": _norm_abs(self.target_dir / rel_path),
                "file_name": src_file.name,
                "file_size": 0,
                "formatted_size": "0 B",
                "exists_in_target": False,
                "action": "ERROR",
                "note": f"源文件读取受限或损坏: {err}"
            }

    def _make_unique_target(self, rel_p: Path, tag: str, registry: Dict[str, str]) -> Tuple[str, Path]:
        while True:
            unique_suffix = uuid.uuid4().hex[:6]
            new_stem = f"{rel_p.stem}_{tag}_{unique_suffix}"
            new_rel = str(rel_p.parent / f"{new_stem}{rel_p.suffix}") if rel_p.parent != Path(".") else f"{new_stem}{rel_p.suffix}"
            cand_target = self.target_dir / new_rel
            cand_key = os.path.normcase(_norm_abs(cand_target))
            if cand_key not in registry and not cand_target.exists():
                return new_rel, cand_target

    def _create_item(
        self,
        item_id: int,
        src_file: Path,
        rel_path: str,
        target_path_registry: Dict[str, str]
    ) -> Dict[str, Any]:
        file_size = src_file.stat().st_size
        target_file = self.target_dir / rel_path
        rel_p = Path(rel_path)

        # 1. 多源映射到同一目标提前发现
        target_norm_key = os.path.normcase(_norm_abs(target_file))
        if target_norm_key in target_path_registry:
            rel_path, target_file = self._make_unique_target(rel_p, "collision", target_path_registry)
            target_norm_key = os.path.normcase(_norm_abs(target_file))
            target_path_registry[target_norm_key] = _norm_abs(src_file)
            return {
                "id": item_id,
                "source_path": _norm_abs(src_file),
                "relative_path": rel_path.replace("\\", "/"),
                "target_path": _norm_abs(target_file),
                "file_name": src_file.name,
                "file_size": file_size,
                "formatted_size": self._format_size(file_size),
                "exists_in_target": False,
                "action": "RESOLVE_CONFLICT",
                "note": "多个源文件映射到同一目标路径，已提前自动改名保留两份"
            }

        # 2. 检查 NAS 目标磁盘上是否已有同名文件
        exists = target_file.exists()
        action = "COPY"
        exist_reason = "新文件写入"

        if exists:
            try:
                target_size = target_file.stat().st_size
            except OSError as stat_err:
                rel_path, target_file = self._make_unique_target(rel_p, "conflict", target_path_registry)
                target_norm_key = os.path.normcase(_norm_abs(target_file))
                target_path_registry[target_norm_key] = _norm_abs(src_file)
                return {
                    "id": item_id,
                    "source_path": _norm_abs(src_file),
                    "relative_path": rel_path.replace("\\", "/"),
                    "target_path": _norm_abs(target_file),
                    "file_name": src_file.name,
                    "file_size": file_size,
                    "formatted_size": self._format_size(file_size),
                    "exists_in_target": True,
                    "action": "RESOLVE_CONFLICT",
                    "note": f"目标同名文件属性无法读取 ({stat_err})，为保护已有数据已改名保留两份"
                }

            if self.conflict_mode == "SKIP_IDENTICAL":
                if target_size == file_size:
                    src_qfp = compute_quick_fingerprint(str(src_file))
                    dst_qfp = compute_quick_fingerprint(str(target_file))
                    if src_qfp and dst_qfp and src_qfp == dst_qfp:
                        action = "SKIP_IDENTICAL"
                        exist_reason = "按指纹判断重复（文件大小与首中尾指纹一致），自动跳过"
                    else:
                        rel_path, target_file = self._make_unique_target(rel_p, "conflict", target_path_registry)
                        action = "RESOLVE_CONFLICT"
                        exist_reason = (
                            "目标存在不同内容的同名文件，已自动改名保留两份"
                            if (src_qfp and dst_qfp)
                            else "文件指纹读取受限，为保护数据绝不覆盖，已自动改名保留两份"
                        )
                else:
                    rel_path, target_file = self._make_unique_target(rel_p, "conflict", target_path_registry)
                    action = "RESOLVE_CONFLICT"
                    exist_reason = f"目标已存在同名文件 (大小不同: {self._format_size(target_size)})，已自动改名保留两份"
            elif self.conflict_mode == "RENAME":
                rel_path, target_file = self._make_unique_target(rel_p, "conflict", target_path_registry)
                action = "RENAME"
                exist_reason = "目标已存在同名文件，已按设定自动改名保留两份"
            else:
                action = "OVERWRITE"
                exist_reason = "用户显式选择覆盖目标同名文件（写入校验通过后原子替换）"

        target_norm_key = os.path.normcase(_norm_abs(target_file))
        target_path_registry[target_norm_key] = _norm_abs(src_file)

        return {
            "id": item_id,
            "source_path": _norm_abs(src_file),
            "relative_path": rel_path.replace("\\", "/"),
            "target_path": _norm_abs(target_file),
            "file_name": src_file.name,
            "file_size": file_size,
            "formatted_size": self._format_size(file_size),
            "exists_in_target": exists,
            "action": action,
            "note": exist_reason
        }

    @staticmethod
    def _format_size(size_bytes: int) -> str:
        if size_bytes < 1024:
            return f"{size_bytes} B"
        elif size_bytes < 1024 * 1024:
            return f"{size_bytes / 1024:.2f} KB"
        elif size_bytes < 1024 * 1024 * 1024:
            return f"{size_bytes / (1024 * 1024):.2f} MB"
        else:
            return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"


class DirectTransferPipeline:
    """
    高可靠双缓冲通用直传执行管道：
    - 大文件 (>64MB) 免除冗余全量源哈希计算，直接走双缓冲流传输 + 多点加密抽检，断点续传瞬间启动；
    - 小文件 (<=64MB) 完整计算并比对 100% 全量 BLAKE2b 哈希；
    - 支持任务重启后继续传输（跳过已完成且目标存在的项目）；
    - 绝不漏报扫描期不可读异常文件。
    """
    def __init__(
        self,
        task_id: str,
        items: List[Dict[str, Any]],
        cancel_check: Optional[Callable[[], bool]] = None
    ):
        self.task_id = task_id
        self.items = items
        self.cancel_check = cancel_check
        self.is_cancelled = False

    def execute(
        self,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
        state_persist_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        total_items = len(self.items)
        total_bytes = sum(
            int(it.get("file_size", 0))
            for it in self.items
            if it.get("action") not in ("SKIP_IDENTICAL", "ERROR")
        )
        copied_bytes = 0
        success_count = 0
        fail_count = 0
        skip_count = 0
        conflict_count = 0
        error_summary_list = []
        created_dirs: Set[str] = set()
        LARGE_FILE_THRESHOLD = 64 * 1024 * 1024

        start_time = time.time()

        for idx, item in enumerate(self.items):
            if self.cancel_check and self.cancel_check():
                self.is_cancelled = True
                break

            action = item.get("action", "COPY")
            source_path = item["source_path"]
            target_path = item["target_path"]
            file_size = int(item.get("file_size") or 0)
            file_name = item.get("file_name") or Path(source_path).name

            # 恢复执行时，跳过先前已成功核验落盘且目标文件仍存在的项目
            if item.get("transfer_status") == "COMPLETED" and target_path and os.path.exists(target_path):
                success_count += 1
                copied_bytes += file_size
                if action in ("RESOLVE_CONFLICT", "RENAME"):
                    conflict_count += 1
                continue

            if action == "ERROR":
                fail_count += 1
                err_note = item.get("note") or "扫描阶段读取失败"
                item["transfer_status"] = "FAILED"
                item["verify_desc"] = err_note
                error_summary_list.append(f"[{file_name}] {err_note}")
                continue

            if action in ("RESOLVE_CONFLICT", "RENAME"):
                conflict_count += 1

            if action == "SKIP_IDENTICAL":
                skip_count += 1
                item["transfer_status"] = "SKIPPED"
                item["verify_level"] = "FINGERPRINT_SKIP"
                item["verify_desc"] = "按指纹判断重复，自动跳过"
                if progress_callback:
                    progress_callback({
                        "task_id": self.task_id,
                        "phase": "TRANSFERRING",
                        "current_index": idx + 1,
                        "total_files": total_items,
                        "current_file": file_name,
                        "copied_bytes": copied_bytes,
                        "total_bytes": total_bytes,
                        "speed_mb": 0.0,
                        "success_count": success_count,
                        "fail_count": fail_count,
                        "skip_count": skip_count,
                        "status": "IN_PROGRESS",
                        "verify_desc": item["verify_desc"]
                    })
                continue

            target_file = Path(target_path)
            temp_file = build_deterministic_temp_path(source_path, file_size, target_file)
            is_large_file = file_size > LARGE_FILE_THRESHOLD

            try:
                parent_str = str(target_file.parent)
                if parent_str not in created_dirs:
                    target_file.parent.mkdir(parents=True, exist_ok=True)
                    created_dirs.add(parent_str)

                if not os.path.exists(source_path):
                    raise FileNotFoundError(f"源文件不存在或无法读取: {source_path}")

                src_stat = os.stat(source_path)

                def _on_chunk(delta_bytes: int, speed_mb: float):
                    nonlocal copied_bytes
                    copied_bytes = max(0, copied_bytes + delta_bytes)
                    if progress_callback:
                        progress_callback({
                            "task_id": self.task_id,
                            "phase": "TRANSFERRING",
                            "current_index": idx + 1,
                            "total_files": total_items,
                            "current_file": file_name,
                            "copied_bytes": copied_bytes,
                            "total_bytes": total_bytes,
                            "speed_mb": round(speed_mb, 2),
                            "success_count": success_count,
                            "fail_count": fail_count,
                            "skip_count": skip_count,
                            "status": "IN_PROGRESS"
                        })

                def _on_retry(attempt: int, max_attempts: int, err_detail: str):
                    if progress_callback:
                        progress_callback({
                            "task_id": self.task_id,
                            "phase": "TRANSFERRING",
                            "current_index": idx + 1,
                            "total_files": total_items,
                            "current_file": f"{file_name} (网络波动重试中 {attempt}/{max_attempts}...)",
                            "copied_bytes": copied_bytes,
                            "total_bytes": total_bytes,
                            "speed_mb": 0.0,
                            "success_count": success_count,
                            "fail_count": fail_count,
                            "skip_count": skip_count,
                            "status": "IN_PROGRESS"
                        })

                # 大文件 (>64MB) 后置走多点加密抽检，无需在拷贝期白算全量 src_hasher
                computed_src_hash, _, was_cancelled = stream_copy_resilient(
                    source_path=source_path,
                    temp_file=temp_file,
                    file_size=file_size,
                    compute_source_hash=(not is_large_file),
                    max_retries=5,
                    cancel_check=self.cancel_check,
                    on_chunk_copied=_on_chunk,
                    on_retry=_on_retry,
                )

                if was_cancelled:
                    self.is_cancelled = True
                    if file_size <= 16 * 1024 * 1024 and temp_file.exists():
                        try:
                            temp_file.unlink(missing_ok=True)
                        except OSError:
                            pass
                    break

                if progress_callback:
                    progress_callback({
                        "task_id": self.task_id,
                        "phase": "VERIFYING",
                        "current_index": idx + 1,
                        "total_files": total_items,
                        "current_file": file_name,
                        "copied_bytes": copied_bytes,
                        "total_bytes": total_bytes,
                        "speed_mb": 0.0,
                        "success_count": success_count,
                        "fail_count": fail_count,
                        "skip_count": skip_count,
                        "status": "IN_PROGRESS"
                    })

                if not temp_file.exists():
                    raise FileNotFoundError(f"目标临时文件丢失: {temp_file}")

                target_stat = temp_file.stat()
                if target_stat.st_size != file_size:
                    try:
                        temp_file.unlink(missing_ok=True)
                    except OSError:
                        pass
                    raise IOError(f"目标文件大小不匹配! 期望 {file_size} 字节 vs 实际写入 {target_stat.st_size} 字节")

                if is_large_file:
                    _, src_fp = compute_multipoint_fingerprint(source_path, cancel_check=self.cancel_check)
                    _, dst_fp = compute_multipoint_fingerprint(str(temp_file), cancel_check=self.cancel_check)
                    if src_fp != dst_fp:
                        try:
                            temp_file.unlink(missing_ok=True)
                        except OSError:
                            pass
                        raise IOError(f"目标文件多点指纹抽检不匹配! 源指纹: {src_fp[:16]} vs 目标指纹: {dst_fp[:16]}")
                    verify_level = "SAMPLE_FINGERPRINT"
                    verify_desc = "复制完成，抽检通过（文件大小与多点加密特征一致）"
                    target_hash_record = f"fp:{dst_fp}"
                else:
                    target_computed_hash = compute_file_hash(str(temp_file), cancel_check=self.cancel_check)
                    if target_computed_hash != computed_src_hash:
                        try:
                            temp_file.unlink(missing_ok=True)
                        except OSError:
                            pass
                        raise IOError(f"目标文件全量哈希校验失败! 源哈希: {str(computed_src_hash)[:16]} vs 目标哈希: {target_computed_hash[:16]}")
                    verify_level = "FULL_HASH"
                    verify_desc = "复制完成，全量哈希核验一致"
                    target_hash_record = target_computed_hash

                if self.cancel_check and self.cancel_check():
                    self.is_cancelled = True
                    try:
                        temp_file.unlink(missing_ok=True)
                    except OSError:
                        pass
                    break

                # 原子替换或安全改名落地（绝不先手动删除旧目标文件）
                final_target = target_file
                if action == "OVERWRITE":
                    if final_target.exists():
                        try:
                            os.chmod(final_target, stat.S_IWRITE)
                        except OSError:
                            pass
                    os.replace(temp_file, final_target)
                else:
                    if final_target.exists():
                        safe_stem = final_target.stem
                        safe_ext = final_target.suffix
                        final_target = final_target.parent / f"{safe_stem}_conflict_{uuid.uuid4().hex[:6]}{safe_ext}"
                    temp_file.rename(final_target)

                try:
                    os.utime(final_target, (src_stat.st_atime, src_stat.st_mtime))
                except Exception:
                    pass

                item["target_path"] = _norm_abs(final_target)
                item["transfer_status"] = "COMPLETED"
                item["verify_level"] = verify_level
                item["verify_desc"] = verify_desc
                item["target_hash"] = target_hash_record
                success_count += 1

            except InterruptedError:
                self.is_cancelled = True
                if file_size <= 16 * 1024 * 1024 and temp_file.exists():
                    try:
                        temp_file.unlink(missing_ok=True)
                    except OSError:
                        pass
                break
            except Exception as e:
                err_msg = str(e)
                if "已安全保留断点进度" not in err_msg and temp_file.exists():
                    try:
                        temp_file.unlink(missing_ok=True)
                    except OSError:
                        pass
                fail_count += 1
                item["transfer_status"] = "FAILED"
                item["verify_desc"] = err_msg
                error_summary_list.append(f"[{file_name}] {err_msg}")

            # 阶段性持久化任务进度（如每 10 个文件或遇到失败），支持断电/重启后精确续跑
            if state_persist_callback and ((idx + 1) % 10 == 0 or item.get("transfer_status") == "FAILED"):
                try:
                    state_persist_callback({
                        "status": "IN_PROGRESS",
                        "success_count": success_count,
                        "skip_count": skip_count,
                        "conflict_count": conflict_count,
                        "fail_count": fail_count,
                        "copied_bytes": copied_bytes,
                        "items": self.items,
                        "errors": error_summary_list,
                    })
                except Exception:
                    pass

        duration = time.time() - start_time
        final_status = "COMPLETED"
        if self.is_cancelled:
            final_status = "INTERRUPTED"
        elif fail_count > 0:
            final_status = "FAILED" if (success_count == 0 and skip_count == 0) else "PARTIAL_FAILURE"

        if final_status == "COMPLETED":
            if conflict_count > 0:
                summary_verdict = f"本次选择范围处理完成：成功复制 {success_count} 项，按指纹跳过重复 {skip_count} 项，自动改名保留冲突 {conflict_count} 项。"
            else:
                summary_verdict = f"本次选择范围处理完成：共 {total_items} 项（成功复制 {success_count} 项，按指纹跳过重复 {skip_count} 项）。"
        elif final_status == "INTERRUPTED":
            summary_verdict = f"任务已暂停/中止：已完成 {success_count} 项，未完成的大文件已安全保留断点切片，可随时点击继续恢复传输。"
        else:
            summary_verdict = f"存在未完成失败项：成功 {success_count} 项，跳过 {skip_count} 项，失败 {fail_count} 项（详见下方异常列表，可修复网络/空间后继续重试）。"

        result = {
            "task_id": self.task_id,
            "status": final_status,
            "summary_verdict": summary_verdict,
            "total_files": total_items,
            "success_count": success_count,
            "skip_count": skip_count,
            "conflict_count": conflict_count,
            "fail_count": fail_count,
            "copied_bytes": copied_bytes,
            "total_bytes": total_bytes,
            "duration_seconds": round(duration, 2),
            "average_speed_mb": round((copied_bytes / (1024 * 1024)) / max(duration, 0.01), 2),
            "errors": error_summary_list,
            "items": self.items,
            "completed_at": datetime.now().isoformat()
        }

        if state_persist_callback:
            try:
                state_persist_callback(result)
            except Exception:
                pass

        if progress_callback:
            progress_callback({
                "task_id": self.task_id,
                "phase": "FINISHED",
                "final_result": result,
                "status": final_status
            })

        return result
