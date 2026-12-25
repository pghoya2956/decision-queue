// Decision queue worker. Among Orca's workspaces it treats those with `.agent/decision-queue.toml` as queue
// projects and tells the panel when a queue log (`.decision-queue/events.jsonl`) changes. It reads cards only
// through the queue tool's `order --json`, and writes submits and questions only through the tool's `submit`
// and `event ask`. It never writes the log itself.
//
// A remote workspace (one from another machine's Orca, hostId other than local) runs the same shell commands on
// the SSH target in the `remoteSsh` setting. Queue folders are not synced between machines, so reads and writes
// both happen on the machine that holds the queue.
//
// Orca copies a plugin's files when it installs it, so the worker cannot find the queue tool from its own place.
// One shell call on the queue's machine looks, in order, at (1) the `tool` setting, (2) the Claude Code and Codex
// plugin caches (~/.claude, ~/.claude-*, ~/.codex or $CODEX_HOME): the newest version of this plugin from this
// repository's marketplace (CACHE_DIR). It never runs a copy inside the queue project: opening a cloned repository
// must not run code that came with it. uv comes from the setting, /opt/homebrew/bin/uv, ~/.local/bin/uv, then PATH.
//
// Values from the panel and from settings are checked before they reach a command line: card ids, option keys and
// hashes by form, with -- before positional values, and the SSH target and ssh executable before ssh starts.
import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import { homedir, hostname } from 'node:os'
import { basename, dirname, join } from 'node:path'
import type { OrcaWorkerApi } from 'orca/worker'
import { STRINGS, type Lang, type Strings } from './i18n.ts'
import type { Card, Flow, NeedsPerson, QueueSummary, QueueView, Row } from './protocol'

const TICK_MS = 2000
const ROOTS_EVERY_MS = 30000
/** Settings that make the worker find workspaces again. Read on each refresh; a change triggers a new search */
const PLACE_KEYS = ['tool', 'uv', 'extraRoots', 'remoteSsh', 'remoteUv', 'sshBin']
const HOUR_MS = 3600000
/** SSH target, from the panel or settings: only a ~/.ssh/config host name form (a leading - would become an ssh option) */
const SSH_NAME = /^[A-Za-z0-9_][A-Za-z0-9._@-]*$/
/** Card id: the queue tool's ID_RE */
const CARD_ID = /^[a-z0-9][a-z0-9-]*$/
/** Option key: no leading - and no whitespace */
const OPTION_KEY = /^[^\s-]\S{0,63}$/
/** Option hash: SHA-256 hex */
const HASH = /^[0-9a-f]{64}$/
const LISTEN_FRESH_S = 10
const TOOL_IN_CACHE = 'skills/decision-queue/scripts/queue.py'
/** The only cache folder trusted: this plugin from this repository's marketplace (.claude-plugin/marketplace.json). A
 * plugin of the same name from another marketplace may carry any code; a tool elsewhere goes in the tool setting */
const CACHE_DIR = 'plugins/cache/decision-queue/decision-queue'
const SEP = '\u001e'

type Run = { code: number; stdout: string; stderr: string }
/** One queue project. id is the name shared with the panel (a path locally, `<ssh target>:<path>` remotely). An empty tool means the tool was not found */
type Place = { id: string; path: string; ssh: string; project: string; projectName: string; label: string; tool: string; uv: string }
/** Which project a workspace belongs to (Orca's projectId, or the other machine's repoId) */
type Ws = { id: string; path: string; project: string; projectName: string }
/** Reminder material for one card in front of the person. since: when it came to the front, due: deadline (NaN if none), ms */
type Front = { id: string; title: string; since: number; due: number }
/** front: the cards from the last successful read. known: whether any read succeeded yet */
type Seen = { sig: string; summary: QueueSummary; front: Front[]; known: boolean }

