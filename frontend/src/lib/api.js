/**
 * 统一后端 API 客户端封装：
 * - 自动兼容 JSON 与非 JSON 异常响应（彻底杜绝 SyntaxError: Unexpected token 崩溃）
 * - 支持 AbortSignal 取消过期请求
 */

export class ApiError extends Error {
  constructor(message, status = 500, payload = null) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.payload = payload;
  }
}

export async function apiFetch(url, options = {}) {
  const { body, headers, signal, ...rest } = options;
  const finalHeaders = { ...(headers || {}) };
  let finalBody = body;

  if (body !== undefined && body !== null && typeof body === 'object' && !(body instanceof FormData)) {
    finalHeaders['Content-Type'] = finalHeaders['Content-Type'] || 'application/json';
    finalBody = JSON.stringify(body);
  }

  const res = await fetch(url, {
    ...rest,
    headers: finalHeaders,
    body: finalBody,
    signal,
  });

  const contentType = res.headers.get('content-type') || '';
  const isJson = contentType.includes('application/json');

  let data = null;
  if (isJson) {
    try {
      data = await res.json();
    } catch {
      data = null;
    }
  } else {
    try {
      const txt = await res.text();
      data = txt ? { detail: txt } : null;
    } catch {
      data = null;
    }
  }

  if (!res.ok) {
    const msg =
      (data && (data.detail || data.error || data.message)) ||
      `请求失败 (HTTP ${res.status})`;
    throw new ApiError(typeof msg === 'string' ? msg : JSON.stringify(msg), res.status, data);
  }

  return data;
}
