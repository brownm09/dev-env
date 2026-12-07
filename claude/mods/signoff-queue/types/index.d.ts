// The sign-off queue mod's state, and the JSON it reads from `signoff-queue.py --json` (dev-env#1477).

/** A readout comment, as `signoff-queue.py`'s `as_json` writes it. */
export type Readout = { url: string; body: string; digest: string }

/** One PR waiting for sign-off, as `signoff-queue.py`'s `as_json` writes it. */
export type QueueItem = {
  repo: string
  number: number
  url: string
  title: string
  state: string
  head: string
  labels: string[]
  status: 'ready' | 'approved' | 'no-readout' | 'no-box' | 'error'
  statusText: string
  stateLine: string
  error: string
  waiting: boolean
  readout: Readout | null
}

/** The queue as last built, shared across sessions through `$.store`. */
export type Snapshot = { at: number; items: QueueItem[]; error?: string }

/** What one answer wrote, for the line after it and the summary. */
export type Answer = { name: string; decision: string; notes: string[]; link: string }

/** The pane's passing state: work in progress, and the line saying what the last action did. */
export type View = { busy: string; flash: { text: string; isError: boolean } | null }

declare module 'claude-code' {
  interface PluginState {
    'signoff-queue': {
      snapshot: Shaped<Snapshot | null>
      answers: Shaped<Record<string, Answer>>
      view: View
    }
  }
}
