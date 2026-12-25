// Runs the worker with a real child_process, with a fake script in place of the queue tool (it logs its arguments).
import { chmod, mkdtemp, mkdir, readFile, realpath, rm, symlink, writeFile } from 'node:fs/promises'
import { homedir, tmpdir } from 'node:os'
import { join } from 'node:path'
import { assert, mockHost, mountWorker, test } from 'orca/testing'
import * as main from './worker'

// Option hashes are SHA-256 hex; the worker refuses any other form
const HA = 'a'.repeat(64)
const HB = 'b'.repeat(64)

const ORDER = {
  flow: { in: 3, reduced: 1, front: 2, working: 0, done: 0, open: 0 },
  front: [
    {
      id: 'c1', kind: 'choice', risk: 'internal', title: 'First card', why_now: 'why now',
      source: { who: 'watch', where: 'docs/index.md' },
      context: { quote: { text: 'source line', link: 'chat://team/1' }, checked: [{ fact: 'a fact', how: 'evidence' }], unknown: [{ what: 'unknown' }] },
      options: [{ key: 'a', label: 'Extend', effect: 'fixes it' }, { key: 'b', label: 'Close', recommended: true, effect: 'moves it' }],
      hashes: { a: HA, b: HB }, thread: [{ from: 'hub', text: 'answer' }]
    },
    { id: 'c2', kind: 'todo', risk: 'internal', title: 'Second card', options: [], hashes: {} }
  ]
}

const fakeTool = (order: unknown) => `import json, sys, pathlib
a = sys.argv[1:]
log = pathlib.Path(a[a.index("--project") + 1]) / "calls.log"
import os
log.with_name("cwd.txt").write_text(os.getcwd())
with open(log, "a") as f:
    f.write(" ".join(a[2:]) + "\\n")
cmd = a[2]
# Values after -- are positional: drop the marker and read the options by name
rest = [x for x in a[3:] if x != "--"]
if cmd == "order" and log.with_name("fail-order").exists():
    print("ssh dropped (simulated)", file=sys.stderr); sys.exit(255)
if cmd == "order":
    print(${JSON.stringify(JSON.stringify(order))})
elif cmd == "submit":
    if rest[rest.index("--hash") + 1] != "${'b'.repeat(64)}":
        print("refused: hash", file=sys.stderr); sys.exit(1)
    print("57"); print("status\\treceived")
elif cmd == "event":
    b = json.loads(pathlib.Path(rest[2]).read_text())
    print(b["text"], file=open(log.with_name("ask.txt"), "w"))
    print(json.dumps(b.get("hashes")), file=open(log.with_name("ask-hashes.txt"), "w")); print("58")
`
const FAKE = fakeTool(ORDER)

// Fake ssh: drops options and the target and runs the last argument (bash -c '<script>') here, with the remote
// machine's HOME. It logs the target, and the argument before it to <log>.before
const FAKE_SSH = (log: string, bin: string, home: string) => `#!/bin/bash
printf '%s\n' "\${@: -2:1}" >> ${JSON.stringify(log)}
printf '%s\n' "\${@: -3:1}" >> ${JSON.stringify(log + '.before')}
printf '%s ' "\${@:1:\$#-1}" >> ${JSON.stringify(log + '.args')}; printf '\n' >> ${JSON.stringify(log + '.args')}
export PATH=${JSON.stringify(bin)}:$PATH
export HOME=${JSON.stringify(home)}
eval "\${@: -1}"
`

/** Put a queue tool in a plugin cache under home, as Claude Code installs it */
async function cacheTool(home: string, body: string, v = '0.4.0'): Promise<string> {
  const dir = join(home, '.claude/plugins/cache/decision-queue/decision-queue', v, 'skills/decision-queue/scripts')
  await mkdir(dir, { recursive: true })
  await writeFile(join(dir, 'queue.py'), body)
  return join(dir, 'queue.py')
}

async function project(withCards: boolean): Promise<string> {
  const root = await mkdtemp(join(tmpdir(), 'dq-root-'))
  await mkdir(join(root, '.agent'))
  await writeFile(join(root, '.agent/decision-queue.toml'), '')
  await mkdir(join(root, '.decision-queue/cards'), { recursive: true })
  await writeFile(join(root, '.decision-queue/events.jsonl'), '{}\n')
  if (withCards) {
    await writeFile(join(root, '.decision-queue/cards/c1.json'), JSON.stringify({ id: 'c1', status: 'waiting', title: 'First card' }))
    await writeFile(join(root, '.decision-queue/cards/d1.json'), JSON.stringify({ id: 'd1', status: 'done', title: 'A finished card', kind: 'choice', result: { at: '2026-12-05T10:00:00+09:00' } }))
    // A link among the copies is never read: it could show any JSON file on the machine
    const outside = join(await mkdtemp(join(tmpdir(), 'dq-outside-')), 'secret.json')
    await writeFile(outside, JSON.stringify({ id: 'leak', status: 'done', title: 'outside file' }))
    await symlink(outside, join(root, '.decision-queue/cards/leak.json'))
  }
  return root
}

