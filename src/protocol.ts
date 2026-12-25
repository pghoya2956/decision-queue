// The contract between the panel and the worker. Both read this file.
export {}

export type Fact = { fact: string; how: string }
/** why: why this option is recommended (empty on older cards and on options that are not recommended) */
export type Option = { key: string; label: string; recommended: boolean; effect: string; why: string }
export type Card = {
  id: string
  kind: string
  risk: string
  title: string
  whyNow: string
  /** Why a person decides this and the hub cannot. Empty on cards from before 0.5.0 */
  whyPerson: string
  who: string
  where: string
  quote: string
  checked: Fact[]
  unknown: string[]
  options: Option[]
  hashes: Record<string, string>
  thread: { from: string; text: string }[]
}
export type Flow = { in: number; reduced: number; front: number; working: number; done: number }
export type QueueSummary = {
  root: string
  /** Project name. When two queues share a name, the worktree folder name is added */
  name: string
  /** Project id (matched against the workspace in view) */
  project: string
  front: number
  working: number
  done: number
  listening: boolean
  error: string
  /** The queue tool was not found for this queue */
  missingTool?: boolean
  /** The queue has an event log (.decision-queue/events.jsonl). Queues without one are left out of Other projects */
  hasLog?: boolean
}
/** One card that is not in front of the person (running, done and so on) */
export type Row = { id: string; title: string; kind: string; status: string; at: string }
/** A workspace Orca marks as needing a person (an agent waits for permission) */
export type NeedsPerson = { name: string; path: string; state: string }
export type QueueView = {
  root: string
  flow: Flow
  cards: Card[]
  others: Row[]
  listening: boolean
  error: string
  /** The queue tool was not found: the panel shows the install lines instead of an error */
  missingTool?: boolean
}
/** The panel's language, sent with each request so the worker's messages match it */
export type LangInput = { lang?: 'en' | 'ko' }

declare module 'orca' {
  interface PluginRequests {
    /** Summaries of the decision queue projects this Orca sees */
    'dq.list': {
      input: { focus?: string } & LangInput
      output: {
        queues: QueueSummary[]
        sessions: NeedsPerson[]
        /** Project id of the workspace in view */
        focusProject: string
        /** The queue whose path matches the workspace in view (empty if none). The panel uses the picked queue, then this, then focusProject */
        focusRoot?: string
        /** The workspace ids the worker matched (the panel's and its own). Shown when no queue matches */
        focusSeen?: string
        /** The workspace in view belongs to another machine */
        focusRemote?: boolean
        /** The "SSH target for remote workspaces" setting */
        remoteSsh?: string
        /** The "Language" setting: empty follows Orca, or en, ko */
        language?: string
      }
    }
    /** The workspace id in view as the worker reads it (empty if unknown), for a panel whose own context has no id */
    'dq.focus': { output: { id: string } }
    /** Write the "SSH target for remote workspaces" setting and find workspaces again */
    'dq.setSsh': { input: { ssh: string } & LangInput; output: { ok: boolean; message: string } }
    /** The cards in front of the person for one queue */
    'dq.view': { input: { root: string } & LangInput; output: QueueView }
    /** Record the person's choice with the queue tool's submit. note is the text sent with it (left out when empty) */
    'dq.submit': {
      input: { root: string; id: string; choice: string; hash: string; note?: string } & LangInput
      output: { ok: boolean; message: string }
    }
    /** Diagnostics: the workspaces this Orca passed and the SSH target's answer */
    'dq.diag': {
      output: { workspaces: { id: string; projectId: string; name: string; path: string; hostId: string | null }[]; remoteSsh: string; probe: { code: number; stdout: string; stderr: string }; places: string[]; context: unknown }
    }
    /** Record a question about a card with the queue tool's event ask. hashes are the option hashes this panel showed (if the question is a decision, they are the shown record) */
    'dq.ask': { input: { root: string; id: string; text: string; hashes?: Record<string, string> } & LangInput; output: { ok: boolean; message: string } }
  }
  interface PluginPanelEvents {
    /** The queue log changed */
    'dq.changed': { root: string }
    /** The workspace in view changed, as the worker sees it */
    'dq.focus': Record<string, never>
  }
}
