export interface OpsRoute {
  id?: string;
  section: 'incidents' | 'inject';
  title: string;
  hash: string;
}

export function resolveOpsRoute(hash: string): OpsRoute {
  const match = /^#\/ops(?:\/([A-Za-z0-9_:-]+))?\/?(?:\?.*)?$/.exec(hash);
  const id = match?.[1];
  if (id === 'inject') return { id, section: 'inject', title: '工单注入', hash: '#/ops/inject' };
  if (id) return { id, section: 'incidents', title: '工单详情', hash: '#/ops/' + id };
  return { section: 'incidents', title: '工单列表', hash: '#/ops' };
}
