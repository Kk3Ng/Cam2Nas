import React, { useState, useEffect, useCallback } from 'react';
import { Power } from 'lucide-react';
import { apiFetch } from './lib/api';
import { FeedbackProvider, useToast, useConfirm } from './components/ui/ToastProvider';
import { Sidebar } from './components/layout/Sidebar';
import { IntakeWorkspace } from './features/intake/IntakeWorkspace';
import { DirectTransferWorkspace } from './features/transfer/DirectTransferWorkspace';
import { DedupWorkspace } from './features/dedup/DedupWorkspace';
import { LedgerWorkspace } from './features/ledger/LedgerWorkspace';
import { SearchWorkspace } from './features/search/SearchWorkspace';
import { SettingsWorkspace } from './features/settings/SettingsWorkspace';

function applyThemeToDocument(mode) {
  const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
  const shouldBeDark = mode === 'dark' || (mode === 'system' && prefersDark);
  if (shouldBeDark) {
    document.documentElement.classList.add('dark');
  } else {
    document.documentElement.classList.remove('dark');
  }
}

function clampScale(val) {
  const n = Number(val);
  if (Number.isNaN(n)) return 1;
  return Math.round(Math.min(1.3, Math.max(0.85, n)) * 100) / 100;
}

function AppShell() {
  const toast = useToast();
  const confirm = useConfirm();

  const [activeTab, setActiveTab] = useState('intake');
  const [settings, setSettings] = useState({
    default_source_dir: '',
    default_target_dir: '',
    default_transfer_target_dir: '',
    default_dedup_dirs: JSON.stringify([]),
    default_template: '{YYYY}/{DateRange}_{Event}/{OriginalName}',
    theme_mode: 'system',
    ui_scale_v2: '1',
  });

  const [themeMode, setThemeMode] = useState(() => {
    try {
      return localStorage.getItem('cam2nas_theme') || 'system';
    } catch {
      return 'system';
    }
  });

  const [uiScale, setUiScale] = useState(() => {
    try {
      return clampScale(localStorage.getItem('cam2nas_ui_scale_v2') || '1');
    } catch {
      return 1;
    }
  });

  const [isEngineOnline, setIsEngineOnline] = useState(true);
  const [isShutDown, setIsShutDown] = useState(false);
  const [resumeBatchId, setResumeBatchId] = useState('');

  const [busyMap, setBusyMap] = useState({
    intake: false,
    transfer: false,
    dedup: false,
  });

  // 应用界面缩放倍率到根 CSS 变量
  useEffect(() => {
    document.documentElement.style.setProperty('--ui-scale', String(uiScale));
    try {
      localStorage.setItem('cam2nas_ui_scale_v2', String(uiScale));
    } catch {
      // ignore
    }
  }, [uiScale]);

  // 支持 Ctrl + / Ctrl - / Ctrl 0 键盘快捷缩放界面
  const updateScaleAndPersist = useCallback((nextVal) => {
    const clamped = clampScale(nextVal);
    setUiScale(clamped);
    apiFetch('/api/settings', {
      method: 'POST',
      body: { key: 'ui_scale_v2', value: String(clamped) },
    }).catch(() => {});
  }, []);

  useEffect(() => {
    const onKeyDown = (e) => {
      if (!(e.ctrlKey || e.metaKey)) return;
      if (e.key === '=' || e.key === '+') {
        e.preventDefault();
        setUiScale((prev) => {
          const next = clampScale(prev + 0.05);
          apiFetch('/api/settings', {
            method: 'POST',
            body: { key: 'ui_scale_v2', value: String(next) },
          }).catch(() => {});
          return next;
        });
      } else if (e.key === '-') {
        e.preventDefault();
        setUiScale((prev) => {
          const next = clampScale(prev - 0.05);
          apiFetch('/api/settings', {
            method: 'POST',
            body: { key: 'ui_scale_v2', value: String(next) },
          }).catch(() => {});
          return next;
        });
      } else if (e.key === '0') {
        e.preventDefault();
        updateScaleAndPersist(1);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [updateScaleAndPersist]);

  // 跟随系统深浅主题实时联动监听
  useEffect(() => {
    applyThemeToDocument(themeMode);
    try {
      localStorage.setItem('cam2nas_theme', themeMode);
    } catch {
      // ignore
    }

    const mediaQuery = window.matchMedia('(prefers-color-scheme: dark)');
    const onSystemThemeChange = () => {
      if (themeMode === 'system') {
        applyThemeToDocument('system');
      }
    };
    mediaQuery.addEventListener('change', onSystemThemeChange);
    return () => mediaQuery.removeEventListener('change', onSystemThemeChange);
  }, [themeMode]);

  // 初次加载后端持久化的默认设置
  useEffect(() => {
    apiFetch('/api/settings')
      .then((data) => {
        setSettings(data);
        if (data.theme_mode && !localStorage.getItem('cam2nas_theme_manual')) {
          setThemeMode(data.theme_mode);
        }
        if (data.ui_scale_v2 && !localStorage.getItem('cam2nas_ui_scale_v2')) {
          setUiScale(clampScale(data.ui_scale_v2));
        }
      })
      .catch(() => {});
  }, []);

  // 轻量防重叠心跳保活
  useEffect(() => {
    if (isShutDown) return;
    let timer = null;
    let stopped = false;

    const beat = async () => {
      if (stopped) return;
      try {
        await apiFetch('/api/system/heartbeat', { method: 'POST' });
        if (!stopped) setIsEngineOnline(true);
      } catch {
        if (!stopped) setIsEngineOnline(false);
      }
      if (!stopped) {
        timer = setTimeout(beat, 5000);
      }
    };
    beat();

    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
    };
  }, [isShutDown]);

  const handleThemeChange = useCallback((nextMode) => {
    setThemeMode(nextMode);
    try {
      localStorage.setItem('cam2nas_theme_manual', '1');
    } catch {
      // ignore
    }
    apiFetch('/api/settings', {
      method: 'POST',
      body: { key: 'theme_mode', value: nextMode },
    }).catch(() => {});
  }, []);

  const handleQuickSaveSettings = useCallback(
    async (partialObj, successMsg = '已保存为默认路径') => {
      try {
        await apiFetch('/api/settings/batch', {
          method: 'POST',
          body: { settings: partialObj },
        });
        setSettings((prev) => ({ ...prev, ...partialObj }));
        toast.success(successMsg);
      } catch (err) {
        toast.error(err.message);
      }
    },
    [toast]
  );

  const handleRequestShutdown = useCallback(async () => {
    const anyBusy = busyMap.intake || busyMap.transfer || busyMap.dedup;
    const ok = await confirm({
      title: anyBusy ? '警告：后台仍有任务正在运行！' : '确认关闭 Cam2Nas 后台服务？',
      description: anyBusy
        ? '当前有正在执行的入库传输或查重巡检任务。若强制关闭，任务将被中断（大文件保留安全断点）。建议先暂停任务后再退出，是否仍要立即关闭？'
        : '关闭后本地引擎将释放端口并安全退出进程。下次使用重新双击 Cam2Nas 即可启动。',
      confirmText: anyBusy ? '强制停止并退出' : '安全退出程序',
      tone: anyBusy ? 'danger' : 'primary',
    });
    if (!ok) return;

    try {
      await apiFetch('/api/system/shutdown', {
        method: 'POST',
        body: { force: true },
      });
    } catch {
      // ignore
    }
    setIsShutDown(true);
    setTimeout(() => {
      try {
        window.close();
      } catch {
        // ignore
      }
    }, 300);
  }, [busyMap, confirm]);

  if (isShutDown) {
    return (
      <div className="h-full w-full flex items-center justify-center p-6 bg-[#f4f4f6] dark:bg-[#09090b]">
        <div className="max-w-md w-full p-8 rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200 dark:border-white/10 text-center space-y-3 shadow-xl">
          <div className="w-12 h-12 mx-auto rounded-2xl bg-zinc-100 dark:bg-white/[0.06] flex items-center justify-center text-zinc-500">
            <Power className="w-6 h-6" />
          </div>
          <h2 className="text-base font-bold text-zinc-900 dark:text-zinc-100">
            Cam2Nas 服务已安全停止退出
          </h2>
          <p className="text-xs text-zinc-500 dark:text-zinc-400 leading-relaxed">
            后台进程与本地端口已释放，您可以安全关闭当前窗口。
          </p>
        </div>
      </div>
    );
  }

  let parsedDedupDirs = [];
  try {
    const arr = JSON.parse(settings.default_dedup_dirs || '[]');
    if (Array.isArray(arr) && arr.length > 0) parsedDedupDirs = arr;
  } catch {
    // fallback
  }

  return (
    <div className="h-full w-full flex overflow-hidden bg-[var(--bg-canvas)] text-[var(--text-primary)]">
      <Sidebar
        activeTab={activeTab}
        onSelectTab={setActiveTab}
        busyIndicators={busyMap}
        isEngineOnline={isEngineOnline}
        themeMode={themeMode}
        onChangeTheme={handleThemeChange}
        uiScale={uiScale}
        onStepScale={(delta) => updateScaleAndPersist(uiScale + delta)}
        onResetScale={() => updateScaleAndPersist(1)}
        onRequestShutdown={handleRequestShutdown}
      />

      {/* 右侧大屏自适应流式工作区（解除 7xl 窄盒束缚，2K/4K 全屏舒展铺开） */}
      <main className="flex-1 h-full overflow-y-auto">
        <div className="w-full max-w-[1760px] 2xl:max-w-[2080px] mx-auto px-6 lg:px-10 2xl:px-14 py-6 lg:py-8">
          <div className={activeTab === 'intake' ? 'block' : 'hidden'}>
            <IntakeWorkspace
              defaultSourceDir={settings.default_source_dir}
              defaultTargetDir={settings.default_target_dir}
              defaultTemplate={settings.default_template}
              resumeBatchId={resumeBatchId}
              onClearResumeBatchId={() => setResumeBatchId('')}
              onSaveDefaultPaths={(obj) =>
                handleQuickSaveSettings(obj, '已将当前归档目录与规则设为默认')
              }
              onBusyChange={(b) => setBusyMap((prev) => ({ ...prev, intake: b }))}
            />
          </div>

          <div className={activeTab === 'transfer' ? 'block' : 'hidden'}>
            <DirectTransferWorkspace
              defaultTargetDir={settings.default_transfer_target_dir}
              onSaveDefaultTarget={(dir) =>
                handleQuickSaveSettings(
                  { default_transfer_target_dir: dir },
                  `已将 "${dir}" 设为直传默认目标目录`
                )
              }
              onBusyChange={(b) => setBusyMap((prev) => ({ ...prev, transfer: b }))}
            />
          </div>

          <div className={activeTab === 'dedup' ? 'block' : 'hidden'}>
            <DedupWorkspace
              defaultDirs={parsedDedupDirs}
              onSaveDefaultDirs={(dirs) =>
                handleQuickSaveSettings(
                  { default_dedup_dirs: JSON.stringify(dirs) },
                  '已将当前目录列表设为默认查重路径'
                )
              }
              onBusyChange={(b) => setBusyMap((prev) => ({ ...prev, dedup: b }))}
            />
          </div>

          {activeTab === 'ledger' && (
            <LedgerWorkspace
              onResumeBatch={(bid) => {
                setResumeBatchId(bid);
                setActiveTab('intake');
              }}
            />
          )}

          {activeTab === 'search' && <SearchWorkspace />}

          {activeTab === 'settings' && (
            <SettingsWorkspace
              settings={settings}
              onSettingsUpdated={(updated) => setSettings((prev) => ({ ...prev, ...updated }))}
              themeMode={themeMode}
              onChangeTheme={handleThemeChange}
              uiScale={uiScale}
              onChangeScale={updateScaleAndPersist}
              onRequestShutdown={handleRequestShutdown}
            />
          )}
        </div>
      </main>
    </div>
  );
}

export default function App() {
  return (
    <FeedbackProvider>
      <AppShell />
    </FeedbackProvider>
  );
}
