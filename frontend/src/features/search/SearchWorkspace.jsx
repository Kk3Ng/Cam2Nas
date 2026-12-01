import React, { useState } from 'react';
import { Search, Copy, Check, Camera, HardDrive } from 'lucide-react';
import { apiFetch } from '../../lib/api';
import { formatBytes, formatDateTime, formatVerifyBadge } from '../../lib/format';
import { useToast } from '../../components/ui/ToastProvider';

export function SearchWorkspace() {
  const toast = useToast();
  const [query, setQuery] = useState('');
  const [results, setResults] = useState([]);
  const [searched, setSearched] = useState(false);
  const [loading, setLoading] = useState(false);
  const [copiedPath, setCopiedPath] = useState('');

  const handleSearch = async (e) => {
    e?.preventDefault();
    if (!query.trim()) {
      toast.info('请输入文件名、相机型号、路径关键词或哈希前缀');
      return;
    }
    setLoading(true);
    try {
      const data = await apiFetch(`/api/ledger/search?q=${encodeURIComponent(query.trim())}&limit=100`);
      setResults(data.results || []);
      setSearched(true);
    } catch (err) {
      toast.error(err.message);
    } finally {
      setLoading(false);
    }
  };

  const copyText = async (text) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedPath(text);
      toast.success('路径已复制到剪贴板');
      setTimeout(() => setCopiedPath(''), 2000);
    } catch {
      toast.warning('无法访问剪贴板，请手动选中复制');
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-bold text-zinc-900 dark:text-zinc-100">全局资产检索</h1>
        <p className="text-sm text-zinc-500 dark:text-zinc-400 mt-1">
          在历史入库总账中按原始文件名、BLAKE2b 哈希指纹、拍摄机型或 NAS 归档路径秒级定位资产
        </p>
      </div>

      <form
        onSubmit={handleSearch}
        className="p-4 rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] flex items-center gap-3 shadow-2xs"
      >
        <div className="relative flex-1">
          <Search className="w-4 h-4 text-zinc-400 absolute left-3.5 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="例如：DSC0001.ARW、Sony A7M4、毕业旅行、或哈希片段..."
            className="w-full pl-10 pr-4 py-2.5 rounded-xl text-xs bg-zinc-50 dark:bg-[#18181d] border border-zinc-200 dark:border-white/10 text-zinc-900 dark:text-zinc-100 focus:outline-none focus:ring-2 focus:ring-emerald-500/40"
          />
        </div>
        <button
          type="submit"
          disabled={loading}
          className="px-5 py-2.5 rounded-xl text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white disabled:opacity-50 transition-colors"
        >
          {loading ? '检索中...' : '立即检索'}
        </button>
      </form>

      {searched && (
        <div className="rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] overflow-hidden">
          <div className="px-5 py-3 border-b border-zinc-200/80 dark:border-white/[0.06] text-xs text-zinc-500 dark:text-zinc-400">
            共检索到 <span className="font-semibold text-zinc-900 dark:text-zinc-100">{results.length}</span> 条已入库资产记录
          </div>

          {results.length === 0 ? (
            <div className="py-16 text-center text-xs text-zinc-400">
              未匹配到符合关键词的已入库资产
            </div>
          ) : (
            <div className="divide-y divide-zinc-200/60 dark:divide-white/[0.05]">
              {results.map((r) => {
                const badge = formatVerifyBadge(r.verify_status);
                return (
                  <div
                    key={r.file_hash}
                    className="p-4 hover:bg-zinc-50/70 dark:hover:bg-white/[0.02] flex flex-wrap items-center justify-between gap-4 transition-colors"
                  >
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="flex items-center gap-2.5 flex-wrap">
                        <span className="text-xs font-semibold text-zinc-900 dark:text-zinc-100">
                          {r.original_name}
                        </span>
                        <span className="text-[11px] font-mono tabular-nums text-zinc-500">
                          {formatBytes(r.file_size)}
                        </span>
                        <span className="px-2 py-0.5 rounded text-[10px] font-medium bg-emerald-500/12 text-emerald-600 dark:text-emerald-400">
                          {badge.label}
                        </span>
                        {r.camera_model && (
                          <span className="inline-flex items-center gap-1 text-[11px] text-zinc-500 dark:text-zinc-400">
                            <Camera className="w-3 h-3" />
                            {r.camera_model}
                          </span>
                        )}
                      </div>

                      <div className="flex items-center gap-2 text-[11px] font-mono text-zinc-600 dark:text-zinc-300">
                        <HardDrive className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
                        <span className="truncate" title={r.target_path}>
                          {r.target_path}
                        </span>
                      </div>

                      <div className="text-[11px] text-zinc-400 font-mono tabular-nums">
                        拍摄时间: {formatDateTime(r.shot_time)} · 入库时间: {formatDateTime(r.imported_at)} · BLAKE2b: {r.file_hash?.slice(0, 20)}...
                      </div>
                    </div>

                    <button
                      type="button"
                      onClick={() => copyText(r.target_path)}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-white/[0.06] shrink-0 transition-colors"
                    >
                      {copiedPath === r.target_path ? (
                        <>
                          <Check className="w-3.5 h-3.5 text-emerald-500" />
                          已复制
                        </>
                      ) : (
                        <>
                          <Copy className="w-3.5 h-3.5" />
                          复制 NAS 路径
                        </>
                      )}
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
