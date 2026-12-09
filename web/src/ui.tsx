import { AlertCircle, ArrowLeft, ArrowRight, Inbox, LoaderCircle, X } from 'lucide-react';
import { useEffect, useId, useRef, useState, type ReactNode } from 'react';

export function dateTime(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '—' : new Intl.DateTimeFormat('zh-CN', {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
  }).format(date);
}
export function useResource<T>(load: () => Promise<T>, interval?: number) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [version, setVersion] = useState(0);
  useEffect(() => {
    let active = true;
    let pending = false;
    setLoading(true);
    async function refresh() {
      if (pending) return;
      pending = true;
      try {
        const value = await load();
        if (active) {
          setData(value);
          setError('');
        }
      } catch (cause) {
        if (active) setError(message(cause));
      } finally {
        pending = false;
        if (active) setLoading(false);
      }
    }
    void refresh();
    const timer = interval ? window.setInterval(refresh, interval) : undefined;
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [load, interval, version]);
  return { data, error, loading, refresh: () => setVersion(count => count + 1) };
}

export function CursorNavigation({ label, page, after, loading, previous, next }: {
  label: string; page: number; after?: string | null; loading: boolean;
  previous: () => void; next: (cursor: string) => void;
}) {
  if (page === 1 && !after) return null;
  return <nav className="pagination list-pagination" aria-label={label}>
    <button type="button" className="icon-button" aria-label="上一页" disabled={page === 1 || loading} onClick={previous}><ArrowLeft size={16} /></button>
    <span>第 {page} 页</span>
    <button type="button" className="icon-button" aria-label="下一页" disabled={!after || loading}
      onClick={() => { if (after) next(after); }}><ArrowRight size={16} /></button>
  </nav>;
}

export function message(error: unknown) {
  if (error instanceof Error && error.message === 'Failed to fetch') return '无法连接到服务，请确认系统已经启动。';
  return error instanceof Error ? error.message : '操作未完成，请重试。';
}

export function ErrorNotice({ error }: { error?: string }) {
  if (!error) return null;
  return <div className="notice danger" role="alert"><AlertCircle size={17} /><span>{error}</span></div>;
}

export function Loading() {
  return <div className="empty loading" role="status"><LoaderCircle size={22} className="spin" /> 加载中…</div>;
}

export function Empty({ title, body, action }: { title: string; body?: string; action?: ReactNode }) {
  return <div className="empty">
    <div className="empty-icon"><Inbox size={24} strokeWidth={1.7} /></div>
    <strong>{title}</strong>{body && <p>{body}</p>}{action}
  </div>;
}

export function PageHeading({ title, description, actions }: { title: string; description: string; actions?: ReactNode }) {
  return <header className="page-heading"><div><h1>{title}</h1><p>{description}</p></div>{actions && <div className="heading-actions">{actions}</div>}</header>;
}

export function Modal({ title, children, onClose, locked }: { title: string; children: ReactNode; onClose: () => void; locked?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => {
    ref.current?.showModal();
  }, []);
  return <dialog ref={ref} aria-labelledby={titleId} onCancel={event => { event.preventDefault(); if (!locked) onClose(); }}>
    <div className="modal-header"><h2 id={titleId}>{title}</h2>
      <button type="button" className="icon-button" aria-label="关闭" disabled={locked} onClick={onClose}><X size={20} /></button>
    </div>
    {children}
  </dialog>;
}

export function ConfirmAction({ title, description, action, confirm, close, danger = true }: {
  title: string; description: string; action: string; confirm: () => Promise<void>; close: () => void; danger?: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function run() {
    setBusy(true);
    setError('');
    try {
      await confirm();
      close();
    } catch (cause) {
      setError(message(cause));
    } finally {
      setBusy(false);
    }
  }
  return <Modal title={title} onClose={close} locked={busy}>
    <div className="editor-body"><p>{description}</p><ErrorNotice error={error} /></div>
    <div className="editor-footer">
      <button type="button" className="button secondary" disabled={busy} onClick={close}>取消</button>
      <button type="button" className={'button ' + (danger ? 'danger' : 'primary')} disabled={busy} onClick={() => void run()}>{busy ? '正在提交…' : action}</button>
    </div>
  </Modal>;
}