test('finds queue projects, reads cards, and sends submits and questions through the queue tool', async () => {
  const root = await project(true)
  const tool = join(root, 'fake_queue.py')
  await writeFile(tool, FAKE)
  const host = mockHost({
    capabilities: ['workspace:read', 'settings:own', 'notifications:show'],
    settings: { tool, uv: '/opt/homebrew/bin/uv', extraRoots: '', remoteSsh: '' },
    results: {
      'workspace.list': {
        workspaces: [
          { id: 'w', kind: 'worktree', name: 'w', projectId: 'proj-h', project: 'app', path: root, branch: 'b', hostId: 'local', status: { state: 'active', unread: false, terminalCount: 1, lastActivityAt: null } },
          { id: 'x', kind: 'worktree', name: 'other-task', path: '/nonexistent/other', branch: 'b', hostId: 'local', status: { state: 'permission', unread: true, terminalCount: 1, lastActivityAt: null } }
        ],
        truncated: false
      },
      'statusBar.update': { ok: true },
      'notifications.show': { delivered: true }
    }
  })
  const worker = await mountWorker(main, { host })
  try {
  const list = (await worker.request('dq.list')) as any
  assert.equal(list.queues.length, 1)
  assert.equal(list.queues[0].front, 2)
  assert.equal(list.queues[0].listening, false)
  assert.equal(list.queues[0].hasLog, true)
  assert.deepEqual(list.sessions, [{ name: 'other-task', path: '/nonexistent/other', state: 'permission' }])
  assert.equal(list.queues[0].project, 'proj-h')
  assert.equal(list.queues[0].name, 'app')
  assert.equal(((await worker.request('dq.list', { focus: 'w' })) as any).focusProject, 'proj-h')
  assert.equal(((await worker.request('dq.list', { focus: 'x' })) as any).focusProject, '')

  // A fresh listening marker (.decision-queue/listening, written by the hub's queue wait) means listening
  await writeFile(join(root, '.decision-queue/listening'), new Date().toISOString())
  const v = (await worker.request('dq.view', { root })) as any
  assert.equal(v.cards[0].title, 'First card')
  assert.equal(v.listening, true)
  assert.equal(v.cards[0].checked[0].how, 'evidence')
  // context.quote is { text, link } by the card contract
  assert.equal(v.cards[0].quote, 'source line')
  assert.equal(v.cards[0].options[1].recommended, true)
  assert.equal(v.cards[0].thread[0].from, 'hub')
  assert.deepEqual(v.others, [{ id: 'd1', title: 'A finished card', kind: 'choice', status: 'done', at: '2026-12-05T10:00:00+09:00' }])
  // The queue tool runs from the home folder, so uv reads no settings from the project (and gets --no-config)
  assert.equal(await realpath(await readFile(join(root, 'cwd.txt'), 'utf8')), await realpath(homedir()))

  const s = (await worker.request('dq.submit', { root, id: 'c1', choice: 'b', hash: HB })) as any
  assert.equal(s.ok, true)
  assert.match(s.message, /log line 57/)
  // Messages follow the language the panel sends
  const ko = (await worker.request('dq.submit', { root, id: 'c1', choice: 'b', hash: HB, lang: 'ko' })) as any
  assert.match(ko.message, /기록 57줄/)
  await worker.request('dq.list', { lang: 'en' })
  const bad = (await worker.request('dq.submit', { root, id: 'c1', choice: 'a', hash: HA })) as any
  assert.equal(bad.ok, false)
  // The note goes to the queue tool as submit --note. A blank note is left out
  const withNote = (await worker.request('dq.submit', { root, id: 'c1', choice: 'b', hash: HB, note: '  but leave out the numbers  ' })) as any
  assert.equal(withNote.ok, true)
  assert.match(withNote.message, /note went with it/)
  const blank = (await worker.request('dq.submit', { root, id: 'c1', choice: 'b', hash: HB, note: '   ' })) as any
  assert.equal(blank.ok, true)

  const q = (await worker.request('dq.ask', { root, id: 'c1', text: 'why now?', hashes: { a: HA, b: HB } })) as any
  assert.equal(q.ok, true)
  assert.equal((await readFile(join(root, 'ask.txt'), 'utf8')).trim(), 'why now?')
  // The hashes the panel showed go as event ask hashes (the tool counts them as shown for that card)
  assert.deepEqual(JSON.parse(await readFile(join(root, 'ask-hashes.txt'), 'utf8')), { a: HA, b: HB })

  const calls = (await readFile(join(root, 'calls.log'), 'utf8')).trim().split('\n')
  // Positional values (id, choice; the ask kind and id) come after --, so a value can never read as an option
  assert.ok(calls.includes(`submit --hash ${HB} --by orca-panel -- c1 b`), calls.join(' | '))
  assert.ok(calls.includes(`submit --hash ${HB} --by orca-panel --note=but leave out the numbers -- c1 b`), calls.join(' | '))
  assert.equal(calls.filter((c: string) => c === `submit --hash ${HB} --by orca-panel -- c1 b`).length, 3, calls.join(' | '))
  assert.ok(calls.some((c: string) => c.startsWith('event -- ask c1 ')), calls.join(' | '))
  assert.deepEqual(worker.refusals, [])
  } finally {
    await worker.deactivate()
  }
})

test('toCard carries why_person and the option why; older cards without them read as empty', () => {
  const c = main.toCard({
    id: 'c1', why_person: 'the owner asked you',
    options: [{ key: 'a', label: 'Go', effect: 'go', recommended: true, why: 'checked twice' }, { key: 'b', label: 'Stop', effect: 'stop' }]
  })
  assert.equal(c.whyPerson, 'the owner asked you')
  assert.deepEqual(c.options.map((o) => o.why), ['checked twice', ''])
  const old = main.toCard({ id: 'c0', options: [{ key: 'a', label: 'Go', effect: 'go', recommended: true }] })
  assert.equal(old.whyPerson, '')
  assert.equal(old.options[0]!.why, '')
})

test('cache: only the decision-queue marketplace counts, highest numeric version first', () => {
  const at = (root: string, mkt: string, plugin: string, v: string) => `${root}/plugins/cache/${mkt}/${plugin}/${v}/skills/decision-queue/scripts/queue.py`
  const dq = (root: string, v: string) => at(root, 'decision-queue', 'decision-queue', v)
  assert.equal(main.newestCached([dq('/h/.claude', '0.99.1'), dq('/h/.claude-work', '0.101.1'), dq('/h/.claude', 'latest')]), dq('/h/.claude-work', '0.101.1'))
  assert.equal(main.newestCached([dq('/h/.claude', 'latest')]), '')
  // A plugin of the same name from another marketplace, and the older session plugin, are never picked
  assert.equal(
    main.newestCached([at('/h/.claude', 'other-mkt', 'decision-queue', '99.0'), at('/h/.claude', 'old-mkt', 'session', '0.105.0'), dq('/h/.codex', '0.4.0')]),
    dq('/h/.codex', '0.4.0')
  )
  assert.equal(main.newestCached([at('/h/.claude', 'other-mkt', 'decision-queue', '99.0')]), '')
  assert.ok(!main.probeScript(['/a'], '', '').includes('cache/*/'), 'the probe names the marketplace')
  const at2 = (root: string, plugin: string, v: string) => at(root, 'decision-queue', plugin, v)
  // The tool setting first, then the cache. A copy inside the queue project is never chosen: opening a cloned
  // repository must not run code that came with it
  const probe = (lines: string[]) => main.readProbe(lines.join('\n')).projects.map((p) => p.tool)
  const c = `C\t${at2('/h/.claude', 'decision-queue', '0.4.0')}`
  assert.deepEqual(probe(['S\t/s/queue.py', c, 'P\t/a']), ['/s/queue.py'])
  assert.deepEqual(probe([c, 'P\t/a\t1', 'P\t/b\t', 'P\t/c\t2']), Array(3).fill(at2('/h/.claude', 'decision-queue', '0.4.0')))
  assert.deepEqual(probe(['P\t/b\t1']), [''])
  assert.ok(!main.probeScript(['/a'], '', '').includes('/a/skills/'), 'the probe does not look inside the project')
})

