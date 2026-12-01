import React, { useState, useEffect } from 'react';
import {
  X,
  ChevronLeft,
  ChevronRight,
  Columns2,
  Maximize2,
  ZoomIn,
  ZoomOut,
  CheckCircle2,
  Trash2,
} from 'lucide-react';
import { formatBytes } from '../../lib/format';

/**
 * 摄影师级暗房全屏高清检视器 & 双图同屏焦点比对台 (Lightbox)：
 * - 支持单图高清检视 (1x / 2x 细节放大)
 * - 支持双图同屏对比模式：左侧固定本组推荐保留主图，右侧切换组内其余照片，直观对比分辨率、体积与画质
 * - 支持键盘 Esc 关闭、左右方向键切换同组照片
 */
export function ImageLightbox({
  open,
  group,
  initialIndex = 0,
  quarantineSet,
  onToggleQuarantine,
  onClose,
}) {
  const [activeIndex, setActiveIndex] = useState(initialIndex);
  const [compareMode, setCompareMode] = useState(false);
  const [zoomed, setZoomed] = useState(false);

  const items = group?.items || [];
  const safeIndex = Math.min(Math.max(0, activeIndex), Math.max(0, items.length - 1));
  const currentItem = items[safeIndex];
  const primaryItem = items[0];

  useEffect(() => {
    setActiveIndex(initialIndex);
    setZoomed(false);
    setCompareMode(items.length >= 2 && initialIndex > 0);
  }, [open, initialIndex, items.length]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e) => {
      if (e.key === 'Escape') onClose();
      if (e.key === 'ArrowLeft') {
        setActiveIndex((i) => (i > 0 ? i - 1 : items.length - 1));
      }
      if (e.key === 'ArrowRight') {
        setActiveIndex((i) => (i < items.length - 1 ? i + 1 : 0));
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, items.length, onClose]);

  if (!open || !currentItem) return null;

  const isCurrentQuarantined = quarantineSet?.has(currentItem.path);
  const previewUrl = (p) => `/api/dedup/preview?path=${encodeURIComponent(p)}&size=large`;

  const renderInfoBar = (item, badgeLabel) => {
    const isQ = quarantineSet?.has(item.path);
    return (
      <div className="px-4 py-2.5 bg-zinc-950/90 border-t border-white/10 flex items-center justify-between gap-3 text-xs text-zinc-300">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span className="px-1.5 py-0.5 text-[10px] font-semibold rounded bg-white/10 text-zinc-200">
              {badgeLabel}
            </span>
            <span className="font-medium text-zinc-100 truncate">{item.file_name}</span>
            {item.is_raw && (
              <span className="px-1.5 py-0.5 text-[10px] font-mono rounded bg-amber-500/20 text-amber-300">
                RAW
              </span>
            )}
          </div>
          <div className="mt-1 text-[11px] font-mono text-zinc-400 truncate" title={item.path}>
            {item.path}
          </div>
        </div>
        <div className="flex items-center gap-3 shrink-0 font-mono tabular-nums text-[11px]">
          <span>
            {item.width > 0 ? `${item.width}×${item.height}` : '原始尺寸'} · {formatBytes(item.file_size)}
          </span>
          {onToggleQuarantine && (
            <button
              type="button"
              onClick={() => onToggleQuarantine(item)}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg font-sans font-semibold transition-colors ${
                isQ
                  ? 'bg-rose-500/20 text-rose-300 ring-1 ring-rose-500/50 hover:bg-rose-500/30'
                  : 'bg-emerald-500/20 text-emerald-300 ring-1 ring-emerald-500/50 hover:bg-emerald-500/30'
              }`}
            >
              {isQ ? (
                <>
                  <Trash2 className="w-3.5 h-3.5" />
                  待隔离（点击改为保留）
                </>
              ) : (
                <>
                  <CheckCircle2 className="w-3.5 h-3.5" />
                  保留此图（点击改为隔离）
                </>
              )}
            </button>
          )}
        </div>
      </div>
    );
  };

  return (
    <div className="fixed inset-0 z-[92] bg-[#070709]/95 backdrop-blur-md flex flex-col text-zinc-100">
      {/* 暗房顶部控制栏 */}
      <div className="h-14 px-5 border-b border-white/10 flex items-center justify-between gap-4 shrink-0">
        <div className="flex items-center gap-3">
          <span className="text-xs font-mono px-2.5 py-1 rounded-md bg-white/10 tabular-nums">
            第 {safeIndex + 1} / {items.length} 张
          </span>
          <span className="text-xs text-zinc-400 hidden sm:inline">
            支持键盘 ← → 切换同组照片，Esc 退出检视
          </span>
        </div>

        <div className="flex items-center gap-2">
          {items.length >= 2 && (
            <button
              type="button"
              onClick={() => setCompareMode((v) => !v)}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${
                compareMode
                  ? 'bg-emerald-600 text-white'
                  : 'bg-white/10 text-zinc-200 hover:bg-white/15'
              }`}
            >
              {compareMode ? <Maximize2 className="w-3.5 h-3.5" /> : <Columns2 className="w-3.5 h-3.5" />}
              {compareMode ? '退出双图对比' : '同屏对比主图'}
            </button>
          )}

          {!compareMode && (
            <button
              type="button"
              onClick={() => setZoomed((z) => !z)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-white/10 text-zinc-200 hover:bg-white/15 transition-colors"
            >
              {zoomed ? <ZoomOut className="w-3.5 h-3.5" /> : <ZoomIn className="w-3.5 h-3.5" />}
              {zoomed ? '适应屏幕' : '放大细节'}
            </button>
          )}

          <button
            type="button"
            onClick={onClose}
            className="p-2 rounded-lg bg-white/10 hover:bg-white/20 text-zinc-200 transition-colors"
            title="关闭 (Esc)"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      </div>

      {/* 图像画布区 */}
      <div className="flex-1 min-h-0 relative flex">
        {items.length > 1 && (
          <>
            <button
              type="button"
              onClick={() => setActiveIndex((i) => (i > 0 ? i - 1 : items.length - 1))}
              className="absolute left-4 top-1/2 -translate-y-1/2 z-10 p-2.5 rounded-full bg-black/60 hover:bg-black/80 border border-white/15 text-white transition-colors"
            >
              <ChevronLeft className="w-5 h-5" />
            </button>
            <button
              type="button"
              onClick={() => setActiveIndex((i) => (i < items.length - 1 ? i + 1 : 0))}
              className="absolute right-4 top-1/2 -translate-y-1/2 z-10 p-2.5 rounded-full bg-black/60 hover:bg-black/80 border border-white/15 text-white transition-colors"
            >
              <ChevronRight className="w-5 h-5" />
            </button>
          </>
        )}

        {compareMode && primaryItem ? (
          <div className="flex-1 grid grid-cols-1 md:grid-cols-2 divide-y md:divide-y-0 md:divide-x divide-white/10 min-h-0">
            <div className="flex flex-col min-h-0">
              <div className="flex-1 min-h-0 flex items-center justify-center p-6 overflow-auto">
                <img
                  src={previewUrl(primaryItem.path)}
                  alt={primaryItem.file_name}
                  className="max-w-full max-h-full object-contain rounded shadow-2xl"
                />
              </div>
              {renderInfoBar(primaryItem, '基准主图')}
            </div>

            <div className="flex flex-col min-h-0">
              <div className="flex-1 min-h-0 flex items-center justify-center p-6 overflow-auto">
                <img
                  src={previewUrl(currentItem.path)}
                  alt={currentItem.file_name}
                  className="max-w-full max-h-full object-contain rounded shadow-2xl"
                />
              </div>
              {renderInfoBar(currentItem, `当前对比 (#${safeIndex + 1})`)}
            </div>
          </div>
        ) : (
          <div className="flex-1 flex flex-col min-h-0">
            <div className="flex-1 min-h-0 flex items-center justify-center p-6 overflow-auto">
              <img
                src={previewUrl(currentItem.path)}
                alt={currentItem.file_name}
                onClick={() => setZoomed((z) => !z)}
                className={`transition-transform duration-200 rounded shadow-2xl cursor-zoom-in ${
                  zoomed ? 'scale-175 cursor-zoom-out' : 'max-w-full max-h-full object-contain'
                }`}
              />
            </div>
            {renderInfoBar(
              currentItem,
              isCurrentQuarantined ? '已标记待隔离' : '当前保留'
            )}
          </div>
        )}
      </div>
    </div>
  );
}
