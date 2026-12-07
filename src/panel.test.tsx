import { assert, mockHost, mount, test } from 'orca/testing'
import { langOf, STRINGS } from './i18n.ts'
import * as panel from './panel'

const CARD = (id: string, title: string) => ({
  id, kind: 'choice', risk: 'internal', title, whyNow: 'why now', who: 'watch', where: 'docs/index.md', quote: 'source line',
  checked: [{ fact: 'one fact', how: 'how it was checked' }], unknown: ['unknown'],
  options: [{ key: 'a', label: 'Extend', recommended: false, effect: 'fixes the expiry' }, { key: 'b', label: 'Close', recommended: true, effect: 'moves it to done' }],
  hashes: { a: 'ha', b: 'hb' }, thread: []
})

const QUEUE = { root: '/r', name: 'r', project: 'p1', front: 2, working: 1, done: 1, listening: true, error: '' }
const VIEW = {
  root: '/r', flow: { in: 4, reduced: 0, front: 2, working: 1, done: 1 },
  cards: [CARD('c1', 'First card'), CARD('c2', 'Second card')],
  others: [
    { id: 'r1', title: 'A running card', kind: 'choice', status: 'running', at: '2026-12-06T10:00:00+09:00' },
    { id: 'd1', title: 'A finished card', kind: 'choice', status: 'done', at: '2026-12-05T10:00:00+09:00' }
  ],
  listening: true, error: ''
}

/** A host whose worker answers with one queue; sent collects submits and questions */
function host(sent: unknown[], language = '') {
  return mockHost({
    results: { 'workspace.readContext': { workspaceId: 'w1', branch: 'b', displayName: 'w1', terminals: [] } },
    requests: {
      'dq.list': (input: unknown) => {
        sent.push({ list: input })
        return { queues: [QUEUE], sessions: [{ name: 'other-task', path: '/w/other', state: 'permission' }], focusProject: 'p1', language }
      },
      'dq.view': () => VIEW,
      'dq.submit': (input: unknown) => {
        sent.push(input)
        return { ok: true, message: 'Sent (log line 57). The hub picks it up.' }
      },
      'dq.ask': (input: unknown) => {
        sent.push(input)
        return { ok: true, message: 'Question recorded.' }
      }
    }
  })
}

const strip = (x: any) => {
  const { lang, ...rest } = x
  return rest
}

test('language follows the locale, and the Language setting overrides it', () => {
  assert.equal(langOf('ko-KR'), 'ko')
  assert.equal(langOf('ko'), 'ko')
  assert.equal(langOf('en-US'), 'en')
  assert.equal(langOf('ja-JP'), 'en')
  assert.equal(langOf(undefined), 'en')
  assert.equal(langOf('ko-KR', 'en'), 'en')
  assert.equal(langOf('en-US', 'ko'), 'ko')
  // every string has both languages
  assert.deepEqual(Object.keys(STRINGS.ko).sort(), Object.keys(STRINGS.en).sort())
  assert.deepEqual(Object.keys(STRINGS.ko.kind).sort(), Object.keys(STRINGS.en.kind).sort())
})