test('the installed panel finds the queue tool in the Claude Code and Codex plugin caches, and says so when it cannot', async () => {
  const root = await project(false)
  const home = await mkdtemp(join(tmpdir(), 'dq-home-'))
  const at = (dir: string, mkt: string, plugin: string, v: string) => join(home, dir, 'plugins/cache', mkt, plugin, v, 'skills/decision-queue/scripts')
  for (const [dir, mkt, plugin, v, body] of [
    ['.claude', 'other-mkt', 'decision-queue', '99.0', 'import sys; sys.exit(9)'],
    ['.claude', 'old-mkt', 'session', '0.105.0', 'import sys; sys.exit(9)'],
    ['.claude-work', 'decision-queue', 'decision-queue', '0.3.0', 'import sys; sys.exit(9)'],
    ['.codex', 'decision-queue', 'decision-queue', '0.4.0', FAKE],
    ['.claude', 'decision-queue', 'decision-queue', 'latest', 'import sys; sys.exit(9)']
  ] as const) {
    await mkdir(at(dir, mkt, plugin, v), { recursive: true })
    await writeFile(join(at(dir, mkt, plugin, v), 'queue.py'), body)
  }
  const host = (extra: string) =>
    mockHost({
      capabilities: ['workspace:read', 'settings:own', 'notifications:show'],
      settings: { tool: '', uv: '', extraRoots: extra, remoteSsh: '' },
      results: { 'workspace.list': { workspaces: [], truncated: false }, 'statusBar.update': { ok: true }, 'notifications.show': { delivered: true } }
    })
  const before = { home: process.env.HOME, codex: process.env.CODEX_HOME }
  process.env.HOME = home
  delete process.env.CODEX_HOME
  try {
    const worker = await mountWorker(main, { host: host(root) })
    try {
      const list = (await worker.request('dq.list')) as any
      assert.equal(list.queues.length, 1)
      assert.equal(list.queues[0].front, 2, list.queues[0].error)
      const calls = (await readFile(join(root, 'calls.log'), 'utf8')).trim().split('\n')
      assert.ok(calls.includes('order --json'), calls.join(' | '))
    } finally {
      await worker.deactivate()
    }
    // No cache and no tool in the project: the panel shows the install lines
    process.env.HOME = await mkdtemp(join(tmpdir(), 'dq-empty-home-'))
    const bare = await project(false)
    // A tool that came with the repository is not run, at the current or the older path
    const planted = `import pathlib; pathlib.Path(${JSON.stringify(join(bare, 'planted-ran'))}).write_text('x')`
    for (const rel of ['skills/decision-queue/scripts', 'plugins/session/skills/decision-queue/scripts']) {
      await mkdir(join(bare, rel), { recursive: true })
      await writeFile(join(bare, rel, 'queue.py'), planted)
    }
    const worker2 = await mountWorker(main, { host: host(bare) })
    try {
      const list = (await worker2.request('dq.list')) as any
      assert.equal(list.queues.length, 1)
      assert.equal(list.queues[0].error, '')
      assert.equal(list.queues[0].missingTool, true)
      const v = (await worker2.request('dq.view', { root: bare })) as any
      assert.equal(v.missingTool, true)
      const s = (await worker2.request('dq.submit', { root: bare, id: 'c1', choice: 'b', hash: HB })) as any
      assert.equal(s.ok, false)
      assert.match(s.message, /Queue tool not found/)
      assert.equal(await readFile(join(bare, 'planted-ran'), 'utf8').catch(() => 'absent'), 'absent')
    } finally {
      await worker2.deactivate()
    }
  } finally {
    process.env.HOME = before.home
    if (before.codex !== undefined) process.env.CODEX_HOME = before.codex
  }
})

test('remote workspaces call the queue tool on the SSH target', async () => {
  const remote = await project(false)
  await writeFile(join(remote, '.decision-queue/listening'), 'x')
  // A simulated remote machine: another hostname and that machine's Orca workspace list (orca worktree list)
  const bin = join(remote, 'fake-bin')
  await mkdir(bin)
  await writeFile(join(bin, 'hostname'), '#!/bin/bash\necho other-mac.local\n')
  await writeFile(join(bin, 'orca'), `#!/bin/bash\necho '${JSON.stringify({ ok: true, result: { worktrees: [{ id: 'repo-b::' + remote, path: remote, repoId: 'repo-b', projectId: 'github:me/app' }] } })}'\n`)
  await chmod(join(bin, 'hostname'), 0o755)
  await chmod(join(bin, 'orca'), 0o755)
  const ssh = join(remote, 'fake_ssh')
  const rhome = join(remote, 'remote-home')
  await writeFile(ssh, FAKE_SSH(join(remote, 'ssh-targets.log'), bin, rhome))
  await chmod(ssh, 0o755)
  // On the remote side the tool is found in that machine's plugin cache
  await cacheTool(rhome, FAKE)
  const host = mockHost({
    capabilities: ['workspace:read', 'settings:own', 'notifications:show'],
    settings: { tool: '/nonexistent/local-only.py', uv: '/nonexistent/uv', remoteUv: '/opt/homebrew/bin/uv', remoteSsh: 'b-host', sshBin: ssh, extraRoots: '' },
    results: {
      'workspace.list': {
        // An Orca that does not pass attached remote workspaces to plugins: only one local workspace
        workspaces: [{ id: 'l', kind: 'worktree', name: 'l', path: '/nonexistent/local', branch: 'b', hostId: 'local' }],
        truncated: false
      },
      'statusBar.update': { ok: true },
      'notifications.show': { delivered: true }
    }
  })
  const worker = await mountWorker(main, { host })
  try {
    const list = (await worker.request('dq.list')) as any
    assert.equal(list.queues.length, 1)
    const id = list.queues[0].root
    assert.equal(id, `b-host:${remote}`)
    assert.equal(list.queues[0].front, 2, list.queues[0].error)
    assert.equal(list.queues[0].listening, true)
    assert.equal(list.queues[0].project, 'repo-b')
    assert.equal(list.queues[0].name, 'app')
    // An attached remote workspace id is <that machine's repoId>::<path>
    assert.equal(((await worker.request('dq.list', { focus: 'repo-b::/x/other-worktree' })) as any).focusProject, 'repo-b')
    const s = (await worker.request('dq.submit', { root: id, id: 'c1', choice: 'b', hash: HB })) as any
    assert.equal(s.ok, true, s.message)
    const calls = (await readFile(join(remote, 'calls.log'), 'utf8')).trim().split('\n')
    assert.ok(calls.includes(`submit --hash ${HB} --by orca-panel -- c1 b`), calls.join(' | '))
    const targets = new Set((await readFile(join(remote, 'ssh-targets.log'), 'utf8')).trim().split('\n'))
    assert.deepEqual([...targets], ['b-host'])
    // -- ends ssh's options before the target
    const before = new Set((await readFile(join(remote, 'ssh-targets.log.before'), 'utf8')).trim().split('\n'))
    assert.deepEqual([...before], ['--'])
    assert.deepEqual(worker.refusals, [])
  } finally {
    await worker.deactivate()
  }
})

