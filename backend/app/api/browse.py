import os
import sys
import json
import subprocess
from pathlib import Path
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from typing import List, Dict, Any, Optional, Callable

from ..services.drive_service import get_available_drives

router = APIRouter(prefix="/api/browse", tags=["browse"])

# 可由 desktop_app (pywebview) 注册主线程原生对话框处理器
_NATIVE_DIALOG_HANDLER: Optional[Callable[[str, str, Optional[str]], List[str]]] = None


def register_native_dialog_handler(handler: Callable[[str, str, Optional[str]], List[str]]) -> None:
    global _NATIVE_DIALOG_HANDLER
    _NATIVE_DIALOG_HANDLER = handler


class MkdirRequest(BaseModel):
    parent_path: str
    folder_name: str


class NativeSelectRequest(BaseModel):
    mode: str = "folder"  # "folder", "file", "files"
    title: Optional[str] = None
    initial_dir: Optional[str] = None


def _format_size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    elif size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    else:
        return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"


@router.get("")
def browse_directory(path: Optional[str] = Query(None), include_files: bool = Query(False)):
    """
    浏览目录：
    - 若未提供 path，列出 Windows 所有驱动器盘符（包括网络映射盘与可移动存储介质）；
    - 若提供了 path，列出该路径下的所有直接子文件夹（若 include_files=True，同时包含文件）。
    """
    if not path or not path.strip():
        drives_info = get_available_drives()
        items = []
        for d in drives_info:
            items.append({
                "name": d["mountpoint"],
                "path": d["mountpoint"],
                "is_dir": True,
                "is_drive": True,
                "is_removable": d.get("is_removable", False),
                "is_remote": d.get("is_remote", False),
                "total_bytes": d.get("total_bytes", 0),
                "free_bytes": d.get("free_bytes", 0),
            })
        return {
            "current_path": "",
            "parent_path": None,
            "items": items
        }

    target = Path(path.strip())
    if not target.exists():
        raise HTTPException(status_code=404, detail="指定路径不存在")
    if not target.is_dir():
        raise HTTPException(status_code=400, detail="指定路径不是文件夹")

    abs_target = os.path.abspath(str(target))
    folders = []
    files = []
    try:
        with os.scandir(abs_target) as it:
            for entry in it:
                try:
                    name = entry.name
                    if name.startswith("$") or name in ("System Volume Information", "Recovery", "desktop.ini", "Thumbs.db"):
                        continue

                    if entry.is_dir(follow_symlinks=False):
                        folders.append({
                            "name": name,
                            "path": os.path.abspath(entry.path),
                            "is_dir": True,
                            "is_drive": False,
                            "is_removable": False
                        })
                    elif include_files and entry.is_file(follow_symlinks=False):
                        size = entry.stat(follow_symlinks=False).st_size
                        files.append({
                            "name": name,
                            "path": os.path.abspath(entry.path),
                            "is_dir": False,
                            "is_drive": False,
                            "file_size": size,
                            "formatted_size": _format_size(size)
                        })
                except (PermissionError, OSError):
                    continue
    except PermissionError:
        raise HTTPException(status_code=403, detail="没有访问该目录的权限")

    folders.sort(key=lambda x: x["name"].lower())
    files.sort(key=lambda x: x["name"].lower())

    target_obj = Path(abs_target)
    parent_path = os.path.abspath(str(target_obj.parent)) if target_obj.parent != target_obj else ""

    return {
        "current_path": abs_target,
        "parent_path": parent_path,
        "items": folders + files
    }


@router.post("/mkdir")
def create_directory(req: MkdirRequest):
    """在指定父路径下安全创建新文件夹（拦截非法名称与路径穿越）"""
    if not req.parent_path.strip() or not req.folder_name.strip():
        raise HTTPException(status_code=400, detail="父路径和文件夹名称不能为空")

    raw_name = req.folder_name.strip()
    if raw_name in (".", ".."):
        raise HTTPException(status_code=400, detail="非法的文件夹名称")

    for ch in '\\/:*?"<>|':
        raw_name = raw_name.replace(ch, "_")
    safe_name = raw_name.strip(". ")
    if not safe_name:
        raise HTTPException(status_code=400, detail="文件夹名称无效")

    parent_dir = Path(os.path.abspath(req.parent_path.strip()))
    if not parent_dir.exists() or not parent_dir.is_dir():
        raise HTTPException(status_code=404, detail="上级目录不存在")

    new_dir = parent_dir / safe_name
    try:
        new_dir.mkdir(parents=False, exist_ok=False)
        return {
            "status": "ok",
            "path": os.path.abspath(str(new_dir)),
            "name": safe_name
        }
    except FileExistsError:
        raise HTTPException(status_code=400, detail="同名文件夹已存在")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"创建文件夹失败: {str(e)}")