test('English: shows the board, opens a card, and submits the choice with its hash', async () => {
  const sent: any[] = []
  const view = await mount(panel, { host: host(sent), locale: 'en-US' })
  assert.ok(view.find({ text: 'My turn 2' }), view.summary().join(' | '))
  assert.ok(view.find({ type: 'ListItem', label: 'A running card' }))
  assert.ok(view.find({ type: 'ListItem', label: 'A finished card' }))
  assert.ok(view.find({ type: 'ListItem', label: 'other-task' }))
  assert.ok(view.find({ text: /Choice, risk internal/ }), view.summary().join(' | '))
  assert.equal(view.find({ type: 'Card' }), null)
  assert.equal(sent[0].list.lang, 'en')

  await view.press({ type: 'ListItem', label: 'First card' })
  assert.ok(view.find({ type: 'Card', label: 'First card' }), JSON.stringify(view.tree()).slice(0, 1500))

  await view.select({ label: 'Choice' }, 'b')
  assert.ok(view.find({ text: 'moves it to done' }))
  await view.press({ text: 'Submit' })
  const submits = sent.filter((x) => x.choice)
  assert.deepEqual(strip(submits[0]), { root: '/r', id: 'c1', choice: 'b', hash: 'hb' })
  assert.equal(submits[0].lang, 'en')
  assert.ok(view.find({ text: /log line 57/ }))

  await view.press({ text: 'Next card' })
  assert.ok(view.find({ type: 'Card', label: 'Second card' }))
  assert.ok(view.find({ text: 'My turn 2/2' }))
  await view.type({ label: 'Note to send with the submit' }, 'why now?')
  await view.press({ text: 'Ask only' })
  // A question carries the option hashes this panel showed. If it is a decision, the hub uses them
  const asks = sent.filter((x) => x.text)
  assert.deepEqual(strip(asks[0]), { root: '/r', id: 'c2', text: 'why now?', hashes: { a: 'ha', b: 'hb' } })

  // The note goes with the submit and the field clears after sending
  await view.select({ label: 'Choice' }, 'a')
  await view.type({ label: 'Note to send with the submit' }, 'also add this to the README')
  await view.press({ text: 'Submit' })
  assert.deepEqual(strip(sent.filter((x) => x.choice)[1]), { root: '/r', id: 'c2', choice: 'a', hash: 'ha', note: 'also add this to the README' })
  await view.press({ text: 'Board' })
  assert.equal(view.find({ type: 'Card' }), null)
  assert.deepEqual(view.errors, [])
  assert.deepEqual(view.refusals, [])
  await view.unmount()
})

test('Korean: a ko locale shows Korean labels and sends lang ko', async () => {
  const sent: any[] = []
  const view = await mount(panel, { host: host(sent), locale: 'ko-KR' })
  assert.ok(view.find({ text: '내 차례 2' }), view.summary().join(' | '))
  assert.ok(view.find({ text: /선택, 위험 안쪽/ }), view.summary().join(' | '))
  assert.equal(sent[0].list.lang, 'ko', JSON.stringify(sent))
  await view.press({ type: 'ListItem', label: 'First card' })
  await view.select({ label: '선택' }, 'b')
  assert.ok(view.find({ type: 'Callout', label: '고르면 하는 일' }), view.summary().join(' | '))
  await view.press({ text: '제출' })
  assert.equal(sent.filter((x) => x.choice)[0].lang, 'ko')
  await view.press({ text: '상황판' })
  assert.deepEqual(view.errors, [])
  await view.unmount()
})

test('the Language setting overrides the Orca locale', async () => {
  const sent: any[] = []
  const view = await mount(panel, { host: host(sent, 'ko'), locale: 'en-US' })
  assert.ok(view.find({ text: '내 차례 2' }), view.summary().join(' | '))
  await view.unmount()
})

test('Markdown marks in card text do not format', () => {
  assert.equal(panel.md('10-05~10-22 baseline, a_b *c*'), '10-05\\~10-22 baseline, a\\_b \\*c\\*')
})

test('shows only the queue of the project in view; other projects are one line each', async () => {
  const asked: string[] = []
  const projectOf: Record<string, string> = { w1: 'p1', w2: 'p2', w3: 'p3' }
  const Q = (root: string, name: string, project: string, front: number) => ({ root, name, project, front, working: 0, done: 0, listening: true, error: '' })
  const V = (root: string, title: string) => ({ root, flow: { in: 1, reduced: 0, front: 1, working: 0, done: 0 }, cards: [CARD('c1', title)], others: [], listening: true, error: '' })
  const h = mockHost({
    results: { 'workspace.readContext': { workspaceId: 'w1', branch: 'b', displayName: 'w1', terminals: [] } },
    requests: {
      'dq.list': (input: any) => {
        asked.push(input?.focus ?? '')
        return { queues: [Q('/a', 'app', 'p1', 1), Q('/b', 'api', 'p2', 1)], sessions: [], focusProject: projectOf[input?.focus] ?? '' }
      },
      'dq.view': (input: any) => (input.root === '/a' ? V('/a', 'App card') : V('/b', 'API card'))
    }
  })
  const view = await mount(panel, { host: h, locale: 'en-US' })
  assert.equal(asked[0], 'w1')
  assert.ok(view.find({ type: 'Heading', text: 'app' }), JSON.stringify(asked) + ' ' + view.summary().join(' | '))
  assert.ok(view.find({ type: 'ListItem', label: 'App card' }))
  assert.equal(view.find({ type: 'ListItem', label: 'API card' }), null)
  assert.ok(view.find({ type: 'ListItem', label: 'api' }))

  // Moving to the api workspace shows the api queue
  await view.emit('workspace.changed', { context: { workspaceId: 'w2', branch: 'b', displayName: 'w2', terminals: [] } })
  assert.ok(view.find({ type: 'ListItem', label: 'API card' }), JSON.stringify(asked) + ' ' + view.summary().join(' | '))
  assert.equal(view.find({ type: 'ListItem', label: 'App card' }), null)

  // A project without a queue
  await view.emit('workspace.changed', { context: { workspaceId: 'w3', branch: 'b', displayName: 'w3', terminals: [] } })
  assert.ok(view.find({ type: 'EmptyState', label: 'This project has no decision queue' }), view.summary().join(' | '))
  await view.press({ type: 'ListItem', label: 'app' })
  assert.ok(view.find({ type: 'ListItem', label: 'App card' }), view.summary().join(' | '))
  await view.press({ text: 'Back to the project in view' })
  assert.ok(view.find({ type: 'EmptyState', label: 'This project has no decision queue' }), 'AFTER-BACK ' + view.summary().join(' | '))
  assert.deepEqual(view.errors, [])
  assert.deepEqual(view.refusals, [])
  await view.unmount()
})