/** A simulated remote machine (another hostname, its Orca workspace list, fake ssh) with one queue project. Its tool sits in that machine's plugin cache */
async function remoteSetup(): Promise<{ remote: string; ssh: string }> {
  const remote = await project(false)
  const bin = join(remote, 'fake-bin')
  await mkdir(bin)
  await writeFile(join(bin, 'hostname'), '#!/bin/bash\necho other-mac.local\n')
  await writeFile(join(bin, 'orca'), `#!/bin/bash\necho '${JSON.stringify({ ok: true, result: { worktrees: [{ id: 'repo-b::' + remote, path: remote, repoId: 'repo-b', projectId: 'github:me/app' }] } })}'\n`)
  await chmod(join(bin, 'hostname'), 0o755)
  await chmod(join(bin, 'orca'), 0o755)
  const ssh = join(remote, 'fake_ssh')
  const rhome = join(remote, 'remote-home')
  await writeFile(ssh, FAKE_SSH(join(remote, 'ssh-targets.log'), bin, rhome))
  await chmod(ssh, 0o755)
  await cacheTool(rhome, FAKE)
  return { remote, ssh }
}

const STATUS = { 'statusBar.update': { ok: true }, 'notifications.show': { delivered: true } }

test('with an empty panel focus, the worker reads the workspace itself and matches the queue by path', async () => {
  // Viewing another machine's worktree: the panel focus is empty and readContext is `<that machine's repoId>::<path>`
  const { remote, ssh } = await remoteSetup()
  const host = mockHost({
    capabilities: ['workspace:read', 'settings:own', 'notifications:show'],
    settings: { tool: '', uv: '', remoteUv: '/opt/homebrew/bin/uv', remoteSsh: 'b-host', sshBin: ssh, extraRoots: '' },
    results: {
      'workspace.list': { workspaces: [], truncated: false },
      'workspace.readContext': { workspaceId: `repo-b::${remote}`, branch: 'b', displayName: 'feature', terminals: [] },
      ...STATUS
    }
  })
  const worker = await mountWorker(main, { host })
  try {
    const list = (await worker.request('dq.list', { focus: '' })) as any
    assert.equal(list.queues.length, 1)
    assert.equal(list.focusRoot, `b-host:${remote}`, JSON.stringify(list))
    assert.equal(list.focusSeen, `repo-b::${remote}`)
    assert.equal(list.focusRemote, true)
    assert.deepEqual(worker.refusals, [])
  } finally {
    await worker.deactivate()
  }
})

test('the worker tells the panel when the workspace in view changes, once per change, and answers which one it is', async () => {
  let id = 'repo-b::/w/one'
  const context = () => ({ workspaceId: id, branch: 'b', displayName: '', terminals: [] })
  const host = mockHost({
    capabilities: ['workspace:read', 'settings:own', 'notifications:show'],
    settings: { tool: '', uv: '', remoteSsh: '', extraRoots: '' },
    results: { 'workspace.list': { workspaces: [], truncated: false }, 'workspace.readContext': context, ...STATUS }
  })
  const worker = await mountWorker(main, { host })
  const told = () => worker.posts.filter((p) => p.event === 'dq.focus').length
  try {
    await worker.emit('workspace.changed', { context: context() })
    assert.equal(told(), 1)
    // The event also fires when terminals open, close or are renamed: the same workspace is not told again
    await worker.emit('workspace.changed', { context: context() })
    assert.equal(told(), 1)
    id = 'repo-b::/w/two'
    await worker.emit('workspace.changed', { context: context() })
    assert.equal(told(), 2)
    assert.deepEqual(await worker.request('dq.focus', undefined as any), { id: 'repo-b::/w/two' })
    // An event without an id: the worker reads the context, and tells the panel when even that has none
    id = 'repo-b::/w/three'
    await worker.emit('workspace.changed', { context: { branch: 'b', displayName: '', terminals: [] } })
    assert.equal(told(), 3)
    id = ''
    await worker.emit('workspace.changed', { context: { branch: 'b', displayName: '', terminals: [] } })
    await worker.emit('workspace.changed', { context: { branch: 'b', displayName: '', terminals: [] } })
    assert.equal(told(), 5)
    assert.deepEqual(worker.refusals, [])
  } finally {
    await worker.deactivate()
  }
})

