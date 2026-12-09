const messages: Record<string, string> = {
  UNAUTHENTICATED: '工作台访问配置已失效，请检查服务设置。', FORBIDDEN: '当前工作台没有执行此操作的权限。',
  OPS_WEB_UNAVAILABLE: '工作台访问尚未配置，请检查服务设置后重试。',
  NOT_FOUND: '记录不存在，或当前身份无法访问。', OPS_UNAVAILABLE: '工单服务暂时无法连接，请稍后重试。',
  VERSION_CONFLICT: '工单或结论已更新。请载入最新版本后再提交，你的输入会保留。',
  ALREADY_REVIEWED: '这份报告已被审阅。可以载入最新状态后补充人工结论。',
  BUDGET_EXHAUSTED: '本次分析预算已用尽。需要再次调查时，请显式发起重新分析。',
  ALREADY_RUNNING: '任务正在运行，请查看现有进度。', SESSION_OWNED: '原分析进程尚未退出，请稍后恢复。',
  INVALID_STATE: '当前状态不支持此操作，请刷新后确认。', INVALID_REVISION: '已有更新的分析，请刷新后查看。',
  DATABASE_BUSY: '工单服务繁忙，可以安全重试。', DATABASE_UNAVAILABLE: '暂时无法读取工单数据，请稍后重试。',
  IDEMPOTENCY_CONFLICT: '提交内容已发生变化，请刷新当前记录后再操作。',
  INVALID_REFERENCE: '所选服务或配置已不可用，请刷新后重新选择。',
};
export class OpsApiError extends Error {
  status: number; code: string;
  constructor(status: number, code: string, detail?: string) {
    super(messages[code] || detail || `请求未完成（${status}）`);
    this.status = status; this.code = code;
  }
}

export class OpsClient {
  private token: string;
  private fetcher: typeof fetch;
  private expired?: () => void;
  constructor(token = '', expired?: () => void, fetcher: typeof fetch = fetch) {
    this.token = token; this.expired = expired; this.fetcher = fetcher;
  }
  async get<T>(path: string, signal?: AbortSignal): Promise<T> { return this.request<T>(path, 'GET', undefined, undefined, signal); }
  mutation<T>(path: string, payload: unknown) {
    // Snapshot both body and key. Retrying an uncertain submission is the same operation.
    const body = JSON.stringify(payload), key = crypto.randomUUID();
    return () => this.request<T>(path, 'POST', body, key);
  }
  private async request<T>(path: string, method: string, body?: string, key?: string, signal?: AbortSignal): Promise<T> {
    if (!path.startsWith('/') || path.startsWith('//')) throw new Error('Invalid operations API path');
    const timeout = AbortSignal.timeout(15000);
    const fetcher = this.fetcher;
    let response: Response;
    try {
      response = await fetcher('/api/ops' + path, { method, body,
        headers: { ...(this.token && { Authorization: 'Bearer ' + this.token }), Accept: 'application/json',
          ...(body && { 'Content-Type': 'application/json' }), ...(key && { 'Idempotency-Key': key }) },
        signal: signal ? AbortSignal.any([signal, timeout]) : timeout, cache: 'no-store', redirect: 'error' });
    } catch (error) {
      if (signal?.aborted) throw error;
      throw new OpsApiError(0, 'NETWORK_ERROR', method === 'GET' ? '连接中断，暂时无法获取最新数据。' : '提交结果暂未确认，请保留输入并安全重试。');
    }
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      if (response.status === 401) this.expired?.();
      const code = data?.code || data?.error?.code || (response.status === 401 ? 'UNAUTHENTICATED' : 'REQUEST_ERROR');
      const detail = data?.detail ?? data?.error?.message;
      throw new OpsApiError(response.status, code, typeof detail === 'string' ? detail : response.status === 422 ? '输入格式不正确，请检查必填内容。' : undefined);
    }
    if (data === null) throw new OpsApiError(502, 'INVALID_RESPONSE', '服务没有返回完整结果，请重试。');
    return data as T;
  }
}

export function query(values: Record<string, string | number | undefined>) {
  const params = new URLSearchParams();
  Object.entries(values).forEach(([key, value]) => { if (value !== undefined && value !== '') params.set(key, String(value)); });
  return params.size ? '?' + params.toString() : '';
}

export class WriteIntent {
  private signature = '';
  private send?: () => Promise<unknown>;
  private client?: OpsClient;
  async execute<T>(client: OpsClient, path: string, payload: unknown): Promise<T> {
    const signature = JSON.stringify([path, payload]);
    if (signature !== this.signature || this.client !== client) {
      this.signature = signature;
      this.client = client;
      this.send = client.mutation(path, payload);
    }
    const send = this.send!;
    const result = await send() as T;
    // A confirmed response ends this user action. A later resume of the same task
    // needs a new key, while an uncertain failure must retain the submitted key.
    if (this.send === send) { this.send = undefined; this.client = undefined; this.signature = ''; }
    return result;
  }
}
