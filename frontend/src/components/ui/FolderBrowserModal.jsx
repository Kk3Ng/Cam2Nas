import React, { useState, useEffect, useCallback } from 'react';
import {
  Folder,
  HardDrive,
  File as FileIcon,
  ArrowUp,
  FolderPlus,
  Check,
  X,
  RefreshCw,
  Server,
  Usb,
  ExternalLink,
  CornerDownLeft,
} from 'lucide-react';
import { apiFetch } from '../../lib/api';
import { formatBytes } from '../../lib/format';
import { useToast } from './ToastProvider';

/**
 * 通用全功能本地与 NAS 路径选择模态框：
 * - mode = 'folder': 选择单个文件夹（支持单击选中或双击进入子目录，支持直接确认当前打开目录）
 * - mode = 'mixed': 多选任意数量的文件与文件夹（用于通用文件直传）
 * - 支持直接粘贴本地或 \\192.168.x.x\Share UNC 网络路径回车跳转
 * - 支持一键联动 Windows 系统原生选择对话框
 */
export function FolderBrowserModal({
  open,
  title = '选择目录',
  initialPath = '',
  mode = 'folder', // 'folder' | 'mixed'
  onClose,
  onConfirm,
}) {
  const toast = useToast();
  const [currentPath, setCurrentPath] = useState('');
  const [parentPath, setParentPath] = useState(null);
  const [pathInput, setPathInput] = useState('');
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(false);

  const [selectedSingleFolder, setSelectedSingleFolder] = useState('');
  const [checkedPaths, setCheckedPaths] = useState(new Set());

  const [creatingFolder, setCreatingFolder] = useState(false);
  const [newFolderName, setNewFolderName] = useState('');

  const loadDirectory = useCallback(
    async (targetPath) => {
      setLoading(true);
      try {
        const clean = (targetPath || '').trim();
        const includeFiles = mode === 'mixed';
        const q = clean
          ? `/api/browse?path=${encodeURIComponent(clean)}&include_files=${includeFiles}`
          : `/api/browse?include_files=${includeFiles}`;
        const data = await apiFetch(q);
        setCurrentPath(data.current_path || '');
        setPathInput(data.current_path || '');
        setParentPath(data.parent_path);
        setItems(data.items || []);
        setSelectedSingleFolder('');
      } catch (err) {
        if (targetPath) {
          toast.warning(`无法打开路径 "${targetPath}"，已回退至驱动器列表`);
          const fallback = await apiFetch(`/api/browse?include_files=${mode === 'mixed'}`);
          setCurrentPath('');
          setPathInput('');
          setParentPath(null);
          setItems(fallback.items || []);
        } else {
          toast.error(err.message);
        }
      } finally {
        setLoading(false);
      }
    },
    [mode, toast]
  );

  useEffect(() => {
    if (open) {
      setCheckedPaths(new Set());
      setCreatingFolder(false);
      setNewFolderName('');
      loadDirectory(initialPath);
    }
  }, [open, initialPath, loadDirectory]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e) => {
      if (e.key === 'Escape' && !creatingFolder) onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, creatingFolder, onClose]);

  if (!open) return null;

  const handleJumpPath = (e) => {
    e.preventDefault();
    loadDirectory(pathInput);
  };

  const handleNativeDialog = async () => {
    try {
      const dlgMode = mode === 'mixed' ? 'files' : 'folder';
      const res = await apiFetch('/api/browse/native-select', {
        method: 'POST',
        body: {
          mode: dlgMode,
          title,
          initial_dir: currentPath || initialPath || undefined,
        },
      });
      if (!res.cancelled && res.selected?.length > 0) {
        if (mode === 'mixed') {
          onConfirm(res.selected);
        } else {
          onConfirm(res.selected[0]);
        }
        onClose();
      }
    } catch (err) {
      toast.error(`调起系统对话框失败: ${err.message}`);
    }
  };

  const handleCreateFolder = async () => {
    if (!currentPath) {
      toast.warning('请先进入一个具体的磁盘或目录后再新建文件夹');
      return;
    }
    if (!newFolderName.trim()) return;
    try {
      const res = await apiFetch('/api/browse/mkdir', {
        method: 'POST',
        body: { parent_path: currentPath, folder_name: newFolderName.trim() },
      });
      toast.success(`已创建文件夹 "${res.name}"`);
      setCreatingFolder(false);
      setNewFolderName('');
      await loadDirectory(res.path);
    } catch (err) {
      toast.error(err.message);
    }
  };

  const toggleChecked = (itemPath) => {
    setCheckedPaths((prev) => {
      const next = new Set(prev);
      if (next.has(itemPath)) next.delete(itemPath);
      else next.add(itemPath);
      return next;
    });
  };

  const handleConfirm = () => {
    if (mode === 'mixed') {
      const list = Array.from(checkedPaths);
      if (list.length === 0) {
        if (currentPath) {
          onConfirm([currentPath]);
          onClose();
        } else {
          toast.warning('请勾选至少一个文件/文件夹，或进入目标文件夹后确认');
        }
        return;
      }
      onConfirm(list);
      onClose();
    } else {
      const chosen = selectedSingleFolder || currentPath;
      if (!chosen) {
        toast.warning('请选择一个有效的文件夹路径');
        return;
      }
      onConfirm(chosen);
      onClose();
    }
  };

  return (
    <div className="fixed inset-0 z-[85] flex items-center justify-center p-4 bg-black/55 backdrop-blur-xs">
      <div className="w-full max-w-2xl rounded-2xl bg-white dark:bg-[#141418] border border-zinc-200 dark:border-white/10 shadow-2xl flex flex-col max-h-[82vh] overflow-hidden">
        {/* 标题栏 */}
        <div className="px-5 py-4 border-b border-zinc-200 dark:border-white/[0.08] flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="p-2 rounded-lg bg-emerald-500/10 text-emerald-600 dark:text-emerald-400">
              <Folder className="w-4 h-4" />
            </div>
            <div>
              <h3 className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">{title}</h3>
              <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                {mode === 'mixed'
                  ? '可勾选多个文件或文件夹，双击文件夹可深入下级目录'
                  : '双击进入子文件夹，或直接在上方地址栏输入本地 / UNC 路径'}
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleNativeDialog}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-white/[0.06] transition-colors"
              title="使用系统原生资源管理器窗口选择"
            >
              <ExternalLink className="w-3.5 h-3.5" />
              系统窗口选择
            </button>
            <button
              type="button"
              onClick={onClose}
              className="p-1.5 rounded-lg text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-white/[0.06] transition-colors"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* 地址栏与快捷工具 */}
        <div className="px-5 py-3 bg-zinc-50/80 dark:bg-zinc-900/50 border-b border-zinc-200 dark:border-white/[0.06] flex items-center gap-2">
          <button
            type="button"
            disabled={currentPath === '' && parentPath === null}
            onClick={() => loadDirectory(parentPath ?? '')}
            className="p-2 rounded-lg border border-zinc-200 dark:border-white/10 bg-white dark:bg-zinc-900 text-zinc-700 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800 disabled:opacity-35 disabled:pointer-events-none transition-colors"
            title="返回上级目录（顶端返回此电脑盘符列表）"
          >
            <ArrowUp className="w-3.5 h-3.5" />
          </button>

          <form onSubmit={handleJumpPath} className="flex-1 flex items-center gap-1.5">
            <input
              type="text"
              value={pathInput}
              onChange={(e) => setPathInput(e.target.value)}
              placeholder="此电脑 · 所有驱动器（可直接粘贴路径如 Z:\Archive\Photos 回车跳转）"
              className="w-full px-3 py-1.5 rounded-lg text-xs font-mono bg-white dark:bg-zinc-900 border border-zinc-200 dark:border-white/10 text-zinc-900 dark:text-zinc-100 focus:outline-none focus:ring-2 focus:ring-emerald-500/40"
            />
            <button
              type="submit"
              className="p-2 rounded-lg border border-zinc-200 dark:border-white/10 bg-white dark:bg-zinc-900 text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors"
              title="跳转到输入的路径"
            >
              <CornerDownLeft className="w-3.5 h-3.5" />
            </button>
          </form>

          <button
            type="button"
            onClick={() => loadDirectory(currentPath)}
            className="p-2 rounded-lg border border-zinc-200 dark:border-white/10 bg-white dark:bg-zinc-900 text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors"
            title="刷新当前目录"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          </button>

          {mode === 'folder' && currentPath && (
            <button
              type="button"
              onClick={() => setCreatingFolder((v) => !v)}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium border border-zinc-200 dark:border-white/10 bg-white dark:bg-zinc-900 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors"
            >
              <FolderPlus className="w-3.5 h-3.5 text-emerald-500" />
              新建
            </button>
          )}
        </div>

        {/* 内联新建文件夹输入条 */}
        {creatingFolder && (
          <div className="px-5 py-2.5 bg-emerald-500/[0.06] border-b border-emerald-500/20 flex items-center gap-2">
            <FolderPlus className="w-4 h-4 text-emerald-500 shrink-0" />
            <input
              type="text"
              autoFocus
              value={newFolderName}
              onChange={(e) => setNewFolderName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') handleCreateFolder();
                if (e.key === 'Escape') {
                  setCreatingFolder(false);
                  setNewFolderName('');
                }
              }}
              placeholder="输入新文件夹名称后按 Enter 创建..."
              className="flex-1 px-2.5 py-1 rounded-md text-xs bg-white dark:bg-zinc-900 border border-emerald-500/40 text-zinc-900 dark:text-zinc-100 focus:outline-none"
            />
            <button
              type="button"
              onClick={handleCreateFolder}
              className="px-3 py-1 rounded-md text-xs font-medium bg-emerald-600 hover:bg-emerald-500 text-white"
            >
              创建
            </button>
            <button
              type="button"
              onClick={() => {
                setCreatingFolder(false);
                setNewFolderName('');
              }}
              className="px-2 py-1 rounded-md text-xs text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200"
            >
              取消
            </button>
          </div>
        )}

        {/* 目录与文件列表主体 */}
        <div className="flex-1 overflow-y-auto p-3 min-h-[280px]">
          {loading ? (
            <div className="h-56 flex items-center justify-center text-xs text-zinc-500 gap-2">
              <RefreshCw className="w-4 h-4 animate-spin text-emerald-500" />
              正在读取目录列表...
            </div>
          ) : items.length === 0 ? (
            <div className="h-56 flex flex-col items-center justify-center text-xs text-zinc-400 gap-2">
              <Folder className="w-8 h-8 stroke-[1.3] opacity-50" />
              <span>当前目录为空</span>
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-1">
              {items.map((item) => {
                const isChecked = checkedPaths.has(item.path);
                const isSelectedSingle = selectedSingleFolder === item.path;

                const renderIcon = () => {
                  if (item.is_drive) {
                    if (item.is_remote) return <Server className="w-4 h-4 text-sky-500 shrink-0" />;
                    if (item.is_removable) return <Usb className="w-4 h-4 text-emerald-500 shrink-0" />;
                    return <HardDrive className="w-4 h-4 text-zinc-500 dark:text-zinc-400 shrink-0" />;
                  }
                  if (item.is_dir) return <Folder className="w-4 h-4 text-amber-500/90 shrink-0" />;
                  return <FileIcon className="w-4 h-4 text-zinc-400 shrink-0" />;
                };

                return (
                  <div
                    key={item.path}
                    onClick={() => {
                      if (mode === 'mixed') {
                        toggleChecked(item.path);
                      } else if (item.is_dir) {
                        if (item.is_drive) {
                          loadDirectory(item.path);
                        } else {
                          setSelectedSingleFolder(item.path);
                        }
                      }
                    }}
                    onDoubleClick={() => {
                      if (item.is_dir) {
                        loadDirectory(item.path);
                      }
                    }}
                    className={`group flex items-center justify-between gap-3 px-3 py-2 rounded-lg cursor-pointer select-none transition-colors ${
                      isChecked || isSelectedSingle
                        ? 'bg-emerald-500/12 dark:bg-emerald-500/15 ring-1 ring-emerald-500/40'
                        : 'hover:bg-zinc-100 dark:hover:bg-white/[0.05]'
                    }`}
                  >
                    <div className="flex items-center gap-2.5 min-w-0">
                      {mode === 'mixed' && !item.is_drive && (
                        <input
                          type="checkbox"
                          checked={isChecked}
                          onChange={() => {}}
                          className="rounded border-zinc-300 dark:border-zinc-600 text-emerald-600 focus:ring-0"
                        />
                      )}
                      {renderIcon()}
                      <span className="text-xs font-medium text-zinc-800 dark:text-zinc-200 truncate">
                        {item.name}
                      </span>
                      {item.is_remote && (
                        <span className="px-1.5 py-0.5 text-[10px] rounded bg-sky-500/10 text-sky-600 dark:text-sky-400">
                          NAS 网络盘
                        </span>
                      )}
                      {item.is_removable && (
                        <span className="px-1.5 py-0.5 text-[10px] rounded bg-emerald-500/10 text-emerald-600 dark:text-emerald-400">
                          移动存储卡
                        </span>
                      )}
                    </div>

                    <div className="flex items-center gap-3 shrink-0">
                      {item.is_drive && item.total_bytes > 0 && (
                        <span className="text-[11px] font-mono tabular-nums text-zinc-500 dark:text-zinc-400">
                          可用 {formatBytes(item.free_bytes)} / {formatBytes(item.total_bytes)}
                        </span>
                      )}
                      {!item.is_dir && item.formatted_size && (
                        <span className="text-[11px] font-mono tabular-nums text-zinc-400">
                          {item.formatted_size}
                        </span>
                      )}
                      {item.is_dir && !item.is_drive && (
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            loadDirectory(item.path);
                          }}
                          className="opacity-0 group-hover:opacity-100 px-2 py-0.5 rounded text-[11px] text-zinc-500 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-zinc-100 bg-zinc-200/60 dark:bg-white/10 transition-opacity"
                        >
                          打开下级
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* 底部状态与确认栏 */}
        <div className="px-5 py-3.5 border-t border-zinc-200 dark:border-white/[0.08] bg-zinc-50/70 dark:bg-zinc-900/40 flex items-center justify-between gap-3">
          <div className="text-xs text-zinc-500 dark:text-zinc-400 truncate font-mono">
            {mode === 'mixed'
              ? checkedPaths.size > 0
                ? `已勾选 ${checkedPaths.size} 项`
                : currentPath || '未选择路径'
              : selectedSingleFolder || currentPath || '请选择一个目录'}
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={onClose}
              className="px-4 py-1.5 rounded-lg text-xs font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-200/70 dark:hover:bg-white/[0.06] transition-colors"
            >
              取消
            </button>
            <button
              type="button"
              onClick={handleConfirm}
              className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-lg text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white shadow-xs transition-colors"
            >
              <Check className="w-3.5 h-3.5" />
              确认选择
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
