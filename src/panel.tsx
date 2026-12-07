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
 * Paired Orca hosts may not report focus changes, so the pick stays until the workspace id really changes to one
 * that matches another queue (or the person goes back to the project in view)
 */
const pinned = atom('')
/** The stored copy of the pick, read once when the panel opens. Kept apart from pinned so a late storage echo never overrides a newer pick */
const savedPin = atom('pinnedQueue', '', { persist: 'storage' })
function pin(root: string): void {
  set(pinned, root)
  set(savedPin, root)
}
/** The queue to show (decided from the two above) */
const root = atom('')
const view = atom<QueueView | null>(null)
/** The open card id. Empty shows the board */
const open = atom('')
const choice = atom('')
/** Words to send with the submit. Also used to ask without deciding */
const question = atom('')
const note = atom<{ ok: boolean; text: string } | null>(null)
const busy = atom(false)

/** focusMoved: the workspace id in view changed since the last list */
async function loadList(focusMoved = false): Promise<void> {
  const r = await plugin.request('dq.list', { focus: read(focus), lang: curLang() })
  set(langSetting, r.language ?? '')
  set(queues, r.queues)
  set(sessions, r.sessions)
  set(focusProject, r.focusProject)
  set(focusSeen, r.focusSeen ?? '')
  set(focusRemote, r.focusRemote === true)
  set(remoteSsh, r.remoteSsh ?? '')
  const byFocus =
    r.queues.find((q) => r.focusRoot && q.root === r.focusRoot) ?? r.queues.find((q) => q.project && q.project === r.focusProject)
  // A new workspace id that matches another queue replaces the pick. One that matches no queue keeps it
  if (focusMoved && byFocus && byFocus.root !== read(pinned)) pin('')
  const pick = r.queues.find((q) => q.root === read(pinned)) ?? byFocus
  if (pick?.root !== read(root)) set(open, '')
  set(root, pick?.root ?? '')
  await loadView()
}

/** Paired Orca hosts can send workspace.changed without a workspaceId: then read the context again and judge by that */
async function onFocus(context: { workspaceId?: string } | null): Promise<void> {
  let id = context?.workspaceId ?? ''
  if (!id) id = (await host.call('workspace.readContext').catch(() => null))?.workspaceId ?? ''
  if (!id || id === read(focus)) return
  set(focus, id)
  await loadList(true)
}

async function loadView(): Promise<void> {
  const r = read(root)
  if (!r) {
    set(view, null)
    return
  }
  const v = await plugin.request('dq.view', { root: r, lang: curLang() })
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
  set(busy, true)
  try {
    const memo = read(question).trim()
    const r = await plugin.request('dq.submit', { root: v.root, id: c.id, choice: key, hash: c.hashes[key] ?? '', ...(memo ? { note: memo } : {}), lang: curLang() })
    set(note, { ok: r.ok, text: r.message })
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
  set(busy, true)
  try {
    const r = await plugin.request('dq.ask', { root: v.root, id: c.id, text: q, hashes: { ...c.hashes }, lang: curLang() })
    set(note, { ok: r.ok, text: r.message })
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
  set(pinned, read(savedPin))
  ctx.subscriptions.push(plugin.on('dq.changed', () => void loadList()))
  ctx.subscriptions.push(on('workspace.changed', (e) => void onFocus(e.context)))
  void host
    .call('workspace.readContext')
    .then((c) => set(focus, c?.workspaceId ?? ''), () => undefined)
    .finally(() => void loadList())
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
            onPress={() => {
              pin(x.root)
              return loadList()
            }}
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
  return (
    <Stack gap="md">
      <Row justify="between">
        <Heading>{qs.find((x) => x.root === read(root))?.name ?? T().board}</Heading>
        <Row gap="xs">
          <Badge tone={cards.length ? 'warning' : 'success'}>{T().myTurn(cards.length)}</Badge>
          <Badge tone="accent">{T().working(working.length)}</Badge>
          <Badge>{T().finished(finished.length)}</Badge>
        </Row>
      </Row>
      {read(pinned) && (
        <Button size="sm" variant="ghost" icon="collapse" onPress={() => {
            pin('')
            return loadList()
          }}>
          {T().backToFocus}
        </Button>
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
      {v?.missingTool ? (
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
      <Others />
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
