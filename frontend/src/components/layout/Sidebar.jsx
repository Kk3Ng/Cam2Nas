import React from 'react';
import {
  Aperture,
  Camera,
  FolderSync,
  ScanSearch,
  FileCheck2,
  Search,
  SlidersHorizontal,
  Monitor,
  Sun,
  Moon,
  Power,
  Minus,
  Plus,
} from 'lucide-react';

const NAV_GROUPS = [
  {
    label: '核心流转',
    items: [
      {
        id: 'intake',
        name: '素材智能入库',
        desc: '相机 / 无人机按日归档',
        icon: Camera,
      },
      {
        id: 'transfer',
        name: '通用文件直传',
        desc: '任意大文件断点续传',
        icon: FolderSync,
      },
    ],
  },
  {
    label: '资产治理与审计',
    items: [
      {
        id: 'dedup',
        name: '相册查重巡检',
        desc: '精确与相似视觉去重',
        icon: ScanSearch,
      },
      {
        id: 'ledger',
        name: '入库审计账本',
        desc: '批次历史与校验报告',
        icon: FileCheck2,
      },
      {
        id: 'search',
        name: '全局资产检索',
        desc: '跨批次哈希与路径查询',
        icon: Search,
      },
    ],
  },
  {
    label: '工作站偏好',
    items: [
      {
        id: 'settings',
        name: '默认路径与设置',
        desc: '预设目录、规则与显示',
        icon: SlidersHorizontal,
      },
    ],
  },
];