const text = (v: unknown): string => (typeof v === 'string' ? v : '')
const num = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) ? v : 0)
/** Shell single-quote quoting */
export const q = (s: string): string => `'${s.replace(/'/g, `'\\''`)}'`

export function toCard(c: any): Card {
  const ctx = c?.context ?? {}
  const src = c?.source ?? {}
  return {
    id: text(c?.id),
    kind: text(c?.kind),
    risk: text(c?.risk),
    title: text(c?.title),
    whyNow: text(c?.why_now),
    whyPerson: text(c?.why_person),
    who: text(src.who),
    where: text(src.where),
    // context.quote is { text, link } by the card contract; a bare string from older cards also reads
    quote: text(ctx.quote && typeof ctx.quote === 'object' ? ctx.quote.text : ctx.quote),
    checked: (Array.isArray(ctx.checked) ? ctx.checked : [])
      .map((x: any) => ({ fact: text(x?.fact), how: text(x?.how) }))
      .filter((x: { fact: string }) => x.fact),
    unknown: (Array.isArray(ctx.unknown) ? ctx.unknown : []).map((x: any) => text(x?.what)).filter(Boolean),
    options: (Array.isArray(c?.options) ? c.options : []).map((o: any) => ({
      key: text(o?.key),
      label: text(o?.label),
      recommended: o?.recommended === true,
      effect: text(o?.effect),
      why: text(o?.why)
    })),
    hashes: c?.hashes && typeof c.hashes === 'object' ? c.hashes : {},
    thread: (Array.isArray(c?.thread) ? c.thread : []).map((t: any) => ({ from: text(t?.from), text: text(t?.text) }))
  }
}

/**
 * The queue.py to use among plugin cache paths: the highest version under CACHE_DIR. Versions compare number by
 * number (0.101.1 > 0.99.1); folders that are not numeric versions and other marketplaces are skipped
 */
export function newestCached(paths: string[]): string {
  const higher = (a: number[], b: number[]) => {
    for (let i = 0; i < Math.max(a.length, b.length); i++) if ((a[i] ?? 0) !== (b[i] ?? 0)) return (a[i] ?? 0) > (b[i] ?? 0)
    return false
  }
  let best: { key: number[]; path: string } | null = null
  const re = new RegExp(`/${CACHE_DIR}/([^/]+)/skills/decision-queue/scripts/queue\\.py$`)
  for (const path of paths) {
    const m = path.match(re)
    if (!m || !/^\d+(\.\d+)*$/.test(m[1]!)) continue
    const key = m[1]!.split('.').map(Number)
    if (!best || higher(key, best.key)) best = { key, path }
  }
  return best?.path ?? ''
}

/**
 * A script that finds queue projects, queue tool candidates and uv on one machine in one shell call. Output is
 * tab-separated lines: `S <tool setting>`, `C <cached queue.py>`, `U <uv>`, `P <project path>`
 */
export function probeScript(paths: string[], tool: string, uv: string): string {
  const home = (v: string) => `$(x ${q(v)})`
  const dirs = ['"$HOME"/.claude', '"$HOME"/.claude-*', '"$HOME"/.codex', '"${CODEX_HOME:-$HOME/.codex}"']
  const caches = dirs.map((d) => `${d}/${CACHE_DIR}/*/${TOOL_IN_CACHE}`).join(' ')
  return [
    `x() { case "$1" in '~/'*) printf '%s' "$HOME/\${1#'~/'}" ;; *) printf '%s' "$1" ;; esac; }`,
    `t=${home(tool)}; [ -n "$t" ] && [ -f "$t" ] && printf 'S\\t%s\\n' "$t"`,
    `for f in ${caches}; do [ -f "$f" ] && printf 'C\\t%s\\n' "$f"; done`,
    `for u in "${home(uv)}" /opt/homebrew/bin/uv "$HOME/.local/bin/uv" "$(command -v uv 2>/dev/null)"; do [ -n "$u" ] && [ -x "$u" ] && { printf 'U\\t%s\\n' "$u"; break; }; done`,
    ...paths.map(
      (p) =>
        `[ -f ${q(p + '/.agent/decision-queue.toml')} ] && printf 'P\\t%s\\n' ${q(p)}`
    ),
    'true'
  ].join('\n')
}

/** From probeScript output, pick the tool and uv for each project: the setting, else the newest cached tool */
export function readProbe(out: string): { projects: { path: string; tool: string }[]; uv: string } {
  let setting = ''
  let uv = ''
  const cached: string[] = []
  const found: string[] = []
  for (const line of out.split('\n')) {
    const [k, a = ''] = line.split('\t')
    if (k === 'S' && a) setting ||= a
    else if (k === 'C' && a && !cached.includes(a)) cached.push(a)
    else if (k === 'U' && a) uv ||= a
    else if (k === 'P' && a) found.push(a)
  }
  const tool = setting || newestCached(cached)
  return { projects: found.map((path) => ({ path, tool })), uv }
}

/** The path in a workspace id. Reads `<repoId>::<path>`, `<something>:/<path>` and a bare path; anything else is empty */
export function pathOf(id: string): string {
  const sep = id.indexOf('::')
  if (sep >= 0) return id.slice(sep + 2)
  if (id.startsWith('/')) return id
  const i = id.indexOf(':/')
  return i >= 0 ? id.slice(i + 1) : ''
}