test('with an empty panel focus it uses the queue the worker matched; with none it shows the workspace and an SSH field', async () => {
  const sent: unknown[] = []
  let ssh = ''
  const Q = (root: string, name: string, project: string) => ({ root, name, project, front: 1, working: 0, done: 0, listening: true, error: '' })
  const h = mockHost({
    results: { 'workspace.readContext': null },
    requests: {
      'dq.list': () =>
        ssh
          ? { queues: [Q('b:/x/app', 'app (feature)', 'r1')], sessions: [], focusProject: '', focusRoot: 'b:/x/app', focusSeen: 'r1::/x/app', focusRemote: true, remoteSsh: ssh }
          : { queues: [], sessions: [], focusProject: '', focusRoot: '', focusSeen: 'r1::/x/app', focusRemote: true, remoteSsh: '' },
      'dq.view': () => ({ root: 'b:/x/app', flow: { in: 1, reduced: 0, front: 1, working: 0, done: 0 }, cards: [CARD('c1', 'Remote card')], others: [], listening: true, error: '' }),
      'dq.setSsh': (input: any) => {
        sent.push(input)
        ssh = input.ssh
        return { ok: true, message: 'Saved. Found 1 queues on b.' }
      }
    }
  })
  const view = await mount(panel, { host: h, locale: 'en-US' })
  assert.ok(view.find({ type: 'EmptyState', label: 'No decision queues to show' }), view.summary().join(' | '))
  assert.ok(view.find({ text: 'Workspace in view: r1::/x/app' }), view.summary().join(' | '))
  await view.type({ label: 'SSH target for remote workspaces' }, 'b')
  await view.press({ text: 'Save' })
  assert.deepEqual(sent, [{ ssh: 'b', lang: 'en' }])
  // After saving, it picks the queue the worker matched (focusRoot) even without a project id
  assert.ok(view.find({ type: 'Heading', text: 'app (feature)' }), view.summary().join(' | '))
  assert.ok(view.find({ type: 'ListItem', label: 'Remote card' }))
  assert.deepEqual(view.errors, [])
  assert.deepEqual(view.refusals, [])
  await view.unmount()
})

test('when the queue tool is missing, the empty screen shows the two install lines in either language', async () => {
  for (const [locale, title] of [['en-US', 'Queue tool not found'], ['ko-KR', '큐 도구를 찾지 못했습니다']] as const) {
    const h = mockHost({
      results: { 'workspace.readContext': { workspaceId: 'w1', branch: 'b', displayName: 'w1', terminals: [] } },
      requests: {
        'dq.list': () => ({ queues: [{ ...QUEUE, front: 0, missingTool: true }], sessions: [], focusProject: 'p1' }),
        'dq.view': () => ({ root: '/r', flow: { in: 0, reduced: 0, front: 0, working: 0, done: 0 }, cards: [], others: [], listening: false, error: '', missingTool: true })
      }
    })
    const view = await mount(panel, { host: h, locale })
    assert.ok(view.find({ type: 'EmptyState', label: title }), view.summary().join(' | '))
    assert.ok(view.find({ text: /\/plugin marketplace add pghoya2956\/decision-queue/ }), view.summary().join(' | '))
    assert.ok(view.find({ text: /\/plugin install decision-queue@decision-queue/ }))
    assert.deepEqual(view.errors, [])
    await view.unmount()
  }
})