export function Sidebar({
  activeTab,
  onSelectTab,
  busyIndicators = {},
  isEngineOnline = true,
  themeMode = 'system',
  onChangeTheme,
  uiScale = 1,
  onStepScale,
  onResetScale,
  onRequestShutdown,
}) {
  const scalePercent = Math.round(uiScale * 100);

  return (
    <aside className="w-64 shrink-0 h-full flex flex-col border-r border-zinc-200/90 dark:border-white/[0.07] bg-[#efeff2] dark:bg-[#0d0d10] select-none">
      {/* 品牌标识头 */}
      <div className="h-16 px-5 flex items-center gap-3 border-b border-zinc-200/80 dark:border-white/[0.06]">
        <div className="w-9 h-9 rounded-xl bg-emerald-600 text-white flex items-center justify-center shadow-sm shadow-emerald-600/25 shrink-0">
          <Aperture className="w-5 h-5" />
        </div>
        <div className="min-w-0">
          <div className="flex items-center gap-1.5">
            <span className="text-base font-bold tracking-tight text-zinc-900 dark:text-zinc-100">
              Cam2Nas
            </span>
            <span className="px-1.5 py-0.5 text-[0.65rem] font-mono font-semibold rounded bg-zinc-200/80 dark:bg-white/[0.08] text-zinc-600 dark:text-zinc-300">
              PRO
            </span>
          </div>
          <p className="text-xs text-zinc-500 dark:text-zinc-400 truncate">
            影像归档与 NAS 审计工作站
          </p>
        </div>
      </div>

      {/* 分组导航列表 */}
      <nav className="flex-1 overflow-y-auto px-3.5 py-4 space-y-5">
        {NAV_GROUPS.map((group) => (
          <div key={group.label}>
            <div className="px-2.5 mb-1.5 text-xs font-semibold tracking-wider uppercase text-zinc-400 dark:text-zinc-500">
              {group.label}
            </div>
            <div className="space-y-1">
              {group.items.map((item) => {
                const Icon = item.icon;
                const isActive = activeTab === item.id;
                const isRunning = Boolean(busyIndicators[item.id]);

                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => onSelectTab(item.id)}
                    className={`w-full flex items-center justify-between gap-2.5 px-3 py-2.5 rounded-xl text-left transition-all ${
                      isActive
                        ? 'bg-white dark:bg-[#19191f] text-zinc-900 dark:text-zinc-100 shadow-xs ring-1 ring-zinc-900/[0.06] dark:ring-white/[0.09]'
                        : 'text-zinc-600 dark:text-zinc-400 hover:bg-black/[0.04] dark:hover:bg-white/[0.04] hover:text-zinc-900 dark:hover:text-zinc-200'
                    }`}
                  >
                    <div className="flex items-center gap-3 min-w-0">
                      <Icon
                        className={`w-4 h-4 shrink-0 transition-colors ${
                          isActive
                            ? 'text-emerald-600 dark:text-emerald-400'
                            : 'text-zinc-500 dark:text-zinc-400'
                        }`}
                      />
                      <div className="min-w-0">
                        <div className="text-sm font-semibold truncate leading-snug">
                          {item.name}
                        </div>
                        <div className="text-xs text-zinc-400 dark:text-zinc-500 truncate mt-0.5">
                          {item.desc}
                        </div>
                      </div>
                    </div>

                    {isRunning && (
                      <span className="relative flex h-2.5 w-2.5 shrink-0" title="后台任务执行中">
                        <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75" />
                        <span className="relative inline-flex rounded-full h-2.5 w-2.5 bg-emerald-500" />
                      </span>
                    )}
                  </button>
                );
              })}
            </div>
          </div>
        ))}
      </nav>

      {/* 底部缩放微调、外观切换与引擎状态坞 */}
      <div className="p-3.5 border-t border-zinc-200/80 dark:border-white/[0.06] space-y-2.5">
        {/* 界面显示比例快捷调节器 (支持 4K / 高分屏一键微调字号与控件比例) */}
        <div className="flex items-center justify-between px-2.5 py-1.5 rounded-xl bg-zinc-200/55 dark:bg-zinc-900/70 border border-zinc-300/40 dark:border-white/[0.05] text-xs">
          <span className="text-zinc-500 dark:text-zinc-400 font-medium">界面缩放</span>
          <div className="flex items-center gap-1">
            <button
              type="button"
              disabled={uiScale <= 0.85}
              onClick={() => onStepScale?.(-0.05)}
              className="p-1 rounded-md hover:bg-white dark:hover:bg-zinc-800 text-zinc-600 dark:text-zinc-300 disabled:opacity-35 transition-colors"
              title="缩小界面比例 (Ctrl -)"
            >
              <Minus className="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              onClick={onResetScale}
              className="px-1.5 py-0.5 rounded font-mono tabular-nums font-semibold text-zinc-800 dark:text-zinc-200 hover:bg-white dark:hover:bg-zinc-800 transition-colors"
              title="点击恢复 100% 自动高分屏适配比例 (Ctrl 0)"
            >
              {scalePercent}%
            </button>
            <button
              type="button"
              disabled={uiScale >= 1.3}
              onClick={() => onStepScale?.(0.05)}
              className="p-1 rounded-md hover:bg-white dark:hover:bg-zinc-800 text-zinc-600 dark:text-zinc-300 disabled:opacity-35 transition-colors"
              title="放大界面比例 (Ctrl +)"
            >
              <Plus className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>

        {/* 主题三态分段控件（跟随系统 / 浅色 / 暗房） */}
        <div className="p-1 rounded-xl bg-zinc-200/70 dark:bg-zinc-900/90 border border-zinc-300/50 dark:border-white/[0.06] grid grid-cols-3 gap-1">
          {[
            { id: 'system', label: '系统', icon: Monitor },
            { id: 'light', label: '浅色', icon: Sun },
            { id: 'dark', label: '暗房', icon: Moon },
          ].map((opt) => {
            const Icon = opt.icon;
            const active = themeMode === opt.id;
            return (
              <button
                key={opt.id}
                type="button"
                onClick={() => onChangeTheme(opt.id)}
                className={`flex items-center justify-center gap-1 py-1.5 rounded-lg text-xs font-medium transition-all ${
                  active
                    ? 'bg-white dark:bg-zinc-800 text-zinc-900 dark:text-zinc-100 shadow-2xs'
                    : 'text-zinc-500 dark:text-zinc-400 hover:text-zinc-800 dark:hover:text-zinc-200'
                }`}
              >
                <Icon className="w-3.5 h-3.5" />
                {opt.label}
              </button>
            );
          })}
        </div>

        {/* 引擎在线与安全关停 */}
        <div className="flex items-center justify-between px-2 py-0.5">
          <div className="flex items-center gap-2 text-xs text-zinc-500 dark:text-zinc-400">
            <span
              className={`w-2 h-2 rounded-full ${
                isEngineOnline ? 'bg-emerald-500' : 'bg-rose-500'
              }`}
            />
            <span>{isEngineOnline ? '本地引擎在线' : '连接中断'}</span>
          </div>

          <button
            type="button"
            onClick={onRequestShutdown}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-md text-xs font-medium text-zinc-500 hover:text-rose-600 dark:text-zinc-400 dark:hover:text-rose-400 hover:bg-rose-500/10 transition-colors"
            title="安全关闭后台服务并退出"
          >
            <Power className="w-3.5 h-3.5" />
            退出
          </button>
        </div>
      </div>
    </aside>
  );
}