/** Project names by project id, from host API `project.list` (`name`) or the CLI's `orca project list --json` (`displayName`) */
export function projectNames(rows: unknown): Map<string, { name: string; kind: string }> {
  const out = new Map<string, { name: string; kind: string }>()
  for (const p of Array.isArray(rows) ? rows : []) {
    const id = text(p?.id)
    const name = text(p?.name) || text(p?.displayName)
    if (id && !out.has(id)) out.set(id, { name, kind: text(p?.kind) })
  }
  return out
}

/**
 * A workspace's project name, in order: the project list's name for its projectId, the row's project, the repository
 * name in a `<provider>:<owner>/<repo>` projectId, then for a folder project (not git) the row's name or the folder's
 * own name. Only as a last resort the folder above the path: a worktree usually sits under its project's folder, but a
 * folder project does not
 */
export function projectName(
  w: { projectId?: string | null; project?: string | null; kind?: string | null; name?: string | null; path: string },
  projects: Map<string, { name: string; kind: string }>
): string {
  const pid = text(w.projectId)
  const known = projects.get(pid)
  if (known?.name) return known.name
  if (text(w.project)) return text(w.project)
  const tail = pid.includes('/') ? pid.slice(pid.lastIndexOf('/') + 1) : ''
  if (tail) return tail
  if (w.kind === 'folder' || known?.kind === 'folder') return text(w.name) || basename(w.path)
  return basename(dirname(w.path))
}

/**
 * Queue names. When two queues share a project name, add the worktree folder name (unless it equals the project
 * name). If they still clash, add the machine (SSH target, or "this machine"), then the path. A queue is unique
 * by machine and path, so names never end up equal
 */
export function labels(ps: { path: string; projectName: string; ssh?: string }[], here = STRINGS.en.thisMachine): string[] {
  const dupes = (xs: string[]) => {
    const n = new Map<string, number>()
    for (const x of xs) n.set(x, (n.get(x) ?? 0) + 1)
    return (x: string) => (n.get(x) ?? 0) > 1
  }
  const name = (p: { projectName: string }, parts: string[]) => (parts.length ? `${p.projectName} (${parts.join(', ')})` : p.projectName)
  const parts = ps.map(() => [] as string[])
  const byProject = dupes(ps.map((p) => p.projectName))
  ps.forEach((p, i) => {
    const dir = basename(p.path)
    if (byProject(p.projectName) && dir !== p.projectName) parts[i]!.push(dir)
  })
  for (const more of [(p: { ssh?: string }) => p.ssh || here, (p: { path: string }) => p.path]) {
    const now = ps.map((p, i) => name(p, parts[i]!))
    const dup = dupes(now)
    ps.forEach((p, i) => {
      if (dup(now[i]!)) parts[i]!.push(more(p))
    })
  }
  return ps.map((p, i) => name(p, parts[i]!))
}

/** Reminder material from a card in order --json. It came to the front when it reopened, else when it was added */
export function toFront(c: any, firstSeen: (id: string) => number): Front {
  const id = text(c?.id)
  const at = [Date.parse(text(c?.reopened?.at)), Date.parse(text(c?.added_at))].filter(Number.isFinite)
  return { id, title: text(c?.title), since: at.length ? Math.max(...at) : firstSeen(id), due: Date.parse(text(c?.due?.at)) }
}

/**
 * Reminders. Picks, once per card, cards in front of the person longer than remindMs and cards past their deadline.
 * rang holds the keys already notified (worker memory). A restart empties it, so a card may ring once more
 */
export function dueReminders(front: Front[], now: number, remindMs: number, rang: Set<string>, root: string): { old: Front[]; late: Front[] } {
  const old: Front[] = []
  const late: Front[] = []
  for (const f of front) {
    // The keys carry when the card came to the front and its deadline: a reopened card or a new deadline rings again
    const o = `old\u0000${root}\u0000${f.id}\u0000${f.since}`
    const l = `late\u0000${root}\u0000${f.id}\u0000${f.due}`
    if (remindMs > 0 && now - f.since >= remindMs && !rang.has(o)) {
      rang.add(o)
      old.push(f)
    }
    if (Number.isFinite(f.due) && now > f.due && !rang.has(l)) {
      rang.add(l)
      late.push(f)
    }
  }
  return { old, late }
}

/** Forget reminders and first-seen times of cards no longer in front. live holds `<queue>\u0000<card id>` of the current front */
export function forget(rang: Set<string>, firstSeen: Map<string, number>, live: Set<string>): void {
  for (const k of [...rang]) {
    const [, root, id] = k.split('\u0000')
    if (!live.has(`${root}\u0000${id}`)) rang.delete(k)
  }
  for (const k of [...firstSeen.keys()]) if (!live.has(k)) firstSeen.delete(k)
}