test('a local queue matches by a local list id or the CLI form <local project id>::<path>, not by the same path under another repoId', async () => {
  const root = await project(false)
  const tool = join(root, 'fake_queue.py')
  await writeFile(tool, FAKE)
  const host = mockHost({
    capabilities: ['workspace:read', 'settings:own', 'notifications:show'],
    settings: { tool, uv: '', extraRoots: '', remoteSsh: '' },
    results: {
      'workspace.list': { workspaces: [{ id: 'identity:wt2:local:x', kind: 'worktree', name: 'w', projectId: 'proj-h', project: 'app', path: root, branch: 'b', hostId: 'local' }], truncated: false },
      'workspace.readContext': null,
      ...STATUS
    }
  })
  const worker = await mountWorker(main, { host })
  try {
    for (const focus of ['identity:wt2:local:x', `proj-h::${root}`]) {
      const list = (await worker.request('dq.list', { focus })) as any
      assert.equal(list.focusRoot, root, JSON.stringify(list))
      assert.equal(list.focusRemote, false)
    }
    // Another machine uses the same path (a synced folder): another repoId is remote, so the local queue is not picked
    const other = (await worker.request('dq.list', { focus: `other-repo::${root}` })) as any
    assert.equal(other.focusRoot, '')
    assert.equal(other.focusRemote, true)
    assert.equal(other.focusSeen, `other-repo::${root}`)
  } finally {
    await worker.deactivate()
  }
})

test('a changed setting triggers a new search without waiting for the list cache', async () => {
  const { remote, ssh } = await remoteSetup()
  const cur: Record<string, unknown> = { tool: '', uv: '', remoteUv: '/opt/homebrew/bin/uv', remoteSsh: '', sshBin: ssh, extraRoots: '', remindHours: 4 }
  const host = mockHost({
    capabilities: ['workspace:read', 'settings:own', 'notifications:show'],
    results: {
      // Simulates a person changing Settings: the value changes without a write from this worker
      'settings.get': (params: any) => ({ settings: cur, ...(params?.key ? { value: cur[params.key] } : {}) }),
      'workspace.list': { workspaces: [], truncated: false },
      ...STATUS
    }
  })
  const worker = await mountWorker(main, { host })
  try {
    assert.equal(((await worker.request('dq.list')) as any).queues.length, 0)
    cur.remoteSsh = 'b-host'
    const list = (await worker.request('dq.list')) as any
    assert.equal(list.queues.length, 1, JSON.stringify(list))
    assert.equal(list.queues[0].root, `b-host:${remote}`)
  } finally {
    await worker.deactivate()
  }
})

test('viewing a remote workspace with no SSH target: the value typed in the panel is saved and the search runs again', async () => {
  const { remote, ssh } = await remoteSetup()
  const host = mockHost({
    capabilities: ['workspace:read', 'settings:own', 'notifications:show'],
    settings: { tool: '', uv: '', remoteUv: '/opt/homebrew/bin/uv', remoteSsh: '', sshBin: ssh, extraRoots: '' },
    results: {
      'workspace.list': { workspaces: [], truncated: false },
      'workspace.readContext': { workspaceId: `repo-b::${remote}`, branch: 'b', displayName: 'x', terminals: [] },
      ...STATUS
    }
  })
  const worker = await mountWorker(main, { host })
  try {
    const before = (await worker.request('dq.list')) as any
    assert.equal(before.queues.length, 0)
    assert.equal(before.focusRemote, true)
    assert.equal(before.remoteSsh, '')
    // A value that would become an ssh option is not written
    const bad = (await worker.request('dq.setSsh', { ssh: '-oProxyCommand=touch /tmp/x' })) as any
    assert.equal(bad.ok, false)
    assert.equal(host.data().settings.remoteSsh, '')
    const ok = (await worker.request('dq.setSsh', { ssh: ' b-host ' })) as any
    assert.equal(ok.ok, true, ok.message)
    assert.match(ok.message, /Found 1 queues/)
    assert.equal(host.data().settings.remoteSsh, 'b-host')
    const after = (await worker.request('dq.list')) as any
    assert.equal(after.focusRoot, `b-host:${remote}`)
    assert.equal(after.remoteSsh, 'b-host')
    assert.deepEqual(worker.refusals, [])
  } finally {
    await worker.deactivate()
  }
})

test('two queues with the same project name get the worktree folder name', async () => {
  assert.deepEqual(
    main.labels([
      { path: '/w/app', projectName: 'app' },
      { path: '/w/app/feature', projectName: 'app' },
      { path: '/w/api', projectName: 'api' }
    ]),
    ['app', 'app (feature)', 'api']
  )
  const a = await project(false)
  const b = await project(false)
  const tool = join(a, 'fake_queue.py')
  await writeFile(tool, FAKE)
  const ws = (id: string, path: string) => ({ id, kind: 'worktree', name: id, projectId: 'proj-h', project: 'app', path, branch: 'b', hostId: 'local' })
  const host = mockHost({
    capabilities: ['workspace:read', 'settings:own', 'notifications:show'],
    settings: { tool, uv: '', extraRoots: '', remoteSsh: '' },
    results: { 'workspace.list': { workspaces: [ws('a', a), ws('b', b)], truncated: false }, ...STATUS }
  })
  const worker = await mountWorker(main, { host })
  try {
    const list = (await worker.request('dq.list')) as any
    const names = list.queues.map((q: any) => q.name).sort()
    const dir = (p: string) => p.slice(p.lastIndexOf('/') + 1)
    assert.deepEqual(names, [`app (${dir(a)})`, `app (${dir(b)})`].sort())
    const bar = host.callsOf('statusBar.update').at(-1) as any
    assert.ok(names.every((n: string) => bar.tooltip.includes(n)), bar.tooltip)
  } finally {
    await worker.deactivate()
  }
})

