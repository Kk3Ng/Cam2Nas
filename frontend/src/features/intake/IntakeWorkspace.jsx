import React, { useState, useEffect, useRef, useCallback } from 'react';
import {
  Camera,
  Usb,
  Server,
  HardDrive,
  FolderOpen,
  RefreshCw,
  Play,
  Square,
  RotateCcw,
  BookmarkCheck,
  CheckCircle2,
  AlertTriangle,
  XCircle,
  Sparkles,
  FolderTree,
  List,
  Split,
  Ban,
  Undo2,
  Download,
  X,
  Link2,
} from 'lucide-react';
import { apiFetch } from '../../lib/api';
import { formatBytes, TEMPLATE_PRESETS } from '../../lib/format';
import { useToast, useConfirm } from '../../components/ui/ToastProvider';
import { FolderBrowserModal } from '../../components/ui/FolderBrowserModal';
import { StepIndicator } from '../../components/ui/StepIndicator';
import { Pagination } from '../../components/ui/Pagination';

const INTAKE_STEPS = [
  { id: 'CONFIG', label: '来源与归档规则' },
  { id: 'PREVIEW', label: '行程命名与预检' },
  { id: 'TRANSFERRING', label: '双缓冲核验入库' },
  { id: 'FINISHED', label: '完整性审计报告' },
];

