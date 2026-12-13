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

/** One of Switchyard's waits on the user, as `signoff-queue.py`'s `build_waits` writes it
 * (dev-env#1656): shown only, since Switchyard is answered from a terminal. `label` says what kind
 * of wait it is and each link what its URL is, in the script's words, so the two never differ. */
export type SwitchyardWait = {
  kind: 'merge' | 'escalation' | 'capacity' | 'plan'
  label: string
  title: string
  question: string
  options: string[]
  commands: string[]
  links: SwitchyardLink[]
  note: string
}

/** A wait's URL and what it is: "Pull request", "Issue" or "Link". */
export type SwitchyardLink = { label: string; url: string }

/** Switchyard's waits, and `note`: why any are missing (empty when none are). */
export type Switchyard = { entries: SwitchyardWait[]; note: string }

/** The queue as last built, shared across sessions through `$.store`. `at`: when it was built;
 * `claimedAt`: when a session claimed its rebuild, so others wait for it. */
export type Snapshot = { at: number; items: QueueItem[]; switchyard?: Switchyard; error?: string; claimedAt?: number }

/** What one answer wrote, for the line after it and the summary; `text`, the change request posted,
 * shown when the PR is reopened (dev-env#1501). */
export type Answer = { name: string; decision: string; notes: string[]; link: string; text?: string }

/** The pane's passing state: an answer being written (`busy`), the pane's own rebuild (`reading`),
 * the line saying what the last action did, and `open`, the answered PR the user went back to (its
 * `repo#number@head`), drawn instead of the next unanswered one (dev-env#1501). */
export type View = {
  busy: string
  reading: boolean
  flash: { text: string; isError: boolean } | null
  open?: string | null
  /** Drawing Switchyard's waits instead of a PR (dev-env#1656). */
  switchyard?: boolean
}

declare module 'claude-code' {
  interface PluginState {
    'signoff-queue': {
      latest: Shaped<Snapshot | null>
      snapshot: Shaped<Snapshot | null>
      answers: Shaped<Record<string, Answer>>
      view: Shaped<View>
    }
  }
}
