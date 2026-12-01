import React, { useState, useEffect, useMemo, useRef, useCallback } from 'react';
import {
  ScanSearch,
  FolderPlus,
  Trash2,
  Play,
  Square,
  RotateCcw,
  BookmarkCheck,
  ShieldAlert,
  CheckCircle2,
  History,
  Maximize2,
  FolderCheck,
  X,
  Sparkles,
  Layers,
} from 'lucide-react';
import { apiFetch } from '../../lib/api';
import { formatBytes, formatDateTime } from '../../lib/format';
import { useToast, useConfirm } from '../../components/ui/ToastProvider';
import { FolderBrowserModal } from '../../components/ui/FolderBrowserModal';
import { ImageLightbox } from '../../components/ui/ImageLightbox';
import { Pagination } from '../../components/ui/Pagination';

function getParentFolder(fullPath) {
  if (!fullPath) return '';
  const idx = Math.max(fullPath.lastIndexOf('\\'), fullPath.lastIndexOf('/'));
  return idx > 0 ? fullPath.slice(0, idx) : fullPath;
}

export function DedupWorkspace({
  defaultDirs = [],
  onSaveDefaultDirs,
  onBusyChange,
}) {
  const toast = useToast();
  const confirm = useConfirm();

  const [targetDirs, setTargetDirs] = useState(defaultDirs);
  const [newDirInput, setNewDirInput] = useState('');
  const [mode, setMode] = useState('EXACT'); // EXACT | SIMILAR
  const [threshold, setThreshold] = useState(4);
  const [scanAllFiles, setScanAllFiles] = useState(true);

  const [scanning, setScanning] = useState(false);
  const [progress, setProgress] = useState(null);
  const [cacheSummary, setCacheSummary] = useState(null);
  const [dedupResult, setDedupResult] = useState(null);

  // 选中的待隔离文件路径集合
  const [quarantineSet, setQuarantineSet] = useState(new Set());
  const [executingQuarantine, setExecutingQuarantine] = useState(false);

  // 分页控制（彻底解决数千张缩略图一次性全量挂载导致 DOM 假死崩溃的顽疾）
  const [groupPage, setGroupPage] = useState(1);
  const groupsPerPage = 20;

  // 模态框：文件夹浏览、高清 Lightbox、按目录批量裁决、隔离区批次还原
  const [browserOpen, setBrowserOpen] = useState(false);
  const [lightboxState, setLightboxState] = useState({ open: false, group: null, index: 0 });
  const [folderRuleModalOpen, setFolderRuleModalOpen] = useState(false);
  const [restoreModalOpen, setRestoreModalOpen] = useState(false);
  const [quarantineBatches, setQuarantineBatches] = useState([]);
  const [loadingBatches, setLoadingBatches] = useState(false);

  const pollTimerRef = useRef(null);
  const unmountedRef = useRef(false);

  useEffect(() => {
    unmountedRef.current = false;
    return () => {
      unmountedRef.current = true;
      if (pollTimerRef.current) clearTimeout(pollTimerRef.current);
    };
  }, []);

  // 同步外部默认目录更新（仅当当前未加载扫描结果且未手动清空时）
  const initializedRef = useRef(false);
  useEffect(() => {
    if (!initializedRef.current && Array.isArray(defaultDirs) && defaultDirs.length > 0) {
      setTargetDirs(defaultDirs);
      initializedRef.current = true;
    }
  }, [defaultDirs]);

  const applyResultAndDefaultSelection = useCallback((res) => {
    setDedupResult(res);
    setGroupPage(1);
    const initialSet = new Set();
    for (const grp of res?.groups || []) {
      for (const itm of grp.items || []) {
        if (itm.recommendation === 'QUARANTINE') {
          initialSet.add(itm.path);
        }
      }
    }
    setQuarantineSet(initialSet);
  }, []);

  const loadCacheSummary = useCallback(async () => {
    try {
      const summary = await apiFetch('/api/dedup/cache');
      if (!unmountedRef.current) {
        setCacheSummary(summary.has_cache ? summary : null);
      }
    } catch {
      // ignore
    }
  }, []);

  // 启动时检查是否有后台正在运行的查重任务或本地历史缓存摘要
  const startProgressPolling = useCallback(() => {
    if (pollTimerRef.current) clearTimeout(pollTimerRef.current);
    setScanning(true);
    onBusyChange?.(true);

    const poll = async () => {
      if (unmountedRef.current) return;
      try {
        const prog = await apiFetch('/api/dedup/progress');
        if (unmountedRef.current) return;
        setProgress(prog);

        if (!prog.is_running) {
          setScanning(false);
          onBusyChange?.(false);
          if (prog.phase === 'DONE') {
            const full = await apiFetch('/api/dedup/cache/load');
            if (!unmountedRef.current) {
              applyResultAndDefaultSelection(full);
              loadCacheSummary();
              toast.success(prog.message || '相册查重巡检已完成');
            }
          } else if (prog.phase === 'CANCELLED') {
            toast.info('查重扫描已中止');
          } else if (prog.phase === 'ERROR') {
            toast.error(prog.message || '查重扫描发生异常');
          }
          return;
        }
      } catch {
        // transient
      }
      pollTimerRef.current = setTimeout(poll, 450);
    };
    poll();
  }, [applyResultAndDefaultSelection, loadCacheSummary, onBusyChange, toast]);

  useEffect(() => {
    loadCacheSummary();
    apiFetch('/api/dedup/progress')
      .then((prog) => {
        if (prog.is_running) {
          startProgressPolling();
        }
      })
      .catch(() => {});
  }, [loadCacheSummary, startProgressPolling]);

  const addTargetDir = (dirPath) => {
    const clean = (dirPath || '').trim();
    if (!clean) return;
    if (targetDirs.some((d) => d.toLowerCase() === clean.toLowerCase())) {
      toast.info('该目录已在比对列表中');
      return;
    }
    setTargetDirs((prev) => [...prev, clean]);
    setNewDirInput('');
  };

  const handleStartScan = async () => {
    if (targetDirs.length === 0) {
      toast.warning('请先添加至少一个需要查重的相册目录');
      return;
    }
    try {
      await apiFetch('/api/dedup/scan-async', {
        method: 'POST',
        body: {
          target_dirs: targetDirs,
          mode,
          threshold,
          scan_all_files: scanAllFiles,
        },
      });
      startProgressPolling();
    } catch (err) {
      toast.error(err.message);
    }
  };

  const handleCancelScan = async () => {
    try {
      await apiFetch('/api/dedup/cancel', { method: 'POST' });
      toast.info('正在安全中止扫描线程...');
    } catch (err) {
      toast.error(err.message);
    }
  };

  const handleLoadCache = async () => {
    try {
      const full = await apiFetch('/api/dedup/cache/load');
      applyResultAndDefaultSelection(full);
      if (Array.isArray(full.target_dirs) && full.target_dirs.length > 0) {
        setTargetDirs(full.target_dirs);
      }
      toast.success('已载入上次排查存档');
    } catch (err) {
      toast.error(err.message);
    }
  };

  const toggleItemQuarantine = useCallback((item, group) => {
    setQuarantineSet((prev) => {
      const next = new Set(prev);
      if (next.has(item.path)) {
        next.delete(item.path);
      } else {
        // 安全防呆：禁止把同一组的最后一张保留图也勾选隔离（确保每组至少保留 1 份！）
        if (group) {
          const remainingKept = group.items.filter(
            (x) => x.path !== item.path && !next.has(x.path)
          );
          if (remainingKept.length === 0) {
            toast.warning('每组重复素材必须至少保留 1 份，严禁整组全部隔离！');
            return prev;
          }
        }
        next.add(item.path);
      }
      return next;
    });
  }, [toast]);

  // 使用 useMemo 缓存目录聚合统计（修复旧版在渲染期执行 O(F*G*I) 三重嵌套循环卡死界面的性能灾难）
  const folderStats = useMemo(() => {
    if (!dedupResult?.groups) return [];
    const map = new Map();
    for (const grp of dedupResult.groups) {
      for (const itm of grp.items) {
        const folder = getParentFolder(itm.path);
        const prev = map.get(folder) || { folder, count: 0, totalBytes: 0 };
        prev.count += 1;
        prev.totalBytes += itm.file_size || 0;
        map.set(folder, prev);
      }
    }
    return Array.from(map.values()).sort((a, b) => b.count - a.count);
  }, [dedupResult]);

  // 按所属文件夹批量隔离（严格遵守每组至少留 1 份底线！）
  const applyFolderBatchDecision = (targetFolder, action) => {
    if (!dedupResult?.groups) return;
    const normFolder = targetFolder.toLowerCase();
    let changed = 0;

    setQuarantineSet((prev) => {
      const next = new Set(prev);
      for (const grp of dedupResult.groups) {
        for (const itm of grp.items) {
          if (getParentFolder(itm.path).toLowerCase() !== normFolder) continue;
          if (action === 'KEEP') {
            if (next.has(itm.path)) {
              next.delete(itm.path);
              changed += 1;
            }
          } else if (action === 'QUARANTINE') {
            if (!next.has(itm.path)) {
              const othersKept = grp.items.some(
                (other) => other.path !== itm.path && !next.has(other.path)
              );
              if (othersKept) {
                next.add(itm.path);
                changed += 1;
              }
            }
          }
        }
      }
      return next;
    });

    toast.success(
      action === 'QUARANTINE'
        ? `已将该目录下的 ${changed} 个冗余副本标记为待隔离（自动保护每组至少保留 1 份）`
        : `已将该目录下的 ${changed} 个文件恢复为保留状态`
    );
  };

  // 计算当前勾选隔离的汇总体积
  const selectedQuarantineStats = useMemo(() => {
    if (!dedupResult?.groups) return { count: 0, bytes: 0, items: [] };
    const items = [];
    let bytes = 0;
    for (const grp of dedupResult.groups) {
      for (const itm of grp.items) {
        if (quarantineSet.has(itm.path)) {
          items.push(itm);
          bytes += itm.file_size || 0;
        }
      }
    }
    return { count: items.length, bytes, items };
  }, [dedupResult, quarantineSet]);

  const handleExecuteQuarantine = async () => {
    if (selectedQuarantineStats.count === 0) {
      toast.info('当前没有勾选需要移入隔离区的文件');
      return;
    }
    const ok = await confirm({
      title: `确认将 ${selectedQuarantineStats.count} 个冗余副本移入安全隔离区？`,
      description: `预计可释放相册空间 ${formatBytes(selectedQuarantineStats.bytes)}。\n\n零物理删除承诺：所有文件仅平移至所在盘符根目录的「重复隔离区」并生成还原清单，您随时可一键原路无损撤回！`,
      confirmText: '执行安全软隔离',
      tone: 'primary',
    });
    if (!ok) return;

    setExecutingQuarantine(true);
    try {
      const res = await apiFetch('/api/dedup/quarantine', {
        method: 'POST',
        body: {
          target_dirs: targetDirs,
          items: selectedQuarantineStats.items,
        },
      });
      toast.success(
        `已安全隔离 ${res.quarantined_count} 个冗余文件（释放 ${formatBytes(res.freed_bytes)}）`
      );
      // 从当前结果中剔除已移走的文件，剩余不足 2 张的组自动消解
      const movedSet = new Set(selectedQuarantineStats.items.map((x) => x.path));
      setDedupResult((prev) => {
        if (!prev) return null;
        const nextGroups = prev.groups
          .map((g) => ({ ...g, items: g.items.filter((it) => !movedSet.has(it.path)) }))
          .filter((g) => g.items.length >= 2);
        return {
          ...prev,
          duplicate_groups_count: nextGroups.length,
          groups: nextGroups,
        };
      });
      setQuarantineSet(new Set());
    } catch (err) {
      toast.error(err.message);
    } finally {
      setExecutingQuarantine(false);
    }
  };

  const openRestoreModal = async () => {
    setRestoreModalOpen(true);
    setLoadingBatches(true);
    try {
      const q = encodeURIComponent(targetDirs.join(','));
      const data = await apiFetch(`/api/dedup/quarantine-list?target_dirs=${q}`);
      setQuarantineBatches(data.batches || []);
    } catch (err) {
      toast.error(err.message);
    } finally {
      setLoadingBatches(false);
    }
  };

  const handleRestoreBatch = async (manifestPath) => {
    const ok = await confirm({
      title: '确认原路撤回还原该批次隔离文件？',
      description: '系统将按照隔离清单把所有文件无损移回各自原本的相册目录。',
      confirmText: '立即还原',
      tone: 'primary',
    });
    if (!ok) return;
    try {
      const res = await apiFetch('/api/dedup/restore', {
        method: 'POST',
        body: { manifest_path: manifestPath },
      });
      toast.success(`成功原路还原 ${res.restored_count} 个文件`);
      openRestoreModal();
    } catch (err) {
      toast.error(err.message);
    }
  };

  const allGroups = dedupResult?.groups || [];
  const pagedGroups = allGroups.slice(
    (groupPage - 1) * groupsPerPage,
    groupPage * groupsPerPage
  );

  return (
    <div className="space-y-6">
      {/* 头部标题与快捷工具 */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold text-zinc-900 dark:text-zinc-100">
            相册查重与视觉相似巡检
          </h1>
          <p className="text-sm text-zinc-500 dark:text-zinc-400 mt-1">
            支持跨文件夹/跨盘符交叉查重、相机 RAW 内嵌大图检视、双图同屏焦点比对与零删除安全软隔离
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={openRestoreModal}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-medium bg-white dark:bg-[#141418] border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-50 dark:hover:bg-white/[0.04] transition-colors"
          >
            <History className="w-3.5 h-3.5 text-emerald-500" />
            隔离区撤回还原
          </button>
          {dedupResult && (
            <button
              type="button"
              onClick={() => setDedupResult(null)}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-medium border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-white/[0.05] transition-colors"
            >
              <RotateCcw className="w-3.5 h-3.5" />
              重新配置扫描
            </button>
          )}
        </div>
      </div>

      {/* 配置与扫描面板（当未在检视结果时展开） */}
      {!dedupResult && !scanning && (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
          {/* 比对目录管理 */}
          <div className="lg:col-span-7 p-6 rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] space-y-4 shadow-2xs">
            <div className="flex items-center justify-between gap-2">
              <div>
                <h2 className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">
                  待查重相册目录（支持多目录联合交叉对比）
                </h2>
                <p className="text-[11px] text-zinc-500 dark:text-zinc-400 mt-0.5">
                  例如同时加入 NAS 相册与本地备份盘，一次性揪出跨目录重复副本
                </p>
              </div>
              {targetDirs.length > 0 && onSaveDefaultDirs && (
                <button
                  type="button"
                  onClick={() => onSaveDefaultDirs(targetDirs)}
                  className="inline-flex items-center gap-1 text-[11px] font-medium text-emerald-600 dark:text-emerald-400 hover:underline shrink-0"
                >
                  <BookmarkCheck className="w-3.5 h-3.5" />
                  设为默认查重路径
                </button>
              )}
            </div>

            <div className="space-y-2">
              {targetDirs.map((dir, i) => (
                <div
                  key={`${dir}_${i}`}
                  className="flex items-center justify-between gap-3 px-3.5 py-2.5 rounded-xl bg-zinc-50 dark:bg-[#18181d] border border-zinc-200/80 dark:border-white/10"
                >
                  <span className="text-xs font-mono text-zinc-800 dark:text-zinc-200 truncate">
                    {dir}
                  </span>
                  <button
                    type="button"
                    onClick={() => setTargetDirs((prev) => prev.filter((_, idx) => idx !== i))}
                    className="p-1 rounded text-zinc-400 hover:text-rose-500 transition-colors"
                    title="移除该目录"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              ))}

              <div className="flex items-center gap-2 pt-1">
                <input
                  type="text"
                  value={newDirInput}
                  onChange={(e) => setNewDirInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault();
                      addTargetDir(newDirInput);
                    }
                  }}
                  placeholder="手动输入目录路径回车添加，或点击右侧浏览..."
                  className="flex-1 px-3.5 py-2 rounded-xl text-xs font-mono bg-zinc-50 dark:bg-[#18181d] border border-zinc-200 dark:border-white/10 text-zinc-900 dark:text-zinc-100 focus:outline-none focus:ring-2 focus:ring-emerald-500/40"
                />
                <button
                  type="button"
                  onClick={() => addTargetDir(newDirInput)}
                  className="px-3.5 py-2 rounded-xl text-xs font-medium border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800"
                >
                  添加
                </button>
                <button
                  type="button"
                  onClick={() => setBrowserOpen(true)}
                  className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-medium bg-emerald-600 hover:bg-emerald-500 text-white transition-colors"
                >
                  <FolderPlus className="w-3.5 h-3.5" />
                  浏览添加
                </button>
              </div>
            </div>

            {/* 本地历史排查缓存快速恢复条 */}
            {cacheSummary && (
              <div className="mt-4 p-3.5 rounded-xl bg-sky-500/[0.06] border border-sky-500/25 flex flex-wrap items-center justify-between gap-3">
                <div className="text-xs">
                  <div className="font-semibold text-zinc-900 dark:text-zinc-100">
                    发现上次查重存档（{cacheSummary.saved_at}）
                  </div>
                  <div className="text-[11px] text-zinc-500 dark:text-zinc-400 mt-0.5 font-mono tabular-nums">
                    模式: {cacheSummary.mode === 'SIMILAR' ? '视觉相似' : '精确重复'} · 共发现{' '}
                    {cacheSummary.duplicate_groups_count} 组（可释放{' '}
                    {formatBytes(cacheSummary.total_redundant_bytes)}）
                  </div>
                </div>
                <button
                  type="button"
                  onClick={handleLoadCache}
                  className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-sky-600 hover:bg-sky-500 text-white transition-colors"
                >
                  直接载入上次结果
                </button>
              </div>
            )}
          </div>

          {/* 查重引擎模式选择 */}
          <div className="lg:col-span-5 p-6 rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] flex flex-col justify-between space-y-5 shadow-2xs">
            <div className="space-y-4">
              <h2 className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">
                查重算法模式
              </h2>

              <div className="space-y-2.5">
                <label
                  className={`flex items-start gap-3 p-3.5 rounded-xl border cursor-pointer transition-all ${
                    mode === 'EXACT'
                      ? 'border-emerald-500/60 bg-emerald-500/[0.05] dark:bg-emerald-500/[0.08]'
                      : 'border-zinc-200 dark:border-white/10'
                  }`}
                >
                  <input
                    type="radio"
                    checked={mode === 'EXACT'}
                    onChange={() => setMode('EXACT')}
                    className="mt-0.5 text-emerald-600 focus:ring-0"
                  />
                  <div>
                    <div className="text-xs font-semibold text-zinc-900 dark:text-zinc-100 flex items-center gap-1.5">
                      <Layers className="w-3.5 h-3.5 text-emerald-500" />
                      字节级 100% 精确去重（极速三层漏斗）
                    </div>
                    <p className="text-[11px] text-zinc-500 dark:text-zinc-400 mt-1 leading-relaxed">
                      尺寸初筛 → 首中尾稀疏指纹 → 全量 BLAKE2b 对账，精准找出改名或散落在不同文件夹的完全相同照片与大视频。
                    </p>
                  </div>
                </label>

                <label
                  className={`flex items-start gap-3 p-3.5 rounded-xl border cursor-pointer transition-all ${
                    mode === 'SIMILAR'
                      ? 'border-emerald-500/60 bg-emerald-500/[0.05] dark:bg-emerald-500/[0.08]'
                      : 'border-zinc-200 dark:border-white/10'
                  }`}
                >
                  <input
                    type="radio"
                    checked={mode === 'SIMILAR'}
                    onChange={() => setMode('SIMILAR')}
                    className="mt-0.5 text-emerald-600 focus:ring-0"
                  />
                  <div>
                    <div className="text-xs font-semibold text-zinc-900 dark:text-zinc-100 flex items-center gap-1.5">
                      <Sparkles className="w-3.5 h-3.5 text-amber-500" />
                      DCT 视觉感知相似查重（识别压缩图 / 连拍）
                    </div>
                    <p className="text-[11px] text-zinc-500 dark:text-zinc-400 mt-1 leading-relaxed">
                      提取 64 位感知哈希 + NumPy 向量化矩阵聚类，识别微信有损压缩副本、不同尺寸导出图与高度雷同连拍，自动推荐保留 RAW 或最高像素原片。
                    </p>
                  </div>
                </label>
              </div>

              {mode === 'EXACT' ? (
                <label className="flex items-center gap-2 text-xs text-zinc-700 dark:text-zinc-300 cursor-pointer pt-1">
                  <input
                    type="checkbox"
                    checked={scanAllFiles}
                    onChange={(e) => setScanAllFiles(e.target.checked)}
                    className="rounded border-zinc-300 text-emerald-600 focus:ring-0"
                  />
                  包含所有文件类型（同时扫描视频、PSD、文档与压缩包）
                </label>
              ) : (
                <div className="pt-1 space-y-1.5">
                  <div className="flex items-center justify-between text-xs">
                    <span className="text-zinc-700 dark:text-zinc-300">相似敏感度阈值（汉明距离）</span>
                    <span className="font-mono font-semibold text-emerald-600 dark:text-emerald-400">
                      ≤ {threshold} {threshold <= 3 ? '(严苛·仅极度相似)' : threshold <= 6 ? '(均衡推荐)' : '(宽松·含连拍)'}
                    </span>
                  </div>
                  <input
                    type="range"
                    min={1}
                    max={10}
                    value={threshold}
                    onChange={(e) => setThreshold(Number(e.target.value))}
                    className="w-full accent-emerald-600"
                  />
                </div>
              )}
            </div>

            <button
              type="button"
              disabled={targetDirs.length === 0}
              onClick={handleStartScan}
              className="w-full py-3 rounded-xl text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white shadow-sm shadow-emerald-600/20 disabled:opacity-45 flex items-center justify-center gap-2 transition-colors"
            >
              <Play className="w-4 h-4" />
              启动相册深度查重扫描
            </button>
          </div>
        </div>
      )}

      {/* 扫描进行中实时看板 */}
      {scanning && (
        <div className="p-8 rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] space-y-5">
          <div className="flex items-center justify-between gap-4">
            <div className="flex items-center gap-3">
              <ScanSearch className="w-6 h-6 text-emerald-500 animate-pulse" />
              <div>
                <h2 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
                  {progress?.message || '正在初始化并发扫描引擎...'}
                </h2>
                {progress?.current_file && (
                  <p className="text-xs font-mono text-zinc-500 mt-0.5 truncate max-w-xl">
                    当前分析: {progress.current_file}
                  </p>
                )}
              </div>
            </div>
            <span className="text-xl font-bold font-mono tabular-nums text-emerald-600 dark:text-emerald-400">
              {progress?.percent || 0}%
            </span>
          </div>

          <div className="h-2.5 w-full rounded-full bg-zinc-100 dark:bg-zinc-800 overflow-hidden">
            <div
              className="h-full bg-emerald-500 transition-all duration-300 rounded-full"
              style={{ width: `${progress?.percent || 5}%` }}
            />
          </div>

          <div className="flex justify-end">
            <button
              type="button"
              onClick={handleCancelScan}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold border border-rose-500/30 text-rose-600 dark:text-rose-400 hover:bg-rose-500/10 transition-colors"
            >
              <Square className="w-3.5 h-3.5" />
              中止查重扫描
            </button>
          </div>
        </div>
      )}

      {/* 查重结果检视工作台 */}
      {dedupResult && !scanning && (
        <div className="space-y-5">
          {/* 悬浮操作汇总条 */}
          <div className="sticky top-0 z-20 p-4 rounded-2xl bg-white/95 dark:bg-[#141419]/95 backdrop-blur-md border border-zinc-200/90 dark:border-white/10 shadow-md flex flex-wrap items-center justify-between gap-4">
            <div className="flex flex-wrap items-center gap-5 text-xs">
              <div>
                <span className="text-zinc-500">重复组数：</span>
                <span className="font-bold font-mono tabular-nums text-zinc-900 dark:text-zinc-100">
                  {allGroups.length} 组
                </span>
              </div>
              <div>
                <span className="text-zinc-500">已勾选隔离：</span>
                <span className="font-bold font-mono tabular-nums text-rose-600 dark:text-rose-400">
                  {selectedQuarantineStats.count} 个文件
                </span>
              </div>
              <div>
                <span className="text-zinc-500">预计释放空间：</span>
                <span className="font-bold font-mono tabular-nums text-emerald-600 dark:text-emerald-400">
                  {formatBytes(selectedQuarantineStats.bytes)}
                </span>
              </div>
            </div>

            <div className="flex items-center gap-2 flex-wrap">
              <button
                type="button"
                onClick={() => setFolderRuleModalOpen(true)}
                className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-medium border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-white/[0.06] transition-colors"
              >
                <FolderCheck className="w-3.5 h-3.5 text-sky-500" />
                按所属文件夹批量裁决
              </button>
              <button
                type="button"
                disabled={executingQuarantine || selectedQuarantineStats.count === 0}
                onClick={handleExecuteQuarantine}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white shadow-sm shadow-emerald-600/20 disabled:opacity-45 transition-colors"
              >
                <ShieldAlert className="w-3.5 h-3.5" />
                {executingQuarantine ? '正在移入隔离区...' : '一键移入安全隔离区'}
              </button>
            </div>
          </div>

          {allGroups.length === 0 ? (
            <div className="p-16 rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] flex flex-col items-center justify-center text-center gap-2">
              <CheckCircle2 className="w-10 h-10 text-emerald-500 stroke-[1.5]" />
              <h3 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
                相册非常干净，未发现任何重复或高度相似冗余文件！
              </h3>
            </div>
          ) : (
            <>
              <div className="space-y-4">
                {pagedGroups.map((grp, idxOnPage) => {
                  const globalIdx = (groupPage - 1) * groupsPerPage + idxOnPage + 1;
                  return (
                    <div
                      key={grp.group_id}
                      className="p-5 rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] space-y-4"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-200/70 dark:border-white/[0.06] pb-3 text-xs">
                        <div className="flex items-center gap-2.5">
                          <span className="px-2 py-0.5 rounded-md font-mono font-semibold bg-zinc-100 dark:bg-white/[0.07] text-zinc-800 dark:text-zinc-200 tabular-nums">
                            #{globalIdx}
                          </span>
                          <span className="font-semibold text-zinc-800 dark:text-zinc-200">
                            {grp.type === 'SIMILAR'
                              ? `视觉相似组（相似度 ${grp.similarity_score || 95}%+）`
                              : '100% 字节级完全相同副本'}
                          </span>
                          <span className="text-zinc-400 font-mono">
                            共 {grp.items.length} 份
                          </span>
                        </div>
                        <span className="text-[11px] text-zinc-400">
                          点击图片放大对比焦点细节，点击右上角按钮切换保留/隔离
                        </span>
                      </div>

                      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 2xl:grid-cols-5 gap-4">
                        {grp.items.map((itm, itemIdx) => {
                          const isQuarantine = quarantineSet.has(itm.path);
                          return (
                            <div
                              key={itm.path}
                              className={`group rounded-xl border overflow-hidden flex flex-col transition-all ${
                                isQuarantine
                                  ? 'border-rose-500/45 bg-rose-500/[0.03] dark:bg-rose-500/[0.05]'
                                  : 'border-emerald-500/45 bg-emerald-500/[0.03] dark:bg-emerald-500/[0.05]'
                              }`}
                            >
                              {/* 无色偏暗灰底完整画幅预览区（不强行裁切竖构图照片！） */}
                              <div
                                onClick={() =>
                                  setLightboxState({ open: true, group: grp, index: itemIdx })
                                }
                                className="relative h-44 bg-zinc-900 flex items-center justify-center cursor-zoom-in overflow-hidden"
                              >
                                <img
                                  src={`/api/dedup/preview?path=${encodeURIComponent(itm.path)}&size=thumb`}
                                  alt={itm.file_name}
                                  loading="lazy"
                                  className="max-w-full max-h-full object-contain transition-transform duration-200 group-hover:scale-[1.03]"
                                  onError={(e) => {
                                    e.currentTarget.style.display = 'none';
                                  }}
                                />

                                {/* 左上角放大提示 */}
                                <span className="opacity-0 group-hover:opacity-100 absolute left-2.5 top-2.5 p-1.5 rounded-lg bg-black/70 text-white transition-opacity">
                                  <Maximize2 className="w-3.5 h-3.5" />
                                </span>

                                {/* 右上角独立裁决切换按钮 */}
                                <button
                                  type="button"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    toggleItemQuarantine(itm, grp);
                                  }}
                                  className={`absolute right-2.5 top-2.5 px-2.5 py-1 rounded-lg text-[11px] font-semibold shadow-md transition-colors ${
                                    isQuarantine
                                      ? 'bg-rose-600 hover:bg-rose-500 text-white'
                                      : 'bg-emerald-600 hover:bg-emerald-500 text-white'
                                  }`}
                                >
                                  {isQuarantine ? '移入隔离' : '保留原片'}
                                </button>

                                {itm.is_raw && (
                                  <span className="absolute left-2.5 bottom-2.5 px-1.5 py-0.5 rounded text-[10px] font-mono font-bold bg-amber-500 text-zinc-950">
                                    RAW
                                  </span>
                                )}
                              </div>

                              {/* 元数据参数对比 */}
                              <div className="p-3 flex-1 flex flex-col justify-between space-y-1.5 text-xs">
                                <div>
                                  <div
                                    className="font-semibold text-zinc-900 dark:text-zinc-100 truncate"
                                    title={itm.file_name}
                                  >
                                    {itm.file_name}
                                  </div>
                                  <div
                                    className="text-[11px] font-mono text-zinc-500 dark:text-zinc-400 truncate mt-0.5"
                                    title={itm.path}
                                  >
                                    {getParentFolder(itm.path)}
                                  </div>
                                </div>
                                <div className="pt-1 border-t border-zinc-200/60 dark:border-white/[0.06] flex items-center justify-between text-[11px] font-mono tabular-nums text-zinc-500">
                                  <span>
                                    {itm.width > 0 ? `${itm.width}×${itm.height}` : '媒体文件'}
                                  </span>
                                  <span>{formatBytes(itm.file_size)}</span>
                                </div>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  );
                })}
              </div>

              <div className="rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08]">
                <Pagination
                  currentPage={groupPage}
                  totalItems={allGroups.length}
                  pageSize={groupsPerPage}
                  onPageChange={(p) => {
                    setGroupPage(p);
                    window.scrollTo({ top: 0, behavior: 'smooth' });
                  }}
                />
              </div>
            </>
          )}
        </div>
      )}

      {/* 按文件夹批量裁决模态框 */}
      {folderRuleModalOpen && (
        <div className="fixed inset-0 z-[85] flex items-center justify-center p-4 bg-black/55 backdrop-blur-xs">
          <div className="w-full max-w-2xl rounded-2xl bg-white dark:bg-[#141418] border border-zinc-200 dark:border-white/10 shadow-2xl flex flex-col max-h-[80vh] overflow-hidden">
            <div className="px-5 py-4 border-b border-zinc-200 dark:border-white/[0.08] flex items-center justify-between">
              <div>
                <h3 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
                  按所属文件夹批量保留 / 隔离
                </h3>
                <p className="text-[11px] text-zinc-500 mt-0.5">
                  内置防误删保护：若同一组重复照片全部位于同一目录，系统将自动保留其中最优的 1 张绝不全删
                </p>
              </div>
              <button
                type="button"
                onClick={() => setFolderRuleModalOpen(false)}
                className="p-1.5 rounded-lg text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto divide-y divide-zinc-200/60 dark:divide-white/[0.06] p-2">
              {folderStats.map((fs) => (
                <div
                  key={fs.folder}
                  className="p-3 flex flex-wrap items-center justify-between gap-3 text-xs"
                >
                  <div className="min-w-0 flex-1">
                    <div className="font-mono text-zinc-800 dark:text-zinc-200 truncate" title={fs.folder}>
                      {fs.folder}
                    </div>
                    <div className="text-[11px] text-zinc-400 font-mono tabular-nums mt-0.5">
                      涉及 {fs.count} 个重复候选文件 · 共 {formatBytes(fs.totalBytes)}
                    </div>
                  </div>
                  <div className="flex items-center gap-2 shrink-0">
                    <button
                      type="button"
                      onClick={() => applyFolderBatchDecision(fs.folder, 'KEEP')}
                      className="px-3 py-1.5 rounded-lg text-[11px] font-semibold bg-emerald-500/12 text-emerald-700 dark:text-emerald-400 hover:bg-emerald-500/20"
                    >
                      优先保留此目录
                    </button>
                    <button
                      type="button"
                      onClick={() => applyFolderBatchDecision(fs.folder, 'QUARANTINE')}
                      className="px-3 py-1.5 rounded-lg text-[11px] font-semibold bg-rose-500/12 text-rose-700 dark:text-rose-400 hover:bg-rose-500/20"
                    >
                      隔离此目录副本
                    </button>
                  </div>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* 隔离区历史批次还原模态框 */}
      {restoreModalOpen && (
        <div className="fixed inset-0 z-[85] flex items-center justify-center p-4 bg-black/55 backdrop-blur-xs">
          <div className="w-full max-w-xl rounded-2xl bg-white dark:bg-[#141418] border border-zinc-200 dark:border-white/10 shadow-2xl flex flex-col max-h-[75vh] overflow-hidden">
            <div className="px-5 py-4 border-b border-zinc-200 dark:border-white/[0.08] flex items-center justify-between">
              <h3 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
                重复隔离区批次 · 一键原路还原
              </h3>
              <button
                type="button"
                onClick={() => setRestoreModalOpen(false)}
                className="p-1.5 rounded-lg text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto p-4">
              {loadingBatches ? (
                <div className="py-12 text-center text-xs text-zinc-500">正在检索隔离区清单...</div>
              ) : quarantineBatches.length === 0 ? (
                <div className="py-12 text-center text-xs text-zinc-400">
                  当前盘符下暂无待还原的隔离批次记录
                </div>
              ) : (
                <div className="space-y-2.5">
                  {quarantineBatches.map((b) => (
                    <div
                      key={b.manifest_path}
                      className="p-3.5 rounded-xl bg-zinc-50 dark:bg-[#1a1a20] border border-zinc-200 dark:border-white/10 flex items-center justify-between gap-3 text-xs"
                    >
                      <div className="min-w-0">
                        <div className="font-semibold text-zinc-900 dark:text-zinc-100 font-mono">
                          批次 {b.batch_id}
                        </div>
                        <div className="text-[11px] text-zinc-500 font-mono tabular-nums mt-0.5">
                          {formatDateTime(b.created_at)} · 共隔离 {b.total_quarantined} 项 (
                          {formatBytes(b.freed_bytes)})
                        </div>
                      </div>
                      <button
                        type="button"
                        onClick={() => handleRestoreBatch(b.manifest_path)}
                        className="px-3.5 py-1.5 rounded-lg text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white shrink-0"
                      >
                        原路无损还原
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      <FolderBrowserModal
        open={browserOpen}
        title="添加需要查重的相册文件夹"
        initialPath={targetDirs[0] || ''}
        mode="folder"
        onClose={() => setBrowserOpen(false)}
        onConfirm={(picked) => addTargetDir(picked)}
      />

      <ImageLightbox
        open={lightboxState.open}
        group={lightboxState.group}
        initialIndex={lightboxState.index}
        quarantineSet={quarantineSet}
        onToggleQuarantine={(itm) => toggleItemQuarantine(itm, lightboxState.group)}
        onClose={() => setLightboxState((prev) => ({ ...prev, open: false }))}
      />
    </div>
  );
}