export function toFlow(f: any): Flow {
  return { in: num(f?.in), reduced: num(f?.reduced), front: num(f?.front), working: num(f?.working), done: num(f?.done) }
}

export function toRows(raw: string): Row[] {
  const rows: Row[] = []
  for (const part of raw.split(SEP)) {
    if (!part.trim()) continue
    let c: any
    try {
      c = JSON.parse(part)
    } catch {
      continue
    }
    if (!c || c.status === 'waiting') continue
    rows.push({ id: text(c.id), title: text(c.title), kind: text(c.kind), status: text(c.status), at: text(c.result?.at) || text(c.added_at) })
  }
  return rows.sort((a, b) => b.at.localeCompare(a.at))
}

export default function activate(orca: OrcaWorkerApi): void {
  const seen = new Map<string, Seen>()
  let places: Place[] = []
  let placesAt = 0
  let sessions: NeedsPerson[] = []
  let localWs: Ws[] = []
  /** Workspace ids marked as another machine's (hostId other than local) */
  let lang: Lang = 'en'
  const S = (): Strings => STRINGS[lang]
  /** Remember the panel's language from a request */
  const hear = (input: unknown) => {
    const l = (input as { lang?: unknown } | undefined)?.lang
    if (l === 'en' || l === 'ko') lang = l
  }
  let remoteIds = new Set<string>()
  let settingsSig = ''
  const rang = new Set<string>()
  const firstSeen = new Map<string, number>()

  const setting = async (key: string): Promise<string> => text(await orca.settings.get(key).catch(() => ''))
  const numSetting = async (key: string, dflt: number): Promise<number> => {
    const v = await orca.settings.get(key).catch(() => undefined)
    return typeof v === 'number' && Number.isFinite(v) ? v : dflt
  }

  /** Run a shell script on this machine (empty ssh) or the SSH target. input is standard input */
  /** A shared ssh connection, with its socket in the person's own ~/.ssh (ssh expands ~). Without ~/.ssh, none */
  const shared = (): string[] =>
    existsSync(join(homedir(), '.ssh')) ? ['-o', 'ControlMaster=auto', '-o', 'ControlPath=~/.ssh/dq-orca-%C', '-o', 'ControlPersist=120'] : []

  async function sh(ssh: string, script: string, input = ''): Promise<Run> {
    // Every SSH target is checked here, whichever way it came in (panel field, settings screen, settings file)
    if (ssh && !SSH_NAME.test(ssh)) return { code: 2, stdout: '', stderr: `refused: remoteSsh is not a host name: ${ssh}` }
    const bin = (await setting('sshBin')).trim() || 'ssh'
    if (ssh && bin !== 'ssh' && !bin.startsWith('/')) return { code: 2, stdout: '', stderr: `refused: sshBin must be an absolute path or ssh: ${bin}` }
    const argv = ssh
      ? [
          bin,
          ['-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', ...shared(), '--', ssh, `bash -c ${q(script)}`]
        ] as const
      : (['/bin/bash', ['-c', script]] as const)
    return new Promise((resolve) => {
      const child = spawn(argv[0], [...argv[1]], { stdio: ['pipe', 'pipe', 'pipe'] })
      let out = ''
      let err = ''
      const timer = setTimeout(() => child.kill('SIGTERM'), 30000)
      child.stdout.on('data', (d) => (out += d))
      child.stderr.on('data', (d) => (err += d))
      child.on('error', (e) => {
        clearTimeout(timer)
        resolve({ code: 127, stdout: out, stderr: String(e) })
      })
      child.on('close', (code) => {
        clearTimeout(timer)
        resolve({ code: code ?? 1, stdout: out, stderr: err })
      })
      child.stdin.end(input)
    })
  }

  async function queue(p: Place, args: string[], input = ''): Promise<Run> {
    if (!p.tool) return { code: 127, stdout: '', stderr: S().noTool }
    // Run from the home folder with --no-config, so uv reads no uv.toml or .python-version from the project
    const cmd = [p.uv || 'uv', 'run', '--no-config', '--no-project', 'python', p.tool, '--project', p.path, ...args].map(q).join(' ')
    return sh(p.ssh, `cd "$HOME" && ${cmd}`, input)
  }

  /** Find queue projects among the workspaces. Each SSH target is asked once */
  async function findPlaces(): Promise<Place[]> {
    const listed = await orca.host.call('workspace.list', { includeStatus: true }).catch(
      () => ({ workspaces: [] }) as unknown as { workspaces: { id: string; kind?: string; name: string; path: string; hostId: string | null; projectId?: string | null; project?: string | null; status?: { state: string } }[] }
    )
    remoteIds = new Set(listed.workspaces.filter((w) => w.hostId && w.hostId !== 'local').map((w) => w.id))
    // project.list (host API 1.7, as includeStatus) names folder projects that workspace.list leaves without a project
    const projects = projectNames(
      (await orca.host.call('project.list').catch(() => null) as { projects?: unknown } | null)?.projects
    )
    localWs = listed.workspaces
      .filter((w) => !w.hostId || w.hostId === 'local')
      .map((w) => ({ id: w.id, path: w.path, project: w.projectId ?? '', projectName: projectName(w, projects) }))
    const wsOf = new Map<string, Ws>()
    for (const x of localWs) wsOf.set(`\u0000${x.path}`, x)
    sessions = listed.workspaces
      .filter((w) => w.status?.state === 'permission')
      .map((w) => ({ name: w.name, path: w.path, state: w.status?.state ?? '' }))
    const remote = (await setting('remoteSsh')).trim()
    const byHost = new Map<string, Set<string>>()
    const add = (ssh: string, path: string) => byHost.set(ssh, (byHost.get(ssh) ?? new Set()).add(path))
    for (const w of listed.workspaces) {
      const local = !w.hostId || w.hostId === 'local'
      if (local) add('', w.path)
      else if (remote) add(remote, w.path)
    }
    for (const line of (await setting('extraRoots')).split('\n')) {
      const r = line.trim()
      if (r) add('', r)
    }
    const found: Place[] = []
    // This Orca may not pass another machine's attached workspaces to plugins, so ask that machine's Orca directly.
    // Skip it when that machine is this one (same hostname)
    if (remote) {
      // The same ssh call reads that machine's project list after a separator line, for folder project names
      const r = await sh(
        remote,
        `hostname; export PATH=$PATH:/usr/local/bin:/opt/homebrew/bin; orca worktree list --json 2>/dev/null; printf '\\n${SEP}\\n'; orca project list --json 2>/dev/null; true`
      )
      const cut = r.stdout.indexOf('\n')
      const host = r.stdout.slice(0, cut).trim()
      if (host && host !== hostname()) {
        const [wt = '', pl = ''] = r.stdout.slice(cut + 1).split(SEP)
        const parse = (s: string): any => {
          try {
            return JSON.parse(s)
          } catch {
            return null
          }
        }
        const rows: any[] = parse(wt)?.result?.worktrees ?? []
        const theirs = projectNames(parse(pl)?.result?.projects)
        for (const x of Array.isArray(rows) ? rows : []) {
          const path = text(x?.path)
          if (!path) continue
          add(remote, path)
          wsOf.set(`${remote}\u0000${path}`, {
            id: text(x?.id),
            path,
            project: text(x?.repoId),
            // The CLI row's displayName is the worktree's name; it names the project only for a folder project
            projectName: projectName({ projectId: text(x?.projectId), name: text(x?.displayName), path }, theirs)
          })
        }
      } else byHost.delete(remote)
    }
    const tool = (await setting('tool')).trim()
    for (const [ssh, paths] of byHost) {
      const r = await sh(ssh, probeScript([...paths], tool, (await setting(ssh ? 'remoteUv' : 'uv')).trim()))
      const got = readProbe(r.stdout)
      for (const { path, tool: t } of got.projects) {
        const ws = wsOf.get(`${ssh}\u0000${path}`)
        const projectName = ws?.projectName ?? basename(dirname(path))
        found.push({ id: ssh ? `${ssh}:${path}` : path, path, ssh, project: ws?.project ?? '', projectName, label: projectName, tool: t, uv: got.uv })
      }
    }
    found.sort((a, b) => a.id.localeCompare(b.id))
    const named = labels(found, S().thisMachine)
    return found.map((p, i) => ({ ...p, label: named[i]! }))
  }

  /** Read each log's size and time and the listening marker's age (seconds), once per target */
  async function signatures(ps: Place[]): Promise<Map<string, { sig: string; listening: boolean; hasLog: boolean }>> {
    const out = new Map<string, { sig: string; listening: boolean; hasLog: boolean }>()
    const byHost = new Map<string, Place[]>()
    for (const p of ps) byHost.set(p.ssh, [...(byHost.get(p.ssh) ?? []), p])
    for (const [ssh, group] of byHost) {
      const script =
        'now=$(date +%s); ' +
        group
          .map((p) => {
            const d = `${p.path}/.decision-queue`
            return `f=${q(d + '/events.jsonl')}; if [ -f "$f" ]; then e="$(wc -c < "$f" | tr -d ' '):$(date -r "$f" +%s)"; else e=none; fi; l=$(date -r ${q(d + '/listening')} +%s 2>/dev/null || echo 0); printf '%s\\t%s\\t%s\\n' ${q(p.id)} "$e" $((now-l))`
          })
          .join('; ')
      const r = await sh(ssh, script)
      for (const line of r.stdout.split('\n')) {
        const [id, e, age] = line.split('\t')
        if (!id || e === undefined || age === undefined) continue
        const listening = Number(age) >= 0 && Number(age) < LISTEN_FRESH_S
        out.set(id, { sig: `${e}:${listening}`, listening, hasLog: e !== 'none' })
      }
    }
    return out
  }

  // Cards not in front of the person come from the copies the tool writes (cards/<id>.json). Read only
  async function others(p: Place): Promise<Row[]> {
    // Links are skipped (the folder and each copy): one could point at any JSON file on the machine
    const d = q(p.path + '/.decision-queue/cards')
    const r = await sh(p.ssh, `[ -L ${d} ] || for f in ${d}/*.json; do [ -f "$f" ] && [ ! -L "$f" ] && cat "$f" && printf '${SEP}'; done; true`)
    return toRows(r.stdout)
  }

  const placeOf = (id: string): Place | undefined => places.find((p) => p.id === id)

  async function read(p: Place, listening?: boolean): Promise<{ view: QueueView; front: Front[] }> {
    const ear = listening ?? (await signatures([p])).get(p.id)?.listening ?? false
    const empty = (error: string, missingTool = false) => ({
      view: { root: p.id, flow: toFlow({}), cards: [], others: [], listening: ear, error, ...(missingTool ? { missingTool } : {}) },
      front: []
    })
    if (!p.tool) return empty('', true)
    const r = await queue(p, ['order', '--json'])
    if (r.code !== 0) return empty(S().orderFailed(r.code, r.stderr.trim().slice(0, 300)))
    try {
      const j = JSON.parse(r.stdout)
      const raw: any[] = Array.isArray(j.front) ? j.front : []
      const seenAt = (id: string) => {
        const k = `${p.id}\u0000${id}`
        if (!firstSeen.has(k)) firstSeen.set(k, Date.now())
        return firstSeen.get(k)!
      }
      return {
        view: { root: p.id, flow: toFlow(j.flow), cards: raw.map(toCard), others: await others(p), listening: ear, error: '' },
        front: raw.map((c) => toFront(c, seenAt))
      }
    } catch (e) {
      return empty(S().orderUnreadable(String(e).slice(0, 200)))
    }
  }
  const view = async (p: Place, listening?: boolean): Promise<QueueView> => (await read(p, listening)).view

  async function paintStatus(): Promise<void> {
    const total = [...seen.values()].reduce((n, s) => n + s.summary.front, 0)
    const names = [...seen.values()].map((s) => `${s.summary.name} ${s.summary.front}`).join(', ')
    await orca.host
      .call('statusBar.update', {
        id: 'count',
        text: S().statusText(total),
        tone: total > 0 ? 'warning' : 'neutral',
        tooltip: S().statusTip(names)
      })
      .catch(() => undefined)
  }

  // One refresh at a time. While one runs, wait for it instead of starting another (so the panel's first request does not get an empty list)
  let running: Promise<void> | null = null
  function tick(): Promise<void> {
    running ??= refresh().finally(() => {
      running = null
    })
    return running
  }
  async function refresh(): Promise<void> {
    try {
      // settings.onDidChange clears placesAt, but even without that notice a changed value triggers a new search
      const all = ((await orca.settings.get().catch(() => ({}))) ?? {}) as Record<string, unknown>
      const sig = JSON.stringify(PLACE_KEYS.map((k) => all[k] ?? ''))
      if (sig !== settingsSig || !placesAt || Date.now() - placesAt > ROOTS_EVERY_MS) {
        settingsSig = sig
        places = await findPlaces()
        placesAt = Date.now()
      }
      for (const id of [...seen.keys()]) if (!placeOf(id)) seen.delete(id)
      const sigs = await signatures(places)
      for (const p of places) {
        const s = sigs.get(p.id)
        if (!s) continue
        const before = seen.get(p.id)
        if (before && before.sig === s.sig) continue
        const { view: v, front: got } = await read(p, s.listening)
        // A failed read (no tool, order failed, bad JSON) does not mean zero cards. Keep the last good value so the
        // reminders are not forgotten and recovery does not announce the cards as new
        const ok = v.error === '' && !v.missingTool
        const front = ok ? got : (before?.front ?? [])
        const summary: QueueSummary = {
          root: p.id,
          name: p.label,
          project: p.project,
          front: v.flow.front,
          working: v.flow.working,
          done: v.flow.done,
          listening: v.listening,
          error: v.error,
          hasLog: s.hasLog,
          ...(v.missingTool ? { missingTool: true } : {})
        }
        seen.set(p.id, { sig: s.sig, summary, front, known: ok || (before?.known ?? false) })
        orca.panels.post('dq.changed', { root: p.id })
        if (ok && before?.known && front.length > before.front.length) {
          await orca.host
            .call('notifications.show', { title: S().appName, body: S().grew(summary.name, summary.front) })
            .catch(() => undefined)
        }
      }
      // Names (with their disambiguation) can change when the list is searched again
      for (const p of places) {
        const s = seen.get(p.id)
        if (s) s.summary.name = p.label
      }
      await remind()
      await paintStatus()
    } catch (e) {
      orca.log(`refresh failed: ${String(e)}`)
    }
  }

  /** Notify cards long in front of the person and cards past their deadline, one notice per queue (once per card) */
  async function remind(): Promise<void> {
    const remindMs = (await numSetting('remindHours', 4)) * HOUR_MS
    const now = Date.now()
    forget(rang, firstSeen, new Set([...seen.values()].flatMap((s) => s.front.map((f) => `${s.summary.root}\u0000${f.id}`))))
    for (const s of seen.values()) {
      const { old, late } = dueReminders(s.front, now, remindMs, rang, s.summary.root)
      const say = (fs: Front[], what: string) => S().remindLine(s.summary.name, fs[0]!.title || fs[0]!.id, fs.length - 1, what)
      const lines = [
        ...(old.length ? [say(old, S().remindOld(Math.round((remindMs / HOUR_MS) * 10) / 10))] : []),
        ...(late.length ? [say(late, S().remindLate)] : [])
      ]
      if (lines.length) {
        await orca.host.call('notifications.show', { title: S().appName, body: lines.join('\n') }).catch(() => undefined)
      }
    }
  }

  /**
   * The entry when the id is this machine's workspace. Locality comes only from the ids in the local list: two
   * machines can use the same path (a synced folder), so an equal path does not make it local. This machine's Orca
   * CLI also names local worktrees `<repoId>::<path>`, so that form counts as local only when repoId is a local
   * project id and the path matches. Another machine's workspace ids look like `<its repoId>::<path>`
   */
  function localOf(id: string): Ws | undefined {
    const sep = id.indexOf('::')
    return localWs.find((x) => x.id === id || (sep > 0 && x.project === id.slice(0, sep) && x.path === id.slice(sep + 2)))
  }

  async function projectOf(focus: string): Promise<string> {
    if (!focus) return ''
    const sep = focus.indexOf('::')
    const local = () => localOf(focus)?.project
    let hit = local()
    // A local workspace missing from the list (just created): read the list once more
    if (hit === undefined && sep < 0) {
      placesAt = 0
      await tick()
      hit = local()
    }
    if (hit) return hit
    return sep > 0 ? focus.slice(0, sep) : ''
  }

  /**
   * The queue for the workspace in view. Both the panel's id and the id the worker reads itself are candidates.
   * Matching is by path, not project id, so another machine's id form still matches when the path is the same
   */
  function rootOf(id: string): { root: string; remote: boolean } {
    // A `::` id missing from the local list is another machine's (localOf); an id without `::` is this machine's
    const local = localOf(id)
    const path = local?.path ?? pathOf(id)
    const remote = !local && (remoteIds.has(id) || id.includes('::'))
    const hit = places.find((p) => p.path === path && (p.ssh !== '') === remote)
    return { root: hit?.id ?? '', remote }
  }

  const idInView = async () => text((await orca.host.call('workspace.readContext', undefined).catch(() => null))?.workspaceId)
  orca.panels.handle('dq.focus', async () => ({ id: await idInView() }))
  // The event also fires when terminals open, close or are renamed: tell the panel only when the workspace changes
  let told = ''
  const focusSub = orca.events.on('workspace.changed', async ({ context }) => {
    const id = text(context?.workspaceId) || (await idInView())
    if (id && id === told) return
    told = id
    orca.panels.post('dq.focus', {})
  })
  stops.push(() => focusSub.dispose())

  orca.panels.handle('dq.list', async (input) => {
    hear(input)
    await tick()
    const fromPanel = text((input as { focus?: string } | undefined)?.focus)
    const ids = [...new Set([fromPanel, await idInView()].filter(Boolean))]
    let focusProject = ''
    let focusRoot = ''
    let focusRemote = false
    for (const id of ids) {
      focusProject ||= await projectOf(id)
      const r = rootOf(id)
      focusRemote ||= r.remote
      focusRoot ||= r.root
    }
    return {
      queues: [...seen.values()].map((s) => s.summary),
      sessions,
      focusProject,
      focusRoot,
      focusSeen: ids.join(', '),
      focusRemote,
      remoteSsh: (await setting('remoteSsh')).trim(),
      language: (await setting('language')).trim()
    }
  })

  orca.panels.handle('dq.setSsh', async (input) => {
    hear(input)
    const v = text(input.ssh).trim()
    if (!SSH_NAME.test(v)) return { ok: false, message: S().sshBad(v) }
    await orca.settings.set('remoteSsh', v)
    if (running) await running
    placesAt = 0
    await tick()
    const n = places.filter((p) => p.ssh === v).length
    return { ok: true, message: S().sshSaved(v, n) }
  })

  orca.panels.handle('dq.diag', async () => {
    const listed = await orca.host.call('workspace.list', { includeStatus: true }).catch((e) => ({ workspaces: [], error: String(e) }) as any)
    const remoteSsh = (await setting('remoteSsh')).trim()
    const probe = remoteSsh ? await sh(remoteSsh, 'hostname') : { code: 0, stdout: '(no remote SSH)', stderr: '' }
    return {
      workspaces: (listed.workspaces ?? []).map((w: any) => ({ id: text(w.id), projectId: text(w.projectId), name: text(w.name), path: text(w.path), hostId: w.hostId ?? null })),
      remoteSsh,
      probe: { code: probe.code, stdout: probe.stdout.trim().slice(0, 300), stderr: probe.stderr.trim().slice(0, 500) },
      places: (await findPlaces()).map((p) => `${p.id} tool ${p.tool || 'none'} uv ${p.uv || 'none'}`),
      context: await orca.host.call('workspace.readContext', undefined).catch((e) => String(e))
    }
  })

  orca.panels.handle('dq.view', async (input) => {
    hear(input)
    const { root } = input
    const p = placeOf(root)
    if (!p) return { root, flow: toFlow({}), cards: [], others: [], listening: false, error: S().unknownQueue(root) }
    return view(p)
  })

  orca.panels.handle('dq.submit', async (input) => {
    hear(input)
    const { root, id, choice, hash, note } = input
    const p = placeOf(root)
    if (!p) return { ok: false, message: S().unknownQueue(root) }
    const memo = text(note).trim()
    if (!CARD_ID.test(text(id)) || !OPTION_KEY.test(text(choice)) || !HASH.test(text(hash))) {
      return { ok: false, message: S().submitRefused(`bad card id, option or hash: ${JSON.stringify([id, choice, hash]).slice(0, 200)}`) }
    }
    const r = await queue(p, ['submit', '--hash', hash, '--by', 'orca-panel', ...(memo ? [`--note=${memo}`] : []), '--', id, choice])
    if (r.code !== 0) return { ok: false, message: S().submitRefused((r.stderr || r.stdout).trim().slice(0, 300)) }
    const line = r.stdout.split('\n')[0]?.trim() ?? '?'
    const ear = (await signatures([p])).get(p.id)?.listening ?? false
    void tick()
    return {
      ok: true,
      message: (ear ? S().sent(line) : S().recorded(line)) + (memo ? S().withNote : '')
    }
  })

  orca.panels.handle('dq.ask', async (input) => {
    hear(input)
    const { root, id, text: body, hashes } = input
    const p = placeOf(root)
    if (!p) return { ok: false, message: S().unknownQueue(root) }
    if (!CARD_ID.test(text(id))) return { ok: false, message: S().askRefused(`bad card id: ${JSON.stringify(id).slice(0, 100)}`) }
    const r = await queue(p, ['event', '--', 'ask', id, '/dev/stdin'],
      JSON.stringify({ text: body, by: 'orca-panel', ...(hashes && Object.keys(hashes).length ? { hashes } : {}) }))
    if (r.code !== 0) return { ok: false, message: S().askRefused((r.stderr || r.stdout).trim().slice(0, 300)) }
    void tick()
    return { ok: true, message: S().asked }
  })

  const timer = setInterval(() => void tick(), TICK_MS)
  void tick()
  stops.push(() => clearInterval(timer))
  // When the person changes a setting, the next refresh finds workspaces again
  const sub = orca.settings.onDidChange(() => {
    placesAt = 0
    void tick()
  })
  stops.push(() => sub.dispose())
}

const stops: (() => void)[] = []
export function deactivate(): void {
  for (const f of stops.splice(0)) f()
}
