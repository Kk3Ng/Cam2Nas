import React, { useState, useEffect } from 'react';
import {
  FolderOpen,
  Save,
  RotateCcw,
  Plus,
  Trash2,
  Monitor,
  Sun,
  Moon,
  Power,
  ShieldCheck,
} from 'lucide-react';
import { apiFetch } from '../../lib/api';
import { TEMPLATE_PRESETS } from '../../lib/format';
import { useToast } from '../../components/ui/ToastProvider';
import { FolderBrowserModal } from '../../components/ui/FolderBrowserModal';

const FACTORY_DEFAULTS = {
  default_source_dir: '',
  default_target_dir: '',
  default_transfer_target_dir: '',
  default_dedup_dirs: [],
  default_template: '{YYYY}/{DateRange}_{Event}/{OriginalName}',
};

export function SettingsWorkspace({
  settings,
  onSettingsUpdated,
  themeMode,
  onChangeTheme,
  uiScale = 1,
  onChangeScale,
  onRequestShutdown,
}) {
  const toast = useToast();

  // 维护完全独立的本地编辑草稿，未点击保存前绝不污染其他工作台状态
  const [sourceDir, setSourceDir] = useState('');
  const [targetDir, setTargetDir] = useState(FACTORY_DEFAULTS.default_target_dir);
  const [transferTargetDir, setTransferTargetDir] = useState(FACTORY_DEFAULTS.default_transfer_target_dir);
  const [dedupDirs, setDedupDirs] = useState(FACTORY_DEFAULTS.default_dedup_dirs);
  const [newDedupDir, setNewDedupDir] = useState('');
  const [template, setTemplate] = useState(FACTORY_DEFAULTS.default_template);
  const [saving, setSaving] = useState(false);

  const [browserConfig, setBrowserConfig] = useState({
    open: false,
    title: '',
    initialPath: '',
    onPick: null,
  });

  useEffect(() => {
    if (!settings) return;
    setSourceDir(settings.default_source_dir || '');
    setTargetDir(settings.default_target_dir || FACTORY_DEFAULTS.default_target_dir);
    setTransferTargetDir(
      settings.default_transfer_target_dir || FACTORY_DEFAULTS.default_transfer_target_dir
    );
    setTemplate(settings.default_template || FACTORY_DEFAULTS.default_template);
    try {
      const parsed = JSON.parse(settings.default_dedup_dirs || '[]');
      if (Array.isArray(parsed) && parsed.length > 0) {
        setDedupDirs(parsed);
      } else {
        setDedupDirs(FACTORY_DEFAULTS.default_dedup_dirs);
      }
    } catch {
      setDedupDirs(FACTORY_DEFAULTS.default_dedup_dirs);
    }
  }, [settings]);

  const openPicker = (title, initialPath, onPick) => {
    setBrowserConfig({ open: true, title, initialPath, onPick });
  };

  const addDedupDir = (dirStr) => {
    const clean = (dirStr || '').trim();
    if (!clean) return;
    if (dedupDirs.some((d) => d.toLowerCase() === clean.toLowerCase())) {
      toast.info('该目录已在默认查重列表中');
      return;
    }
    setDedupDirs((prev) => [...prev, clean]);
    setNewDedupDir('');
  };

  const removeDedupDir = (idx) => {
    setDedupDirs((prev) => prev.filter((_, i) => i !== idx));
  };

  const handleSave = async (e) => {
    e?.preventDefault();
    setSaving(true);
    try {
      const payload = {
        default_source_dir: sourceDir.trim(),
        default_target_dir: targetDir.trim() || FACTORY_DEFAULTS.default_target_dir,
        default_transfer_target_dir:
          transferTargetDir.trim() || FACTORY_DEFAULTS.default_transfer_target_dir,
        default_dedup_dirs: JSON.stringify(
          dedupDirs.length > 0 ? dedupDirs : FACTORY_DEFAULTS.default_dedup_dirs
        ),
        default_template: template.trim() || FACTORY_DEFAULTS.default_template,
        theme_mode: themeMode,
      };
      await apiFetch('/api/settings/batch', {
        method: 'POST',
        body: { settings: payload },
      });
      toast.success('默认路径与归档规则已保存生效');
      onSettingsUpdated?.(payload);
    } catch (err) {
      toast.error(`保存设置失败: ${err.message}`);
    } finally {
      setSaving(false);
    }
  };

  const handleResetFactory = () => {
    setSourceDir(FACTORY_DEFAULTS.default_source_dir);
    setTargetDir(FACTORY_DEFAULTS.default_target_dir);
    setTransferTargetDir(FACTORY_DEFAULTS.default_transfer_target_dir);
    setDedupDirs(FACTORY_DEFAULTS.default_dedup_dirs);
    setTemplate(FACTORY_DEFAULTS.default_template);
    toast.info('已填入推荐预设路径，点击「保存全局设置」即可落盘生效');
  };

  return (
    <div className="max-w-6xl space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold text-zinc-900 dark:text-zinc-100">默认路径与系统设置</h1>
          <p className="text-sm text-zinc-500 dark:text-zinc-400 mt-1">
            集中配置各工作台的默认启动目录、归档目录树规则与界面深浅外观模式
          </p>
        </div>
        <button
          type="button"
          onClick={handleResetFactory}
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-medium border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-white/[0.05] transition-colors"
        >
          <RotateCcw className="w-3.5 h-3.5" />
          清空自定义路径预设
        </button>
      </div>

      <form onSubmit={handleSave} className="space-y-6">
        {/* 1. 默认常用路径配置 */}
        <section className="p-6 rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] space-y-5 shadow-2xs">
          <div className="border-b border-zinc-200/70 dark:border-white/[0.06] pb-3">
            <h2 className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">
              工作台默认路径预设
            </h2>
            <p className="text-xs text-zinc-500 dark:text-zinc-400 mt-0.5">
              每次启动软件时自动载入以下路径，您也可以随时在对应工作台中临时切换其他目录
            </p>
          </div>

          <div className="space-y-4">
            {/* 默认入库归档目录 */}
            <div>
              <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1.5">
                默认相机入库 NAS 归档根目录
              </label>
              <div className="flex items-center gap-2">
                <input
                  type="text"
                  value={targetDir}
                  onChange={(e) => setTargetDir(e.target.value)}
                  placeholder="例如：Z:\Archive\Photos"
                  className="flex-1 px-3.5 py-2 rounded-xl text-xs font-mono bg-zinc-50 dark:bg-[#18181d] border border-zinc-200 dark:border-white/10 text-zinc-900 dark:text-zinc-100 focus:outline-none focus:ring-2 focus:ring-emerald-500/40"
                />
                <button
                  type="button"
                  onClick={() => openPicker('选择默认相机入库 NAS 目录', targetDir, setTargetDir)}
                  className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-medium border border-zinc-200 dark:border-white/10 bg-zinc-50 dark:bg-zinc-900 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors"
                >
                  <FolderOpen className="w-3.5 h-3.5 text-emerald-500" />
                  浏览选择
                </button>
              </div>
            </div>

            {/* 默认相机来源目录 */}
            <div>
              <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1.5">
                默认相机 / 读卡器来源目录（留空则自动探测插入的移动存储卡）
              </label>
              <div className="flex items-center gap-2">
                <input
                  type="text"
                  value={sourceDir}
                  onChange={(e) => setSourceDir(e.target.value)}
                  placeholder="留空可在插入 SD 卡时一键点选盘符，也可固定如 G:\DCIM"
                  className="flex-1 px-3.5 py-2 rounded-xl text-xs font-mono bg-zinc-50 dark:bg-[#18181d] border border-zinc-200 dark:border-white/10 text-zinc-900 dark:text-zinc-100 focus:outline-none focus:ring-2 focus:ring-emerald-500/40"
                />
                <button
                  type="button"
                  onClick={() => openPicker('选择默认相机来源目录', sourceDir, setSourceDir)}
                  className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-medium border border-zinc-200 dark:border-white/10 bg-zinc-50 dark:bg-zinc-900 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors"
                >
                  <FolderOpen className="w-3.5 h-3.5 text-emerald-500" />
                  浏览选择
                </button>
              </div>
            </div>

            {/* 默认通用直传目标目录 */}
            <div>
              <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1.5">
                默认「通用文件直传」NAS 目标目录
              </label>
              <div className="flex items-center gap-2">
                <input
                  type="text"
                  value={transferTargetDir}
                  onChange={(e) => setTransferTargetDir(e.target.value)}
                  placeholder="例如：Z:\Archive"
                  className="flex-1 px-3.5 py-2 rounded-xl text-xs font-mono bg-zinc-50 dark:bg-[#18181d] border border-zinc-200 dark:border-white/10 text-zinc-900 dark:text-zinc-100 focus:outline-none focus:ring-2 focus:ring-emerald-500/40"
                />
                <button
                  type="button"
                  onClick={() =>
                    openPicker('选择默认文件直传目标目录', transferTargetDir, setTransferTargetDir)
                  }
                  className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-medium border border-zinc-200 dark:border-white/10 bg-zinc-50 dark:bg-zinc-900 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors"
                >
                  <FolderOpen className="w-3.5 h-3.5 text-emerald-500" />
                  浏览选择
                </button>
              </div>
            </div>

            {/* 默认相册查重目录列表 */}
            <div>
              <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1.5">
                默认「相册查重巡检」比对目录（支持添加多个目录联合跨盘查重）
              </label>
              <div className="space-y-2">
                {dedupDirs.map((d, idx) => (
                  <div
                    key={`${d}_${idx}`}
                    className="flex items-center justify-between gap-2 px-3.5 py-2 rounded-xl bg-zinc-50 dark:bg-[#18181d] border border-zinc-200 dark:border-white/10"
                  >
                    <span className="text-xs font-mono text-zinc-800 dark:text-zinc-200 truncate">
                      {d}
                    </span>
                    <button
                      type="button"
                      onClick={() => removeDedupDir(idx)}
                      className="p-1 rounded text-zinc-400 hover:text-rose-500 transition-colors"
                      title="移除此默认目录"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                ))}

                <div className="flex items-center gap-2">
                  <input
                    type="text"
                    value={newDedupDir}
                    onChange={(e) => setNewDedupDir(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        e.preventDefault();
                        addDedupDir(newDedupDir);
                      }
                    }}
                    placeholder="输入需要加入默认查重的文件夹路径..."
                    className="flex-1 px-3.5 py-2 rounded-xl text-xs font-mono bg-zinc-50 dark:bg-[#18181d] border border-zinc-200 dark:border-white/10 text-zinc-900 dark:text-zinc-100 focus:outline-none focus:ring-2 focus:ring-emerald-500/40"
                  />
                  <button
                    type="button"
                    onClick={() => addDedupDir(newDedupDir)}
                    className="inline-flex items-center gap-1 px-3 py-2 rounded-xl text-xs font-medium border border-zinc-200 dark:border-white/10 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors"
                  >
                    <Plus className="w-3.5 h-3.5" />
                    添加
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      openPicker(
                        '添加默认查重目录',
                        dedupDirs[0] || FACTORY_DEFAULTS.default_target_dir,
                        (picked) => addDedupDir(picked)
                      )
                    }
                    className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-medium border border-zinc-200 dark:border-white/10 bg-zinc-50 dark:bg-zinc-900 text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors"
                  >
                    <FolderOpen className="w-3.5 h-3.5 text-emerald-500" />
                    浏览添加
                  </button>
                </div>
              </div>
            </div>
          </div>
        </section>

        {/* 2. 默认目录组织模板与外观 */}
        <section className="p-6 rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] space-y-5 shadow-2xs">
          <div className="border-b border-zinc-200/70 dark:border-white/[0.06] pb-3">
            <h2 className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">
              默认归档组织规则与界面外观
            </h2>
          </div>

          <div className="space-y-4">
            <div>
              <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1.5">
                预设目录结构方案
              </label>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5 mb-3">
                {TEMPLATE_PRESETS.map((p) => {
                  const selected = template === p.template;
                  return (
                    <button
                      key={p.id}
                      type="button"
                      onClick={() => setTemplate(p.template)}
                      className={`p-3 rounded-xl border text-left transition-all ${
                        selected
                          ? 'border-emerald-500/60 bg-emerald-500/[0.06] dark:bg-emerald-500/[0.08]'
                          : 'border-zinc-200 dark:border-white/10 hover:bg-zinc-50 dark:hover:bg-white/[0.03]'
                      }`}
                    >
                      <div className="text-xs font-semibold text-zinc-900 dark:text-zinc-100">
                        {p.name}
                      </div>
                      <div className="text-[11px] font-mono text-zinc-500 dark:text-zinc-400 mt-1 truncate">
                        示例: {p.example}
                      </div>
                    </button>
                  );
                })}
              </div>

              <input
                type="text"
                value={template}
                onChange={(e) => setTemplate(e.target.value)}
                className="w-full px-3.5 py-2 rounded-xl text-xs font-mono bg-zinc-50 dark:bg-[#18181d] border border-zinc-200 dark:border-white/10 text-zinc-900 dark:text-zinc-100 focus:outline-none focus:ring-2 focus:ring-emerald-500/40"
              />
              <p className="mt-1.5 text-[11px] text-zinc-500">
                可用占位符：<code className="px-1 py-0.5 rounded bg-zinc-100 dark:bg-white/10">{'{YYYY}'}</code>{' '}
                <code className="px-1 py-0.5 rounded bg-zinc-100 dark:bg-white/10">{'{MM}'}</code>{' '}
                <code className="px-1 py-0.5 rounded bg-zinc-100 dark:bg-white/10">{'{DateRange}'}</code>{' '}
                <code className="px-1 py-0.5 rounded bg-zinc-100 dark:bg-white/10">{'{Event}'}</code>{' '}
                <code className="px-1 py-0.5 rounded bg-zinc-100 dark:bg-white/10">{'{Device}'}</code>{' '}
                <code className="px-1 py-0.5 rounded bg-zinc-100 dark:bg-white/10">{'{OriginalName}'}</code>
              </p>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
              <div>
                <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1.5">
                  色彩主题模式
                </label>
                <div className="grid grid-cols-3 gap-2.5">
                  {[
                    { id: 'system', label: '跟随系统', icon: Monitor },
                    { id: 'light', label: '纸白浅色', icon: Sun },
                    { id: 'dark', label: '数字暗房', icon: Moon },
                  ].map((opt) => {
                    const Icon = opt.icon;
                    const active = themeMode === opt.id;
                    return (
                      <button
                        key={opt.id}
                        type="button"
                        onClick={() => onChangeTheme(opt.id)}
                        className={`flex items-center justify-center gap-2 py-2.5 px-3 rounded-xl border text-xs font-medium transition-all ${
                          active
                            ? 'border-emerald-500/60 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
                            : 'border-zinc-200 dark:border-white/10 text-zinc-600 dark:text-zinc-400 hover:bg-zinc-50 dark:hover:bg-white/[0.04]'
                        }`}
                      >
                        <Icon className="w-4 h-4" />
                        {opt.label}
                      </button>
                    );
                  })}
                </div>
              </div>

              <div>
                <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1.5">
                  高分屏界面显示比例（支持快捷键 Ctrl + / Ctrl -）
                </label>
                <div className="grid grid-cols-4 gap-2">
                  {[
                    { val: 0.9, label: '90%' },
                    { val: 1, label: '100% 推荐' },
                    { val: 1.1, label: '110%' },
                    { val: 1.2, label: '120%' },
                  ].map((s) => {
                    const active = Math.abs(uiScale - s.val) < 0.02;
                    return (
                      <button
                        key={s.val}
                        type="button"
                        onClick={() => onChangeScale?.(s.val)}
                        className={`py-2.5 px-2 rounded-xl border text-xs font-mono font-medium transition-all ${
                          active
                            ? 'border-emerald-500/60 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
                            : 'border-zinc-200 dark:border-white/10 text-zinc-600 dark:text-zinc-400 hover:bg-zinc-50 dark:hover:bg-white/[0.04]'
                        }`}
                      >
                        {s.label}
                      </button>
                    );
                  })}
                </div>
              </div>
            </div>
          </div>

          <div className="pt-2 flex justify-end">
            <button
              type="submit"
              disabled={saving}
              className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white shadow-sm shadow-emerald-600/20 disabled:opacity-50 transition-colors"
            >
              <Save className="w-4 h-4" />
              {saving ? '正在保存...' : '保存全局默认设置'}
            </button>
          </div>
        </section>
      </form>

      {/* 3. 数据安全准则与服务关停 */}
      <section className="p-6 rounded-2xl bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.08] flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-start gap-3 max-w-xl">
          <div className="p-2.5 rounded-xl bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 shrink-0">
            <ShieldCheck className="w-5 h-5" />
          </div>
          <div>
            <h3 className="text-xs font-semibold text-zinc-900 dark:text-zinc-100">
              后台守护与零破坏安全机制
            </h3>
            <p className="text-xs text-zinc-500 dark:text-zinc-400 mt-1 leading-relaxed">
              Cam2Nas 默认常驻后台稳定守护长时大体积传输，不会因网页关闭或息屏而中断。如需彻底关闭后台服务释放端口，请点击右侧按钮安全停机。
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={onRequestShutdown}
          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold border border-rose-500/30 text-rose-600 dark:text-rose-400 hover:bg-rose-500/10 transition-colors"
        >
          <Power className="w-3.5 h-3.5" />
          安全关闭后台服务
        </button>
      </section>

      <FolderBrowserModal
        open={browserConfig.open}
        title={browserConfig.title}
        initialPath={browserConfig.initialPath}
        mode="folder"
        onClose={() => setBrowserConfig((prev) => ({ ...prev, open: false }))}
        onConfirm={(picked) => browserConfig.onPick?.(picked)}
      />
    </div>
  );
}