test('a folder workspace is named by its project, not by the folder above it', async () => {
  // A folder project (not git): workspace.list gives no project name, only projectId, kind folder and the row name
  const parent = await mkdtemp(join(tmpdir(), 'dq-area-'))
  const root = join(parent, 'acme-dir')
  await mkdir(join(root, '.agent'), { recursive: true })
  await writeFile(join(root, '.agent/decision-queue.toml'), '')
  await mkdir(join(root, '.decision-queue/cards'), { recursive: true })
  await writeFile(join(root, '.decision-queue/events.jsonl'), '{}\n')
  const tool = join(root, 'fake_queue.py')
  await writeFile(tool, FAKE)
  const row = { id: 'identity:wt2:local:f1', kind: 'folder', name: 'Acme', projectId: 'repo:u1', project: null, path: root, branch: null, hostId: null }
  const run = async (results: Record<string, unknown>) => {
    const host = mockHost({
      capabilities: ['workspace:read', 'settings:own', 'notifications:show'],
      settings: { tool, uv: '', extraRoots: '', remoteSsh: '' },
      results: { 'workspace.list': { workspaces: [row], truncated: false }, ...STATUS, ...results }
    })
    const worker = await mountWorker(main, { host })
    try {
      return ((await worker.request('dq.list')) as any).queues.map((q: any) => q.name)
    } finally {
      await worker.deactivate()
    }
  }
  // project.list names the project
  assert.deepEqual(await run({ 'project.list': { projects: [{ id: 'repo:u1', name: 'Acme Co', kind: 'folder', hostId: 'local', path: root }], truncated: false } }), ['Acme Co'])
  // Without project.list, the folder row's own name, never the folder above it
  assert.deepEqual(await run({ 'project.list': { projects: [], truncated: false } }), ['Acme'])
  assert.deepEqual(main.projectName({ kind: 'folder', name: '', path: '/w/area/acme' }, new Map()), 'acme')
  assert.deepEqual(main.projectName({ kind: 'worktree', name: 'feature', project: 'app', path: '/w/app/feature' }, new Map()), 'app')
  assert.deepEqual(main.projectName({ kind: 'worktree', name: 'feature', path: '/w/app/feature' }, new Map()), 'app')
})

test('a remote folder workspace is named by that machine\'s project list', async () => {
  const remote = await project(false)
  const bin = join(remote, 'fake-bin')
  await mkdir(bin)
  await writeFile(join(bin, 'hostname'), '#!/bin/bash\necho other-mac.local\n')
  const wt = { ok: true, result: { worktrees: [{ id: 'repo-f::' + remote, path: remote, repoId: 'repo-f', projectId: 'repo:u2', displayName: 'Acme' }] } }
  const pl = { ok: true, result: { projects: [{ id: 'repo:u2', displayName: 'Acme Co', kind: 'folder' }, { id: 'github:me/app', displayName: 'app', kind: 'git' }] } }
  // The CLI prints JSON over several lines, as the real one does
  await writeFile(
    join(bin, 'orca'),
    `#!/bin/bash\necho "$1 $PPID" >> ${JSON.stringify(join(remote, 'orca-calls.log'))}\ncase "$1" in worktree) cat <<'J'\n${JSON.stringify(wt, null, 2)}\nJ\n;; project) cat <<'J'\n${JSON.stringify(pl, null, 2)}\nJ\n;; esac\n`
  )
  await chmod(join(bin, 'hostname'), 0o755)
  await chmod(join(bin, 'orca'), 0o755)
  const ssh = join(remote, 'fake_ssh')
  const rhome = join(remote, 'remote-home')
  await writeFile(ssh, FAKE_SSH(join(remote, 'ssh-targets.log'), bin, rhome))
  await chmod(ssh, 0o755)
  await cacheTool(rhome, FAKE)
  const host = mockHost({
    capabilities: ['workspace:read', 'settings:own', 'notifications:show'],
    settings: { tool: '', uv: '', remoteUv: '/opt/homebrew/bin/uv', remoteSsh: 'b-host', sshBin: ssh, extraRoots: '' },
    results: { 'workspace.list': { workspaces: [], truncated: false }, ...STATUS }
  })
  const worker = await mountWorker(main, { host })
  try {
    const list = (await worker.request('dq.list')) as any
    assert.deepEqual(list.queues.map((q: any) => q.name), ['Acme Co'])
    assert.equal(list.queues[0].project, 'repo-f')
    // One ssh call (one shell) reads both lists
    const calls = (await readFile(join(remote, 'orca-calls.log'), 'utf8')).trim().split('\n').map((l) => l.split(' '))
    assert.deepEqual(calls.map((c) => c[0]), ['worktree', 'project'])
    assert.equal(calls[0]![1], calls[1]![1])
  } finally {
    await worker.deactivate()
  }
})

test('cards long in front of the person and cards past their deadline are notified again, once per card', async () => {
  const rang = new Set<string>()
  const now = Date.parse('2026-12-07T12:00:00+09:00')
  const f = (id: string, since: string, due = '') => ({ id, title: id, since: Date.parse(since), due: Date.parse(due) })
  const front = [f('old', '2026-12-07T06:00:00+09:00'), f('new', '2026-12-07T11:00:00+09:00'), f('late', '2026-12-07T11:30:00+09:00', '2026-12-07T11:50:00+09:00')]
  const first = main.dueReminders(front, now, 4 * 3600000, rang, '/r')
  assert.deepEqual(first.old.map((x) => x.id), ['old'])
  assert.deepEqual(first.late.map((x) => x.id), ['late'])
  const again = main.dueReminders(front, now + 60000, 4 * 3600000, rang, '/r')
  assert.deepEqual([again.old.length, again.late.length], [0, 0])
  // In front since: when it reopened, else when it was added, else when the worker first saw it
  assert.equal(main.toFront({ id: 'x', added_at: '2026-12-01T00:00:00+09:00', reopened: { at: '2026-12-05T00:00:00+09:00' } }, () => 1).since, Date.parse('2026-12-05T00:00:00+09:00'))
  assert.equal(main.toFront({ id: 'x' }, () => 7).since, 7)

  // worker: one notice per queue, and the next refresh does not ring again
  const order = {
    ...ORDER,
    front: [
      { ...ORDER.front[0], added_at: '2026-12-01T09:00:00+09:00' },
      { ...ORDER.front[1], added_at: new Date().toISOString(), due: { at: '2026-12-01T10:00:00+09:00', what: 'deploy' } }
    ]
  }
  const root = await project(false)
  const tool = join(root, 'fake_queue.py')
  await writeFile(tool, fakeTool(order))
  const host = mockHost({
    capabilities: ['workspace:read', 'settings:own', 'notifications:show'],
    settings: { tool, uv: '', extraRoots: '', remoteSsh: '', remindHours: 4 },
    results: { 'workspace.list': { workspaces: [{ id: 'w', kind: 'worktree', name: 'w', projectId: 'p', project: 'app', path: root, branch: 'b', hostId: 'local' }], truncated: false }, ...STATUS }
  })
  const worker = await mountWorker(main, { host })
  try {
    await worker.request('dq.list')
    await writeFile(join(root, '.decision-queue/events.jsonl'), '{}\n{}\n')
    await worker.request('dq.list')
    const shown = host.callsOf('notifications.show') as any[]
    assert.equal(shown.length, 1, JSON.stringify(shown))
    assert.match(shown[0].body, /"First card" in front of you for more than 4 hours/)
    assert.match(shown[0].body, /"Second card" past its deadline/)
  } finally {
    await worker.deactivate()
  }
})

