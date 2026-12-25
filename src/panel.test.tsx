import { assert, mockHost, mount, test } from 'orca/testing'
import { langOf, STRINGS } from './i18n.ts'
import * as panel from './panel'

const CARD = (id: string, title: string) => ({
  id, kind: 'choice', risk: 'internal', title, whyNow: 'why now', whyPerson: id === 'c1' ? 'the owner asked you by name' : '',
  who: 'watch', where: 'docs/index.md', quote: 'source line',
  checked: [{ fact: 'one fact', how: 'how it was checked' }], unknown: ['unknown'],
  options: [{ key: 'a', label: 'Extend', recommended: false, effect: 'fixes the expiry', why: '' },
    { key: 'b', label: 'Close', recommended: true, effect: 'moves it to done', why: id === 'c1' ? 'nothing links to it any more' : '' }],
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
  // Why a person decides, and why the recommendation is recommended, show before anything is picked
  assert.ok(view.find({ text: 'Why you decide: the owner asked you by name' }), view.summary().join(' | '))
  assert.ok(view.find({ text: 'Why b. Close is recommended: nothing links to it any more' }), view.summary().join(' | '))

  await view.select({ label: 'Choice' }, 'b')
  assert.ok(view.find({ text: 'moves it to done' }))
  await view.press({ text: 'Submit' })
  const submits = sent.filter((x) => x.choice)
  assert.deepEqual(strip(submits[0]), { root: '/r', id: 'c1', choice: 'b', hash: 'hb' })
  assert.equal(submits[0].lang, 'en')
  assert.ok(view.find({ text: /log line 57/ }))

  await view.press({ text: 'Next card' })
  assert.ok(view.find({ type: 'Card', label: 'Second card' }))
  // A card from before 0.5.0 has neither field, and neither line shows
  assert.equal(view.find({ text: /^Why you decide/ }), null)
  assert.equal(view.find({ text: /is recommended:/ }), null)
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
  assert.ok(view.find({ text: '왜 내가 정하나: the owner asked you by name' }), view.summary().join(' | '))
  assert.ok(view.find({ text: 'b. Close 권장 이유: nothing links to it any more' }), view.summary().join(' | '))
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
function twoQueues(ctx: { id: string; worker?: string }, extra: any[] = []) {
  const projectOf: Record<string, string> = { w1: 'p1', w2: 'p2', w3: 'p3' }
  const Q = (root: string, name: string, project: string, hasLog = true) => ({ root, name, project, front: 1, working: 0, done: 0, listening: true, error: '', hasLog })
  const V = (root: string, title: string) => ({ root, flow: { in: 1, reduced: 0, front: 1, working: 0, done: 0 }, cards: [CARD('c1', title)], others: [], listening: true, error: '' })
  return mockHost({
    results: { 'workspace.readContext': () => ({ ...(ctx.id ? { workspaceId: ctx.id } : {}), branch: 'b', displayName: ctx.id, terminals: [] }) },
    requests: {
      'dq.list': (input: any) => ({ queues: [Q('/a', 'app', 'p1'), Q('/b', 'api', 'p2'), ...extra], sessions: [], focusProject: projectOf[input?.focus] ?? '' }),
      'dq.view': (input: any) => (input.root === '/a' ? V('/a', 'App card') : input.root === '/c' ? V('/c', 'Web card') : V('/b', 'API card')),
      'dq.focus': () => ({ id: ctx.worker ?? ctx.id }),
      'dq.submit': () => ({ ok: true, message: 'Sent.' })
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
  // Going back is remembered too
  const third = await mount(panel, { host: h, locale: 'en-US' })
  assert.ok(third.find({ type: 'ListItem', label: 'App card' }), third.summary().join(' | '))
  assert.equal(third.find({ text: 'Back to the project in view' }), null)
  await third.unmount()
})

const STALE_EN = 'This is the queue you picked. It may not belong to the workspace in view.'
const STALE_KO = '직접 고른 큐입니다. 지금 보는 작업 공간의 큐가 아닐 수 있습니다.'

test('a focus change follows the workspace: its queue, or the no-queue screen, and forgets the pick', async () => {
  const ctx = { id: 'w1' }
  const h = twoQueues(ctx)
  const view = await mount(panel, { host: h, locale: 'en-US' })
  await view.press({ type: 'ListItem', label: 'api' })
  assert.ok(view.find({ type: 'ListItem', label: 'API card' }), view.summary().join(' | '))
  // A workspace without a queue: the empty screen and the other projects, not the picked queue
  ctx.id = 'w3'
  await view.emit('workspace.changed', { context: { workspaceId: 'w3', branch: 'b', displayName: 'w3', terminals: [] } })
  assert.ok(view.find({ type: 'EmptyState', label: 'This project has no decision queue' }), view.summary().join(' | '))
  assert.ok(view.find({ type: 'ListItem', label: 'api' }))
  assert.equal(view.find({ type: 'ListItem', label: 'API card' }), null)
  await view.unmount()
  // The pick is forgotten, so reopening on w3 stays on the empty screen
  const again = await mount(panel, { host: h, locale: 'en-US' })
  assert.ok(again.find({ type: 'EmptyState', label: 'This project has no decision queue' }), again.summary().join(' | '))
  // A workspace with a queue shows that queue
  ctx.id = 'w2'
  await again.emit('workspace.changed', { context: { workspaceId: 'w2', branch: 'b', displayName: 'w2', terminals: [] } })
  assert.ok(again.find({ type: 'ListItem', label: 'API card' }), again.summary().join(' | '))
  assert.equal(again.find({ text: STALE_EN }), null)
  assert.deepEqual(again.errors, [])
  await again.unmount()
})

test('while the focus id stays the same, the picked queue shows with a dim line saying why', async () => {
  const ctx = { id: 'w1' }
  const h = twoQueues(ctx)
  const view = await mount(panel, { host: h, locale: 'en-US' })
  assert.equal(view.find({ text: STALE_EN }), null)
  await view.press({ type: 'ListItem', label: 'api' })
  assert.ok(view.find({ type: 'ListItem', label: 'API card' }))
  assert.ok(view.find({ text: STALE_EN }), view.summary().join(' | '))
  // An event without an id that reads back the same id is not a change
  await view.emit('workspace.changed', { context: { branch: 'b', displayName: '', terminals: [] } as any })
  assert.ok(view.find({ type: 'ListItem', label: 'API card' }), view.summary().join(' | '))
  await view.unmount()
  // Reopening with the same (possibly stale) id keeps the pick and the line
  const again = await mount(panel, { host: h, locale: 'ko-KR' })
  assert.ok(again.find({ type: 'ListItem', label: 'API card' }), again.summary().join(' | '))
  assert.ok(again.find({ text: STALE_KO }), again.summary().join(' | '))
  // Picking the queue of the workspace in view drops the line
  await again.press({ type: 'ListItem', label: 'app' })
  assert.ok(again.find({ type: 'ListItem', label: 'App card' }))
  assert.equal(again.find({ text: STALE_KO }), null)
  await again.press({ type: 'ListItem', label: 'api' })
  await again.unmount()
  // Reopening on a different id than the panel last saw is a change: it follows the workspace
  ctx.id = 'w3'
  const moved = await mount(panel, { host: h, locale: 'en-US' })
  assert.ok(moved.find({ type: 'EmptyState', label: 'This project has no decision queue' }), moved.summary().join(' | '))
  assert.deepEqual(moved.errors, [])
  await moved.unmount()
})

test('a kept pick lists the other queues right under the dim line, and pressing one moves there and keeps it', async () => {
  const ctx = { id: 'w1' }
  const extra = [{ root: '/c', name: 'web', project: 'p4', front: 3, working: 0, done: 0, listening: true, error: '', hasLog: true }]
  const h = twoQueues(ctx, extra)
  const view = await mount(panel, { host: h, locale: 'en-US' })
  await view.press({ type: 'ListItem', label: 'api' })
  // Order in the drawn tree: the dim line, then the other queues (each with its count), then the cards
  const drawn = JSON.stringify(view.tree())
  const at = (x: string) => drawn.indexOf(x)
  const dim = at(STALE_EN)
  const app = at('"title":"app"')
  const web = at('"title":"web"')
  const card = at('"title":"API card"')
  assert.ok(dim >= 0 && app > dim && web > dim && app < card && web < card, drawn)
  assert.ok(drawn.includes('"title":"web","description":"My turn 3, running 0"'), drawn)
  // The same queues are not listed twice under Other projects
  assert.equal(view.findAll({ type: 'ListItem', label: 'web' }).length, 1, drawn)
  await view.press({ type: 'ListItem', label: 'web' })
  assert.ok(view.find({ type: 'ListItem', label: 'Web card' }), view.summary().join(' | '))
  assert.ok(view.find({ text: STALE_EN }), view.summary().join(' | '))
  await view.unmount()
  const again = await mount(panel, { host: h, locale: 'ko-KR' })
  assert.ok(again.find({ type: 'ListItem', label: 'Web card' }), again.summary().join(' | '))
  assert.ok(JSON.stringify(again.tree()).includes('"title":"api","description":"내 차례 1, 실행 중 0"'), JSON.stringify(again.tree()))
  // With the pick matching the workspace in view, the board is as before: no dim line, other queues at the bottom
  await again.press({ type: 'ListItem', label: 'app' })
  const plain = JSON.stringify(again.tree())
  assert.equal(again.find({ text: STALE_KO }), null)
  assert.ok(plain.indexOf('"title":"App card"') < plain.indexOf('"title":"web"'), plain)
  assert.deepEqual(again.errors, [])
  await again.unmount()
})

test('a tip clears on the next action or a focus change', async () => {
  const sent: any[] = []
  const view = await mount(panel, { host: host(sent), locale: 'en-US' })
  await view.press({ type: 'ListItem', label: 'First card' })
  await view.select({ label: 'Choice' }, 'b')
  await view.press({ text: 'Submit' })
  assert.ok(view.find({ text: /log line 57/ }))
  // opening a card
  await view.press({ text: 'Next card' })
  assert.equal(view.find({ text: /log line 57/ }), null, view.summary().join(' | '))
  // asking replaces it with its own answer
  await view.select({ label: 'Choice' }, 'a')
  await view.press({ text: 'Submit' })
  await view.type({ label: 'Note to send with the submit' }, 'why?')
  await view.press({ text: 'Ask only' })
  assert.equal(view.find({ text: /log line 57/ }), null, view.summary().join(' | '))
  assert.ok(view.find({ text: 'Question recorded.' }))
  // a focus change
  await view.emit('workspace.changed', { context: { workspaceId: 'w9', branch: 'b', displayName: 'w9', terminals: [] } })
  assert.equal(view.find({ text: 'Question recorded.' }), null, view.summary().join(' | '))
  assert.deepEqual(view.errors, [])
  await view.unmount()
})

test('a tip clears when a queue is picked', async () => {
  const view = await mount(panel, { host: twoQueues({ id: 'w1' }), locale: 'en-US' })
  await view.press({ type: 'ListItem', label: 'App card' })
  await view.select({ label: 'Choice' }, 'b')
  await view.press({ text: 'Submit' })
  await view.press({ text: 'Board' })
  assert.ok(view.find({ text: 'Sent.' }), view.summary().join(' | '))
  await view.press({ type: 'ListItem', label: 'api' })
  assert.equal(view.find({ text: 'Sent.' }), null, view.summary().join(' | '))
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

// A desktop paired to another Orca: the panel's own context has no workspaceId, the worker's has it (stablyai/orca#40723)
const PAIRED = { context: { branch: 'b', displayName: '', terminals: [] } as any }

test('on a paired desktop the open panel follows the workspace the worker reads', async () => {
  const ctx = { id: '', worker: 'w1' }
  const h = twoQueues(ctx)
  const view = await mount(panel, { host: h, locale: 'en-US' })
  assert.ok(view.find({ type: 'ListItem', label: 'App card' }), view.summary().join(' | '))
  // The panel's own event arrives without an id
  ctx.worker = 'w2'
  await view.emit('workspace.changed', PAIRED)
  assert.ok(view.find({ type: 'ListItem', label: 'API card' }), view.summary().join(' | '))
  // Or it does not arrive at all, and only the worker says the workspace changed
  ctx.worker = 'w3'
  await view.post('dq.focus', {})
  assert.ok(view.find({ type: 'EmptyState', label: 'This project has no decision queue' }), view.summary().join(' | '))
  assert.deepEqual(view.errors, [])
  await view.unmount()
})

test('on a paired desktop a pick stays until the workspace changes, also across reopening', async () => {
  const ctx = { id: '', worker: 'w1' }
  const h = twoQueues(ctx)
  const view = await mount(panel, { host: h, locale: 'en-US' })
  await view.press({ type: 'ListItem', label: 'api' })
  await view.post('dq.focus', {})
  assert.ok(view.find({ type: 'ListItem', label: 'API card' }), view.summary().join(' | '))
  await view.unmount()
  const same = await mount(panel, { host: h, locale: 'en-US' })
  assert.ok(same.find({ type: 'ListItem', label: 'API card' }), same.summary().join(' | '))
  await same.unmount()
  ctx.worker = 'w3'
  const moved = await mount(panel, { host: h, locale: 'en-US' })
  assert.ok(moved.find({ type: 'EmptyState', label: 'This project has no decision queue' }), moved.summary().join(' | '))
  await moved.unmount()
})

test('when the panel has its own id, the worker id is not used', async () => {
  // The two can name one workspace in different forms; mixing them would read as a change and drop the pick
  const ctx = { id: 'w1', worker: 'repo::/w1' }
  const view = await mount(panel, { host: twoQueues(ctx), locale: 'en-US' })
  await view.press({ type: 'ListItem', label: 'api' })
  await view.post('dq.focus', {})
  assert.ok(view.find({ type: 'ListItem', label: 'API card' }), view.summary().join(' | '))
  await view.unmount()
})

test('a slow answer about an earlier workspace does not undo a later one', async () => {
  const waits: ((v: { id: string }) => void)[] = []
  let hold = false
  const Q = (root: string, name: string, project: string) => ({ root, name, project, front: 1, working: 0, done: 0, listening: true, error: '', hasLog: true })
  const h = mockHost({
    results: { 'workspace.readContext': { branch: 'b', displayName: '', terminals: [] } },
    requests: {
      'dq.focus': () => (hold ? new Promise<{ id: string }>((r) => waits.push(r)) : { id: 'w3' }),
      'dq.list': (input: any) => ({ queues: [Q('/a', 'app', 'p1'), Q('/b', 'api', 'p2')], sessions: [], focusProject: input?.focus === 'w1' ? 'p1' : input?.focus === 'w2' ? 'p2' : '' }),
      'dq.view': (input: any) => ({ root: input.root, flow: { in: 1, reduced: 0, front: 1, working: 0, done: 0 }, cards: [CARD('c1', input.root === '/a' ? 'App card' : 'API card')], others: [], listening: true, error: '' })
    }
  })
  const view = await mount(panel, { host: h, locale: 'en-US' })
  hold = true
  const one = view.emit('workspace.changed', PAIRED)
  const two = view.emit('workspace.changed', PAIRED)
  for (let i = 0; i < 50 && waits.length < 2; i++) await new Promise((r) => setTimeout(r, 5))
  assert.equal(waits.length, 2)
  waits[1]!({ id: 'w2' })
  await new Promise((r) => setTimeout(r, 20))
  waits[0]!({ id: 'w1' })
  await Promise.all([one, two])
  assert.ok(view.find({ type: 'ListItem', label: 'API card' }), view.summary().join(' | '))
  await view.unmount()
})

/** Two queues and w3 without one; dq.view and dq.focus answer when the test says so */
function slowHost(focus: () => unknown, viewOf: (root: string, answer: () => unknown) => unknown, listOf = (_focus: string, answer: () => unknown): unknown => answer()) {
  const Q = (root: string, name: string, project: string) => ({ root, name, project, front: 1, working: 0, done: 0, listening: true, error: '', hasLog: true })
  return mockHost({
    results: { 'workspace.readContext': { branch: 'b', displayName: '', terminals: [] } },
    requests: {
      'dq.focus': focus as any,
      'dq.list': ((input: any) => listOf(input?.focus ?? '', () => ({ queues: [Q('/a', 'app', 'p1'), Q('/b', 'api', 'p2')], sessions: [], focusProject: input?.focus === 'w1' ? 'p1' : input?.focus === 'w2' ? 'p2' : '' }))) as any,
      'dq.view': ((input: any) => viewOf(input.root, () => ({ root: input.root, flow: { in: 1, reduced: 0, front: 1, working: 0, done: 0 }, cards: [CARD('c1', input.root === '/a' ? 'App card' : 'API card')], others: [], listening: true, error: '' }))) as any
    }
  })
}
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms))

test('cards of the queue left behind never show under another queue', async () => {
  let id = 'w3'
  let release = () => {}
  const h = slowHost(() => ({ id }), (root, answer) => (root === '/a' ? new Promise((r) => (release = () => r(answer()))) : answer()))
  const view = await mount(panel, { host: h, locale: 'en-US' })
  id = 'w1'
  const one = view.emit('workspace.changed', PAIRED)
  await wait(40)
  assert.equal(view.find({ type: 'ListItem', label: 'App card' }), null)
  id = 'w2'
  const two = view.emit('workspace.changed', PAIRED)
  await wait(40)
  release()
  await Promise.all([one, two])
  assert.ok(view.find({ type: 'Heading', text: 'api' }), view.summary().join(' | '))
  assert.ok(view.find({ type: 'ListItem', label: 'API card' }), view.summary().join(' | '))
  assert.equal(view.find({ type: 'ListItem', label: 'App card' }), null)
  // While the next queue's cards are still loading, the cards on screen are not the ones left behind
  id = 'w1'
  const three = view.emit('workspace.changed', PAIRED)
  await wait(40)
  assert.ok(view.find({ type: 'Heading', text: 'app' }), view.summary().join(' | '))
  assert.equal(view.find({ type: 'ListItem', label: 'API card' }), null)
  // Loading, not "nothing for you"
  assert.ok(view.find({ type: 'Spinner' }), view.summary().join(' | '))
  assert.equal(view.find({ type: 'EmptyState' }), null)
  release()
  await three
  await view.settled()
  assert.ok(view.find({ type: 'ListItem', label: 'App card' }), view.summary().join(' | '))
  await view.unmount()
})

test('when the panel fails to read its own context, the worker id does not stand in for it', async () => {
  // The same workspace under the worker's name for it: taking it would read as a change and drop the pick
  let fail = false
  const Q = (root: string, name: string, project: string) => ({ root, name, project, front: 1, working: 0, done: 0, listening: true, error: '', hasLog: true })
  const h = mockHost({
    results: {
      'workspace.readContext': () => {
        if (fail) throw new Error('not now')
        return { workspaceId: 'w1', branch: 'b', displayName: 'w1', terminals: [] }
      }
    },
    requests: {
      'dq.focus': () => ({ id: 'repo::/w1' }),
      'dq.list': (input: any) => ({ queues: [Q('/a', 'app', 'p1'), Q('/b', 'api', 'p2')], sessions: [], focusProject: input?.focus === 'w1' ? 'p1' : '' }),
      'dq.view': (input: any) => ({ root: input.root, flow: { in: 1, reduced: 0, front: 1, working: 0, done: 0 }, cards: [CARD('c1', input.root === '/a' ? 'App card' : 'API card')], others: [], listening: true, error: '' })
    }
  })
  const view = await mount(panel, { host: h, locale: 'en-US' })
  await view.press({ type: 'ListItem', label: 'api' })
  fail = true
  await view.post('dq.focus', {})
  assert.ok(view.find({ type: 'ListItem', label: 'API card' }), view.summary().join(' | '))
  await view.unmount()
  const again = await mount(panel, { host: h, locale: 'en-US' })
  assert.ok(again.find({ type: 'ListItem', label: 'API card' }), again.summary().join(' | '))
  await again.unmount()
})

test('a slow queue list for an earlier workspace does not undo a later one', async () => {
  let id = 'w3'
  let release = () => {}
  const h = slowHost(() => ({ id }), (_root, answer) => answer(),
    (focus, answer) => (focus === 'w1' ? new Promise((r) => (release = () => r(answer()))) : answer()))
  const view = await mount(panel, { host: h, locale: 'en-US' })
  id = 'w1'
  const one = view.emit('workspace.changed', PAIRED)
  await wait(40)
  id = 'w2'
  const two = view.emit('workspace.changed', PAIRED)
  await wait(40)
  release()
  await Promise.all([one, two])
  await view.settled()
  assert.ok(view.find({ type: 'ListItem', label: 'API card' }), view.summary().join(' | '))
  await view.unmount()
})

test('a later check that finds no id does not drop an earlier answer', async () => {
  let n = 0
  const h = slowHost(() => {
    n++
    if (n === 1) return { id: 'w3' }
    if (n === 2) return wait(30).then(() => ({ id: 'w2' }))
    return { id: '' }
  }, (_root, answer) => answer())
  const view = await mount(panel, { host: h, locale: 'en-US' })
  await Promise.all([view.emit('workspace.changed', PAIRED), view.emit('workspace.changed', PAIRED)])
  await wait(60)
  await view.settled()
  assert.ok(view.find({ type: 'ListItem', label: 'API card' }), view.summary().join(' | '))
  await view.unmount()
})

test('queues without an event log are left out of Other projects', async () => {
  const Q = (root: string, name: string, project: string, hasLog: boolean) => ({ root, name, project, front: 0, working: 0, done: 0, listening: true, error: '', hasLog })
  const view = await mount(panel, { host: twoQueues({ id: 'w1' }, [Q('/c', 'web', 'p9', false)]), locale: 'en-US' })
  assert.ok(view.find({ type: 'ListItem', label: 'api' }), view.summary().join(' | '))
  assert.equal(view.find({ type: 'ListItem', label: 'web' }), null)
  await view.unmount()
})

test('after a failed first read, an event with the id last seen is not a change', async () => {
  let fail = true
  const Q = (root: string, name: string, project: string) => ({ root, name, project, front: 1, working: 0, done: 0, listening: true, error: '', hasLog: true })
  const h = mockHost({
    storage: { pinnedQueue: '/b', lastFocus: 'w1' },
    results: {
      'workspace.readContext': () => {
        if (fail) throw new Error('not yet')
        return { workspaceId: 'w1', branch: 'b', displayName: 'w1', terminals: [] }
      }
    },
    requests: {
      'dq.list': (input: any) => ({ queues: [Q('/a', 'app', 'p1'), Q('/b', 'api', 'p2')], sessions: [], focusProject: input?.focus === 'w1' ? 'p1' : '' }),
      'dq.view': (input: any) => ({ root: input.root, flow: { in: 1, reduced: 0, front: 1, working: 0, done: 0 }, cards: [CARD('c1', input.root === '/a' ? 'App card' : 'API card')], others: [], listening: true, error: '' })
    }
  })
  const view = await mount(panel, { host: h, locale: 'en-US' })
  assert.ok(view.find({ type: 'ListItem', label: 'API card' }), view.summary().join(' | '))
  fail = false
  await view.emit('workspace.changed', { context: { workspaceId: 'w1', branch: 'b', displayName: 'w1', terminals: [] } })
  assert.ok(view.find({ type: 'ListItem', label: 'API card' }), view.summary().join(' | '))
  assert.ok(view.find({ text: STALE_EN }), view.summary().join(' | '))
  await view.unmount()
})

test('a tip from a submit that answers after a focus change does not show', async () => {
  let answer: (v: { ok: boolean; message: string }) => void = () => undefined
  const ctx = { id: 'w1' }
  const view = await mount(panel, {
    host: mockHost({
      results: { 'workspace.readContext': () => ({ workspaceId: ctx.id, branch: 'b', displayName: ctx.id, terminals: [] }) },
      requests: {
        'dq.list': (input: any) => ({ queues: [{ root: '/a', name: 'app', project: 'p1', front: 1, working: 0, done: 0, listening: true, error: '', hasLog: true }], sessions: [], focusProject: input?.focus === 'w1' ? 'p1' : '' }),
        'dq.view': () => ({ root: '/a', flow: { in: 1, reduced: 0, front: 1, working: 0, done: 0 }, cards: [CARD('c1', 'App card')], others: [], listening: true, error: '' }),
        'dq.submit': () => new Promise((r) => (answer = r))
      }
    }),
    locale: 'en-US'
  })
  await view.press({ type: 'ListItem', label: 'App card' })
  await view.select({ label: 'Choice' }, 'b')
  const pressed = view.press({ text: 'Submit' })
  ctx.id = 'w3'
  setTimeout(() => answer({ ok: true, message: 'Late sent.' }), 20)
  await view.emit('workspace.changed', { context: { workspaceId: 'w3', branch: 'b', displayName: 'w3', terminals: [] } })
  await pressed
  assert.equal(view.find({ text: 'Late sent.' }), null, view.summary().join(' | '))
  await view.unmount()
})