export function IntakeWorkspace({
  defaultSourceDir = '',
  defaultTargetDir = '',
  defaultTemplate = '{YYYY}/{DateRange}_{Event}/{OriginalName}',
  resumeBatchId = '',
  onClearResumeBatchId,
  onSaveDefaultPaths,
  onBusyChange,
}) {
  const toast = useToast();
  const confirm = useConfirm();

  const [stage, setStage] = useState('CONFIG'); // CONFIG | PREVIEW | TRANSFERRING | FINISHED
  const [drives, setDrives] = useState([]);
  const [loadingDrives, setLoadingDrives] = useState(false);

  const [sourceDir, setSourceDir] = useState(defaultSourceDir);
  const [targetDir, setTargetDir] = useState(defaultTargetDir);
  const [template, setTemplate] = useState(defaultTemplate);
  const [eventName, setEventName] = useState('');
  const [deviceOverride, setDeviceOverride] = useState('');

  // 目标目录防抖可写性检测状态
  const [targetCheck, setTargetCheck] = useState(null);
  const [checkingTarget, setCheckingTarget] = useState(false);

  // 扫描与重规划状态
  const [isScanning, setIsScanning] = useState(false);
  const [scanProgress, setScanProgress] = useState(null);
  const [scanResult, setScanResult] = useState(null);

  // 多日事件编辑与单文件覆盖项
  const [dateEvents, setDateEvents] = useState({});
  const [dateEventsDirty, setDateEventsDirty] = useState(false);
  const [itemOverrides, setItemOverrides] = useState({});

  // 预览视图控制
  const [viewMode, setViewMode] = useState('TREE'); // TREE | TABLE
  const [activeFilter, setActiveFilter] = useState('ALL'); // ALL | COPY | SKIP | CONFLICT | PAIR | ERROR
  const [tablePage, setTablePage] = useState(1);
  const [treeGroupPages, setTreeGroupPages] = useState({});
  const [selectedPaths, setSelectedPaths] = useState(new Set());

  // 独立拆分事件模态框状态（完整受控声明，彻底修复旧版 ReferenceError 白屏崩溃）
  const [splitModalOpen, setSplitModalOpen] = useState(false);
  const [splitTargetPaths, setSplitTargetPaths] = useState([]);
  const [splitEventInput, setSplitEventInput] = useState('');

  // 文件夹选择模态框
  const [browserModal, setBrowserModal] = useState({
    open: false,
    title: '',
    initialPath: '',
    onPick: null,
  });

  // 传输实时状态与最终报告
  const [activeBatchId, setActiveBatchId] = useState('');
  const [transferState, setTransferState] = useState(null);
  const [finalReport, setFinalReport] = useState(null);

  const pollTimerRef = useRef(null);
  const scanPollRef = useRef(null);
  const unmountedRef = useRef(false);

  useEffect(() => {
    unmountedRef.current = false;
    return () => {
      unmountedRef.current = true;
      if (pollTimerRef.current) clearTimeout(pollTimerRef.current);
      if (scanPollRef.current) clearInterval(scanPollRef.current);
    };
  }, []);

  // 同步外部初始默认配置
  const syncedDefaultsRef = useRef(false);
  useEffect(() => {
    if (!syncedDefaultsRef.current && (defaultTargetDir || defaultTemplate)) {
      if (defaultSourceDir && !sourceDir) setSourceDir(defaultSourceDir);
      if (defaultTargetDir) setTargetDir(defaultTargetDir);
      if (defaultTemplate) setTemplate(defaultTemplate);
      syncedDefaultsRef.current = true;
    }
  }, [defaultSourceDir, defaultTargetDir, defaultTemplate, sourceDir]);

  const loadDrives = useCallback(async () => {
    setLoadingDrives(true);
    try {
      const list = await apiFetch('/api/drives');
      if (!unmountedRef.current) {
        setDrives(list || []);
        // 若来源为空且探测到唯一移动存储卡，贴心自动预填
        if (!sourceDir) {
          const removable = (list || []).filter((d) => d.is_removable);
          if (removable.length === 1) {
            setSourceDir(removable[0].mountpoint);
          }
        }
      }
    } catch {
      // ignore
    } finally {
      if (!unmountedRef.current) setLoadingDrives(false);
    }
  }, [sourceDir]);

  useEffect(() => {
    loadDrives();
  }, [loadDrives]);

  // 500ms 防抖检测目标归档目录可写性（后端已重构为零 mkdir 副作用）
  useEffect(() => {
    const clean = (targetDir || '').trim();
    if (!clean) {
      setTargetCheck(null);
      return;
    }
    const timer = setTimeout(async () => {
      setCheckingTarget(true);
      try {
        const res = await apiFetch('/api/drives/check-writable', {
          method: 'POST',
          body: { path: clean },
        });
        if (!unmountedRef.current) setTargetCheck(res);
      } catch (err) {
        if (!unmountedRef.current) {
          setTargetCheck({ writable: false, error: err.message });
        }
      } finally {
        if (!unmountedRef.current) setCheckingTarget(false);
      }
    }, 500);
    return () => clearTimeout(timer);
  }, [targetDir]);

  // 防重叠递归追踪批次执行状态
  const trackIntakeBatch = useCallback(
    (batchId) => {
      if (pollTimerRef.current) clearTimeout(pollTimerRef.current);
      setActiveBatchId(batchId);
      setStage('TRANSFERRING');
      onBusyChange?.(true);

      const poll = async () => {
        if (unmountedRef.current) return;
        try {
          const state = await apiFetch(`/api/intake/status/${encodeURIComponent(batchId)}`);
          if (unmountedRef.current) return;
          setTransferState(state);

          if (state.phase === 'FINISHED' || state.phase === 'ERROR') {
            const report = state.final_result || {
              batch_id: batchId,
              status: 'FAILED',
              safe_to_format: false,
              total_files: 0,
              success_count: 0,
              fail_count: 1,
              skip_count: 0,
              excluded_count: 0,
              unrecognized_count: 0,
              copied_bytes: 0,
              errors: [state.error || '入库管道发生异常'],
            };
            setFinalReport(report);
            setStage('FINISHED');
            onBusyChange?.(false);
            return;
          }
        } catch (err) {
          if (err.status === 404) {
            onBusyChange?.(false);
            toast.error('未找到该入库批次');
            setStage('CONFIG');
            return;
          }
        }
        pollTimerRef.current = setTimeout(poll, 400);
      };

      poll();
    },
    [onBusyChange, toast]
  );

  // 响应从「入库审计账本」跳转过来的断点续传请求，或页面刷新后自动接管后台进行中批次
  useEffect(() => {
    if (resumeBatchId) {
      apiFetch('/api/intake/start', {
        method: 'POST',
        body: { batch_id: resumeBatchId },
      })
        .then(() => {
          toast.info(`已启动断点续传批次 ${resumeBatchId}`);
          trackIntakeBatch(resumeBatchId);
        })
        .catch((err) => {
          // 若已在运行中，直接挂载监控
          if (err.status === 400) {
            trackIntakeBatch(resumeBatchId);
          } else {
            toast.error(err.message);
          }
        })
        .finally(() => {
          onClearResumeBatchId?.();
        });
    }
  }, [resumeBatchId, onClearResumeBatchId, toast, trackIntakeBatch]);

  useEffect(() => {
    // 初次挂载时检查是否有正在后台运行的批次并自动接管进度展示
    apiFetch('/api/ledger/batches?limit=5')
      .then((data) => {
        const running = (data.batches || []).find(
          (b) => b.status === 'IN_PROGRESS' || b.status === 'VERIFYING'
        );
        if (running && stage === 'CONFIG') {
          trackIntakeBatch(running.id);
        }
      })
      .catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 执行扫描或重规划（单一受控入口，防止并发写库冲突）
  const executeScanPlan = async ({
    nextDateEvents = dateEvents,
    nextOverrides = itemOverrides,
    existingBatchId = scanResult?.batch_id || null,
    silent = false,
  } = {}) => {
    if (!sourceDir.trim() || !targetDir.trim()) {
      toast.warning('请完整填写素材来源目录与 NAS 归档目标目录');
      return null;
    }

    setIsScanning(true);
    setScanProgress({ percent: 5, message: '正在遍历源目录文件树...' });

    if (scanPollRef.current) clearInterval(scanPollRef.current);
    scanPollRef.current = setInterval(async () => {
      try {
        const p = await apiFetch('/api/scan/progress');
        if (!unmountedRef.current && p.is_scanning) {
          setScanProgress(p);
        }
      } catch {
        // ignore
      }
    }, 350);

    try {
      const res = await apiFetch('/api/scan', {
        method: 'POST',
        body: {
          source_dir: sourceDir.trim(),
          target_dir: targetDir.trim(),
          template: template.trim(),
          event_name: eventName.trim() || null,
          device_override: deviceOverride.trim() || null,
          date_events: nextDateEvents,
          item_overrides: nextOverrides,
          batch_id: existingBatchId,
        },
      });

      setScanResult(res);
      // 合并每日事件名（保留已自动匹配出的事件名展示）
      const syncedDates = { ...nextDateEvents };
      for (const d of res.daily_breakdown || []) {
        if (!(d.date in syncedDates) && d.event_name) {
          syncedDates[d.date] = d.event_name;
        }
      }
      setDateEvents(syncedDates);
      setDateEventsDirty(false);
      setItemOverrides(res.item_overrides || {});
      setStage('PREVIEW');

      // 清理在最新结果中已不存在的勾选路径
      const validPaths = new Set((res.items || []).map((x) => x.source_path));
      setSelectedPaths((prev) => new Set([...prev].filter((p) => validPaths.has(p))));

      if (!silent) {
        toast.success(`扫描完成：共识别 ${res.stats?.total_files || 0} 个媒体与伴生文件`);
      }
      return res;
    } catch (err) {
      toast.error(err.message);
      return null;
    } finally {
      if (scanPollRef.current) {
        clearInterval(scanPollRef.current);
        scanPollRef.current = null;
      }
      setIsScanning(false);
      setScanProgress(null);
    }
  };

  const handleApplyDateEvents = async () => {
    await executeScanPlan({
      nextDateEvents: dateEvents,
      nextOverrides: itemOverrides,
      existingBatchId: scanResult?.batch_id,
      silent: false,
    });
  };

  // 打开单独分类/拆分事件弹窗
  const openSplitModalForPaths = (paths, initialEvent = '') => {
    if (!paths || paths.length === 0) return;
    setSplitTargetPaths(paths);
    setSplitEventInput(initialEvent || '');
    setSplitModalOpen(true);
  };

  const handleConfirmSplitEvent = async (e) => {
    e?.preventDefault();
    const nextOv = { ...itemOverrides };
    const cleanEv = splitEventInput.trim();
    for (const p of splitTargetPaths) {
      nextOv[p] = {
        ...(nextOv[p] || {}),
        custom_event: cleanEv || null,
        excluded: false,
      };
    }
    setSplitModalOpen(false);
    setSelectedPaths(new Set());
    await executeScanPlan({
      nextDateEvents: dateEvents,
      nextOverrides: nextOv,
      existingBatchId: scanResult?.batch_id,
      silent: true,
    });
    toast.success(
      cleanEv
        ? `已将 ${splitTargetPaths.length} 个文件拆分归类至事件「${cleanEv}」`
        : `已恢复 ${splitTargetPaths.length} 个文件的默认当日事件归类`
    );
  };

  const handleToggleExcludePaths = async (paths, shouldExclude) => {
    if (!paths || paths.length === 0) return;
    const nextOv = { ...itemOverrides };
    for (const p of paths) {
      nextOv[p] = {
        ...(nextOv[p] || {}),
        excluded: shouldExclude,
      };
    }
    setSelectedPaths(new Set());
    await executeScanPlan({
      nextDateEvents: dateEvents,
      nextOverrides: nextOv,
      existingBatchId: scanResult?.batch_id,
      silent: true,
    });
    toast.info(
      shouldExclude
        ? `已将 ${paths.length} 个文件设为本次暂不导入`
        : `已将 ${paths.length} 个文件恢复纳入本次导入`
    );
  };

  const handleStartIntake = async () => {
    let latestPlan = scanResult;
    // 仅当用户修改了每日事件输入框但尚未点击“应用”时，才在启动前自动同步重规划一次
    if (dateEventsDirty) {
      latestPlan = await executeScanPlan({
        nextDateEvents: dateEvents,
        nextOverrides: itemOverrides,
        existingBatchId: scanResult?.batch_id,
        silent: true,
      });
      if (!latestPlan) return;
    }

    if (!latestPlan?.batch_id) return;
    try {
      await apiFetch('/api/intake/start', {
        method: 'POST',
        body: { batch_id: latestPlan.batch_id },
      });
      trackIntakeBatch(latestPlan.batch_id);
    } catch (err) {
      toast.error(`启动入库失败: ${err.message}`);
    }
  };

  const handleCancelIntake = async () => {
    if (!activeBatchId) return;
    const ok = await confirm({
      title: '暂停并中止当前入库批次？',
      description:
        '已完成校验的文件已安全记录在总账中，未完成的大视频将保留安全断点切片。中止期间请勿清空原存储卡！',
      confirmText: '暂停入库',
      tone: 'warning',
    });
    if (!ok) return;
    try {
      await apiFetch(`/api/intake/cancel/${encodeURIComponent(activeBatchId)}`, {
        method: 'POST',
      });
      toast.info('正在安全收尾当前分块并保存进度...');
    } catch (err) {
      toast.error(err.message);
    }
  };

  const handleResetWizard = () => {
    setScanResult(null);
    setDateEvents({});
    setDateEventsDirty(false);
    setItemOverrides({});
    setSelectedPaths(new Set());
    setTransferState(null);
    setFinalReport(null);
    setActiveBatchId('');
    setStage('CONFIG');
    loadDrives();
  };

  // 切换筛选条件时，同时重置平铺表分页与所有目录树内部分页（修复分页越界变空 Bug）
  const handleSelectFilter = (filterKey) => {
    setActiveFilter(filterKey);
    setTablePage(1);
    setTreeGroupPages({});
  };

  const matchItemFilter = (it) => {
    if (activeFilter === 'COPY') return it.action === 'COPY' || it.action === 'RESOLVE_CONFLICT';
    if (activeFilter === 'SKIP') return it.action === 'SKIP_DUPLICATE';
    if (activeFilter === 'CONFLICT') return it.action === 'RESOLVE_CONFLICT';
    if (activeFilter === 'PAIR') return Boolean(it.pair_group_id);
    if (activeFilter === 'ERROR') return it.action === 'ERROR';
    return true;
  };

  const toggleSelectOne = (srcPath) => {
    setSelectedPaths((prev) => {
      const next = new Set(prev);
      if (next.has(srcPath)) next.delete(srcPath);
      else next.add(srcPath);
      return next;
    });
  };

  const toggleSelectGroup = (itemsList) => {
    const paths = itemsList.map((x) => x.source_path);
    setSelectedPaths((prev) => {
      const next = new Set(prev);
      const allSelected = paths.length > 0 && paths.every((p) => next.has(p));
      if (allSelected) {
        paths.forEach((p) => next.delete(p));
      } else {
        paths.forEach((p) => next.add(p));
      }
      return next;
    });
  };

  const stepIndex = INTAKE_STEPS.findIndex((s) => s.id === stage);
  const stats = scanResult?.stats || {};

  // 计算精确传输百分比（以实际需拷贝的 copy_bytes 为分母，修复含跳过项时进度跳变 Bug）
  const copyDenominator =
    transferState?.total_bytes > 0
      ? transferState.total_bytes
      : stats.copy_bytes > 0
        ? stats.copy_bytes
        : 0;
  const transferPercent =
    copyDenominator > 0
      ? Math.min(100, Math.round(((transferState?.copied_bytes || 0) / copyDenominator) * 100))
      : transferState?.total_files > 0
        ? Math.min(100, Math.round(((transferState?.current_index || 0) / transferState.total_files) * 100))
        : 0;

  const filteredFlatItems = (scanResult?.items || []).filter(matchItemFilter);
  const flatPageSize = 35;
  const pagedFlatItems = filteredFlatItems.slice(
    (tablePage - 1) * flatPageSize,
    tablePage * flatPageSize
  );

  return (
    <div className="space-y-6">
      {/* 顶部标题与步骤导航 */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold text-zinc-900 dark:text-zinc-100">
            相机与无人机素材智能入库
          </h1>
          <p className="text-sm text-zinc-500 dark:text-zinc-400 mt-1">
            全目录无盲区扫描（含 Sony M4ROOT / AVCHD / RAW+XMP 配对）、多日行程自动合并命名与双重完整性核验
          </p>
        </div>
        <StepIndicator steps={INTAKE_STEPS} currentStepIndex={stepIndex} />
      </div>

      {/* ================= 阶段 1：来源盘符与归档规则配置 ================= */}
      {stage === 'CONFIG' && (
        <div className="space-y-6">
          {/* 磁盘与存储卡快捷选择面板 */}
          <section className="p-6 rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] space-y-4 shadow-2xs">
            <div className="flex items-center justify-between">
              <div>
                <h2 className="text-base font-semibold text-zinc-900 dark:text-zinc-100">
                  快捷点选物理盘符 / 存储卡 / NAS 挂载盘
                </h2>
                <p className="text-xs text-zinc-500 dark:text-zinc-400 mt-0.5">
                  点击任意盘符卡片即可快速填入下方「素材来源目录」
                </p>
              </div>
              <button
                type="button"
                onClick={loadDrives}
                className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-medium border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-white/[0.05] transition-colors"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${loadingDrives ? 'animate-spin' : ''}`} />
                刷新设备
              </button>
            </div>

            <div className="grid grid-cols-[repeat(auto-fit,minmax(14rem,1fr))] gap-3.5">
              {drives.map((d) => {
                // 大小写不敏感匹配盘符高亮
                const mpLower = d.mountpoint.toLowerCase();
                const isSourceSelected = sourceDir.toLowerCase().startsWith(mpLower);
                const isTargetSelected = targetDir.toLowerCase().startsWith(mpLower);

                return (
                  <div
                    key={d.mountpoint}
                    onClick={() => setSourceDir(d.mountpoint)}
                    className={`p-4 rounded-xl border cursor-pointer transition-all flex flex-col justify-between gap-3 ${
                      isSourceSelected
                        ? 'border-emerald-500/60 bg-emerald-500/[0.06] dark:bg-emerald-500/[0.10] ring-1 ring-emerald-500/30'
                        : isTargetSelected
                          ? 'border-sky-500/50 bg-sky-500/[0.04] dark:bg-sky-500/[0.08]'
                          : 'border-zinc-200 dark:border-white/10 hover:bg-zinc-50 dark:hover:bg-white/[0.03]'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        {d.is_removable ? (
                          <Usb className="w-4 h-4 text-emerald-500" />
                        ) : d.is_remote ? (
                          <Server className="w-4 h-4 text-sky-500" />
                        ) : (
                          <HardDrive className="w-4 h-4 text-zinc-500 dark:text-zinc-400" />
                        )}
                        <span className="font-mono font-bold text-base text-zinc-900 dark:text-zinc-100">
                          {d.mountpoint}
                        </span>
                      </div>
                      <span
                        className={`px-2 py-0.5 rounded-md text-xs font-medium ${
                          d.is_removable
                            ? 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400'
                            : d.is_remote
                              ? 'bg-sky-500/15 text-sky-600 dark:text-sky-400'
                              : 'bg-zinc-200/70 dark:bg-white/10 text-zinc-600 dark:text-zinc-400'
                        }`}
                      >
                        {d.is_removable ? '相机存储卡' : d.is_remote ? 'NAS 网络盘' : '本地磁盘'}
                      </span>
                    </div>

                    <div className="space-y-1.5">
                      <div className="h-2 w-full rounded-full bg-zinc-200 dark:bg-zinc-800 overflow-hidden">
                        <div
                          className={`h-full rounded-full ${
                            d.percent > 90 ? 'bg-rose-500' : 'bg-emerald-500'
                          }`}
                          style={{ width: `${Math.min(100, d.percent || 0)}%` }}
                        />
                      </div>
                      <div className="flex items-center justify-between text-xs font-mono tabular-nums text-zinc-500 dark:text-zinc-400">
                        <span>可用 {formatBytes(d.free_bytes)}</span>
                        <span>共 {formatBytes(d.total_bytes)}</span>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </section>

          {/* 详细路径与归档命名表单 */}
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
            <section className="lg:col-span-7 p-6 rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] space-y-5 shadow-2xs">
              <h2 className="text-base font-semibold text-zinc-900 dark:text-zinc-100">
                来源路径与 NAS 目标归档目录
              </h2>

              <div className="space-y-4">
                <div>
                  <label className="block text-sm font-medium text-zinc-700 dark:text-zinc-300 mb-1.5">
                    1. 素材来源目录（SD 卡盘符或本地待整理文件夹）
                  </label>
                  <div className="flex items-center gap-2.5">
                    <input
                      type="text"
                      value={sourceDir}
                      onChange={(e) => setSourceDir(e.target.value)}
                      placeholder="例如：G:\ 或 D:\CameraImport"
                      className="flex-1 px-4 py-2.5 rounded-xl text-sm font-mono bg-zinc-50 dark:bg-[#18181d] border border-zinc-200 dark:border-white/10 text-zinc-900 dark:text-zinc-100 focus:outline-none focus:ring-2 focus:ring-emerald-500/40"
                    />
                    <button
                      type="button"
                      onClick={() =>
                        setBrowserModal({
                          open: true,
                          title: '选择相机素材来源目录',
                          initialPath: sourceDir,
                          onPick: setSourceDir,
                        })
                      }
                      className="inline-flex items-center gap-1.5 px-4 py-2.5 rounded-xl text-sm font-medium border border-zinc-200 dark:border-white/10 bg-zinc-50 dark:bg-zinc-900 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors"
                    >
                      <FolderOpen className="w-4 h-4 text-emerald-500" />
                      浏览
                    </button>
                  </div>
                </div>

                <div>
                  <div className="flex items-center justify-between mb-1.5">
                    <label className="text-sm font-medium text-zinc-700 dark:text-zinc-300">
                      2. NAS 归档目标根目录
                    </label>
                    {targetDir.trim() && onSaveDefaultPaths && (
                      <button
                        type="button"
                        onClick={() =>
                          onSaveDefaultPaths({
                            default_target_dir: targetDir.trim(),
                            default_template: template.trim(),
                          })
                        }
                        className="inline-flex items-center gap-1 text-xs font-medium text-emerald-600 dark:text-emerald-400 hover:underline"
                      >
                        <BookmarkCheck className="w-3.5 h-3.5" />
                        保存为默认归档目录
                      </button>
                    )}
                  </div>
                  <div className="flex items-center gap-2.5">
                    <input
                      type="text"
                      value={targetDir}
                      onChange={(e) => setTargetDir(e.target.value)}
                      placeholder="例如：Z:\Archive\Photos"
                      className="flex-1 px-4 py-2.5 rounded-xl text-sm font-mono bg-zinc-50 dark:bg-[#18181d] border border-zinc-200 dark:border-white/10 text-zinc-900 dark:text-zinc-100 focus:outline-none focus:ring-2 focus:ring-emerald-500/40"
                    />
                    <button
                      type="button"
                      onClick={() =>
                        setBrowserModal({
                          open: true,
                          title: '选择 NAS 归档目标根目录',
                          initialPath: targetDir,
                          onPick: setTargetDir,
                        })
                      }
                      className="inline-flex items-center gap-1.5 px-4 py-2.5 rounded-xl text-sm font-medium border border-zinc-200 dark:border-white/10 bg-zinc-50 dark:bg-zinc-900 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors"
                    >
                      <FolderOpen className="w-4 h-4 text-emerald-500" />
                      浏览
                    </button>
                  </div>

                  {/* 防抖可写性与容量探测反馈 */}
                  <div className="mt-2.5 min-h-[22px] text-xs">
                    {checkingTarget ? (
                      <span className="text-zinc-400 inline-flex items-center gap-1.5">
                        <RefreshCw className="w-3.5 h-3.5 animate-spin" />
                        正在校验目标目录可写状态...
                      </span>
                    ) : targetCheck ? (
                      targetCheck.writable ? (
                        <span className="text-emerald-600 dark:text-emerald-400 inline-flex items-center gap-1.5 font-mono tabular-nums">
                          <CheckCircle2 className="w-4 h-4 shrink-0" />
                          {targetCheck.will_create
                            ? '上级目录可写（入库时自动建夹）'
                            : '具备写入权限'}{' '}
                          · 可用容量 {formatBytes(targetCheck.free_bytes)}
                        </span>
                      ) : (
                        <span className="text-rose-500 inline-flex items-center gap-1.5">
                          <XCircle className="w-4 h-4 shrink-0" />
                          目标不可写: {targetCheck.error || '无法访问该路径'}
                        </span>
                      )
                    ) : null}
                  </div>
                </div>
              </div>
            </section>

            <section className="lg:col-span-5 p-6 rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] flex flex-col justify-between space-y-5 shadow-2xs">
              <div className="space-y-4">
                <h2 className="text-base font-semibold text-zinc-900 dark:text-zinc-100">
                  行程命名与目录结构（扫描后仍可按天精细拆分）
                </h2>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5">
                  <div>
                    <label className="block text-sm font-medium text-zinc-700 dark:text-zinc-300 mb-1.5">
                      统一行程 / 事件名称（选填）
                    </label>
                    <input
                      type="text"
                      value={eventName}
                      onChange={(e) => setEventName(e.target.value)}
                      placeholder="留空可自动合流已有同日相册"
                      className="w-full px-3.5 py-2.5 rounded-xl text-sm bg-zinc-50 dark:bg-[#18181d] border border-zinc-200 dark:border-white/10 text-zinc-900 dark:text-zinc-100 focus:outline-none focus:ring-2 focus:ring-emerald-500/40"
                    />
                  </div>
                  <div>
                    <label className="block text-sm font-medium text-zinc-700 dark:text-zinc-300 mb-1.5">
                      强制覆盖机型名（选填）
                    </label>
                    <input
                      type="text"
                      value={deviceOverride}
                      onChange={(e) => setDeviceOverride(e.target.value)}
                      placeholder="默认自动读取 EXIF 机型"
                      className="w-full px-3.5 py-2.5 rounded-xl text-sm bg-zinc-50 dark:bg-[#18181d] border border-zinc-200 dark:border-white/10 text-zinc-900 dark:text-zinc-100 focus:outline-none focus:ring-2 focus:ring-emerald-500/40"
                    />
                  </div>
                </div>

                <div>
                  <label className="block text-sm font-medium text-zinc-700 dark:text-zinc-300 mb-1.5">
                    目录组织模板
                  </label>
                  <select
                    value={
                      TEMPLATE_PRESETS.some((p) => p.template === template) ? template : 'CUSTOM'
                    }
                    onChange={(e) => {
                      if (e.target.value !== 'CUSTOM') setTemplate(e.target.value);
                    }}
                    className="w-full px-3.5 py-2.5 rounded-xl text-sm bg-zinc-50 dark:bg-[#18181d] border border-zinc-200 dark:border-white/10 text-zinc-900 dark:text-zinc-100 mb-2.5 focus:outline-none"
                  >
                    {TEMPLATE_PRESETS.map((p) => (
                      <option key={p.id} value={p.template}>
                        {p.name}
                      </option>
                    ))}
                    <option value="CUSTOM">自定义模板...</option>
                  </select>
                  <input
                    type="text"
                    value={template}
                    onChange={(e) => setTemplate(e.target.value)}
                    className="w-full px-3.5 py-2.5 rounded-xl text-sm font-mono bg-zinc-50 dark:bg-[#18181d] border border-zinc-200 dark:border-white/10 text-zinc-900 dark:text-zinc-100 focus:outline-none focus:ring-2 focus:ring-emerald-500/40"
                  />
                </div>
              </div>

              {/* 扫描按钮与实时进度反馈 */}
              <div className="space-y-2.5">
                {isScanning && scanProgress && (
                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between text-xs font-mono text-zinc-500">
                      <span className="truncate max-w-[260px]">{scanProgress.message}</span>
                      <span>{scanProgress.percent || 5}%</span>
                    </div>
                    <div className="h-2 w-full rounded-full bg-zinc-200 dark:bg-zinc-800 overflow-hidden">
                      <div
                        className="h-full bg-emerald-500 transition-all duration-300"
                        style={{ width: `${scanProgress.percent || 5}%` }}
                      />
                    </div>
                  </div>
                )}

                <button
                  type="button"
                  disabled={isScanning || !sourceDir.trim() || !targetDir.trim()}
                  onClick={() =>
                    executeScanPlan({
                      nextDateEvents: {},
                      nextOverrides: {},
                      existingBatchId: null,
                    })
                  }
                  className="w-full py-3 rounded-xl text-sm font-semibold bg-emerald-600 hover:bg-emerald-500 text-white shadow-sm shadow-emerald-600/20 disabled:opacity-45 flex items-center justify-center gap-2 transition-colors"
                >
                  {isScanning ? (
                    <>
                      <RefreshCw className="w-4 h-4 animate-spin" />
                      正在并发提取 EXIF 与比对总账...
                    </>
                  ) : (
                    <>
                      <Camera className="w-4 h-4" />
                      开始全盘素材扫描与风险预检
                    </>
                  )}
                </button>
              </div>
            </section>
          </div>
        </div>
      )}

      {/* ================= 阶段 2：多日行程命名与目标目录树预览 ================= */}
      {stage === 'PREVIEW' && scanResult && (
        <div className="space-y-5 pb-16">
          {/* 非媒体未知文件或扫描错误醒目提示 */}
          {(stats.unrecognized_count > 0 || stats.error_count > 0) && (
            <div className="p-4 rounded-2xl bg-amber-500/[0.08] border border-amber-500/35 flex items-start gap-3 text-xs">
              <AlertTriangle className="w-5 h-5 text-amber-500 shrink-0 mt-0.5" />
              <div className="space-y-1 text-zinc-800 dark:text-zinc-200">
                {stats.unrecognized_count > 0 && (
                  <div>
                    源目录中检测到 <strong>{stats.unrecognized_count}</strong> 个非相机媒体格式文件（如文档、压缩包等）未纳入本次影像归档。如需备份这些杂项文件请使用左侧「通用文件直传」，完成前请勿直接格式化整张卡！
                  </div>
                )}
                {stats.error_count > 0 && (
                  <div className="text-rose-500 font-semibold">
                    存在 {stats.error_count} 个文件或子目录无法读取，已在下方异常分组列出！
                  </div>
                )}
              </div>
            </div>
          )}

          {/* 5 维筛选统计卡（克制石墨灰底色 + 精准语义指示色） */}
          <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
            {[
              {
                key: 'ALL',
                label: '识别总素材',
                val: stats.total_files || 0,
                sub: formatBytes(stats.total_bytes || 0),
                tone: 'text-zinc-900 dark:text-zinc-100',
              },
              {
                key: 'COPY',
                label: '本次待写入',
                val: stats.copy_count || 0,
                sub: formatBytes(stats.copy_bytes || 0),
                tone: 'text-emerald-600 dark:text-emerald-400',
              },
              {
                key: 'SKIP',
                label: '已备份跳过',
                val: stats.skip_duplicate_count || 0,
                sub: formatBytes(stats.skip_duplicate_bytes || 0),
                tone: 'text-sky-600 dark:text-sky-400',
              },
              {
                key: 'CONFLICT',
                label: '同名改名保护',
                val: stats.conflict_count || 0,
                sub: '保留双份零覆盖',
                tone: 'text-amber-600 dark:text-amber-400',
              },
              {
                key: 'PAIR',
                label: 'RAW+伴生配对组',
                val: stats.paired_groups_count || 0,
                sub: '自动同夹归档',
                tone: 'text-zinc-800 dark:text-zinc-200',
              },
            ].map((c) => (
              <button
                key={c.key}
                type="button"
                onClick={() => handleSelectFilter(c.key)}
                className={`p-4 rounded-2xl border text-left transition-all ${
                  activeFilter === c.key
                    ? 'bg-white dark:bg-[#191920] border-emerald-500/50 ring-1 ring-emerald-500/30'
                    : 'bg-white dark:bg-[#121216] border-zinc-200/80 dark:border-white/[0.08] hover:border-zinc-300 dark:hover:border-white/15'
                }`}
              >
                <div className="text-[11px] text-zinc-500 dark:text-zinc-400">{c.label}</div>
                <div className={`text-xl font-bold font-mono tabular-nums mt-1 ${c.tone}`}>
                  {c.val}
                </div>
                <div className="text-[11px] font-mono text-zinc-400 mt-0.5">{c.sub}</div>
              </button>
            ))}
          </div>

          {/* 多日行程分天命名与智能合流面板 */}
          {scanResult.daily_breakdown?.length > 0 && (
            <section className="p-5 rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <h3 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                    拍摄日期聚类与分日事件命名（连续多天填写相同事件名将自动合并为日期区间文件夹）
                  </h3>
                </div>
                <button
                  type="button"
                  disabled={isScanning || !dateEventsDirty}
                  onClick={handleApplyDateEvents}
                  className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white disabled:opacity-40 transition-colors"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${isScanning ? 'animate-spin' : ''}`} />
                  应用每日事件并更新预览路径
                </button>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
                {scanResult.daily_breakdown.map((d) => (
                  <div
                    key={d.date}
                    className="p-3.5 rounded-xl bg-zinc-50 dark:bg-[#18181d] border border-zinc-200/80 dark:border-white/[0.07] space-y-2"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono font-bold text-xs text-zinc-900 dark:text-zinc-100">
                        {d.date}
                      </span>
                      <span className="text-[11px] font-mono tabular-nums text-zinc-500">
                        {d.count} 项 · {formatBytes(d.size_bytes)}
                      </span>
                    </div>

                    <input
                      type="text"
                      value={dateEvents[d.date] ?? ''}
                      onChange={(e) => {
                        setDateEvents((prev) => ({ ...prev, [d.date]: e.target.value }));
                        setDateEventsDirty(true);
                      }}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') {
                          e.preventDefault();
                          handleApplyDateEvents();
                        }
                      }}
                      placeholder="输入当日事件名（如：厦门环岛路）..."
                      className="w-full px-2.5 py-1.5 rounded-lg text-xs bg-white dark:bg-zinc-900 border border-zinc-200 dark:border-white/10 text-zinc-900 dark:text-zinc-100 focus:outline-none focus:ring-2 focus:ring-emerald-500/40"
                    />

                    <div className="flex items-center justify-between gap-2 text-[11px]">
                      <span className="font-mono text-zinc-500 truncate" title={d.merged_folder}>
                        归入: {d.merged_folder}
                      </span>
                      {d.detected_existing_folder && (
                        <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-emerald-500/12 text-emerald-600 dark:text-emerald-400 shrink-0">
                          <Sparkles className="w-3 h-3" />
                          自动匹配已有相册
                        </span>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </section>
          )}

          {/* 预览主列表卡片（树视图 / 明细表切换 + 启动按钮） */}
          <section className="rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] overflow-hidden">
            <div className="px-5 py-3.5 border-b border-zinc-200/80 dark:border-white/[0.06] flex flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-1.5 p-1 rounded-xl bg-zinc-100 dark:bg-[#18181d]">
                <button
                  type="button"
                  onClick={() => setViewMode('TREE')}
                  className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${
                    viewMode === 'TREE'
                      ? 'bg-white dark:bg-zinc-800 text-zinc-900 dark:text-zinc-100 shadow-2xs'
                      : 'text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200'
                  }`}
                >
                  <FolderTree className="w-3.5 h-3.5" />
                  NAS 目标目录树
                </button>
                <button
                  type="button"
                  onClick={() => setViewMode('TABLE')}
                  className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${
                    viewMode === 'TABLE'
                      ? 'bg-white dark:bg-zinc-800 text-zinc-900 dark:text-zinc-100 shadow-2xs'
                      : 'text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200'
                  }`}
                >
                  <List className="w-3.5 h-3.5" />
                  素材平铺明细表
                </button>
              </div>

              <div className="flex items-center gap-2.5">
                <button
                  type="button"
                  onClick={() => setStage('CONFIG')}
                  className="px-3.5 py-1.5 rounded-xl text-xs font-medium border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-white/[0.05]"
                >
                  返回上一步
                </button>
                <button
                  type="button"
                  disabled={isScanning || stats.total_files === 0}
                  onClick={handleStartIntake}
                  className="inline-flex items-center gap-1.5 px-5 py-2 rounded-xl text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white shadow-sm shadow-emerald-600/20 disabled:opacity-45 transition-colors"
                >
                  <Play className="w-3.5 h-3.5" />
                  启动双缓冲安全入库 ({stats.copy_count || 0} 项写入)
                </button>
              </div>
            </div>

            {/* 视图 A：NAS 目标目录树 */}
            {viewMode === 'TREE' ? (
              <div className="divide-y divide-zinc-200/70 dark:divide-white/[0.06]">
                {(scanResult.target_tree || []).map((grp) => {
                  const visibleItems = (grp.items || []).filter(matchItemFilter);
                  if (visibleItems.length === 0) return null;

                  const grpPageSize = 25;
                  const totalGrpPages = Math.max(1, Math.ceil(visibleItems.length / grpPageSize));
                  const curGrpPage = Math.min(treeGroupPages[grp.folder_path] || 1, totalGrpPages);
                  const pagedGrpItems = visibleItems.slice(
                    (curGrpPage - 1) * grpPageSize,
                    curGrpPage * grpPageSize
                  );
                  const allGrpSelected = visibleItems.every((x) =>
                    selectedPaths.has(x.source_path)
                  );

                  return (
                    <div key={grp.folder_path} className="p-4 space-y-2.5">
                      <div className="flex flex-wrap items-center justify-between gap-2 bg-zinc-50 dark:bg-[#18181d] px-3.5 py-2.5 rounded-xl border border-zinc-200/60 dark:border-white/[0.05]">
                        <div className="flex items-center gap-2.5 min-w-0">
                          <input
                            type="checkbox"
                            checked={allGrpSelected}
                            onChange={() => toggleSelectGroup(visibleItems)}
                            className="rounded border-zinc-300 text-emerald-600 focus:ring-0"
                          />
                          <span className="font-mono font-semibold text-xs text-zinc-900 dark:text-zinc-100 truncate">
                            {grp.folder_path}
                          </span>
                          <span className="text-[11px] font-mono tabular-nums text-zinc-500">
                            ({visibleItems.length} 项 · {formatBytes(grp.total_bytes)})
                          </span>
                        </div>

                        {!grp.is_excluded_group && !grp.is_error_group && (
                          <button
                            type="button"
                            onClick={() =>
                              openSplitModalForPaths(
                                visibleItems.map((x) => x.source_path),
                                visibleItems[0]?.custom_event || ''
                              )
                            }
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-medium border border-zinc-200 dark:border-white/10 text-zinc-600 dark:text-zinc-300 hover:bg-white dark:hover:bg-zinc-800 transition-colors"
                          >
                            <Split className="w-3 h-3 text-emerald-500" />
                            整组单独重命名事件
                          </button>
                        )}
                      </div>

                      <div className="overflow-x-auto">
                        <table className="w-full text-left border-collapse text-xs">
                          <tbody className="divide-y divide-zinc-100 dark:divide-white/[0.04]">
                            {pagedGrpItems.map((it) => {
                              const checked = selectedPaths.has(it.source_path);
                              return (
                                <tr
                                  key={it.source_path}
                                  className={`hover:bg-zinc-50/80 dark:hover:bg-white/[0.02] ${
                                    checked ? 'bg-emerald-500/[0.04]' : ''
                                  }`}
                                >
                                  <td className="py-2 px-3 w-8">
                                    <input
                                      type="checkbox"
                                      checked={checked}
                                      onChange={() => toggleSelectOne(it.source_path)}
                                      className="rounded border-zinc-300 text-emerald-600 focus:ring-0"
                                    />
                                  </td>
                                  <td className="py-2 px-2 font-medium text-zinc-800 dark:text-zinc-200">
                                    <div className="flex items-center gap-2">
                                      <span>{it.file_name}</span>
                                      {it.pair_group_id && (
                                        <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded text-[10px] font-mono bg-zinc-200/70 dark:bg-white/10 text-zinc-600 dark:text-zinc-300">
                                          <Link2 className="w-2.5 h-2.5" />
                                          配对
                                        </span>
                                      )}
                                    </div>
                                  </td>
                                  <td className="py-2 px-2 font-mono tabular-nums text-[11px] text-zinc-500">
                                    {formatBytes(it.file_size)}
                                  </td>
                                  <td className="py-2 px-2 text-[11px] text-zinc-500">
                                    {it.effective_device}
                                  </td>
                                  <td className="py-2 px-2">
                                    <span
                                      className={`px-2 py-0.5 rounded text-[10px] font-medium ${
                                        it.action === 'COPY'
                                          ? 'bg-emerald-500/12 text-emerald-600 dark:text-emerald-400'
                                          : it.action === 'SKIP_DUPLICATE'
                                            ? 'bg-sky-500/12 text-sky-600 dark:text-sky-400'
                                            : it.action === 'RESOLVE_CONFLICT'
                                              ? 'bg-amber-500/12 text-amber-600 dark:text-amber-400'
                                              : it.action === 'ERROR'
                                                ? 'bg-rose-500/15 text-rose-500'
                                                : 'bg-zinc-500/15 text-zinc-500'
                                      }`}
                                    >
                                      {it.action === 'COPY'
                                        ? '新入库'
                                        : it.action === 'SKIP_DUPLICATE'
                                          ? '重复跳过'
                                          : it.action === 'RESOLVE_CONFLICT'
                                            ? '改名保留'
                                            : it.action === 'EXCLUDED'
                                              ? '已排除'
                                              : '异常'}
                                    </span>
                                  </td>
                                  <td className="py-2 px-3 text-right">
                                    <div className="inline-flex items-center gap-1.5">
                                      <button
                                        type="button"
                                        onClick={() =>
                                          openSplitModalForPaths(
                                            [it.source_path],
                                            it.custom_event || ''
                                          )
                                        }
                                        className="px-2 py-0.5 rounded text-[11px] text-zinc-500 hover:text-emerald-600 dark:hover:text-emerald-400 hover:bg-zinc-100 dark:hover:bg-white/[0.06]"
                                      >
                                        单独分类
                                      </button>
                                      <button
                                        type="button"
                                        onClick={() =>
                                          handleToggleExcludePaths(
                                            [it.source_path],
                                            !it.is_excluded
                                          )
                                        }
                                        className="px-2 py-0.5 rounded text-[11px] text-zinc-500 hover:text-rose-500 hover:bg-zinc-100 dark:hover:bg-white/[0.06]"
                                      >
                                        {it.is_excluded ? '恢复导入' : '排除'}
                                      </button>
                                    </div>
                                  </td>
                                </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>

                      {totalGrpPages > 1 && (
                        <Pagination
                          compact
                          currentPage={curGrpPage}
                          totalItems={visibleItems.length}
                          pageSize={grpPageSize}
                          onPageChange={(p) =>
                            setTreeGroupPages((prev) => ({ ...prev, [grp.folder_path]: p }))
                          }
                        />
                      )}
                    </div>
                  );
                })}
              </div>
            ) : (
              /* 视图 B：平铺明细表 */
              <div>
                <div className="overflow-x-auto">
                  <table className="w-full text-left border-collapse text-xs">
                    <thead className="bg-zinc-50 dark:bg-white/[0.02] text-[11px] text-zinc-500 border-b border-zinc-200/70 dark:border-white/[0.06]">
                      <tr>
                        <th className="py-2.5 px-4 w-8" />
                        <th className="py-2.5 px-3">原文件名</th>
                        <th className="py-2.5 px-3">大小</th>
                        <th className="py-2.5 px-3">动作</th>
                        <th className="py-2.5 px-3">规划目标相对路径</th>
                        <th className="py-2.5 px-4 text-right">操作</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-zinc-200/60 dark:divide-white/[0.05]">
                      {pagedFlatItems.map((it) => (
                        <tr key={it.source_path} className="hover:bg-zinc-50/70 dark:hover:bg-white/[0.02]">
                          <td className="py-2.5 px-4">
                            <input
                              type="checkbox"
                              checked={selectedPaths.has(it.source_path)}
                              onChange={() => toggleSelectOne(it.source_path)}
                              className="rounded border-zinc-300 text-emerald-600 focus:ring-0"
                            />
                          </td>
                          <td className="py-2.5 px-3 font-medium text-zinc-900 dark:text-zinc-100">
                            {it.file_name}
                          </td>
                          <td className="py-2.5 px-3 font-mono tabular-nums text-zinc-500">
                            {formatBytes(it.file_size)}
                          </td>
                          <td className="py-2.5 px-3 text-[11px]">{it.action}</td>
                          <td className="py-2.5 px-3 font-mono text-[11px] text-zinc-600 dark:text-zinc-300 max-w-md truncate" title={it.target_path}>
                            {it.relative_target_path}
                          </td>
                          <td className="py-2.5 px-4 text-right">
                            <button
                              type="button"
                              onClick={() =>
                                openSplitModalForPaths([it.source_path], it.custom_event || '')
                              }
                              className="text-[11px] text-emerald-600 dark:text-emerald-400 hover:underline mr-2.5"
                            >
                              分类
                            </button>
                            <button
                              type="button"
                              onClick={() =>
                                handleToggleExcludePaths([it.source_path], !it.is_excluded)
                              }
                              className="text-[11px] text-zinc-500 hover:text-rose-500"
                            >
                              {it.is_excluded ? '恢复' : '排除'}
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                <Pagination
                  currentPage={tablePage}
                  totalItems={filteredFlatItems.length}
                  pageSize={flatPageSize}
                  onPageChange={setTablePage}
                />
              </div>
            )}
          </section>

          {/* 底部多选浮动批处理工具条 */}
          {selectedPaths.size > 0 && (
            <div className="fixed bottom-6 left-1/2 -translate-x-1/2 z-40 px-5 py-3 rounded-2xl bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-900 shadow-2xl flex items-center gap-4 text-xs">
              <span className="font-semibold tabular-nums">已选中 {selectedPaths.size} 个文件</span>
              <div className="h-4 w-px bg-white/20 dark:bg-zinc-300" />
              <button
                type="button"
                onClick={() => openSplitModalForPaths(Array.from(selectedPaths), '')}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-semibold transition-colors"
              >
                <Split className="w-3.5 h-3.5" />
                批量拆分/命名事件
              </button>
              <button
                type="button"
                onClick={() => handleToggleExcludePaths(Array.from(selectedPaths), true)}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-white/10 dark:bg-zinc-200 hover:bg-white/20 font-medium transition-colors"
              >
                <Ban className="w-3.5 h-3.5" />
                设为暂不导入
              </button>
              <button
                type="button"
                onClick={() => handleToggleExcludePaths(Array.from(selectedPaths), false)}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-white/10 dark:bg-zinc-200 hover:bg-white/20 font-medium transition-colors"
              >
                <Undo2 className="w-3.5 h-3.5" />
                恢复导入
              </button>
              <button
                type="button"
                onClick={() => setSelectedPaths(new Set())}
                className="p-1 opacity-70 hover:opacity-100"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
          )}
        </div>
      )}

      {/* ================= 阶段 3：双缓冲异步流式入库与后置对账监控 ================= */}
      {stage === 'TRANSFERRING' && (
        <div className="p-8 rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] space-y-6 shadow-xs">
          <div className="flex flex-wrap items-center justify-between gap-4">
            <div className="flex items-center gap-3">
              <span className="relative flex h-3 w-3">
                <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75" />
                <span className="relative inline-flex rounded-full h-3 w-3 bg-emerald-500" />
              </span>
              <div>
                <h2 className="text-base font-bold text-zinc-900 dark:text-zinc-100">
                  {transferState?.phase === 'VERIFYING'
                    ? '后置独立完整性对账校验中（确保 NAS 物理落盘字节无损）...'
                    : transferState?.phase === 'CANCELLING'
                      ? '正在安全停止并保存当前进度...'
                      : '双缓冲流式安全写入 NAS 存储中...'}
                </h2>
                <p className="text-xs font-mono text-zinc-500 dark:text-zinc-400 mt-0.5 truncate max-w-xl">
                  当前处理: {transferState?.current_file || '初始化中...'}
                </p>
              </div>
            </div>

            <div className="text-right font-mono tabular-nums">
              <div className="text-2xl font-bold text-emerald-600 dark:text-emerald-400">
                {transferState?.speed_mb > 0
                  ? `${transferState.speed_mb.toFixed(1)} MB/s`
                  : '对账校验中'}
              </div>
              <div className="text-xs text-zinc-500">
                {formatBytes(transferState?.copied_bytes || 0)} / {formatBytes(copyDenominator)} (
                {transferPercent}%)
              </div>
            </div>
          </div>

          <div className="h-3 w-full rounded-full bg-zinc-100 dark:bg-zinc-800 overflow-hidden">
            <div
              className="h-full bg-emerald-500 transition-all duration-300 rounded-full"
              style={{ width: `${transferPercent}%` }}
            />
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
            <div className="p-3.5 rounded-xl bg-zinc-50 dark:bg-[#18181d] border border-zinc-200/60 dark:border-white/[0.05]">
              <div className="text-[11px] text-zinc-500">当前序号</div>
              <div className="text-base font-bold font-mono tabular-nums mt-0.5">
                {transferState?.current_index || 0} / {transferState?.total_files || 0}
              </div>
            </div>
            <div className="p-3.5 rounded-xl bg-zinc-50 dark:bg-[#18181d] border border-zinc-200/60 dark:border-white/[0.05]">
              <div className="text-[11px] text-zinc-500">已核验入库</div>
              <div className="text-base font-bold font-mono tabular-nums text-emerald-600 dark:text-emerald-400 mt-0.5">
                {transferState?.success_count || 0}
              </div>
            </div>
            <div className="p-3.5 rounded-xl bg-zinc-50 dark:bg-[#18181d] border border-zinc-200/60 dark:border-white/[0.05]">
              <div className="text-[11px] text-zinc-500">重复/排除跳过</div>
              <div className="text-base font-bold font-mono tabular-nums text-sky-600 dark:text-sky-400 mt-0.5">
                {transferState?.skip_count || 0}
              </div>
            </div>
            <div className="p-3.5 rounded-xl bg-zinc-50 dark:bg-[#18181d] border border-zinc-200/60 dark:border-white/[0.05]">
              <div className="text-[11px] text-zinc-500">失败项</div>
              <div className="text-base font-bold font-mono tabular-nums text-rose-500 mt-0.5">
                {transferState?.fail_count || 0}
              </div>
            </div>
          </div>

          <div className="flex justify-end">
            <button
              type="button"
              onClick={handleCancelIntake}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold border border-rose-500/30 text-rose-600 dark:text-rose-400 hover:bg-rose-500/10 transition-colors"
            >
              <Square className="w-3.5 h-3.5" />
              安全暂停并保留断点
            </button>
          </div>
        </div>
      )}

      {/* ================= 阶段 4：最终入库完整性审计报告 ================= */}
      {stage === 'FINISHED' && finalReport && (
        <div className="space-y-5">
          <div
            className={`p-6 rounded-2xl border flex flex-wrap items-start justify-between gap-4 ${
              finalReport.status === 'COMPLETED' && finalReport.safe_to_format
                ? 'bg-emerald-500/[0.06] border-emerald-500/35'
                : finalReport.status === 'COMPLETED'
                  ? 'bg-amber-500/[0.06] border-amber-500/35'
                  : 'bg-rose-500/[0.06] border-rose-500/35'
            }`}
          >
            <div className="flex items-start gap-3.5 max-w-2xl">
              {finalReport.status === 'COMPLETED' && finalReport.safe_to_format ? (
                <CheckCircle2 className="w-6 h-6 text-emerald-500 shrink-0 mt-0.5" />
              ) : finalReport.status === 'COMPLETED' || finalReport.status === 'INTERRUPTED' ? (
                <AlertTriangle className="w-6 h-6 text-amber-500 shrink-0 mt-0.5" />
              ) : (
                <XCircle className="w-6 h-6 text-rose-500 shrink-0 mt-0.5" />
              )}
              <div className="space-y-1.5">
                <h2 className="text-base font-bold text-zinc-900 dark:text-zinc-100">
                  {finalReport.status === 'COMPLETED' && finalReport.safe_to_format
                    ? '本次扫描范围内的全部媒体文件已入库并通过核验'
                    : finalReport.status === 'COMPLETED'
                      ? '入库已完成（存在排除项或非媒体文件未导入，请核查后再处理原盘）'
                      : finalReport.status === 'INTERRUPTED'
                        ? '入库已暂停（已完成项与断点均已保留，请勿清理原卡）'
                        : '入库存在失败项（严禁清理原存储卡！）'}
                </h2>
                <p className="text-xs text-zinc-600 dark:text-zinc-300 leading-relaxed">
                  小于等于 64MB 文件已完成 100% 全量 BLAKE2b 字节核验，大于 64MB 大视频已完成大小及多点加密抽检核验，所有已入库资产均已登记至永久总账。
                </p>
                <div className="pt-1 flex flex-wrap items-center gap-4 text-xs font-mono tabular-nums text-zinc-600 dark:text-zinc-400">
                  <span>成功入库: {finalReport.success_count}</span>
                  <span>重复/排除跳过: {finalReport.skip_count}</span>
                  <span>手动排除: {finalReport.excluded_count || 0}</span>
                  <span>失败: {finalReport.fail_count}</span>
                  <span>实际写入: {formatBytes(finalReport.copied_bytes || 0)}</span>
                </div>
              </div>
            </div>

            <div className="flex items-center gap-2.5 flex-wrap">
              {finalReport.status !== 'COMPLETED' && finalReport.batch_id && (
                <button
                  type="button"
                  onClick={async () => {
                    try {
                      await apiFetch('/api/intake/start', {
                        method: 'POST',
                        body: { batch_id: finalReport.batch_id },
                      });
                      trackIntakeBatch(finalReport.batch_id);
                    } catch (err) {
                      toast.error(err.message);
                    }
                  }}
                  className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white transition-colors"
                >
                  <Play className="w-3.5 h-3.5" />
                  断点继续入库
                </button>
              )}
              {finalReport.batch_id && (
                <a
                  href={`/api/ledger/batches/${encodeURIComponent(finalReport.batch_id)}/export?format=csv`}
                  className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-medium bg-white dark:bg-zinc-900 border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-50 dark:hover:bg-zinc-800 transition-colors"
                >
                  <Download className="w-3.5 h-3.5 text-emerald-500" />
                  导出 CSV 对账单
                </a>
              )}
              <button
                type="button"
                onClick={handleResetWizard}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-medium bg-white dark:bg-zinc-900 border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-50 dark:hover:bg-zinc-800 transition-colors"
              >
                <RotateCcw className="w-3.5 h-3.5" />
                开始新批次导卡
              </button>
            </div>
          </div>

          {finalReport.errors?.length > 0 && (
            <div className="p-5 rounded-2xl bg-white dark:bg-[#121216] border border-amber-500/35 space-y-2">
              <h3 className="text-xs font-semibold text-amber-600 dark:text-amber-400">
                注意事项与异常明细（共 {finalReport.errors.length} 条）
              </h3>
              <div className="max-h-56 overflow-y-auto space-y-1.5 font-mono text-[11px] text-zinc-700 dark:text-zinc-300">
                {finalReport.errors.map((line, idx) => (
                  <div key={idx} className="p-2 rounded bg-amber-500/[0.06]">
                    {line}
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {/* 单独分类 / 拆分事件受控模态框 */}
      {splitModalOpen && (
        <div className="fixed inset-0 z-[88] flex items-center justify-center p-4 bg-black/55 backdrop-blur-xs">
          <form
            onSubmit={handleConfirmSplitEvent}
            className="w-full max-w-md rounded-2xl bg-white dark:bg-[#141418] border border-zinc-200 dark:border-white/10 shadow-2xl p-6 space-y-4"
          >
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
                拆分 / 单独指定事件文件夹（共 {splitTargetPaths.length} 个文件）
              </h3>
              <button
                type="button"
                onClick={() => setSplitModalOpen(false)}
                className="p-1 text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <p className="text-xs text-zinc-500 dark:text-zinc-400 leading-relaxed">
              适合同一天上午拍了风光、晚上拍了聚餐需要拆成两个独立文件夹的场景。留空确认则恢复跟随当日默认事件名。
            </p>
            <input
              type="text"
              autoFocus
              value={splitEventInput}
              onChange={(e) => setSplitEventInput(e.target.value)}
              placeholder="输入独立事件名称（例如：夜景街拍）..."
              className="w-full px-3.5 py-2.5 rounded-xl text-xs bg-zinc-50 dark:bg-zinc-900 border border-zinc-200 dark:border-white/10 text-zinc-900 dark:text-zinc-100 focus:outline-none focus:ring-2 focus:ring-emerald-500/40"
            />
            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setSplitModalOpen(false)}
                className="px-4 py-2 rounded-lg text-xs font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-white/[0.06]"
              >
                取消
              </button>
              <button
                type="submit"
                className="px-4 py-2 rounded-lg text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white"
              >
                应用并更新预览
              </button>
            </div>
          </form>
        </div>
      )}

      <FolderBrowserModal
        open={browserModal.open}
        title={browserModal.title}
        initialPath={browserModal.initialPath}
        mode="folder"
        onClose={() => setBrowserModal((prev) => ({ ...prev, open: false }))}
        onConfirm={(picked) => browserModal.onPick?.(picked)}
      />
    </div>
  );
}
