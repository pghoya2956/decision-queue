// `orca plugin check` runs the worker on a fresh host and draws the panel.
// empty: the first screen with no queue project. demo: the demo queue in examples/demo (built by examples/make_demo.py),
// read through this repo's queue tool (read only). demo-ko: the same queue with the Language setting on Korean.
import { defineCheck } from 'orca/testing'

const at = (rel: string) => decodeURIComponent(new URL(rel, import.meta.url).pathname).replace(/\/$/, '')
const DEMO = at('../examples/demo/')
const TOOL = at('../skills/decision-queue/scripts/queue.py')
const status = { 'statusBar.update': { ok: true }, 'notifications.show': { delivered: true } }
const demo = (language: string) => ({
  settings: { tool: TOOL, uv: '', extraRoots: '', language },
  results: {
    'workspace.list': {
      workspaces: [{ id: 'w', kind: 'worktree', name: 'demo', projectId: 'p', project: 'demo', path: DEMO, branch: 'main', hostId: 'local' }],
      truncated: false
    },
    'workspace.readContext': { workspaceId: 'w', branch: 'main', displayName: 'demo', terminals: [] },
    ...status
  }
})

export default defineCheck({
  empty: { results: { 'workspace.list': { workspaces: [], truncated: false }, ...status } },
  demo: demo(''),
  'demo-ko': demo('ko')
})
