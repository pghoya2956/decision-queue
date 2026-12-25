// Decision queue panel. The default view is a board (one line per group); pressing a card opens it to choose and
// submit. Text follows Orca's UI language (Korean for `ko*`, English otherwise) unless the Language setting says.
import {
  atom,
  Badge,
  Button,
  Callout,
  Card,
  Collapsible,
  EmptyState,
  env,
  Heading,
  host,
  Input,
  List,
  ListItem,
  Markdown,
  on,
  plugin,
  RadioGroup,
  read,
  Row,
  set,
  Spinner,
  Stack,
  Text,
  Textarea,
  type PanelContext
} from 'orca'
import { label, langOf, STRINGS, type Lang, type Strings } from './i18n.ts'
import type { NeedsPerson, QueueSummary, QueueView } from './protocol'

/** Card text shows as written. Escapes Markdown marks (like the ~ in 10-05~10-22) so they do not format */
export const md = (t: string): string => t.replace(/[\\`*_~[\]<>#|]/g, (m) => `\\${m}`)

const WORKING = new Set(['submitted', 'received', 'running', 'handoff'])
const DONE_SHOWN = 8

/** The Language setting as the worker last reported it (empty follows Orca's locale) */
const langSetting = atom('')
const curLang = (): Lang => langOf(env.locale, read(langSetting))
const T = (): Strings => STRINGS[curLang()]
const queues = atom<QueueSummary[] | null>(null)
const sessions = atom<NeedsPerson[]>([])
/** The workspace id in view and its project */
const focus = atom('')
const focusProject = atom('')
/** The workspace ids the worker matched, whether it is another machine's, and the SSH target setting */
const focusSeen = atom('')
const focusRemote = atom(false)
const remoteSsh = atom('')
const sshDraft = atom('')
/**
 * The queue picked under Other projects, kept in the plugin's storage so it survives closing the panel.
 * The pick stays while the workspace id stays the same, and is dropped when the id really changes (or the person
 * goes back to the project in view)
 */
const pinned = atom('')
/**
 * The pick and the last workspace id are written to storage directly and read once when the panel opens. A
 * persisted atom echoed an older write back over a newer one, so clearing the pick did not stick
 */
const PIN_KEY = 'pinnedQueue'
const FOCUS_KEY = 'lastFocus'
function store(key: string, value: string): void {
  void host.call('storage.set', { key, value }).catch(() => undefined)
}
async function stored(key: string): Promise<string> {
  const r = await host.call('storage.get', { key }).catch(() => null)
  return typeof r?.value === 'string' ? r.value : ''
}
function pin(root: string): void {
  set(pinned, root)
  store(PIN_KEY, root)
}
/**
 * Records the workspace id in view, also in storage. A paired host can report the same stale id on every reopen,
 * so only an id different from this one counts as a focus change, also across reopening the panel
 */
function seeFocus(id: string): void {
  set(focus, id)
  set(lastSeen, id)
  store(FOCUS_KEY, id)
}
/** The workspace id last seen, here or (until the first read) from storage. A change is an id different from it */
const lastSeen = atom('')
/** Settles when the stored pick and last id are read. Focus events wait for it so a late read never undoes them */
let ready: Promise<void> = Promise.resolve()
/** The queue to show (decided from the two above) */
const root = atom('')
/** The queue that matches the workspace in view, if any */
const focusRoot = atom('')
const view = atom<QueueView | null>(null)
/** The open card id. Empty shows the board */
const open = atom('')
const choice = atom('')
/** Words to send with the submit. Also used to ask without deciding */
const question = atom('')
const note = atom<{ ok: boolean; text: string } | null>(null)
const busy = atom(false)

/** Count the requests, so an answer that arrives after a later request is dropped */
let listTurn = 0
let viewTurn = 0

async function loadList(): Promise<void> {
  const turn = ++listTurn
  const r = await plugin.request('dq.list', { focus: read(focus), lang: curLang() })
  if (turn !== listTurn) return
  set(langSetting, r.language ?? '')
  set(queues, r.queues)
  set(sessions, r.sessions)
  set(focusProject, r.focusProject)
  set(focusSeen, r.focusSeen ?? '')
  set(focusRemote, r.focusRemote === true)
  set(remoteSsh, r.remoteSsh ?? '')
  const byFocus =
    r.queues.find((q) => r.focusRoot && q.root === r.focusRoot) ?? r.queues.find((q) => q.project && q.project === r.focusProject)
  set(focusRoot, byFocus?.root ?? '')
  const pick = r.queues.find((q) => q.root === read(pinned)) ?? byFocus
  if ((pick?.root ?? '') !== read(root)) {
    // Never show the cards of the queue left behind under the new queue's name
    set(open, '')
    set(view, null)
  }
  set(root, pick?.root ?? '')
  await loadView()
}

/**
 * The workspace id in view. On a desktop paired to another Orca the panel's context has no id (stablyai/orca#40723)
 * but the worker's does, so ask the worker then. Only then: the two can name one workspace in different forms
 */
async function idInView(given = ''): Promise<string> {
  if (given) return given
  try {
    const own = (await host.call('workspace.readContext'))?.workspaceId
    return own || (await plugin.request('dq.focus')).id
  } catch {
    // A failed read is not "no id": nothing is known, so nothing changes
    return ''
  }
}

/** Focus checks started, and the latest one that found an id: a slow answer never undoes a later one */
let focusTurn = 0
let focusDone = 0
async function onFocus(context: { workspaceId?: string } | null): Promise<void> {
  const turn = ++focusTurn
  const id = await idInView(context?.workspaceId)
  await ready
  if (!id || turn < focusDone) return
  focusDone = turn
  if (id === read(lastSeen)) {
    // The same id as before (say the first read failed): not a change, but now the panel knows it
    if (id === read(focus)) return
    seeFocus(id)
  } else moveFocus(id)
  await loadList()
}

/** The workspace id really changed: follow it, forget the pick and the last tip */
function moveFocus(id: string): void {
  seeFocus(id)
  pin('')
  set(note, null)
}

/** Picks a queue (empty goes back to the project in view). A new action clears the last tip */
function pick(root: string): Promise<void> {
  pin(root)
  set(note, null)
  return loadList()
}

async function loadView(): Promise<void> {
  const turn = ++viewTurn
  const r = read(root)
  if (!r) {
    set(view, null)
    return
  }
  const v = await plugin.request('dq.view', { root: r, lang: curLang() })
  if (turn !== viewTurn) return
  set(view, v)
  // If the open card left the front (after a submit), go back to the board
  if (read(open) && !v.cards.some((c) => c.id === read(open))) set(open, '')
}

function show(id: string): void {
  set(open, id)
  set(choice, '')
  set(question, '')
  set(note, null)
}

async function submit(): Promise<void> {
  const v = read(view)
  const c = v?.cards.find((x) => x.id === read(open))
  const key = read(choice)
  if (!v || !c || !key) return
  set(note, null)
  set(busy, true)
  try {
    const memo = read(question).trim()
    const at = read(focus)
    const r = await plugin.request('dq.submit', { root: v.root, id: c.id, choice: key, hash: c.hashes[key] ?? '', ...(memo ? { note: memo } : {}), lang: curLang() })
    // An answer that arrives after a focus change belongs to the workspace left behind
    if (read(focus) === at) set(note, { ok: r.ok, text: r.message })
    if (r.ok) {
      set(choice, '')
      set(question, '')
    }
    await loadView()
  } finally {
    set(busy, false)
  }
}

async function ask(): Promise<void> {
  const v = read(view)
  const c = v?.cards.find((x) => x.id === read(open))
  const q = read(question).trim()
  if (!v || !c || !q) return
  set(note, null)
  set(busy, true)
  try {
    const at = read(focus)
    const r = await plugin.request('dq.ask', { root: v.root, id: c.id, text: q, hashes: { ...c.hashes }, lang: curLang() })
    if (read(focus) === at) set(note, { ok: r.ok, text: r.message })
    if (r.ok) set(question, '')
    await loadView()
  } finally {
    set(busy, false)
  }
}

async function saveSsh(): Promise<void> {
  const v = read(sshDraft).trim()
  if (!v) return
  set(busy, true)
  try {
    const r = await plugin.request('dq.setSsh', { ssh: v, lang: curLang() })
    set(note, { ok: r.ok, text: r.message })
    if (r.ok) set(sshDraft, '')
    await loadList()
  } finally {
    set(busy, false)
  }
}

// The panel loads afresh each time it opens (a components panel closes when hidden). setup reads the current workspace each time
export function setup(ctx: PanelContext): void {
  set(note, null)
  ctx.subscriptions.push(plugin.on('dq.changed', () => void loadList()))
  ctx.subscriptions.push(on('workspace.changed', (e) => void onFocus(e.context)))
  ctx.subscriptions.push(plugin.on('dq.focus', () => void onFocus(null)))
  ready = (async () => {
    const [saved, seen, id] = await Promise.all([stored(PIN_KEY), stored(FOCUS_KEY), idInView()])
    set(pinned, saved)
    set(lastSeen, seen)
    // The first id after opening is the baseline. It is a change only when it differs from the id last seen
    if (id && seen && id !== seen) moveFocus(id)
    else if (id) seeFocus(id)
    else set(focus, '')
  })().catch(() => undefined)
  void ready.finally(() => void loadList())
}

function Others() {
  // Queues without an event log yet are left out here; the queue of the project in view shows even when empty
  const qs = (read(queues) ?? []).filter((x) => x.root !== read(root) && x.hasLog !== false)
  if (qs.length === 0) return null
  return (
    <Stack gap="xs">
      <Heading level={3}>{T().otherProjects}</Heading>
      <List label={T().otherProjects}>
        {qs.map((x) => (
          <ListItem
            title={x.name}
            description={T().otherLine(x.front, x.working)}
            icon="folder"
            onPress={() => pick(x.root)}
          />
        ))}
      </List>
    </Stack>
  )
}

/** When no queue matches: show the workspace ids the worker matched, dimmed, and an SSH target field for another machine's workspace */
function FocusHint() {
  const msg = read(note)
  return (
    <Stack gap="sm">
      {read(focusRemote) && !read(remoteSsh) && (
        <Card title={T().sshTitle} description={T().sshHint}>
          <Stack gap="xs">
            <Input
              label={T().sshTitle}
              labelHidden
              placeholder={T().sshPlaceholder}
              value={read(sshDraft)}
              onChange={(t) => set(sshDraft, t)}
              onSubmit={() => saveSsh()}
            />
            <Button size="sm" tone="accent" disabled={!read(sshDraft).trim() || read(busy)} onPress={saveSsh}>
              {T().save}
            </Button>
          </Stack>
        </Card>
      )}
      {msg && (
        <Callout tone={msg.ok ? 'success' : 'danger'} icon={msg.ok ? 'check' : 'warning'}>
          <Text size="sm">{msg.text}</Text>
        </Callout>
      )}
      <Text muted size="sm">{T().viewing(read(focusSeen))}</Text>
    </Stack>
  )
}

/** The queue tool was not found: show the two install lines */
function InstallHint() {
  return (
    <Stack gap="sm">
      <EmptyState title={T().noTool} description={T().noToolHint} icon="download" />
      <Markdown content={'```\n' + T().installLines + '\n```'} />
    </Stack>
  )
}

function Notes() {
  const v = read(view)
  const msg = read(note)
  return (
    <Stack gap="sm">
      {v && !v.listening && !v.missingTool && (
        <Callout tone="neutral" icon="info" title={T().notListening}>
          <Text size="sm">{T().notListeningHint}</Text>
        </Callout>
      )}
      {v?.error ? (
        <Callout tone="danger" icon="error" title={T().readFailed}>
          <Text size="sm">{v.error}</Text>
        </Callout>
      ) : null}
      {msg && (
        <Callout tone={msg.ok ? 'success' : 'danger'} icon={msg.ok ? 'check' : 'warning'}>
          <Text size="sm">{msg.text}</Text>
        </Callout>
      )}
    </Stack>
  )
}

function Board() {
  const qs = read(queues) ?? []
  const v = read(view)
  const waiting = read(sessions)
  const cards = v?.cards ?? []
  const working = (v?.others ?? []).filter((r) => WORKING.has(r.status))
  const finished = (v?.others ?? []).filter((r) => !WORKING.has(r.status))
  // A kept pick lists the other queues right under the line saying why, open, so moving is one press
  const kept = !!read(pinned) && read(root) === read(pinned) && read(root) !== read(focusRoot)
  return (
    <Stack gap="md">
      <Row justify="between">
        <Heading>{qs.find((x) => x.root === read(root))?.name ?? T().board}</Heading>
        {v && (
          <Row gap="xs">
            <Badge tone={cards.length ? 'warning' : 'success'}>{T().myTurn(cards.length)}</Badge>
            <Badge tone="accent">{T().working(working.length)}</Badge>
            <Badge>{T().finished(finished.length)}</Badge>
          </Row>
        )}
      </Row>
      {kept && (
        <Stack gap="xs">
          <Text muted size="sm">{T().staleFocus}</Text>
          <Others />
          <Button size="sm" variant="ghost" icon="collapse" onPress={() => pick('')}>
            {T().backToFocus}
          </Button>
        </Stack>
      )}
      <Notes />
      {waiting.length > 0 && (
        <Stack gap="xs">
          <Heading level={3}>{T().sessionsWaiting(waiting.length)}</Heading>
          <List label={T().sessionsWaiting(waiting.length)}>
          {waiting.map((s) => (
            <ListItem title={s.name} description={s.path} icon="agent" />
          ))}
        </List>
        </Stack>
      )}
      {!v ? (
        <Spinner label={T().loading} />
      ) : v.missingTool ? (
        <InstallHint />
      ) : cards.length === 0 ? (
        <EmptyState title={T().noCards} description={T().noCardsHint} icon="check" />
      ) : (
        <Stack gap="xs">
          <Heading level={3}>{T().myTurn(cards.length)}</Heading>
          <List label={T().myTurn(cards.length)}>
          {cards.map((c) => (
            <ListItem
              title={c.title}
              description={`${T().risky(label(T().kind, c.kind), label(T().risk, c.risk))}${c.who ? `, ${c.who}` : ''}`}
              icon="flag"
              onPress={() => show(c.id)}
            />
          ))}
        </List>
        </Stack>
      )}
      {working.length > 0 && (
        <Stack gap="xs">
          <Heading level={3}>{T().working(working.length)}</Heading>
          <List label={T().working(working.length)}>
          {working.map((r) => (
            <ListItem title={r.title} description={label(T().status, r.status)} icon="play" />
          ))}
        </List>
        </Stack>
      )}
      {finished.length > 0 && (
        <Stack gap="xs">
          <Heading level={3}>{T().finished(finished.length)}</Heading>
          <List label={T().finished(finished.length)}>
          {finished.slice(0, DONE_SHOWN).map((r) => (
            <ListItem title={r.title} description={`${label(T().status, r.status)}${r.at ? `, ${r.at.slice(0, 10)}` : ''}`} icon="check" />
          ))}
        </List>
        </Stack>
      )}
      {!kept && <Others />}
    </Stack>
  )
}

function Detail() {
  const v = read(view)
  const cards = v?.cards ?? []
  const i = cards.findIndex((x) => x.id === read(open))
  const c = cards[i]
  const picked = read(choice)
  const working = read(busy)
  if (!c) return <Board />
  const opt = c.options.find((o) => o.key === picked)
  const rec = c.options.find((o) => o.recommended)
  return (
    <Stack gap="sm">
      <Row justify="between">
        <Button size="sm" variant="ghost" icon="collapse" onPress={() => set(open, '')}>
          {T().board}
        </Button>
        <Text muted size="sm">{T().position(i + 1, cards.length)}</Text>
      </Row>
      <Notes />
      <Card title={c.title} description={`${T().risky(label(T().kind, c.kind), label(T().risk, c.risk))}${c.who ? T().from(c.who, c.where) : ''}`}>
        <Stack gap="sm">
          {c.whyNow && <Text>{c.whyNow}</Text>}
          {c.whyPerson && <Text>{T().whyPerson(c.whyPerson)}</Text>}
          {c.checked.length > 0 && (
            <Collapsible title={T().checked(c.checked.length)} defaultOpen>
              <Markdown content={c.checked.map((f) => `- ${md(f.fact)}${f.how ? `  \n  *${md(f.how)}*` : ''}`).join('\n')} />
            </Collapsible>
          )}
          {c.unknown.length > 0 && (
            <Collapsible title={T().unknown(c.unknown.length)}>
              <Markdown content={c.unknown.map((u) => `- ${md(u)}`).join('\n')} />
            </Collapsible>
          )}
          {c.quote && (
            <Collapsible title={T().quote}>
              <Markdown content={c.quote.split('\n').map((l) => `> ${md(l)}`).join('\n')} />
            </Collapsible>
          )}
        </Stack>
      </Card>
      <RadioGroup
        label={T().choice}
        value={picked}
        options={c.options.map((o) => ({ value: o.key, label: `${o.key}. ${o.label}${o.recommended ? T().recommended : ''}` }))}
        onChange={(k) => set(choice, k)}
      />
      {rec?.why && <Text muted size="sm">{T().whyRecommended(`${rec.key}. ${rec.label}`, rec.why)}</Text>}
      {opt && (
        <Callout tone="accent" icon="info" title={T().effect}>
          <Text size="sm">{opt.effect}</Text>
        </Callout>
      )}
      <Textarea
        label={T().noteLabel}
        placeholder={T().notePlaceholder}
        rows={3}
        value={read(question)}
        onChange={(t) => set(question, t)}
      />
      <Row gap="xs">
        <Button tone="accent" disabled={!picked || working} onPress={submit}>
          {working ? T().sending : T().submit}
        </Button>
        <Button variant="outline" disabled={!read(question).trim() || working} onPress={ask}>
          {T().askOnly}
        </Button>
        {picked && (
          <Button variant="ghost" disabled={working} onPress={() => set(choice, '')}>
            {T().cancel}
          </Button>
        )}
        {i + 1 < cards.length && (
          <Button variant="ghost" icon="expand" onPress={() => show(cards[i + 1]!.id)}>
            {T().nextCard}
          </Button>
        )}
      </Row>
      {c.thread.length > 0 && (
        <Collapsible title={T().thread(c.thread.length)} defaultOpen>
          <Markdown
            content={c.thread
              .map((t) => `**${t.from === 'hub' ? T().hub : t.from === 'me' ? T().me : t.from}**: ${md(t.text)}`)
              .join('\n\n')}
          />
        </Collapsible>
      )}
    </Stack>
  )
}

export default function Panel() {
  const qs = read(queues)
  if (qs === null) return <Spinner label={T().loading} />
  if (qs.length === 0) {
    return (
      <Stack gap="md">
        <EmptyState title={T().noQueues} description={T().noQueuesHint} icon="flag" />
        <FocusHint />
      </Stack>
    )
  }
  if (!read(root)) {
    return (
      <Stack gap="md">
        <EmptyState title={T().noQueueHere} description={T().noQueueHereHint} icon="flag" />
        <FocusHint />
        <Others />
      </Stack>
    )
  }
  return read(open) ? <Detail /> : <Board />
}
