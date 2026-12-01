import React, { createContext, useContext, useState, useCallback, useEffect } from 'react';
import { CheckCircle2, AlertTriangle, XCircle, Info, X } from 'lucide-react';

const ToastContext = createContext(null);
const ConfirmContext = createContext(null);

export function useToast() {
  const ctx = useContext(ToastContext);
  if (!ctx) throw new Error('useToast must be used within FeedbackProvider');
  return ctx;
}

export function useConfirm() {
  const ctx = useContext(ConfirmContext);
  if (!ctx) throw new Error('useConfirm must be used within FeedbackProvider');
  return ctx;
}

export function FeedbackProvider({ children }) {
  const [toasts, setToasts] = useState([]);
  const [confirmState, setConfirmState] = useState(null);

  const removeToast = useCallback((id) => {
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const pushToast = useCallback(
    (type, message, title = '', duration = 4200) => {
      const id = `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
      setToasts((prev) => [...prev.slice(-4), { id, type, title, message }]);
      if (duration > 0) {
        setTimeout(() => removeToast(id), duration);
      }
    },
    [removeToast]
  );

  const toastApi = React.useMemo(
    () => ({
      success: (msg, title = '') => pushToast('success', msg, title),
      error: (msg, title = '操作异常') => pushToast('error', msg, title, 6000),
      warning: (msg, title = '注意') => pushToast('warning', msg, title, 5000),
      info: (msg, title = '') => pushToast('info', msg, title),
    }),
    [pushToast]
  );

  const confirm = useCallback((options) => {
    return new Promise((resolve) => {
      setConfirmState({
        title: options.title || '请确认操作',
        description: options.description || '',
        confirmText: options.confirmText || '确认执行',
        cancelText: options.cancelText || '取消',
        tone: options.tone || 'primary', // 'primary' | 'danger' | 'warning'
        resolve,
      });
    });
  }, []);

  const closeConfirm = useCallback(
    (result) => {
      if (confirmState?.resolve) {
        confirmState.resolve(result);
      }
      setConfirmState(null);
    },
    [confirmState]
  );

  useEffect(() => {
    if (!confirmState) return;
    const onKeyDown = (e) => {
      if (e.key === 'Escape') closeConfirm(false);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [confirmState, closeConfirm]);

  return (
    <ToastContext.Provider value={toastApi}>
      <ConfirmContext.Provider value={confirm}>
        {children}

        {/* 右上角非阻塞悬浮通知队列 */}
        <div className="fixed top-4 right-4 z-[90] flex flex-col gap-2.5 w-full max-w-sm pointer-events-none">
          {toasts.map((t) => {
            const iconMap = {
              success: <CheckCircle2 className="w-4 h-4 text-emerald-500 shrink-0 mt-0.5" />,
              error: <XCircle className="w-4 h-4 text-rose-500 shrink-0 mt-0.5" />,
              warning: <AlertTriangle className="w-4 h-4 text-amber-500 shrink-0 mt-0.5" />,
              info: <Info className="w-4 h-4 text-sky-500 shrink-0 mt-0.5" />,
            };
            const borderMap = {
              success: 'border-emerald-500/30',
              error: 'border-rose-500/35',
              warning: 'border-amber-500/35',
              info: 'border-sky-500/30',
            };
            return (
              <div
                key={t.id}
                className={`pointer-events-auto flex items-start gap-3 px-4 py-3 rounded-xl bg-white/95 dark:bg-zinc-900/95 backdrop-blur-md border ${borderMap[t.type] || 'border-zinc-200 dark:border-zinc-800'} shadow-lg shadow-black/10 dark:shadow-black/40 transition-all`}
              >
                {iconMap[t.type]}
                <div className="flex-1 min-w-0 text-xs leading-relaxed">
                  {t.title && (
                    <div className="font-semibold text-zinc-900 dark:text-zinc-100 mb-0.5">
                      {t.title}
                    </div>
                  )}
                  <div className="text-zinc-600 dark:text-zinc-300 break-words">{t.message}</div>
                </div>
                <button
                  type="button"
                  onClick={() => removeToast(t.id)}
                  className="text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200 p-0.5 rounded transition-colors"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              </div>
            );
          })}
        </div>

        {/* 统一模态确认对话框（替代原生 window.confirm） */}
        {confirmState && (
          <div className="fixed inset-0 z-[95] flex items-center justify-center p-4 bg-black/55 backdrop-blur-xs">
            <div className="w-full max-w-md rounded-2xl bg-white dark:bg-[#141418] border border-zinc-200 dark:border-white/10 shadow-2xl p-6">
              <div className="flex items-start gap-3.5">
                <div
                  className={`p-2.5 rounded-xl shrink-0 ${
                    confirmState.tone === 'danger'
                      ? 'bg-rose-500/10 text-rose-500'
                      : confirmState.tone === 'warning'
                        ? 'bg-amber-500/10 text-amber-500'
                        : 'bg-emerald-500/10 text-emerald-500'
                  }`}
                >
                  <AlertTriangle className="w-5 h-5" />
                </div>
                <div className="flex-1 min-w-0">
                  <h3 className="text-base font-semibold text-zinc-900 dark:text-zinc-100">
                    {confirmState.title}
                  </h3>
                  <p className="mt-2 text-xs leading-relaxed text-zinc-600 dark:text-zinc-400 whitespace-pre-line">
                    {confirmState.description}
                  </p>
                </div>
              </div>
              <div className="mt-6 flex items-center justify-end gap-2.5">
                <button
                  type="button"
                  onClick={() => closeConfirm(false)}
                  className="px-4 py-2 rounded-lg text-xs font-medium text-zinc-700 dark:text-zinc-300 bg-zinc-100 hover:bg-zinc-200 dark:bg-zinc-800 dark:hover:bg-zinc-700 transition-colors"
                >
                  {confirmState.cancelText}
                </button>
                <button
                  type="button"
                  onClick={() => closeConfirm(true)}
                  className={`px-4 py-2 rounded-lg text-xs font-semibold text-white transition-colors ${
                    confirmState.tone === 'danger'
                      ? 'bg-rose-600 hover:bg-rose-500'
                      : confirmState.tone === 'warning'
                        ? 'bg-amber-600 hover:bg-amber-500'
                        : 'bg-emerald-600 hover:bg-emerald-500'
                  }`}
                >
                  {confirmState.confirmText}
                </button>
              </div>
            </div>
          </div>
        )}
      </ConfirmContext.Provider>
    </ToastContext.Provider>
  );
}
