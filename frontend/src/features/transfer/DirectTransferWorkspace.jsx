import React, { useState, useEffect, useRef, useCallback } from 'react';
import {
  FolderPlus,
  FilePlus,
  Trash2,
  Play,
  Square,
  RotateCcw,
  FolderOpen,
  CheckCircle2,
  AlertTriangle,
  XCircle,
  BookmarkCheck,
  RefreshCw,
  ShieldCheck,
  History,
} from 'lucide-react';
import { apiFetch } from '../../lib/api';
import { formatBytes, formatDateTime } from '../../lib/format';
import { useToast, useConfirm } from '../../components/ui/ToastProvider';
import { FolderBrowserModal } from '../../components/ui/FolderBrowserModal';
import { StepIndicator } from '../../components/ui/StepIndicator';
import { Pagination } from '../../components/ui/Pagination';

const TRANSFER_STEPS = [
  { id: 'SELECT', label: '选择来源与目标' },
  { id: 'PREVIEW', label: '冲突与容量预检' },
  { id: 'TRANSFERRING', label: '双缓冲断点直传' },
  { id: 'FINISHED', label: '核验结果报告' },
];

export function DirectTransferWorkspace({
  defaultTargetDir = '',
  onSaveDefaultTarget,
  onBusyChange,
}) {
  const toast = useToast();
  const confirm = useConfirm();

  const [stage, setStage] = useState('SELECT'); // SELECT | PREVIEW | TRANSFERRING | FINISHED
  const [sources, setSources] = useState([]);
  const [manualText, setManualText] = useState('');
  const [showManualInput, setShowManualInput] = useState(false);

  const [targetDir, setTargetDir] = useState(defaultTargetDir);
  const [conflictMode, setConflictMode] = useState('SKIP_IDENTICAL');
  const [preserveStructure, setPreserveStructure] = useState(true);

  const [targetStatus, setTargetStatus] = useState(null);
  const [checkingTarget, setCheckingTarget] = useState(false);

  const [analyzing, setAnalyzing] = useState(false);
  const [planResult, setPlanResult] = useState(null);
  const [previewFilter, setPreviewFilter] = useState('ALL');
  const [previewPage, setPreviewPage] = useState(1);

  const [activeTaskId, setActiveTaskId] = useState('');
  const [transferState, setTransferState] = useState(null);
  const [finalResult, setFinalResult] = useState(null);
  const [recentTasks, setRecentTasks] = useState([]);

  const [browserModal, setBrowserModal] = useState({
    open: false,
    title: '',
    mode: 'folder',
    initialPath: '',
    onPick: null,
  });

  const pollTimerRef = useRef(null);
  const unmountedRef = useRef(false);

  useEffect(() => {
    unmountedRef.current = false;
    return () => {
      unmountedRef.current = true;
      if (pollTimerRef.current) clearTimeout(pollTimerRef.current);
    };
  }, []);

  useEffect(() => {
    if (defaultTargetDir && !targetDir) {
      setTargetDir(defaultTargetDir);
    }
  }, [defaultTargetDir, targetDir]);

  // 加载历史直传任务（用于断网/重启软件后查看或一键续传）
  const loadRecentTasks = useCallback(async () => {
    try {
      const data = await apiFetch('/api/transfer/history?limit=8');
      if (!unmountedRef.current) {
        setRecentTasks(data.tasks || []);
      }
    } catch {
      // ignore
    }
  }, []);

  useEffect(() => {
    loadRecentTasks();
  }, [loadRecentTasks]);

  // 500ms 防抖检测目标目录可写性与剩余空间（后端已保证零 mkdir 副作用）
  useEffect(() => {
    const clean = (targetDir || '').trim();
    if (!clean) {
      setTargetStatus(null);
      return;
    }
    const timer = setTimeout(async () => {
      setCheckingTarget(true);
      try {
        const res = await apiFetch('/api/drives/check-writable', {
          method: 'POST',
          body: { path: clean },
        });
        if (!unmountedRef.current) setTargetStatus(res);
      } catch (err) {
        if (!unmountedRef.current) {
          setTargetStatus({ writable: false, error: err.message });
        }
      } finally {
        if (!unmountedRef.current) setCheckingTarget(false);
      }
    }, 500);
    return () => clearTimeout(timer);
  }, [targetDir]);

  const addSources = (newPaths) => {
    const list = Array.isArray(newPaths) ? newPaths : [newPaths];
    setSources((prev) => {
      const existingLower = new Set(prev.map((p) => p.toLowerCase()));
      const next = [...prev];
      for (const raw of list) {
        const clean = (raw || '').trim();
        if (clean && !existingLower.has(clean.toLowerCase())) {
          existingLower.add(clean.toLowerCase());
          next.push(clean);
        }
      }
      return next;
    });
  };

  const handleNativePickSources = async (mode) => {
    try {
      const res = await apiFetch('/api/browse/native-select', {
        method: 'POST',
        body: {
          mode,
          title: mode === 'folder' ? '选择要直传的源文件夹' : '选择要直传的文件（可多选）',
          initial_dir: sources[0] || undefined,
        },
      });
      if (!res.cancelled && res.selected?.length > 0) {
        addSources(res.selected);
      }
    } catch (err) {
      toast.error(err.message);
    }
  };

  const handleAddManualLines = () => {
    const lines = manualText
      .split(/\r?\n/)
      .map((s) => s.trim().replace(/^"(.*)"$/, '$1'))
      .filter(Boolean);
    if (lines.length === 0) return;
    addSources(lines);
    setManualText('');
    setShowManualInput(false);
    toast.success(`已添加 ${lines.length} 个源路径`);
  };

  // 防重叠递归轮询直传状态
  const startTrackingTask = useCallback(
    (taskId) => {
      if (pollTimerRef.current) clearTimeout(pollTimerRef.current);
      setActiveTaskId(taskId);
      setStage('TRANSFERRING');
      onBusyChange?.(true);

      const pollOnce = async () => {
        if (unmountedRef.current) return;
        try {
          const state = await apiFetch(`/api/transfer/status/${encodeURIComponent(taskId)}`);
          if (unmountedRef.current) return;
          setTransferState(state);

          if (state.phase === 'FINISHED' || state.phase === 'ERROR') {
            setFinalResult(
              state.final_result || {
                task_id: taskId,
                status: 'FAILED',
                summary_verdict: state.error || '传输任务异常终止',
                total_files: 0,
                success_count: 0,
                skip_count: 0,
                conflict_count: 0,
                fail_count: 1,
                copied_bytes: 0,
                errors: [state.error || '未知传输异常'],
                items: [],
              }
            );
            setStage('FINISHED');
            onBusyChange?.(false);
            loadRecentTasks();
            return;
          }
        } catch (err) {
          // 短暂网络波动继续重试轮询
          if (err.status === 404) {
            onBusyChange?.(false);
            toast.error('未找到该直传任务状态');
            setStage('SELECT');
            return;
          }
        }
        pollTimerRef.current = setTimeout(pollOnce, 400);
      };

      pollOnce();
    },
    [loadRecentTasks, onBusyChange, toast]
  );

  const handleAnalyze = async () => {
    if (sources.length === 0) {
      toast.warning('请先添加至少一个源文件或源文件夹');
      return;
    }
    if (!targetDir.trim()) {
      toast.warning('请指定目标 NAS 存储目录');
      return;
    }
    setAnalyzing(true);
    try {
      const plan = await apiFetch('/api/transfer/analyze', {
        method: 'POST',
        body: {
          sources,
          target_dir: targetDir.trim(),
          conflict_mode: conflictMode,
          preserve_structure: preserveStructure,
        },
      });
      setPlanResult(plan);
      setPreviewFilter('ALL');
      setPreviewPage(1);
      setStage('PREVIEW');
    } catch (err) {
      toast.error(`预检分析失败: ${err.message}`);
    } finally {
      setAnalyzing(false);
    }
  };

  const handleStartTransfer = async () => {
    if (!planResult) return;
    if (conflictMode === 'OVERWRITE') {
      const ok = await confirm({
        title: '确认使用「覆盖同名文件」模式？',
        description:
          '您当前选择了强制覆盖模式，目标端已存在的同名文件将被原子替换。若希望安全保留两份，请取消并切换为默认的「智能跳过重复并保留冲突」。',
        confirmText: '确认覆盖并开始',
        tone: 'warning',
      });
      if (!ok) return;
    }

    try {
      const res = await apiFetch('/api/transfer/start', {
        method: 'POST',
        body: { plan_id: planResult.plan_id },
      });
      startTrackingTask(res.task_id);
    } catch (err) {
      toast.error(`启动直传失败: ${err.message}`);
    }
  };

  const handleResumeTask = async (taskId) => {
    try {
      const res = await apiFetch(`/api/transfer/resume/${encodeURIComponent(taskId)}`, {
        method: 'POST',
      });
      toast.info('已恢复直传任务，已完成文件将自动跳过，大文件从安全断点续写');
      startTrackingTask(res.task_id);
    } catch (err) {
      toast.error(`恢复任务失败: ${err.message}`);
    }
  };

  const handleCancelTransfer = async () => {
    if (!activeTaskId) return;
    const ok = await confirm({
      title: '暂停并中止当前直传任务？',
      description:
        '已完成核验的文件将完整保留，正在传输的大文件（>16MB）将保留安全断点切片，稍后可在下方任务记录中一键继续。',
      confirmText: '暂停传输',
      tone: 'warning',
    });
    if (!ok) return;
    try {
      await apiFetch(`/api/transfer/cancel/${encodeURIComponent(activeTaskId)}`, {
        method: 'POST',
      });
      toast.info('正在安全收尾当前分块并保存断点...');
    } catch (err) {
      toast.error(err.message);
    }
  };

  const handleReset = () => {
    setPlanResult(null);
    setTransferState(null);
    setFinalResult(null);
    setActiveTaskId('');
    setStage('SELECT');
    loadRecentTasks();
  };

  const stepIdx = TRANSFER_STEPS.findIndex((s) => s.id === stage);

  // 过滤预检列表
  const filteredPreviewItems = (planResult?.items || []).filter((it) => {
    if (previewFilter === 'COPY') return it.action === 'COPY' || it.action === 'OVERWRITE';
    if (previewFilter === 'SKIP') return it.action === 'SKIP_IDENTICAL';
    if (previewFilter === 'CONFLICT') return it.action === 'RESOLVE_CONFLICT' || it.action === 'RENAME';
    if (previewFilter === 'ERROR') return it.action === 'ERROR';
    return true;
  });

  const previewPageSize = 30;
  const pagedPreviewItems = filteredPreviewItems.slice(
    (previewPage - 1) * previewPageSize,
    previewPage * previewPageSize
  );

  const percent =
    transferState?.total_bytes > 0
      ? Math.min(100, Math.round((transferState.copied_bytes / transferState.total_bytes) * 100))
      : transferState?.total_files > 0
        ? Math.min(100, Math.round((transferState.current_index / transferState.total_files) * 100))
        : 0;

  return (
    <div className="space-y-6">
      {/* 顶部标题与步骤导航 */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold text-zinc-900 dark:text-zinc-100">通用文件高可靠直传</h1>
          <p className="text-sm text-zinc-500 dark:text-zinc-400 mt-1">
            支持任意文档、压缩包、工程目录与超大视频直传 NAS，内置双缓冲加速、闪断重试与大文件切片续传
          </p>
        </div>
        <StepIndicator steps={TRANSFER_STEPS} currentStepIndex={stepIdx} />
      </div>

      {/* 阶段 1：选择来源与目标配置 */}
      {stage === 'SELECT' && (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
          {/* 左侧：待传输来源清单 */}
          <div className="lg:col-span-7 p-6 rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] flex flex-col space-y-4 shadow-2xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">
                  1. 待传输源文件 / 文件夹清单
                </h2>
                <p className="text-[11px] text-zinc-500 dark:text-zinc-400 mt-0.5">
                  支持混合添加多个不同盘符的文件夹或散装大文件
                </p>
              </div>
              <div className="flex items-center gap-1.5 flex-wrap">
                <button
                  type="button"
                  onClick={() => handleNativePickSources('folder')}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-emerald-600 hover:bg-emerald-500 text-white transition-colors"
                >
                  <FolderPlus className="w-3.5 h-3.5" />
                  选文件夹
                </button>
                <button
                  type="button"
                  onClick={() => handleNativePickSources('files')}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-white/[0.05] transition-colors"
                >
                  <FilePlus className="w-3.5 h-3.5 text-emerald-500" />
                  选文件
                </button>
                <button
                  type="button"
                  onClick={() =>
                    setBrowserModal({
                      open: true,
                      title: '勾选要直传的文件或文件夹',
                      mode: 'mixed',
                      initialPath: sources[0] || '',
                      onPick: addSources,
                    })
                  }
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-white/[0.05] transition-colors"
                >
                  <FolderOpen className="w-3.5 h-3.5 text-sky-500" />
                  目录树多选
                </button>
                <button
                  type="button"
                  onClick={() => setShowManualInput((v) => !v)}
                  className="px-2.5 py-1.5 rounded-lg text-xs text-zinc-500 hover:text-zinc-800 dark:text-zinc-400 dark:hover:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-white/[0.05] transition-colors"
                >
                  粘贴路径
                </button>
              </div>
            </div>

            {/* 多行路径粘贴区（修复旧版单行 input 吞换行符 Bug） */}
            {showManualInput && (
              <div className="p-3.5 rounded-xl bg-zinc-50 dark:bg-[#18181d] border border-zinc-200 dark:border-white/10 space-y-2.5">
                <textarea
                  rows={3}
                  value={manualText}
                  onChange={(e) => setManualText(e.target.value)}
                  placeholder={'每行粘贴一个本地文件或文件夹完整路径，例如：\nD:\\Projects\\Archive.zip\nE:\\CameraMedia'}
                  className="w-full px-3 py-2 rounded-lg text-xs font-mono bg-white dark:bg-zinc-900 border border-zinc-200 dark:border-white/10 text-zinc-900 dark:text-zinc-100 focus:outline-none focus:ring-2 focus:ring-emerald-500/40"
                />
                <div className="flex justify-end gap-2">
                  <button
                    type="button"
                    onClick={() => setShowManualInput(false)}
                    className="px-3 py-1 rounded-md text-xs text-zinc-500"
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    onClick={handleAddManualLines}
                    className="px-3 py-1 rounded-md text-xs font-medium bg-emerald-600 text-white"
                  >
                    批量加入列表
                  </button>
                </div>
              </div>
            )}

            {/* 已选来源列表 */}
            <div className="flex-1 min-h-[210px] rounded-xl border border-dashed border-zinc-200 dark:border-white/10 bg-zinc-50/50 dark:bg-zinc-950/40 p-3">
              {sources.length === 0 ? (
                <div className="h-48 flex flex-col items-center justify-center text-zinc-400 gap-2 text-xs">
                  <FolderPlus className="w-8 h-8 stroke-[1.3] opacity-50" />
                  <span>点击上方按钮选择要传往 NAS 的文件夹或文件</span>
                </div>
              ) : (
                <div className="space-y-1.5 max-h-64 overflow-y-auto pr-1">
                  {sources.map((src, idx) => (
                    <div
                      key={src}
                      className="flex items-center justify-between gap-3 px-3 py-2 rounded-lg bg-white dark:bg-[#18181d] border border-zinc-200/70 dark:border-white/[0.06]"
                    >
                      <span className="text-xs font-mono text-zinc-800 dark:text-zinc-200 truncate" title={src}>
                        {src}
                      </span>
                      <button
                        type="button"
                        onClick={() => setSources((prev) => prev.filter((_, i) => i !== idx))}
                        className="p-1 rounded text-zinc-400 hover:text-rose-500 transition-colors shrink-0"
                        title="移除此项"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {sources.length > 0 && (
              <div className="flex items-center justify-between text-xs text-zinc-500">
                <span>已添加 {sources.length} 个来源路径</span>
                <button
                  type="button"
                  onClick={() => setSources([])}
                  className="text-rose-500 hover:underline"
                >
                  清空全部
                </button>
              </div>
            )}
          </div>

          {/* 右侧：目标目录与冲突策略 */}
          <div className="lg:col-span-5 p-6 rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] flex flex-col justify-between space-y-5 shadow-2xs">
            <div className="space-y-5">
              <div>
                <div className="flex items-center justify-between mb-1.5">
                  <label className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">
                    2. 目标 NAS 存储目录
                  </label>
                  {targetDir.trim() && onSaveDefaultTarget && (
                    <button
                      type="button"
                      onClick={() => onSaveDefaultTarget(targetDir.trim())}
                      className="inline-flex items-center gap-1 text-[11px] font-medium text-emerald-600 dark:text-emerald-400 hover:underline"
                      title="将当前目录保存为直传默认目标路径"
                    >
                      <BookmarkCheck className="w-3.5 h-3.5" />
                      设为默认路径
                    </button>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  <input
                    type="text"
                    value={targetDir}
                    onChange={(e) => setTargetDir(e.target.value)}
                    placeholder="例如：Z:\Archive\Backup"
                    className="flex-1 px-3.5 py-2 rounded-xl text-xs font-mono bg-zinc-50 dark:bg-[#18181d] border border-zinc-200 dark:border-white/10 text-zinc-900 dark:text-zinc-100 focus:outline-none focus:ring-2 focus:ring-emerald-500/40"
                  />
                  <button
                    type="button"
                    onClick={() =>
                      setBrowserModal({
                        open: true,
                        title: '选择文件直传 NAS 目标目录',
                        mode: 'folder',
                        initialPath: targetDir,
                        onPick: (picked) => setTargetDir(picked),
                      })
                    }
                    className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs font-medium border border-zinc-200 dark:border-white/10 bg-zinc-50 dark:bg-zinc-900 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors shrink-0"
                  >
                    <FolderOpen className="w-3.5 h-3.5 text-emerald-500" />
                    浏览
                  </button>
                </div>

                {/* 可写性与空间状态条 */}
                <div className="mt-2 min-h-[20px] text-[11px]">
                  {checkingTarget ? (
                    <span className="text-zinc-400 inline-flex items-center gap-1.5">
                      <RefreshCw className="w-3 h-3 animate-spin" />
                      正在检测目标存储连接与可用空间...
                    </span>
                  ) : targetStatus ? (
                    targetStatus.writable ? (
                      <span className="text-emerald-600 dark:text-emerald-400 inline-flex items-center gap-1.5 font-mono tabular-nums">
                        <CheckCircle2 className="w-3.5 h-3.5 shrink-0" />
                        {targetStatus.will_create ? '上级目录可写（传输时自动建夹）' : '目标目录可写'} · 剩余{' '}
                        {formatBytes(targetStatus.free_bytes)}
                      </span>
                    ) : (
                      <span className="text-rose-500 inline-flex items-center gap-1.5">
                        <XCircle className="w-3.5 h-3.5 shrink-0" />
                        不可写: {targetStatus.error || '路径无法访问'}
                      </span>
                    )
                  ) : null}
                </div>
              </div>

              {/* 同名冲突安全策略 */}
              <div>
                <label className="block text-xs font-semibold text-zinc-700 dark:text-zinc-300 mb-2">
                  同名文件冲突安全策略
                </label>
                <div className="space-y-2">
                  {[
                    {
                      id: 'SKIP_IDENTICAL',
                      title: '智能跳过重复 + 不同内容自动改名保留两份（推荐）',
                      desc: '指纹相同自动跳过不重传；同名但内容不同绝不覆盖，自动附加后缀保留双份',
                    },
                    {
                      id: 'RENAME',
                      title: '一律改名保留两份',
                      desc: '只要目标存在同名文件，无论内容是否一致均自动更名写入新副本',
                    },
                    {
                      id: 'OVERWRITE',
                      title: '强制原子覆盖同名文件',
                      desc: '先写入临时文件通过校验后再原子替换目标同名文件（请谨慎开启）',
                    },
                  ].map((opt) => (
                    <label
                      key={opt.id}
                      className={`flex items-start gap-2.5 p-3 rounded-xl border cursor-pointer transition-all ${
                        conflictMode === opt.id
                          ? 'border-emerald-500/60 bg-emerald-500/[0.05] dark:bg-emerald-500/[0.08]'
                          : 'border-zinc-200 dark:border-white/10 hover:bg-zinc-50 dark:hover:bg-white/[0.03]'
                      }`}
                    >
                      <input
                        type="radio"
                        name="conflictMode"
                        checked={conflictMode === opt.id}
                        onChange={() => setConflictMode(opt.id)}
                        className="mt-0.5 text-emerald-600 focus:ring-0"
                      />
                      <div>
                        <div className="text-xs font-semibold text-zinc-900 dark:text-zinc-100">
                          {opt.title}
                        </div>
                        <div className="text-[11px] text-zinc-500 dark:text-zinc-400 mt-0.5 leading-relaxed">
                          {opt.desc}
                        </div>
                      </div>
                    </label>
                  ))}
                </div>
              </div>

              <label className="flex items-center gap-2.5 text-xs text-zinc-700 dark:text-zinc-300 cursor-pointer">
                <input
                  type="checkbox"
                  checked={preserveStructure}
                  onChange={(e) => setPreserveStructure(e.target.checked)}
                  className="rounded border-zinc-300 text-emerald-600 focus:ring-0"
                />
                保留源文件夹自身顶层目录与内部子目录层级结构
              </label>
            </div>

            <button
              type="button"
              disabled={analyzing || sources.length === 0 || !targetDir.trim()}
              onClick={handleAnalyze}
              className="w-full py-3 rounded-xl text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white shadow-sm shadow-emerald-600/20 disabled:opacity-45 disabled:pointer-events-none flex items-center justify-center gap-2 transition-colors"
            >
              {analyzing ? (
                <>
                  <RefreshCw className="w-4 h-4 animate-spin" />
                  正在扫描文件清单与冲突预检...
                </>
              ) : (
                <>
                  <ShieldCheck className="w-4 h-4" />
                  开始传输前预检分析
                </>
              )}
            </button>
          </div>
        </div>
      )}

      {/* 最近直传历史与断点续传卡片（仅在初始选择阶段展示） */}
      {stage === 'SELECT' && recentTasks.length > 0 && (
        <div className="p-5 rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] space-y-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2 text-xs font-semibold text-zinc-800 dark:text-zinc-200">
              <History className="w-4 h-4 text-emerald-500" />
              最近直传任务记录（支持断网或重启后一键断点续传）
            </div>
          </div>
          <div className="divide-y divide-zinc-200/60 dark:divide-white/[0.05]">
            {recentTasks.map((t) => {
              const resumable =
                t.status === 'INTERRUPTED' ||
                t.status === 'PARTIAL_FAILURE' ||
                t.status === 'FAILED';
              return (
                <div
                  key={t.id}
                  className="py-2.5 flex flex-wrap items-center justify-between gap-3 text-xs"
                >
                  <div className="min-w-0 space-y-0.5">
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-zinc-800 dark:text-zinc-200 truncate">
                        → {t.target_dir}
                      </span>
                      <span
                        className={`px-2 py-0.5 rounded text-[10px] font-medium ${
                          t.status === 'COMPLETED'
                            ? 'bg-emerald-500/12 text-emerald-600 dark:text-emerald-400'
                            : resumable
                              ? 'bg-amber-500/12 text-amber-600 dark:text-amber-400'
                              : 'bg-sky-500/12 text-sky-500'
                        }`}
                      >
                        {t.status === 'COMPLETED'
                          ? '已完成'
                          : t.status === 'INTERRUPTED'
                            ? '已中断·可续传'
                            : t.status === 'PARTIAL_FAILURE'
                              ? '部分失败·可重试'
                              : t.status}
                      </span>
                    </div>
                    <div className="text-[11px] text-zinc-400 font-mono tabular-nums">
                      {formatDateTime(t.created_at)} · 共 {t.total_files} 项 · 成功 {t.success_count} · 跳过{' '}
                      {t.skip_count}
                      {t.fail_count > 0 ? ` · 失败 ${t.fail_count}` : ''}
                    </div>
                  </div>
                  {resumable && (
                    <button
                      type="button"
                      onClick={() => handleResumeTask(t.id)}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white transition-colors"
                    >
                      <Play className="w-3.5 h-3.5" />
                      断点继续传输
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* 阶段 2：预检清单确认 */}
      {stage === 'PREVIEW' && planResult && (
        <div className="space-y-5">
          <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
            {[
              {
                key: 'ALL',
                label: '扫描总文件',
                val: planResult.total_files,
                sub: planResult.formatted_total_size,
                tone: 'text-zinc-900 dark:text-zinc-100',
              },
              {
                key: 'COPY',
                label: '实际需传输',
                val: planResult.copy_files,
                sub: planResult.formatted_copy_size,
                tone: 'text-emerald-600 dark:text-emerald-400',
              },
              {
                key: 'SKIP',
                label: '指纹重复跳过',
                val: planResult.skip_files,
                sub: '免重复拷贝',
                tone: 'text-sky-600 dark:text-sky-400',
              },
              {
                key: 'CONFLICT',
                label: '同名改名保留',
                val: planResult.conflict_files,
                sub: '零覆盖保护',
                tone: 'text-amber-600 dark:text-amber-400',
              },
              {
                key: 'ERROR',
                label: '扫描读取异常',
                val: planResult.error_files || 0,
                sub: '权限或损坏',
                tone: 'text-rose-600 dark:text-rose-400',
              },
            ].map((card) => (
              <button
                key={card.key}
                type="button"
                onClick={() => {
                  setPreviewFilter(card.key);
                  setPreviewPage(1);
                }}
                className={`p-4 rounded-2xl border text-left transition-all ${
                  previewFilter === card.key
                    ? 'bg-white dark:bg-[#18181f] border-emerald-500/50 ring-1 ring-emerald-500/30'
                    : 'bg-white dark:bg-[#121216] border-zinc-200/80 dark:border-white/[0.08] hover:border-zinc-300 dark:hover:border-white/15'
                }`}
              >
                <div className="text-[11px] text-zinc-500 dark:text-zinc-400">{card.label}</div>
                <div className={`text-xl font-bold font-mono tabular-nums mt-1 ${card.tone}`}>
                  {card.val}
                </div>
                <div className="text-[11px] font-mono text-zinc-400 mt-0.5">{card.sub}</div>
              </button>
            ))}
          </div>

          <div className="rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] overflow-hidden">
            <div className="px-5 py-3.5 border-b border-zinc-200/80 dark:border-white/[0.06] flex flex-wrap items-center justify-between gap-3">
              <div className="text-xs font-semibold text-zinc-800 dark:text-zinc-200">
                预检映射明细（目标目录：<span className="font-mono">{planResult.target_dir}</span>）
              </div>
              <div className="flex items-center gap-2.5">
                <button
                  type="button"
                  onClick={() => setStage('SELECT')}
                  className="px-3.5 py-1.5 rounded-xl text-xs font-medium border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-white/[0.05]"
                >
                  返回修改配置
                </button>
                <button
                  type="button"
                  onClick={handleStartTransfer}
                  className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-xl text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white shadow-sm shadow-emerald-600/20"
                >
                  <Play className="w-3.5 h-3.5" />
                  确认启动安全直传
                </button>
              </div>
            </div>

            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse text-xs">
                <thead className="bg-zinc-50 dark:bg-white/[0.02] text-[11px] text-zinc-500 dark:text-zinc-400 border-b border-zinc-200/70 dark:border-white/[0.06]">
                  <tr>
                    <th className="py-2.5 px-4">源文件名</th>
                    <th className="py-2.5 px-4">大小</th>
                    <th className="py-2.5 px-4">计划动作</th>
                    <th className="py-2.5 px-4">目标相对路径 / 说明</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-zinc-200/60 dark:divide-white/[0.05]">
                  {pagedPreviewItems.map((it) => {
                    const actionStyle = {
                      COPY: 'bg-emerald-500/12 text-emerald-600 dark:text-emerald-400',
                      SKIP_IDENTICAL: 'bg-sky-500/12 text-sky-600 dark:text-sky-400',
                      RESOLVE_CONFLICT: 'bg-amber-500/12 text-amber-600 dark:text-amber-400',
                      RENAME: 'bg-amber-500/12 text-amber-600 dark:text-amber-400',
                      OVERWRITE: 'bg-rose-500/12 text-rose-600 dark:text-rose-400',
                      ERROR: 'bg-rose-500/15 text-rose-600 dark:text-rose-400',
                    };
                    return (
                      <tr key={it.id} className="hover:bg-zinc-50/70 dark:hover:bg-white/[0.02]">
                        <td className="py-2.5 px-4 font-medium text-zinc-900 dark:text-zinc-100 max-w-[220px] truncate" title={it.source_path}>
                          {it.file_name}
                        </td>
                        <td className="py-2.5 px-4 font-mono tabular-nums text-zinc-500">
                          {it.formatted_size}
                        </td>
                        <td className="py-2.5 px-4">
                          <span className={`px-2 py-0.5 rounded text-[11px] font-medium ${actionStyle[it.action] || ''}`}>
                            {it.action}
                          </span>
                        </td>
                        <td className="py-2.5 px-4">
                          <div className="font-mono text-[11px] text-zinc-700 dark:text-zinc-300 truncate max-w-md" title={it.target_path}>
                            {it.relative_path}
                          </div>
                          <div className="text-[11px] text-zinc-400 mt-0.5">{it.note}</div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            <Pagination
              currentPage={previewPage}
              totalItems={filteredPreviewItems.length}
              pageSize={previewPageSize}
              onPageChange={setPreviewPage}
            />
          </div>
        </div>
      )}

      {/* 阶段 3：双缓冲流式直传与校验实时仪表盘 */}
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
                    ? '阶段 2/2 · 正在执行目标文件完整性抽检 / 哈希核验...'
                    : transferState?.phase === 'CANCELLING'
                      ? '正在安全收尾当前分块并保存断点...'
                      : '阶段 1/2 · 双缓冲异步流式传输至 NAS...'}
                </h2>
                <p className="text-xs font-mono text-zinc-500 dark:text-zinc-400 mt-0.5 truncate max-w-xl">
                  当前文件: {transferState?.current_file || '准备中...'}
                </p>
              </div>
            </div>

            <div className="text-right font-mono tabular-nums">
              <div className="text-2xl font-bold text-emerald-600 dark:text-emerald-400">
                {transferState?.speed_mb ? `${transferState.speed_mb.toFixed(1)} MB/s` : '核验/准备中'}
              </div>
              <div className="text-xs text-zinc-500">
                {formatBytes(transferState?.copied_bytes || 0)} / {formatBytes(transferState?.total_bytes || 0)} ({percent}%)
              </div>
            </div>
          </div>

          <div className="h-3 w-full rounded-full bg-zinc-100 dark:bg-zinc-800 overflow-hidden">
            <div
              className="h-full bg-emerald-500 transition-all duration-300 rounded-full"
              style={{ width: `${percent}%` }}
            />
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-4 pt-2">
            <div className="p-3.5 rounded-xl bg-zinc-50 dark:bg-[#18181d] border border-zinc-200/60 dark:border-white/[0.05]">
              <div className="text-[11px] text-zinc-500">文件进度</div>
              <div className="text-base font-bold font-mono tabular-nums mt-0.5">
                {transferState?.current_index || 0} / {transferState?.total_files || 0}
              </div>
            </div>
            <div className="p-3.5 rounded-xl bg-zinc-50 dark:bg-[#18181d] border border-zinc-200/60 dark:border-white/[0.05]">
              <div className="text-[11px] text-zinc-500">已核验成功</div>
              <div className="text-base font-bold font-mono tabular-nums text-emerald-600 dark:text-emerald-400 mt-0.5">
                {transferState?.success_count || 0}
              </div>
            </div>
            <div className="p-3.5 rounded-xl bg-zinc-50 dark:bg-[#18181d] border border-zinc-200/60 dark:border-white/[0.05]">
              <div className="text-[11px] text-zinc-500">按指纹跳过</div>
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
              onClick={handleCancelTransfer}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold border border-rose-500/30 text-rose-600 dark:text-rose-400 hover:bg-rose-500/10 transition-colors"
            >
              <Square className="w-3.5 h-3.5" />
              安全暂停并保留断点
            </button>
          </div>
        </div>
      )}

      {/* 阶段 4：完成或异常核验报告 */}
      {stage === 'FINISHED' && finalResult && (
        <div className="space-y-5">
          <div
            className={`p-6 rounded-2xl border flex flex-wrap items-start justify-between gap-4 ${
              finalResult.status === 'COMPLETED'
                ? 'bg-emerald-500/[0.06] border-emerald-500/30'
                : finalResult.status === 'INTERRUPTED'
                  ? 'bg-amber-500/[0.06] border-amber-500/30'
                  : 'bg-rose-500/[0.06] border-rose-500/30'
            }`}
          >
            <div className="flex items-start gap-3.5 max-w-2xl">
              {finalResult.status === 'COMPLETED' ? (
                <CheckCircle2 className="w-6 h-6 text-emerald-500 shrink-0 mt-0.5" />
              ) : finalResult.status === 'INTERRUPTED' ? (
                <AlertTriangle className="w-6 h-6 text-amber-500 shrink-0 mt-0.5" />
              ) : (
                <XCircle className="w-6 h-6 text-rose-500 shrink-0 mt-0.5" />
              )}
              <div>
                <h2 className="text-base font-bold text-zinc-900 dark:text-zinc-100">
                  {finalResult.status === 'COMPLETED'
                    ? '直传与完整性核验完成'
                    : finalResult.status === 'INTERRUPTED'
                      ? '任务已暂停（断点切片已保留）'
                      : '直传存在失败项，请核查异常明细'}
                </h2>
                <p className="text-xs text-zinc-600 dark:text-zinc-300 mt-1 leading-relaxed">
                  {finalResult.summary_verdict}
                </p>
                <div className="mt-3 flex flex-wrap items-center gap-4 text-xs font-mono tabular-nums text-zinc-500 dark:text-zinc-400">
                  <span>成功复制: {finalResult.success_count}</span>
                  <span>按指纹跳过: {finalResult.skip_count}</span>
                  <span>冲突保留两份: {finalResult.conflict_count}</span>
                  <span>失败: {finalResult.fail_count}</span>
                  {finalResult.average_speed_mb > 0 && (
                    <span>平均速率: {finalResult.average_speed_mb} MB/s</span>
                  )}
                </div>
              </div>
            </div>

            <div className="flex items-center gap-2.5">
              {finalResult.status !== 'COMPLETED' && finalResult.task_id && (
                <button
                  type="button"
                  onClick={() => handleResumeTask(finalResult.task_id)}
                  className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white transition-colors"
                >
                  <Play className="w-3.5 h-3.5" />
                  断点继续重试
                </button>
              )}
              <button
                type="button"
                onClick={handleReset}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-medium bg-white dark:bg-zinc-900 border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-50 dark:hover:bg-zinc-800 transition-colors"
              >
                <RotateCcw className="w-3.5 h-3.5" />
                新建直传任务
              </button>
            </div>
          </div>

          {finalResult.errors?.length > 0 && (
            <div className="p-5 rounded-2xl bg-white dark:bg-[#121216] border border-rose-500/30 space-y-2">
              <h3 className="text-xs font-semibold text-rose-600 dark:text-rose-400">
                失败与未完成项目明细（共 {finalResult.errors.length} 条）
              </h3>
              <div className="max-h-52 overflow-y-auto space-y-1 font-mono text-[11px] text-zinc-700 dark:text-zinc-300">
                {finalResult.errors.map((errLine, i) => (
                  <div key={i} className="p-2 rounded bg-rose-500/[0.06]">
                    {errLine}
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* 核验级别明细抽查表 */}
          {finalResult.items?.length > 0 && (
            <div className="rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] overflow-hidden">
              <div className="px-5 py-3 border-b border-zinc-200/80 dark:border-white/[0.06] text-xs font-semibold text-zinc-800 dark:text-zinc-200">
                本次选择范围核验明细（如实标明全量哈希与多点抽检程度）
              </div>
              <div className="max-h-80 overflow-y-auto">
                <table className="w-full text-left border-collapse text-xs">
                  <thead className="sticky top-0 bg-zinc-100 dark:bg-[#1a1a20] text-[11px] text-zinc-500">
                    <tr>
                      <th className="py-2 px-4">文件名</th>
                      <th className="py-2 px-4">大小</th>
                      <th className="py-2 px-4">校验程度说明</th>
                      <th className="py-2 px-4">最终 NAS 路径</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-zinc-200/60 dark:divide-white/[0.05]">
                    {finalResult.items.slice(0, 100).map((it) => (
                      <tr key={it.id}>
                        <td className="py-2 px-4 font-medium text-zinc-900 dark:text-zinc-100">
                          {it.file_name}
                        </td>
                        <td className="py-2 px-4 font-mono tabular-nums text-zinc-500">
                          {it.formatted_size || formatBytes(it.file_size)}
                        </td>
                        <td className="py-2 px-4 text-[11px] text-emerald-600 dark:text-emerald-400">
                          {it.verify_desc || it.note}
                        </td>
                        <td className="py-2 px-4 font-mono text-[11px] text-zinc-500 truncate max-w-xs" title={it.target_path}>
                          {it.target_path}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      )}

      <FolderBrowserModal
        open={browserModal.open}
        title={browserModal.title}
        mode={browserModal.mode}
        initialPath={browserModal.initialPath}
        onClose={() => setBrowserModal((prev) => ({ ...prev, open: false }))}
        onConfirm={(picked) => browserModal.onPick?.(picked)}
      />
    </div>
  );
}
