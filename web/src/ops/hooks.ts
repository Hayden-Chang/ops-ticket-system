import { useCallback, useEffect, useRef, useState } from 'react';
import { OpsClient, WriteIntent } from './client';
import { message } from '../ui';

export function useOpsQuery<T>(load: (signal: AbortSignal) => Promise<T>, interval = 0) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [updated, setUpdated] = useState<Date>();
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision(value => value + 1), []);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    setLoading(true);
    async function read() {
      try {
        const result = await load(controller.signal);
        if (!controller.signal.aborted) { setData(result); setError(''); setUpdated(new Date()); }
      } catch (cause) {
        if (!controller.signal.aborted) setError(message(cause));
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false);
          if (interval) timer = setTimeout(read, interval);
        }
      }
    }
    void read();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [load, interval, revision]);
  return { data, error, loading, updated, refresh };
}

export function useOpsMutation(client: OpsClient) {
  const intent = useRef(new WriteIntent());
  const pending = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function run<T>(path: string, value: unknown): Promise<T | undefined> {
    if (pending.current) return;
    pending.current = true; setBusy(true); setError('');
    try { return await intent.current.execute<T>(client, path, value); }
    catch (cause) { setError(message(cause)); throw cause; }
    finally { pending.current = false; setBusy(false); }
  }
  return { run, busy, error, clearError: () => setError('') };
}