test('names never clash: the machine, then the path, are added when folder names match too', () => {
  const L = (path: string, ssh = '') => ({ path, projectName: 'app', ssh })
  // The same path on two machines (a synced layout)
  assert.deepEqual(main.labels([L('/w/app/spec'), L('/w/app/spec', 'b')]), ['app (spec, this machine)', 'app (spec, b)'])
  // Two queues whose folder name equals the project name
  const two = main.labels([L('/a/app'), L('/b/app')])
  assert.equal(new Set(two).size, 2, JSON.stringify(two))
  // Without a clash, names stay short
  assert.deepEqual(main.labels([L('/w/app'), L('/w/app/spec')]), ['app', 'app (spec)'])
})

test('locality comes only from the ids in the local list', async () => {
  // This machine has a local worktree at the same path (both machines share a layout). Viewing the other machine's `<repoId>::<path>` is remote
  const { remote, ssh } = await remoteSetup()
  await writeFile(join(remote, 'local_queue.py'), FAKE)
  const results = (ctxId: string) => ({
    'workspace.list': { workspaces: [{ id: 'identity:wt2:local:a1', kind: 'worktree', name: 'a', projectId: 'proj-a', project: 'app', path: remote, branch: 'b', hostId: 'local' }], truncated: false },
    'workspace.readContext': { workspaceId: ctxId, branch: 'b', displayName: 'x', terminals: [] },
    ...STATUS
  })
  const settings = (remoteSsh: string) => ({ tool: '', uv: '', remoteUv: '/opt/homebrew/bin/uv', remoteSsh, sshBin: ssh, extraRoots: '' })
  const run = async (remoteSsh: string, ctxId: string) => {
    const host = mockHost({ capabilities: ['workspace:read', 'settings:own', 'notifications:show'], settings: settings(remoteSsh), results: results(ctxId) })
    const worker = await mountWorker(main, { host })
    try {
      return (await worker.request('dq.list')) as any
    } finally {
      await worker.deactivate()
    }
  }
  const withSsh = await run('b-host', `repo-b::${remote}`)
  assert.equal(withSsh.focusRemote, true)
  assert.equal(withSsh.focusRoot, `b-host:${remote}`, JSON.stringify(withSsh))
  // With no SSH target, it does not pick the local queue and reports remote so the panel can show the field
  const noSsh = await run('', `repo-b::${remote}`)
  assert.equal(noSsh.focusRemote, true)
  assert.equal(noSsh.focusRoot, '', JSON.stringify(noSsh))
  // The project is that machine's repoId too, so the panel does not fall back to the local queue by project id
  assert.equal(noSsh.focusProject, 'repo-b')
  // An id in the local list (the identity:wt2:local:… form) is local even when a remote queue has the same path
  const local = await run('b-host', 'identity:wt2:local:a1')
  assert.equal(local.focusRemote, false)
  assert.equal(local.focusRoot, remote, JSON.stringify(local))
})

test('a reopened card or a changed deadline rings again, and cards that left the front are forgotten', () => {
  const rang = new Set<string>()
  const H = 3600000
  const now = Date.parse('2026-12-07T12:00:00+09:00')
  const f = (since: number, due = NaN) => ({ id: 'c1', title: 'c1', since, due })
  assert.equal(main.dueReminders([f(now - 5 * H)], now, 4 * H, rang, '/r').old.length, 1)
  assert.equal(main.dueReminders([f(now - 5 * H)], now, 4 * H, rang, '/r').old.length, 0)
  // Closed, reopened and again in front over 4 hours: since changed, so it rings again
  assert.equal(main.dueReminders([f(now + 1 * H)], now + 6 * H, 4 * H, rang, '/r').old.length, 1)
  // After ringing for a passed deadline, a new deadline that passes rings again
  assert.equal(main.dueReminders([f(now, now - H)], now, 0, rang, '/r').late.length, 1)
  assert.equal(main.dueReminders([f(now, now + H)], now + 2 * H, 0, rang, '/r').late.length, 1)
  // Forget the card that left the front (c1); keep the remaining card (c2) and the same id in another queue
  const seenAt = new Map([['/r\u0000c1', 1], ['/r\u0000c2', 2], ['/s\u0000c1', 3]])
  main.dueReminders([{ id: 'c2', title: 'c2', since: now - 5 * H, due: NaN }], now, 4 * H, rang, '/r')
  main.dueReminders([{ id: 'c1', title: 'c1', since: now - 5 * H, due: NaN }], now, 4 * H, rang, '/s')
  main.forget(rang, seenAt, new Set(['/r\u0000c2', '/s\u0000c1']))
  assert.deepEqual([...seenAt.keys()], ['/r\u0000c2', '/s\u0000c1'])
  assert.ok([...rang].every((k) => !k.includes('/r\u0000c1')), JSON.stringify([...rang]))
  assert.equal([...rang].length, 2, JSON.stringify([...rang]))
})

