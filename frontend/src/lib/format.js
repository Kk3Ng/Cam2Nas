export function formatBytes(bytes, decimals = 2) {
  const num = Number(bytes);
  if (!num || num <= 0 || Number.isNaN(num)) return '0 B';
  const k = 1024;
  const dm = decimals < 0 ? 0 : decimals;
  const sizes = ['B', 'KB', 'MB', 'GB', 'TB'];
  const i = Math.min(Math.floor(Math.log(num) / Math.log(k)), sizes.length - 1);
  return `${parseFloat((num / Math.pow(k, i)).toFixed(dm))} ${sizes[i]}`;
}

export function formatDateTime(isoStr) {
  if (!isoStr) return '—';
  try {
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return String(isoStr);
    return d.toLocaleString('zh-CN', {
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
    });
  } catch {
    return String(isoStr);
  }
}

export function isVerifiedStatus(status) {
  return status === 'VERIFIED' || status === 'VERIFIED_FULL_HASH' || status === 'VERIFIED_SAMPLE';
}

export function formatVerifyBadge(status) {
  switch (status) {
    case 'VERIFIED':
    case 'VERIFIED_FULL_HASH':
      return { label: '全量哈希一致', tone: 'emerald' };
    case 'VERIFIED_SAMPLE':
      return { label: '抽检核验通过', tone: 'emerald' };
    case 'SKIPPED':
      return { label: '重复已跳过', tone: 'sky' };
    case 'FAILED':
      return { label: '处理失败', tone: 'rose' };
    case 'COPYING':
      return { label: '正在写入', tone: 'amber' };
    case 'VERIFYING':
      return { label: '后置对账中', tone: 'amber' };
    default:
      return { label: status || '待处理', tone: 'zinc' };
  }
}

export const TEMPLATE_PRESETS = [
  {
    id: 'flat_event',
    name: '推荐方案 A · 年份 / 日期区间_事件 / 原名（连续多日自动合并）',
    template: '{YYYY}/{DateRange}_{Event}/{OriginalName}',
    example: '2026/2026-10-01~2026-10-03_川西环线/DSC0001.ARW',
  },
  {
    id: 'device_split',
    name: '方案 B · 年份 / 日期区间_事件 / 拍摄设备 / 原名（多机位区分）',
    template: '{YYYY}/{DateRange}_{Event}/{Device}/{OriginalName}',
    example: '2026/2026-10-01_婚礼跟拍/Sony A7M4/DSC0001.ARW',
  },
  {
    id: 'month_archive',
    name: '方案 C · 年份 / 月份 / 日期_事件 / 原名（按月归档）',
    template: '{YYYY}/{MM}/{YYYY-MM-DD}_{Event}/{OriginalName}',
    example: '2026/10/2026-10-01_日常记录/IMG_0001.JPG',
  },
  {
    id: 'pure_date',
    name: '方案 D · 年份 / 年-月-日 / 原名（纯日期极简归档）',
    template: '{YYYY}/{YYYY-MM-DD}/{OriginalName}',
    example: '2026/2026-10-01/IMG_0001.JPG',
  },
];