def _run_isolated_windows_dialog(mode: str, title: str, initial: Optional[str]) -> List[str]:
    """
    在独立隔离的 PowerShell STA 子进程中调起 Windows 原生系统对话框：
    彻底消除多线程工作池直接调用 tkinter.Tk() 导致的 Tcl_AsyncDelete 进程崩溃与 pywebview STA 冲突！
    """
    ps_script = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Windows.Forms
$mode = $env:CAM2NAS_DLG_MODE
$title = $env:CAM2NAS_DLG_TITLE
$initDir = $env:CAM2NAS_DLG_INIT

$owner = New-Object System.Windows.Forms.Form
$owner.TopMost = $true
$owner.ShowInTaskbar = $false
$owner.Width = 0
$owner.Height = 0
$owner.FormBorderStyle = 'None'
$owner.Opacity = 0
$owner.Show()
$owner.Activate()

$result = @()
if ($mode -eq 'folder') {
    $dlg = New-Object System.Windows.Forms.OpenFileDialog
    $dlg.Title = $title
    $dlg.ValidateNames = $false
    $dlg.CheckFileExists = $false
    $dlg.CheckPathExists = $true
    $dlg.FileName = "选择此文件夹"
    if ($initDir -and (Test-Path -LiteralPath $initDir)) { $dlg.InitialDirectory = $initDir }
    if ($dlg.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {
        $dirPath = [System.IO.Path]::GetDirectoryName($dlg.FileName)
        if ($dirPath) { $result += $dirPath }
    }
} else {
    $dlg = New-Object System.Windows.Forms.OpenFileDialog
    $dlg.Title = $title
    $dlg.Multiselect = ($mode -eq 'files')
    if ($initDir -and (Test-Path -LiteralPath $initDir)) { $dlg.InitialDirectory = $initDir }
    if ($dlg.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {
        $result = @($dlg.FileNames)
    }
}
$owner.Close()
ConvertTo-Json -InputObject @($result) -Compress
"""
    env = os.environ.copy()
    env["CAM2NAS_DLG_MODE"] = mode
    env["CAM2NAS_DLG_TITLE"] = title
    env["CAM2NAS_DLG_INIT"] = initial or ""

    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-STA", "-Command", ps_script],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        creationflags=creation_flags,
    )
    out = (proc.stdout or "").strip()
    if not out:
        return []
    parsed = json.loads(out)
    if isinstance(parsed, str):
        return [os.path.abspath(parsed)] if parsed else []
    if isinstance(parsed, list):
        return [os.path.abspath(str(x)) for x in parsed if x]
    return []


@router.post("/native-select")
def native_select_dialog(req: NativeSelectRequest):
    """调起系统原生现代文件/文件夹选择对话框（100% 线程隔离安全）"""
    initial = req.initial_dir if (req.initial_dir and os.path.exists(req.initial_dir)) else None
    if initial and os.path.isfile(initial):
        initial = os.path.dirname(initial)
    title = req.title or ("请选择文件夹" if req.mode == "folder" else "请选择文件")

    try:
        if _NATIVE_DIALOG_HANDLER is not None:
            selected_paths = _NATIVE_DIALOG_HANDLER(req.mode, title, initial)
        elif sys.platform == "win32":
            selected_paths = _run_isolated_windows_dialog(req.mode, title, initial)
        else:
            selected_paths = []

        return {
            "selected": selected_paths,
            "cancelled": len(selected_paths) == 0
        }
    except Exception as e:
        return {
            "selected": [],
            "cancelled": True,
            "error": str(e)
        }
