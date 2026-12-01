import React, { useState, useEffect, useCallback } from 'react';
import {
  FileCheck2,
  RefreshCw,
  Download,
  Trash2,
  Eye,
  Play,
  CheckCircle2,
  AlertTriangle,
  XCircle,
  X,
  FileSpreadsheet,
  FileJson,
} from 'lucide-react';
import { apiFetch } from '../../lib/api';
import { formatBytes, formatDateTime, formatVerifyBadge } from '../../lib/format';
import { useToast, useConfirm } from '../../components/ui/ToastProvider';
import { Pagination } from '../../components/ui/Pagination';

export function LedgerWorkspace({ onResumeBatch }) {
  const toast = useToast();
  const confirm = useConfirm();

  const [batches, setBatches] = useState([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);

  const [detailModalOpen, setDetailModalOpen] = useState(false);
  const [selectedBatch, setSelectedBatch] = useState(null);
  const [batchItems, setBatchItems] = useState([]);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailPage, setDetailPage] = useState(1);

  const loadBatches = useCallback(async () => {
    setLoading(true);
    try {
      const data = await apiFetch('/api/ledger/batches?limit=100');
      setBatches(data.batches || []);
      setTotal(data.total || 0);
    } catch (err) {
      toast.error(err.message);
    } finally {
      setLoading(false);
    }
  }, [toast]);

  useEffect(() => {
    loadBatches();
  }, [loadBatches]);

  const openBatchDetails = async (batchId) => {
    setDetailModalOpen(true);
    setDetailLoading(true);
    setDetailPage(1);
    try {
      const data = await apiFetch(`/api/ledger/batches/${encodeURIComponent(batchId)}`);
      setSelectedBatch(data.batch);
      setBatchItems(data.items || []);
    } catch (err) {
      toast.error(err.message);
      setDetailModalOpen(false);
    } finally {
      setDetailLoading(false);
    }
  };

  const handleDeleteBatch = async (batchId) => {
    const ok = await confirm({
      title: '删除此批次入库账本记录？',
      description:
        '仅从本地历史数据库中移除该批次及对应总账索引记录，绝对不会删除或改动 NAS 上的任何真实照片与视频文件。',
      confirmText: '删除记录',
      tone: 'danger',
    });
    if (!ok) return;
    try {
      await apiFetch(`/api/ledger/batches/${encodeURIComponent(batchId)}`, { method: 'DELETE' });
      toast.success('已删除该批次账本记录');
      loadBatches();
    } catch (err) {
      toast.error(err.message);
    }
  };

  const handleClearAll = async () => {
    const ok = await confirm({
      title: '确认清空所有历史入库总账？',
      description:
        '清空后，所有历史导入批次与哈希防重索引将被重置为空白（NAS 上的物理素材文件完好无损）。确定继续吗？',
      confirmText: '确认清空全部记录',
      tone: 'danger',
    });
    if (!ok) return;
    try {
      await apiFetch('/api/ledger/clear-all', { method: 'POST' });
      toast.success('所有历史账本记录已重置');
      loadBatches();
    } catch (err) {
      toast.error(err.message);
    }
  };

  const renderBatchStatus = (status) => {
    switch (status) {
      case 'COMPLETED':
        return (
          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-medium bg-emerald-500/12 text-emerald-600 dark:text-emerald-400">
            <CheckCircle2 className="w-3 h-3" />
            已完成
          </span>
        );
      case 'INTERRUPTED':
        return (
          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-medium bg-amber-500/12 text-amber-600 dark:text-amber-400">
            <AlertTriangle className="w-3 h-3" />
            已暂停/可续传
          </span>
        );
      case 'PARTIAL_FAILURE':
      case 'FAILED':
        return (
          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-medium bg-rose-500/12 text-rose-600 dark:text-rose-400">
            <XCircle className="w-3 h-3" />
            {status === 'PARTIAL_FAILURE' ? '部分失败' : '失败'}
          </span>
        );
      case 'IN_PROGRESS':
      case 'VERIFYING':
        return (
          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-medium bg-sky-500/12 text-sky-600 dark:text-sky-400">
            <RefreshCw className="w-3 h-3 animate-spin" />
            运行中
          </span>
        );
      default:
        return (
          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-medium bg-zinc-200/80 dark:bg-white/10 text-zinc-600 dark:text-zinc-300">
            仅预检未执行
          </span>
        );
    }
  };

  const pageSize = 40;
  const pagedDetailItems = batchItems.slice((detailPage - 1) * pageSize, detailPage * pageSize);

  return (
    <div className="space-y-6">
      {/* 头部标题与操作 */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold text-zinc-900 dark:text-zinc-100">入库审计账本</h1>
          <p className="text-sm text-zinc-500 dark:text-zinc-400 mt-1">
            查阅每一次导卡入库的源哈希、目标校验级别（全量哈希 / 多点抽检）并导出权威审计证书
          </p>
        </div>
        <div className="flex items-center gap-2.5">
          <button
            type="button"
            onClick={loadBatches}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-medium bg-white dark:bg-[#141418] border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-50 dark:hover:bg-white/[0.04] transition-colors"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            刷新列表
          </button>
          {batches.length > 0 && (
            <button
              type="button"
              onClick={handleClearAll}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-medium border border-rose-500/25 text-rose-600 dark:text-rose-400 hover:bg-rose-500/10 transition-colors"
            >
              <Trash2 className="w-3.5 h-3.5" />
              清空账本记录
            </button>
          )}
        </div>
      </div>

      {/* 批次列表卡片 */}
      <div className="rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] overflow-hidden shadow-2xs">
        {loading && batches.length === 0 ? (
          <div className="py-20 text-center text-xs text-zinc-500">正在读取历史批次...</div>
        ) : batches.length === 0 ? (
          <div className="py-20 flex flex-col items-center justify-center text-zinc-400 gap-2.5">
            <FileCheck2 className="w-9 h-9 stroke-[1.4] opacity-50" />
            <p className="text-xs">暂无历史入库批次记录</p>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="border-b border-zinc-200/80 dark:border-white/[0.06] bg-zinc-50/70 dark:bg-white/[0.02] text-[11px] font-semibold text-zinc-500 dark:text-zinc-400">
                  <th className="py-3 px-4">时间 / 批次号</th>
                  <th className="py-3 px-4">来源与归档目标</th>
                  <th className="py-3 px-4">状态</th>
                  <th className="py-3 px-4">处理统计</th>
                  <th className="py-3 px-4">数据体量</th>
                  <th className="py-3 px-4 text-right">审计与操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-200/60 dark:divide-white/[0.05]">
                {batches.map((b) => {
                  const canResume =
                    b.status === 'INTERRUPTED' ||
                    b.status === 'PARTIAL_FAILURE' ||
                    b.status === 'FAILED' ||
                    b.status === 'PLANNING';
                  return (
                    <tr
                      key={b.id}
                      className="hover:bg-zinc-50/80 dark:hover:bg-white/[0.02] transition-colors"
                    >
                      <td className="py-3.5 px-4 align-top">
                        <div className="font-medium text-zinc-900 dark:text-zinc-100 tabular-nums">
                          {formatDateTime(b.created_at)}
                        </div>
                        <div className="font-mono text-[11px] text-zinc-400 mt-0.5">{b.id}</div>
                      </td>
                      <td className="py-3.5 px-4 align-top max-w-xs">
                        <div className="font-mono text-[11px] text-zinc-700 dark:text-zinc-300 truncate" title={b.source_dir}>
                          源: {b.source_dir}
                        </div>
                        <div className="font-mono text-[11px] text-zinc-500 dark:text-zinc-400 truncate mt-0.5" title={b.target_dir}>
                          终: {b.target_dir}
                        </div>
                        {b.event_name && (
                          <span className="inline-block mt-1 px-1.5 py-0.5 rounded text-[10px] bg-emerald-500/10 text-emerald-600 dark:text-emerald-400">
                            事件: {b.event_name}
                          </span>
                        )}
                      </td>
                      <td className="py-3.5 px-4 align-top">{renderBatchStatus(b.status)}</td>
                      <td className="py-3.5 px-4 align-top font-mono tabular-nums text-[11px]">
                        <div className="text-zinc-700 dark:text-zinc-300">
                          总计 {b.total_files} · 成功{' '}
                          <span className="text-emerald-600 dark:text-emerald-400 font-semibold">
                            {b.success_count}
                          </span>
                        </div>
                        <div className="text-zinc-500 mt-0.5">
                          跳过 {b.skip_count}
                          {b.fail_count > 0 && (
                            <span className="text-rose-500 ml-2 font-semibold">
                              失败 {b.fail_count}
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="py-3.5 px-4 align-top font-mono tabular-nums text-zinc-700 dark:text-zinc-300">
                        {formatBytes(b.total_bytes)}
                      </td>
                      <td className="py-3.5 px-4 align-top text-right">
                        <div className="inline-flex items-center justify-end gap-1.5 flex-wrap">
                          {canResume && onResumeBatch && (
                            <button
                              type="button"
                              onClick={() => onResumeBatch(b.id)}
                              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-[11px] font-semibold bg-emerald-600 hover:bg-emerald-500 text-white transition-colors"
                              title="断点恢复执行该批次"
                            >
                              <Play className="w-3 h-3" />
                              继续执行
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => openBatchDetails(b.id)}
                            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-[11px] font-medium border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-white/[0.06] transition-colors"
                          >
                            <Eye className="w-3.5 h-3.5" />
                            明细
                          </button>
                          <a
                            href={`/api/ledger/batches/${encodeURIComponent(b.id)}/export?format=csv`}
                            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-[11px] font-medium border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-white/[0.06] transition-colors"
                            title="导出 Excel 兼容 CSV 对账单"
                          >
                            <FileSpreadsheet className="w-3.5 h-3.5 text-emerald-500" />
                            CSV
                          </a>
                          <a
                            href={`/api/ledger/batches/${encodeURIComponent(b.id)}/export?format=json`}
                            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-[11px] font-medium border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-white/[0.06] transition-colors"
                            title="导出 JSON 完整校验报告"
                          >
                            <FileJson className="w-3.5 h-3.5 text-sky-500" />
                            JSON
                          </a>
                          <button
                            type="button"
                            onClick={() => handleDeleteBatch(b.id)}
                            className="p-1.5 rounded-lg text-zinc-400 hover:text-rose-500 hover:bg-rose-500/10 transition-colors"
                            title="删除此条记录"
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        <div className="px-4 py-2.5 bg-zinc-50/50 dark:bg-white/[0.01] border-t border-zinc-200/70 dark:border-white/[0.06] text-[11px] text-zinc-500">
          共记录 {total} 个历史入库批次
        </div>
      </div>

      {/* 批次文件级对账审计详情模态框 */}
      {detailModalOpen && (
        <div className="fixed inset-0 z-[80] flex items-center justify-center p-4 bg-black/55 backdrop-blur-xs">
          <div className="w-full max-w-5xl rounded-2xl bg-white dark:bg-[#141418] border border-zinc-200 dark:border-white/10 shadow-2xl flex flex-col max-h-[85vh] overflow-hidden">
            <div className="px-6 py-4 border-b border-zinc-200 dark:border-white/[0.08] flex items-center justify-between gap-4">
              <div>
                <h3 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
                  批次文件级完整性对账单 · {selectedBatch?.id}
                </h3>
                {selectedBatch && (
                  <p className="text-xs text-zinc-500 dark:text-zinc-400 mt-0.5 font-mono">
                    {selectedBatch.source_dir} → {selectedBatch.target_dir}
                  </p>
                )}
              </div>
              <div className="flex items-center gap-2">
                {selectedBatch && (
                  <a
                    href={`/api/ledger/batches/${encodeURIComponent(selectedBatch.id)}/export?format=csv`}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-emerald-600 hover:bg-emerald-500 text-white transition-colors"
                  >
                    <Download className="w-3.5 h-3.5" />
                    导出 CSV 证书
                  </a>
                )}
                <button
                  type="button"
                  onClick={() => setDetailModalOpen(false)}
                  className="p-1.5 rounded-lg text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-white/[0.06]"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>
            </div>

            <div className="flex-1 overflow-auto">
              {detailLoading ? (
                <div className="py-20 text-center text-xs text-zinc-500">正在加载对账明细...</div>
              ) : (
                <table className="w-full text-left border-collapse text-xs">
                  <thead className="sticky top-0 bg-zinc-100 dark:bg-[#1a1a20] text-[11px] font-semibold text-zinc-600 dark:text-zinc-300 border-b border-zinc-200 dark:border-white/[0.08]">
                    <tr>
                      <th className="py-2.5 px-4">文件名</th>
                      <th className="py-2.5 px-4">体积</th>
                      <th className="py-2.5 px-4">核验结论</th>
                      <th className="py-2.5 px-4">源 BLAKE2b 哈希</th>
                      <th className="py-2.5 px-4">目标核验记录 / 落盘路径</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-zinc-200/60 dark:divide-white/[0.05]">
                    {pagedDetailItems.map((itm) => {
                      const badge = formatVerifyBadge(itm.status);
                      const toneClasses = {
                        emerald:
                          'bg-emerald-500/12 text-emerald-700 dark:text-emerald-400 ring-emerald-500/30',
                        sky: 'bg-sky-500/12 text-sky-700 dark:text-sky-400 ring-sky-500/30',
                        rose: 'bg-rose-500/12 text-rose-700 dark:text-rose-400 ring-rose-500/30',
                        amber: 'bg-amber-500/12 text-amber-700 dark:text-amber-400 ring-amber-500/30',
                        zinc: 'bg-zinc-500/12 text-zinc-600 dark:text-zinc-400 ring-zinc-500/20',
                      };
                      return (
                        <tr key={itm.id} className="hover:bg-zinc-50 dark:hover:bg-white/[0.02]">
                          <td className="py-2.5 px-4 font-medium text-zinc-900 dark:text-zinc-100">
                            {itm.file_name}
                          </td>
                          <td className="py-2.5 px-4 font-mono tabular-nums text-zinc-500">
                            {formatBytes(itm.file_size)}
                          </td>
                          <td className="py-2.5 px-4">
                            <span
                              className={`inline-block px-2 py-0.5 rounded text-[11px] font-medium ring-1 ${
                                toneClasses[badge.tone]
                              }`}
                            >
                              {badge.label}
                            </span>
                          </td>
                          <td className="py-2.5 px-4 font-mono text-[11px] text-zinc-500 max-w-[160px] truncate" title={itm.source_hash || ''}>
                            {itm.source_hash ? `${itm.source_hash.slice(0, 16)}...` : '—'}
                          </td>
                          <td className="py-2.5 px-4 max-w-sm">
                            <div className="font-mono text-[11px] text-zinc-700 dark:text-zinc-300 truncate" title={itm.target_path}>
                              {itm.target_path}
                            </div>
                            {itm.error_message && (
                              <div className="text-[11px] text-rose-500 mt-0.5">{itm.error_message}</div>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>

            <Pagination
              currentPage={detailPage}
              totalItems={batchItems.length}
              pageSize={pageSize}
              onPageChange={setDetailPage}
            />
          </div>
        </div>
      )}
    </div>
  );
}