test('one failed order read does not re-notify cards already notified', async () => {
  const order = { ...ORDER, front: [{ ...ORDER.front[0], added_at: '2026-12-01T09:00:00+09:00' }, ORDER.front[1]] }
  const root = await project(false)
  const tool = join(root, 'fake_queue.py')
  await writeFile(tool, fakeTool(order))
  const host = mockHost({
    capabilities: ['workspace:read', 'settings:own', 'notifications:show'],
    settings: { tool, uv: '', extraRoots: '', remoteSsh: '', remindHours: 4 },
    results: { 'workspace.list': { workspaces: [{ id: 'w', kind: 'worktree', name: 'w', projectId: 'p', project: 'app', path: root, branch: 'b', hostId: 'local' }], truncated: false }, ...STATUS }
  })
  const worker = await mountWorker(main, { host })
  try {
    await worker.request('dq.list')
    assert.equal(host.callsOf('notifications.show').length, 1)
    // order fails when the log changes (ssh dropped)
    await writeFile(join(root, 'fail-order'), '')
    await writeFile(join(root, '.decision-queue/events.jsonl'), '{}\n{}\n')
    const failed = (await worker.request('dq.list')) as any
    assert.match(failed.queues[0].error, /order failed/)
    // It changes again and succeeds: notified cards do not ring again and there is no 'more cards' notice
    await rm(join(root, 'fail-order'))
    await writeFile(join(root, '.decision-queue/events.jsonl'), '{}\n{}\n{}\n')
    const back = (await worker.request('dq.list')) as any
    assert.equal(back.queues[0].error, '')
    assert.deepEqual(host.callsOf('notifications.show').map((x: any) => x.body), [(host.callsOf('notifications.show')[0] as any).body])
  } finally {
    await worker.deactivate()
  }
})

test('a queue folder without an event log is reported with hasLog false', async () => {
  const root = await project(false)
  await rm(join(root, '.decision-queue/events.jsonl'))
  const tool = join(root, 'fake_queue.py')
  await writeFile(tool, FAKE)
  const host = mockHost({
    capabilities: ['workspace:read', 'settings:own', 'notifications:show'],
    settings: { tool, uv: '', extraRoots: root, remoteSsh: '' },
    results: { 'workspace.list': { workspaces: [], truncated: false }, ...STATUS }
  })
  const worker = await mountWorker(main, { host })
  try {
    const list = (await worker.request('dq.list')) as any
    assert.equal(list.queues.length, 1)
    assert.equal(list.queues[0].hasLog, false)
  } finally {
    await worker.deactivate()
  }
})

test('an SSH target or ssh executable from settings that could run a local command is refused before ssh starts', async () => {
  const { remote, ssh } = await remoteSetup()
  const flag = join(remote, 'proxy-ran')
  const run = async (settings: Record<string, unknown>) => {
    const host = mockHost({
      capabilities: ['workspace:read', 'settings:own', 'notifications:show'],
      settings: { tool: '', uv: '', remoteUv: '/opt/homebrew/bin/uv', extraRoots: '', ...settings },
      results: { 'workspace.list': { workspaces: [], truncated: false }, ...STATUS }
    })
    const worker = await mountWorker(main, { host })
    try {
      return { list: (await worker.request('dq.list')) as any, diag: (await worker.request('dq.diag')) as any }
    } finally {
      await worker.deactivate()
    }
  }
  // remoteSsh written in the settings screen or file, not through the panel field
  const opt = await run({ remoteSsh: `-oProxyCommand=touch ${flag}`, sshBin: ssh })
  assert.equal(opt.list.queues.length, 0)
  assert.notEqual(opt.diag.probe.code, 0)
  assert.match(opt.diag.probe.stderr, /remoteSsh/)
  assert.equal(await readFile(join(remote, 'ssh-targets.log'), 'utf8').catch(() => 'absent'), 'absent')
  assert.equal(await readFile(flag, 'utf8').catch(() => 'absent'), 'absent')
  // sshBin must be an absolute path or plain ssh
  const rel = await run({ remoteSsh: 'b-host', sshBin: 'fake-bin/../fake_ssh' })
  assert.equal(rel.list.queues.length, 0)
  assert.match(rel.diag.probe.stderr, /sshBin/)
})

test('the worker checks id, choice and hash from the panel before calling the queue tool', async () => {
  const root = await project(false)
  const tool = join(root, 'fake_queue.py')
  await writeFile(tool, FAKE)
  const host = mockHost({
    capabilities: ['workspace:read', 'settings:own', 'notifications:show'],
    settings: { tool, uv: '', extraRoots: root, remoteSsh: '' },
    results: { 'workspace.list': { workspaces: [], truncated: false }, ...STATUS }
  })
  const worker = await mountWorker(main, { host })
  try {
    await worker.request('dq.list')
    for (const bad of [
      { id: '--by=hub', choice: 'b', hash: HB },
      { id: 'C1', choice: 'b', hash: HB },
      { id: 'c1', choice: '--draft=x', hash: HB },
      { id: 'c1', choice: 'b', hash: '--by=hub' },
      { id: 'c1', choice: 'b', hash: 'hb' }
    ]) {
      const s = (await worker.request('dq.submit', { root, ...bad })) as any
      assert.equal(s.ok, false, JSON.stringify(bad))
    }
    const a = (await worker.request('dq.ask', { root, id: '-c1', text: 'why?' })) as any
    assert.equal(a.ok, false)
    const calls = (await readFile(join(root, 'calls.log'), 'utf8')).trim().split('\n')
    assert.ok(calls.every((c: string) => !c.startsWith('submit') && !c.startsWith('event')), calls.join(' | '))
  } finally {
    await worker.deactivate()
  }
})

test('the ssh connection socket lives in ~/.ssh, and without ~/.ssh no shared connection is used', async () => {
  const before = process.env.HOME
  try {
    for (const withSsh of [true, false]) {
      const { remote, ssh } = await remoteSetup()
      const home = await mkdtemp(join(tmpdir(), 'dq-ssh-home-'))
      if (withSsh) await mkdir(join(home, '.ssh'))
      process.env.HOME = home
      const host = mockHost({
        capabilities: ['workspace:read', 'settings:own', 'notifications:show'],
        settings: { tool: '', uv: '', remoteUv: '/opt/homebrew/bin/uv', remoteSsh: 'b-host', sshBin: ssh, extraRoots: '' },
        results: { 'workspace.list': { workspaces: [], truncated: false }, ...STATUS }
      })
      const worker = await mountWorker(main, { host })
      try {
        assert.equal(((await worker.request('dq.list')) as any).queues.length, 1)
      } finally {
        await worker.deactivate()
      }
      const args = await readFile(join(remote, 'ssh-targets.log.args'), 'utf8')
      assert.ok(!args.includes('/tmp/'), args)
      if (withSsh) assert.ok(args.includes('ControlPath=~/.ssh/dq-orca-%C') && args.includes('ControlMaster=auto'), args)
      else assert.ok(!args.includes('ControlMaster') && !args.includes('ControlPath'), args)
    }
  } finally {
    process.env.HOME = before
  }
})
