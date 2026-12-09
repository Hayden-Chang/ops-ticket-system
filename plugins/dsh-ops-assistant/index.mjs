// Cordis plugin. Harness owns context construction, model calls, tool execution,
// event persistence and session write ownership. This module does not run a loop.
import {createServer} from 'node:http';
import {readFile, writeFile} from 'node:fs/promises';
import {timingSafeEqual} from 'node:crypto';

export const inject = ['tools', 'sessionPersistence'];
const here = new URL('.', import.meta.url);
const equal = (a, b) => a.length === b.length && timingSafeEqual(Buffer.from(a), Buffer.from(b));

export async function apply(ctx) {
  const binding = JSON.parse(await readFile(process.env.OPS_BINDING_FILE, 'utf8'));
  const schemas = JSON.parse(await readFile(new URL('tool-schemas.json', here), 'utf8'));
  const allowed = new Set(binding.tools.concat('load_ops_skill'));
  let agent;
  ctx.on('agent/created', async ({agent: created}) => {
    if (created.session.id !== binding.session_id) throw new Error('Unexpected session');
    agent = created;
    created.ctx.tools.restrict({allow: [...allowed]});
    // Materialize even an empty session before SDK admission can acknowledge it.
    await ctx.sessionPersistence.flush();
  });
  ctx.tools.guard(exec => allowed.has(exec.name) ? undefined : 'Tool outside operations task scope');
  const output = {schema: {type: 'object'}, render: (_args, value) => [{type: 'text', text: JSON.stringify(value)}]};
  ctx.tools.register({name: 'load_ops_skill', description: 'Read the mandatory workflow for this task before using other tools.',
    parameters: {type: 'object', properties: {}, additionalProperties: false}, output,
    async execute() {
      const instructions = await readFile(new URL(`skills/${binding.kind}/SKILL.md`, here), 'utf8');
      return {skill: binding.kind, version: Number(instructions.match(/^version: (\d+)$/m)?.[1] ?? 1), instructions};
    }});
  for (const name of binding.tools) {
    ctx.tools.register({name, description: schemas[name].description, parameters: schemas[name].parameters, output,
      async execute(args, exec) {
        const response = await fetch(`${binding.api_url}/internal/ops/tasks/${binding.task_id}/tools/${name}`, {
          method: 'POST', headers: {'Content-Type': 'application/json', Authorization: `Bearer ${process.env.OPS_WORKER_TOKEN}`},
          signal: AbortSignal.any([exec.signal, AbortSignal.timeout(10000)]),
          body: JSON.stringify({worker_id: binding.worker_id, run_epoch: binding.run_epoch, call_id: exec.callId, arguments: args}),
        });
        const value = await response.json();
        // A structured tool error lets the agent correct invalid evidence; credentials never enter context.
        if (!response.ok) return {error: value.error ?? value.detail ?? value, status: response.status};
        if ((name === 'submit_analysis_report' && value.report_id) || (name === 'submit_routing_proposal' && value.proposal_id)) {
          exec.concludeTurn();
        }
        return value;
      }});
  }

  // Authenticated, loopback-only host bridge. It is not exposed as a model tool.
  // Async bounded persistence reads also backfill missed progress after a restart.
  const server = createServer(async (req, res) => {
    try {
      if (!equal(req.headers.authorization ?? '', `Bearer ${binding.control_token}`)) {
        res.writeHead(401).end(); return;
      }
      const url = new URL(req.url, 'http://localhost');
      let value;
      if (req.method === 'GET' && url.pathname === '/history') {
        await ctx.sessionPersistence.flush();
        const stat = await ctx.sessionPersistence.stat(binding.session_id);
        let events = [];
        if (stat) {
          const offset = Number(url.searchParams.get('offset') ?? 0);
          if (!Number.isSafeInteger(offset) || offset < 0) throw new Error('Invalid cursor');
          const handle = await ctx.sessionPersistence.open(binding.session_id, 'read');
          try { events = (await handle.read(offset, 100)).events; } finally { await handle.close(); }
        }
        value = {exists: Boolean(stat), events, status: agent?.status ?? null,
          pending: agent ? agent.inbox.nextTurn.length + agent.inbox.nextStep.length : 0};
      } else if (req.method === 'POST' && url.pathname === '/wake-pending') {
        if (!agent || agent.status !== 'idle') throw new Error('Agent not idle');
        const pending = [...agent.inbox.nextTurn, ...agent.inbox.nextStep];
        if (pending.length !== 1) throw new Error('Expected exactly one pending admission');
        // Re-deliver the same identified input, not a new business request. If the
        // process dies between remove/send, durable history permits explicit continuation.
        agent.inbox.remove(pending[0].id);
        agent.followup(pending[0]);
        await ctx.sessionPersistence.flush();
        value = {message_id: pending[0].id};
      } else if (req.method === 'POST' && url.pathname === '/cancel') {
        if (agent) { agent.cancel(); await agent.whenIdle(); }
        await ctx.sessionPersistence.flush();
        value = {cancelled: true};
      } else { res.writeHead(404).end(); return; }
      res.writeHead(200, {'Content-Type': 'application/json'}).end(JSON.stringify(value));
    } catch (error) {
      res.writeHead(409, {'Content-Type': 'application/json'}).end(JSON.stringify({error: String(error.message)}));
    }
  });
  await new Promise((resolve, reject) => { server.once('error', reject); server.listen(0, '127.0.0.1', resolve); });
  await writeFile(binding.ready_file, JSON.stringify({port: server.address().port}), {mode: 0o600});
  ctx.on('dispose', () => { server.closeAllConnections(); server.close(); });
}