/** Two queues (app in w1, api in w2) and a workspace w3 with none. ctx is what workspace.readContext answers */
function twoQueues(ctx: { id: string }, extra: any[] = []) {
  const projectOf: Record<string, string> = { w1: 'p1', w2: 'p2', w3: 'p3' }
  const Q = (root: string, name: string, project: string, hasLog = true) => ({ root, name, project, front: 1, working: 0, done: 0, listening: true, error: '', hasLog })
  const V = (root: string, title: string) => ({ root, flow: { in: 1, reduced: 0, front: 1, working: 0, done: 0 }, cards: [CARD('c1', title)], others: [], listening: true, error: '' })
  return mockHost({
    results: { 'workspace.readContext': () => ({ workspaceId: ctx.id, branch: 'b', displayName: ctx.id, terminals: [] }) },
    requests: {
      'dq.list': (input: any) => ({ queues: [Q('/a', 'app', 'p1'), Q('/b', 'api', 'p2'), ...extra], sessions: [], focusProject: projectOf[input?.focus] ?? '' }),
      'dq.view': (input: any) => (input.root === '/a' ? V('/a', 'App card') : V('/b', 'API card'))
    }
  })
}

test('a queue picked under Other projects stays picked after the panel reopens', async () => {
  const h = twoQueues({ id: 'w1' })
  const first = await mount(panel, { host: h, locale: 'en-US' })
  assert.ok(first.find({ type: 'ListItem', label: 'App card' }), first.summary().join(' | '))
  await first.press({ type: 'ListItem', label: 'api' })
  assert.ok(first.find({ type: 'ListItem', label: 'API card' }))
  await first.unmount()
  const again = await mount(panel, { host: h, locale: 'en-US' })
  assert.ok(again.find({ type: 'ListItem', label: 'API card' }), again.summary().join(' | '))
  await again.press({ text: 'Back to the project in view' })
  assert.ok(again.find({ type: 'ListItem', label: 'App card' }))
  assert.deepEqual(again.errors, [])
  await again.unmount()
})

test('the pick moves only when the workspace id changes to one that matches another queue', async () => {
  const h = twoQueues({ id: 'w1' })
  const view = await mount(panel, { host: h, locale: 'en-US' })
  await view.press({ type: 'ListItem', label: 'api' })
  // A workspace without a queue keeps the pick (paired hosts can report stale or unrelated ids)
  await view.emit('workspace.changed', { context: { workspaceId: 'w3', branch: 'b', displayName: 'w3', terminals: [] } })
  assert.ok(view.find({ type: 'ListItem', label: 'API card' }), view.summary().join(' | '))
  // A workspace whose project has a queue moves to it
  await view.emit('workspace.changed', { context: { workspaceId: 'w1', branch: 'b', displayName: 'w1', terminals: [] } })
  assert.ok(view.find({ type: 'ListItem', label: 'App card' }), view.summary().join(' | '))
  await view.press({ text: 'Back to the project in view' }).catch(() => undefined)
  assert.deepEqual(view.errors, [])
  await view.unmount()
})

test('workspace.changed without a workspaceId reads the context again', async () => {
  const ctx = { id: 'w1' }
  const view = await mount(panel, { host: twoQueues(ctx), locale: 'en-US' })
  assert.ok(view.find({ type: 'ListItem', label: 'App card' }), view.summary().join(' | '))
  ctx.id = 'w2'
  await view.emit('workspace.changed', { context: { branch: 'b', displayName: '', terminals: [] } as any })
  assert.ok(view.find({ type: 'ListItem', label: 'API card' }), view.summary().join(' | '))
  assert.deepEqual(view.errors, [])
  await view.unmount()
})

test('queues without an event log are left out of Other projects', async () => {
  const Q = (root: string, name: string, project: string, hasLog: boolean) => ({ root, name, project, front: 0, working: 0, done: 0, listening: true, error: '', hasLog })
  const view = await mount(panel, { host: twoQueues({ id: 'w1' }, [Q('/c', 'web', 'p9', false)]), locale: 'en-US' })
  assert.ok(view.find({ type: 'ListItem', label: 'api' }), view.summary().join(' | '))
  assert.equal(view.find({ type: 'ListItem', label: 'web' }), null)
  await view.unmount()
})
