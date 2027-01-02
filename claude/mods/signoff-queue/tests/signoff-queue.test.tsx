// Tests for the sign-off queue mod (dev-env#1477), run against the engine with
// `claude plugin test claude/mods/signoff-queue`, or through
// `py -3 claude/scripts/tests/test_signoff_queue_mod.py`.
//
// `signoff-queue.py` is replaced by a fake answering `$.process.run` the way the script's
// `--json`, `--approve` and `--request-changes` modes do; those modes, and the real merge gate
// accepting what `--approve` writes, are tested in `claude/scripts/tests/test_signoff_queue.py`.
// Here: what the mod draws, and exactly what it hands the script on each press.
import { expect, mock, test } from 'claude-code/testing'
import type { Engine } from 'claude-code/testing'
import type { On } from 'claude-code'

import type { QueueItem, Sessions, Switchyard } from '../types'

const HEAD = 'a1b2c3d4e5f60718293a4b5c6d7e8f9012345678'
const NEWER = '0f0e0d0c0b0a09080706050403020100ffeeddcc'
const DIGEST = 'd'.repeat(64)

// The directions `/signoff` Step 3 writes for the PR page, and those in readouts posted before dev-env#1494.
const DIRECTIONS = 'Tick the box to approve on GitHub, or answer in the Claude session; either one records the approval.\nTo request changes, reply below.'
const OLD_DIRECTIONS = 'Tick the box to approve on GitHub, or answer in the Claude session. Request changes: reply below.'

function readout(head: string, directions = DIRECTIONS): string {
  return (
    `## Sign-off readout for \`${head.slice(0, 7)}\`\n\n- [ ] **Approve merge** for \`${head.slice(0, 7)}\`\n\n${directions}\n\n` +
    `<!-- design-signoff-readout: sha=${head} -->\n\n## Design decisions\n\n### Pane, not page\n\nTradeoff text.\n\n` +
    '<details>\n<summary>Full review</summary>\n\nFolded review text.\n\n</details>\n'
  )
}

function item(repo: string, number: number, over: Partial<QueueItem> = {}): QueueItem {
  const url = `https://github.com/${repo}/pull/${number}`
  return {
    repo, number, url, title: `PR ${number}`, state: 'open', head: HEAD, labels: [], status: 'ready',
    statusText: 'readout posted, waiting for your answer', stateLine: 'Open: the merge is blocked until you approve',
    error: '', waiting: true, readout: { url: `${url}#issuecomment-1`, body: readout(HEAD), digest: DIGEST }, ...over,
  }
}

const THREE = [
  item('brownm09/dev-env', 1463),
  item('brownm09/dev-env', 1464),
  item('merickvaughn/lifting-logbook', 12, {
    state: 'merged', labels: ['signoff-pending'],
    stateLine: 'Merged, not yet signed off by you (labelled signoff-pending)',
  }),
]

type Run = { argv: readonly string[]; stdin?: string }

/** What `$.process.run` resolves for a script that printed `stdout` and exited with `exitCode`. */
const printed = (stdout: string, exitCode: number) =>
  ({ exitCode, stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false })

/** The fake script: `--json` lists `items` (and Switchyard's waits and the waiting sessions, when
 * given); the action modes answer from `act` (default: success). */
function fakeScript(on: On, items: QueueItem[], act?: (run: Run) => object, switchyard?: Switchyard, sessions?: Sessions) {
  const runs: Run[] = []
  on('session.info', () => ({ value: { platform: 'windows' } as never }))
  on('process.run', (_, e) => {
    const run = { argv: e.argv, stdin: e.init?.stdin }
    runs.push(run)
    const a = e.argv
    let reply: object
    if (a.includes('--sessions')) reply = { ok: true, sessions: sessions ?? { entries: [], note: '' } }
    else if (a.includes('--json')) reply = { ok: true, items, ...(switchyard ? { switchyard } : {}), ...(sessions ? { sessions } : {}) }
    else if (act) reply = act(run)
    else if (a.includes('--approve')) {
      const it = items.find(x => `${x.repo}#${x.number}` === a[a.indexOf('--approve') + 1])
      reply = { ok: true, decision: 'Approved', notes: ['ticked Approve merge in the readout'], link: it?.readout?.url,
                item: it && { ...it, status: 'approved', waiting: false, labels: [] } }
    } else reply = { ok: true, decision: 'Changes requested', notes: ['posted your words as a reply'], link: 'https://github.com/c' }
    return { value: printed(JSON.stringify(reply), 'ok' in reply && reply.ok ? 0 : 1) }
  })
  return runs
}

async function start($: Engine, on: On, isInteractive = true) {
  on('command.register', () => ({ value: { command: 'signoff-queue' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  await $.session.start({ cwd: '/', surface: isInteractive ? 'desktop' : null, isInteractive })
}

const PANE = {
  plugin: 'signoff-queue', component: 'Pane', requestId: 'signoff-queue',
  props: { title: 'Sign-off queue', isFocused: true, bodyColumns: 100, placement: 'dock', scroll: { offset: 0, bodyRows: 60 }, view: {} },
} as const

const BAND = {
  plugin: 'signoff-queue', component: 'AbovePrompt', requestId: 'band',
  props: { hasSurvey: false, isCollapsed: false, isWorking: false, maxRows: 4, bodyColumns: 100, scroll: { offset: 0, bodyRows: 4 }, view: {} },
} as const

const SURFACES = ['desktop', 'terminal'] as const

test('the row above the prompt counts what waits', async ($, on) => {
  mock.clock(on)
  mock.store(on)
  fakeScript(on, [...THREE.slice(0, 2), item('brownm09/dev-env', 9, { waiting: false, status: 'approved' })])
  await start($, on)
  for (const surface of SURFACES) {
    const band = await $.ui.mount({ ...BAND, surface })
    expect((await band.find({ type: 'Text', text: /Sign-off/ }))?.text).toBe('Sign-off: 2 PRs wait for you ')
    expect(await band.find({ key: 'open' })).toBeDefined()
    await band.unmount()
  }
})

test('an empty queue draws no row', async ($, on) => {
  mock.clock(on)
  mock.store(on)
  fakeScript(on, [])
  await start($, on)
  const band = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect(await band.find({ type: 'Text', text: /Sign-off/ })).toBeUndefined()
  await band.unmount()
})

for (const surface of SURFACES) {
  test(`three PRs take one screen and one action each (${surface})`, async ($, on) => {
    mock.clock(on)
    mock.store(on)
    const runs = fakeScript(on, THREE)
    await start($, on)
    const ui = await $.ui.mount({ ...PANE, surface })

    // Screen 1: the readout's top part, the folded review linked, not drawn.
    expect((await ui.find({ type: 'Text', text: /1 of 3/ }))?.text).toContain('1 of 3')
    const md = (await ui.find({ type: 'Markdown' }))?.text ?? ''
    expect(md).toContain('Pane, not page')
    expect(md).not.toContain('Folded review text')
    expect(md).not.toContain('design-signoff-readout')
    expect(md).not.toContain('**Approve merge** for') // the button ticks it; a drawn box would do nothing
    expect(md).not.toMatch(/\n\n\n/)
    expect(md).toContain('[Full review, findings disposition and tests](https://github.com/brownm09/dev-env/pull/1463#issuecomment-1)')
    // The readout's directions for the PR page point at the pane's controls instead.
    expect(md).not.toContain('Tick the box')
    expect(md).not.toContain('reply below')
    expect(md).toContain('In this pane, answer with the controls above.')
    expect(md).toContain('To request changes, type in the Request changes field above.')
    // What each control writes is said beside it.
    expect((await ui.find({ type: 'Text', text: /^Ticks the Approve merge box/ }))?.text)
      .toBe('Ticks the Approve merge box in your readout on GitHub, the record the merge gate reads.')
    expect(await ui.find({ type: 'Text', text: 'Writes nothing: the PR stays in the queue, and you can go back to it from the top of the pane.' })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: 'Posts your words as a reply on the PR. Once it is changed, its new readout brings it back here.' })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: /Approve merge ticks the readout's box/ })).toBeUndefined() // the old dim line
    await ui.press({ key: 'approve' })
    const approve = runs.find(r => r.argv.includes('--approve'))
    expect(approve?.argv.slice(3)).toEqual(['--approve', 'brownm09/dev-env#1463', '--head', HEAD, '--shown', DIGEST])

    // Screen 2: one press of Hold writes nothing.
    expect((await ui.find({ type: 'Text', text: /2 of 3/ }))?.text).toContain('2 of 3')
    expect((await ui.find({ type: 'Text', text: /Approved: brownm09\/dev-env#1463/ }))?.text).toContain('ticked Approve merge')
    const before = runs.length
    await ui.press({ key: 'hold' })
    expect(runs.length).toBe(before)

    // Screen 3: the request typed in the open field, posted with Enter.
    expect((await ui.find({ type: 'Text', text: /3 of 3/ }))?.text).toContain('3 of 3')
    expect((await ui.find({ type: 'Text', text: /^Merged, / }))?.text)
      .toContain('Merged, not yet signed off by you (labelled signoff-pending)')
    // A merged PR's approve says what approving does now.
    expect((await ui.find({ key: 'approve' }))?.props.label).toBe('Approve (already merged)')
    expect((await ui.find({ type: 'Text', text: /The PR has merged/ }))?.text).toBe(
      'The PR has merged, so this records your sign-off: it ticks the Approve merge box in your readout on GitHub and removes the signoff-pending label.',
    )
    // ...and Request changes says it can't stop the merge (dev-env#1505).
    expect((await ui.find({ type: 'Text', text: /^Posts your words/ }))?.text).toBe(
      "Posts your words as a reply on the PR. The PR has already merged, so this can't stop or undo the merge: the reply asks for a follow-up issue.",
    )
    await ui.input({ key: `changes-merickvaughn/lifting-logbook#12@${HEAD}`, text: 'Rename the column.' })
    const changes = runs.find(r => r.argv.includes('--request-changes'))
    expect(changes?.argv.slice(3)).toEqual(['--request-changes', 'merickvaughn/lifting-logbook#12', '--head', HEAD])
    expect(changes?.stdin).toBe('Rename the column.')

    // The summary: decisions counted apart from the Hold, which wrote nothing, then what each answer wrote.
    expect(await ui.find({ type: 'Text', text: 'End of the queue.' })).toBeDefined()
    expect((await ui.find({ type: 'Text', text: /^Of 3/ }))?.text).toBe(
      'Of 3: 2 decided, 1 held. Nothing was written for it: it stays in the queue, and Go back below answers it now.',
    )
    expect((await ui.find({ type: 'Text', text: /2\. brownm09\/dev-env#1464: Held/ }))?.text).toContain('nothing written')
    expect((await ui.find({ key: 'back-1' }))?.props.label).toBe('Go back')
    await ui.unmount()
  })
}

// dev-env#1501: an answer moves on, so the pane says so first, and every answered PR can be reopened.

test('before the first answer the pane says it moves on and how to come back', async ($, on) => {
  mock.clock(on)
  mock.store(on)
  fakeScript(on, THREE)
  await start($, on)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({
    type: 'Text', text: 'After an answer the pane moves to the next PR. Each PR you answer gets a button at the top to go back to it.',
  })).toBeDefined()
  expect(await ui.find({ key: 'back-0' })).toBeUndefined()
  await ui.press({ key: 'hold' })
  expect((await ui.find({ key: 'back-0' }))?.props.label).toBe('1. dev-env#1463 (Held)')
  await ui.unmount()
})

for (const surface of SURFACES) {
  test(`a held PR is reopened and answered without Start over (${surface})`, async ($, on) => {
    mock.clock(on)
    mock.store(on)
    const runs = fakeScript(on, THREE)
    await start($, on)
    const ui = await $.ui.mount({ ...PANE, surface })
    await ui.press({ key: 'hold' })
    expect((await ui.find({ type: 'Text', text: /2 of 3/ }))?.text).toContain('2 of 3')
    await ui.press({ key: 'back-0' })
    expect((await ui.find({ type: 'Text', text: /1 of 3/ }))?.text).toContain('1 of 3')
    expect((await ui.find({ type: 'Text', text: /You held this PR earlier/ }))?.text).toContain('nothing was written')
    await ui.press({ key: 'approve' })
    const approve = runs.find(r => r.argv.includes('--approve'))
    expect(approve?.argv.slice(3)).toEqual(['--approve', 'brownm09/dev-env#1463', '--head', HEAD, '--shown', DIGEST])
    // Back to the first PR not yet answered, with the held one now approved.
    expect((await ui.find({ type: 'Text', text: /2 of 3/ }))?.text).toContain('2 of 3')
    expect((await ui.find({ key: 'back-0' }))?.props.label).toBe('1. dev-env#1463 (Approved)')
    await ui.unmount()
  })
}

test('a held PR reopened can be left held with Back to the queue', async ($, on) => {
  mock.clock(on)
  mock.store(on)
  const runs = fakeScript(on, THREE)
  await start($, on)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'hold' })
  await ui.press({ key: 'back-0' })
  await ui.press({ key: 'queue' })
  expect((await ui.find({ type: 'Text', text: /2 of 3/ }))?.text).toContain('2 of 3')
  expect(runs.some(r => r.argv.includes('--approve'))).toBe(false)
  await ui.unmount()
})

test('an approved or change-requested PR reopens to what was written, linked on GitHub', async ($, on) => {
  mock.clock(on)
  mock.store(on)
  const runs = fakeScript(on, THREE)
  await start($, on)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'approve' })
  await ui.input({ key: `changes-brownm09/dev-env#1464@${HEAD}`, text: 'Shorter labels, please.' })
  expect((await ui.find({ type: 'Text', text: /3 of 3/ }))?.text).toContain('3 of 3')

  await ui.press({ key: 'back-0' })
  expect((await ui.find({ type: 'Text', text: /^Approved \(/ }))?.text).toBe('Approved (ticked Approve merge in the readout). See:')
  expect((await ui.find({ type: 'Link', text: 'your approved readout on GitHub' }))?.props.href).toBe('https://github.com/brownm09/dev-env/pull/1463#issuecomment-1')
  expect(await ui.find({ type: 'Text', text: 'The readout you approved, as posted on GitHub:' })).toBeDefined()
  expect((await ui.find({ type: 'Markdown' }))?.text).toContain('Pane, not page')
  expect(await ui.find({ key: 'approve' })).toBeUndefined() // nothing more is written from here

  await ui.press({ key: 'back-1' })
  expect((await ui.find({ type: 'Text', text: /^Changes requested \(/ }))?.text).toContain('posted your words as a reply')
  expect((await ui.find({ type: 'Link', text: 'your reply on GitHub' }))?.props.href).toBe('https://github.com/c')
  expect(await ui.find({ type: 'Text', text: 'Shorter labels, please.' })).toBeDefined()
  expect(await ui.find({ type: 'Input' })).toBeUndefined()

  const before = runs.length
  await ui.press({ key: 'queue' })
  expect((await ui.find({ type: 'Text', text: /3 of 3/ }))?.text).toContain('3 of 3')
  expect(runs.length).toBe(before)
  await ui.unmount()
})

test('a skipped PR reopened says it waits for a readout, not to answer it', async ($, on) => {
  mock.clock(on)
  mock.store(on)
  fakeScript(on, [item('brownm09/dev-env', 1463, { status: 'no-readout', readout: null }), ...THREE.slice(1)])
  await start($, on)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'skip' })
  await ui.press({ key: 'back-0' })
  expect(await ui.find({
    type: 'Text', text: 'You skipped this PR earlier, so nothing was written for it. It can be answered once its readout is posted.',
  })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /Answer it now/ })).toBeUndefined()
  await ui.unmount()
})

test('a readout posted before the template changed is reworded too', async ($, on) => {
  mock.clock(on)
  mock.store(on)
  const url = 'https://github.com/brownm09/dev-env/pull/1463'
  fakeScript(on, [item('brownm09/dev-env', 1463, { readout: { url: `${url}#issuecomment-1`, body: readout(HEAD, OLD_DIRECTIONS), digest: DIGEST } })])
  await start($, on)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect((await ui.find({ type: 'Markdown' }))?.text).toContain(
    'In this pane, answer with the controls above. To request changes, type in the Request changes field above.',
  )
  await ui.unmount()
})

test('a PR whose box is already ticked offers only to remove the label, and says so', async ($, on) => {
  mock.clock(on)
  mock.store(on)
  fakeScript(on, [item('brownm09/dev-env', 9, { status: 'approved', labels: ['signoff-pending'] })])
  await start($, on)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect((await ui.find({ key: 'approve' }))?.props.label).toBe('Remove the signoff-pending label')
  expect(await ui.find({ type: 'Text', text: "Your readout's box is already ticked on GitHub, so this removes the label and writes nothing else." })).toBeDefined()
  expect((await ui.find({ type: 'Text', text: /Its Approve merge checkbox is left out here/ }))?.text).toContain('it is already ticked.')
  await ui.unmount()
})

test('the script is the one beside the mod, run with pyw -3 on Windows', async ($, on) => {
  const clock = mock.clock(on)
  mock.store(on)
  const runs = fakeScript(on, THREE)
  await start($, on)
  await clock.settle()
  const argv = runs[0]?.argv ?? []
  expect(argv.slice(0, 2)).toEqual(['pyw', '-3']) // `py` from the desktop app flashes a console
  expect(argv[2]).toMatch(/[\\/]\.\.[\\/]\.\.[\\/]scripts[\\/]signoff-queue\.py$/)
  expect(argv[3]).toBe('--json')
})

test('a refused approval stays on the PR, says why, and shows the PR as GitHub has it now', async ($, on) => {
  mock.clock(on)
  mock.store(on)
  const moved = item('brownm09/dev-env', 1463, { head: NEWER, status: 'no-readout', readout: null })
  fakeScript(on, THREE, () => ({ ok: false, error: 'A new commit was pushed after the queue read this PR.', written: false, item: moved }))
  await start($, on)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'approve' })
  expect((await ui.find({ type: 'Text', text: /Not written/ }))?.text).toContain('A new commit was pushed')
  expect((await ui.find({ type: 'Text', text: /1 of 3/ }))?.text).toContain('1 of 3')
  // The new head has no readout, so only Skip is offered.
  expect(await ui.find({ key: 'approve' })).toBeUndefined()
  expect(await ui.find({ key: 'skip' })).toBeDefined()
  await ui.unmount()
})

test('an empty request is not posted', async ($, on) => {
  mock.clock(on)
  mock.store(on)
  const runs = fakeScript(on, THREE)
  await start($, on)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.input({ key: `changes-brownm09/dev-env#1463@${HEAD}`, text: '   ' })
  expect(runs.some(r => r.argv.includes('--request-changes'))).toBe(false)
  expect((await ui.find({ type: 'Text', text: /Say what to change/ }))).toBeDefined()
  await ui.unmount()
})

test('sessions share one build: a fresh one in the store is used, not rebuilt', async ($, on) => {
  const clock = mock.clock(on, { now: 1_000_000 })
  mock.store(on, { 'snapshot-4': { at: 1_000_000 - 60_000, items: THREE.slice(0, 1) } })
  const runs = fakeScript(on, THREE)
  await start($, on)
  await clock.settle()
  expect(runs.length).toBe(0)
  const band = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect((await band.find({ type: 'Text', text: /Sign-off/ }))?.text).toBe('Sign-off: 1 PR waits for you ')
  await band.unmount()
  // Ten minutes on, the build is stale and this session rebuilds it.
  await clock.advance(10 * 60 * 1000)
  expect(runs.filter(r => r.argv.includes('--json')).length).toBe(1)
})

test('a background read never changes the PR under the user: Approve sends what is drawn', async ($, on) => {
  const clock = mock.clock(on)
  mock.store(on)
  const items = [...THREE]
  const runs = fakeScript(on, items)
  await start($, on)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect((await ui.find({ type: 'Link', text: 'brownm09/dev-env#1463' }))).toBeDefined()
  // Another PR now sorts first, and 1463's readout was edited; the timer rebuilds the queue.
  const edited = item('brownm09/dev-env', 1463, { readout: { url: 'https://github.com/r', body: readout(NEWER), digest: 'e'.repeat(64) } })
  items.splice(0, items.length, item('brownm09/dev-env', 1500), edited, ...THREE.slice(1))
  await clock.advance(11 * 60 * 1000)
  expect(runs.filter(r => r.argv.includes('--json')).length).toBe(2)
  // The row above the prompt counts the newest read; the pane still draws the one the user is reading.
  const band = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect((await band.find({ type: 'Text', text: /Sign-off/ }))?.text).toBe('Sign-off: 4 PRs wait for you ')
  await band.unmount()
  expect((await ui.find({ type: 'Text', text: /1 of 3/ }))?.text).toContain('1 of 3')
  expect((await ui.find({ type: 'Link', text: 'brownm09/dev-env#1463' }))).toBeDefined()
  expect((await ui.find({ type: 'Text', text: /read again since this was drawn/ }))).toBeDefined()
  await ui.press({ key: 'approve' })
  const approve = runs.find(r => r.argv.includes('--approve'))
  expect(approve?.argv.slice(3)).toEqual(['--approve', 'brownm09/dev-env#1463', '--head', HEAD, '--shown', DIGEST])
  await ui.unmount()
})

test('two quick presses post one request', async ($, on) => {
  mock.clock(on)
  mock.store(on)
  const runs = fakeScript(on, THREE)
  await start($, on)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  const key = `changes-brownm09/dev-env#1463@${HEAD}`
  await Promise.all([ui.input({ key, text: 'Once.' }), ui.input({ key, text: 'Once.' })])
  expect(runs.filter(r => r.argv.includes('--request-changes')).length).toBe(1)
  await ui.unmount()
})

test('a failure after a write does not say nothing was written', async ($, on) => {
  mock.clock(on)
  mock.store(on)
  fakeScript(on, THREE, () => ({ ok: false, error: 'HTTP 502 removing the label.', written: true, item: null }))
  await start($, on)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'approve' })
  const line = (await ui.find({ type: 'Text', text: /HTTP 502/ }))?.text ?? ''
  expect(line).toContain('Not confirmed')
  expect(line).not.toContain('Not written')
  await ui.unmount()
})

test('a failed Refresh leaves the buttons working', async ($, on) => {
  mock.clock(on)
  mock.store(on)
  let builds = 0
  const runs: Run[] = []
  on('session.info', () => ({ value: { platform: 'windows' } as never }))
  on('process.run', (_, e) => {
    runs.push({ argv: e.argv })
    if (e.argv.includes('--json')) {
      builds += 1
      if (builds > 1) throw new Error('timed out')
      return { value: printed(JSON.stringify({ ok: true, items: THREE }), 0) }
    }
    return { value: printed(JSON.stringify({ ok: true, decision: 'Approved', notes: [], link: 'https://github.com/a' }), 0) }
  })
  await start($, on)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'refresh' })
  expect((await ui.find({ type: 'Text', text: /could not be read/ }))?.text).toContain('did not finish')
  await ui.press({ key: 'approve' })
  expect(runs.some(r => r.argv.includes('--approve'))).toBe(true)
  await ui.unmount()
})

test('a session nobody sees reads nothing and starts no timer', async ($, on) => {
  const clock = mock.clock(on)
  mock.store(on)
  const runs = fakeScript(on, THREE)
  await start($, on, false)
  await clock.advance(30 * 60 * 1000)
  expect(runs.length).toBe(0)
})

// dev-env#1656: Switchyard's waits on the user, shown and never acted on.

const WORKER_PR = 'https://github.com/brownm09/lifting-logbook/pull/40'
const WAITS: Switchyard = {
  note: '',
  entries: [
    { kind: 'merge', label: 'Merge wait', title: 'brownm09/lifting-logbook#40: Lint fix',
      question: 'Switchyard opened this PR and its gate passed it: review it, then merge or close it.',
      options: [], commands: [], links: [{ label: 'Pull request', url: WORKER_PR }], note: '' },
    { kind: 'escalation', label: 'Escalation', title: 'run run-7, item brownm09/lifting-logbook#31',
      question: 'The gate failed on lint. Check again, or skip that check? **not markdown**', options: ['retry', 'run-anyway'],
      commands: ['switchyard answer esc-12 retry', 'switchyard answer esc-12 run-anyway'],
      links: [{ label: 'Pull request', url: WORKER_PR },
        { label: 'Issue', url: 'https://github.com/brownm09/lifting-logbook/issues/31' }], note: '' },
  ],
}

for (const [label, items, text] of [
  ['with a sign-off', THREE.slice(0, 1), 'Sign-off: 1 PR waits for you · Switchyard: 2 waits '],
  ['alone', [], 'Switchyard: 2 waits '],
] as const) {
  test(`the row above the prompt counts Switchyard waits apart from sign-offs (${label})`, async ($, on) => {
    mock.clock(on)
    mock.store(on)
    fakeScript(on, [...items], undefined, WAITS)
    await start($, on)
    const band = await $.ui.mount({ ...BAND, surface: 'desktop' })
    expect((await band.find({ type: 'Text', text: /Switchyard/ }))?.text).toBe(text)
    expect(await band.find({ key: 'open' })).toBeDefined()
    await band.unmount()
  })
}

for (const surface of SURFACES) {
  test(`Switchyard waits show their question, options, commands and URLs, and nothing acts (${surface})`, async ($, on) => {
    mock.clock(on)
    mock.store(on)
    const runs = fakeScript(on, THREE.slice(0, 1), undefined, WAITS)
    await start($, on)
    const ui = await $.ui.mount({ ...PANE, surface })
    expect((await ui.find({ type: 'Text', text: /^Switchyard also waits/ }))?.text).toContain('2 times (not sign-offs)')
    await ui.press({ key: 'switchyard' })
    expect(await ui.find({ type: 'Text', text: '1. Merge wait: brownm09/lifting-logbook#40: Lint fix' })).toBeDefined()
    expect((await ui.find({ type: 'Link', text: WORKER_PR }))?.props.href).toBe(WORKER_PR)
    expect(await ui.find({ type: 'Text', text: '2. Escalation: run run-7, item brownm09/lifting-logbook#31' })).toBeDefined()
    // The question is plain text: it comes from a worker or an issue.
    expect(await ui.find({ type: 'Text', text: WAITS.entries[1]?.question })).toBeDefined()
    expect(await ui.find({ type: 'Markdown' })).toBeUndefined()
    expect(await ui.find({ type: 'Text', text: 'Options: retry, run-anyway' })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: '  $ switchyard answer esc-12 retry' })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: '  $ switchyard answer esc-12 run-anyway' })).toBeDefined()
    const issue = 'https://github.com/brownm09/lifting-logbook/issues/31'
    expect((await ui.find({ type: 'Link', text: issue }))?.props.href).toBe(issue)
    // Each URL says what it is: a PR and its issue are listed together.
    expect(await ui.find({ type: 'Text', text: 'Pull request: ' })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: 'Issue: ' })).toBeDefined()
    expect(await ui.find({ key: 'approve' })).toBeUndefined()
    // Back to the sign-offs, where the PR is as it was; the script was only ever asked to list.
    await ui.press({ key: 'back-signoff' })
    expect((await ui.find({ type: 'Text', text: /1 of 1/ }))?.text).toContain('1 of 1')
    expect(runs.every(r => r.argv.includes('--json'))).toBe(true)
    await ui.unmount()
  })
}

test('when Switchyard could not be read, the pane says why', async ($, on) => {
  mock.clock(on)
  mock.store(on)
  const note = 'switchyard is not on PATH, so its escalations and plan approvals are not listed.'
  fakeScript(on, [], undefined, { entries: [], note })
  await start($, on)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: 'Nothing awaits your sign-off.' })).toBeDefined()
  expect((await ui.find({ type: 'Text', text: /^Switchyard: / }))?.text).toBe(`Switchyard: ${note}`)
  expect(await ui.find({ key: 'switchyard' })).toBeUndefined()
  await ui.unmount()
})

test('a queue that cannot be built says why and offers Refresh', async ($, on) => {
  mock.clock(on)
  mock.store(on)
  on('session.info', () => ({ value: { platform: 'windows' } as never }))
  on('process.run', () => ({ value: printed(JSON.stringify({ ok: false, error: 'HTTP 401: Bad credentials' }), 1) }))
  await start($, on)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect((await ui.find({ type: 'Text', text: /could not be read/ }))?.text).toContain('HTTP 401')
  expect(await ui.find({ key: 'refresh' })).toBeDefined()
  await ui.unmount()
})

// dev-env#1655: Claude sessions waiting on the user's answer, shown and never acted on.

const HOST = 'local_9bdd6c9c-d229-4541-ae4e-e2f61277291b'
const ASKING: Sessions = {
  note: '',
  entries: [{
    id: HOST, link: `#${HOST}`, title: 'dev-env#1655: waiting sessions', cwd: 'C:/Git/dev-env', askedAt: '2026-12-22 14:05',
    questions: [{
      header: 'Merge', question: 'Merge #12 now, or wait for CI? **not markdown**', multiSelect: false,
      options: [{ label: 'Merge now (Recommended)', description: 'CI passed on the last commit' }, { label: 'Wait for CI', description: '' }],
    }],
  }],
}

test('the row above the prompt counts waiting sessions apart from sign-offs', async ($, on) => {
  mock.clock(on)
  mock.store(on)
  fakeScript(on, THREE.slice(0, 1), undefined, undefined, ASKING)
  await start($, on)
  const band = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect((await band.find({ type: 'Text', text: /Claude:/ }))?.text).toBe('Sign-off: 1 PR waits for you · Claude: 1 session waits for your answer ')
  await band.unmount()
})

for (const surface of SURFACES) {
  test(`a waiting session shows its link, question and options verbatim, and nothing acts (${surface})`, async ($, on) => {
    mock.clock(on)
    mock.store(on)
    const runs = fakeScript(on, THREE.slice(0, 1), undefined, undefined, ASKING)
    await start($, on)
    const ui = await $.ui.mount({ ...PANE, surface })
    expect(await ui.find({ type: 'Text', text: 'Claude sessions waiting: 1' })).toBeDefined()
    await ui.press({ key: 'sessions' })
    expect(await ui.find({ type: 'Text', text: '1. dev-env#1655: waiting sessions' })).toBeDefined()
    // A pane draws only URL links, so the app's session link is shown as text to paste.
    expect((await ui.find({ type: 'Text', text: /^Session link: / }))?.text)
      .toBe(`Session link: [dev-env#1655: waiting sessions](#${HOST})`)
    expect(await ui.find({ type: 'Text', text: 'Asked 2026-12-22 14:05 in C:/Git/dev-env' })).toBeDefined()
    // The question is plain text, as asked: a session wrote it.
    expect(await ui.find({ type: 'Text', text: 'Merge: Merge #12 now, or wait for CI? **not markdown**' })).toBeDefined()
    expect(await ui.find({ type: 'Markdown' })).toBeUndefined()
    expect(await ui.find({ type: 'Text', text: '- Merge now (Recommended): CI passed on the last commit' })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: '- Wait for CI' })).toBeDefined()
    expect(await ui.find({ key: 'approve' })).toBeUndefined()
    await ui.press({ key: 'back-signoff' })
    expect((await ui.find({ type: 'Text', text: /1 of 1/ }))?.text).toContain('1 of 1')
    expect(runs.every(r => r.argv.includes('--json'))).toBe(true)
    await ui.unmount()
  })
}

test('a session that stopped waiting is gone after the next build', async ($, on) => {
  const clock = mock.clock(on)
  mock.store(on)
  let sessions: Sessions = ASKING
  on('session.info', () => ({ value: { platform: 'windows' } as never }))
  on('process.run', () => ({ value: printed(JSON.stringify({ ok: true, items: [], sessions }), 0) }))
  await start($, on)
  const band = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect((await band.find({ type: 'Text', text: /Claude:/ }))?.text).toContain('1 session waits')
  await band.unmount()
  sessions = { entries: [], note: '' }
  await clock.advance(11 * 60 * 1000)
  const after = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect(await after.find({ type: 'Text', text: /Claude:/ })).toBeUndefined()
  await after.unmount()
})

// dev-env#1821: a dialog may close before a GitHub build ends, so the pane reads the waiting
// sessions on their own when it opens and on Refresh.

/** The fake script with a GitHub build that never ends; `--sessions` answers what `sessions` returns. */
function hangingBuild(on: On, sessions: () => object) {
  const runs: Run[] = []
  let readAt = 1_000_000
  on('session.info', () => ({ value: { platform: 'windows' } as never }))
  on('process.run', (_, e) => {
    runs.push({ argv: e.argv })
    if (!e.argv.includes('--sessions')) return new Promise(() => {})
    const reply = sessions() as { sessions?: Sessions }
    const stamped = reply.sessions ? { ...reply, sessions: { ...reply.sessions, readAt: readAt++ } } : reply
    return { value: printed(JSON.stringify(stamped), 0) }
  })
  return runs
}

const STORED = { 'snapshot-4': { at: 1_000_000 - 120_000, items: THREE } }

for (const surface of SURFACES) {
  test(`a dialog opened since the last build shows while GitHub is still being read (${surface})`, async ($, on) => {
    const clock = mock.clock(on, { now: 1_000_000 })
    mock.store(on, STORED)
    let open = false
    const runs = hangingBuild(on, () => ({ ok: true, sessions: open ? ASKING : { entries: [], note: '' } }))
    await start($, on)
    await clock.settle()
    const ui = await $.ui.mount({ ...PANE, surface })
    expect(await ui.find({ type: 'Text', text: 'Claude sessions waiting: not read yet' })).toBeDefined()

    open = true
    await ui.press({ key: 'refresh' })
    await clock.settle()
    expect((await ui.find({ type: 'Text', text: /^Working:/ }))?.text).toContain('Reading the queue from GitHub')
    await ui.press({ key: 'sessions' })
    expect(await ui.find({ type: 'Text', text: '1. dev-env#1655: waiting sessions' })).toBeDefined()

    // The dialog was answered: Refresh, pressed while that build still runs, drops it.
    open = false
    await ui.press({ key: 'refresh' })
    await clock.settle()
    expect(await ui.find({ type: 'Text', text: 'No Claude session is waiting for your answer.' })).toBeDefined()
    expect(runs.filter(r => r.argv.includes('--json')).length).toBe(1) // one build, however often Refresh is pressed
    await ui.unmount()
  })
}

test('/signoff-queue shows a waiting session before any build has finished, and the row counts it', async ($, on) => {
  const clock = mock.clock(on)
  mock.store(on)
  hangingBuild(on, () => ({ ok: true, sessions: ASKING }))
  await start($, on)
  await $.command.run({
    command: 'signoff-queue', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: false, columns: 100 },
  })
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'sessions' })
  expect(await ui.find({ type: 'Text', text: '1. dev-env#1655: waiting sessions' })).toBeDefined()
  await ui.unmount()
  const band = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect((await band.find({ type: 'Text', text: /Claude:/ }))?.text).toContain('1 session waits')
  await band.unmount()
})

test('a later build takes over from the sessions read on their own', async ($, on) => {
  const clock = mock.clock(on)
  mock.store(on)
  on('session.info', () => ({ value: { platform: 'windows' } as never }))
  // The read on its own finds the dialog; the build that follows it began before, the next one after it was answered.
  let builds = 0
  on('process.run', (_, e) => ({
    value: printed(JSON.stringify(e.argv.includes('--sessions')
      ? { ok: true, sessions: { ...ASKING, readAt: 500 } }
      : { ok: true, items: THREE, sessions: { entries: [], note: '', readAt: builds++ < 2 ? 400 : 600 } }), 0),
  }))
  await start($, on)
  const counts = async () => {
    const band = await $.ui.mount({ ...BAND, surface: 'desktop' })
    const text = (await band.find({ type: 'Text', text: /Sign-off/ }))?.text
    await band.unmount()
    return text
  }
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'refresh' })
  await clock.settle()
  expect(await counts()).toBe('Sign-off: 3 PRs wait for you · Claude: 1 session waits for your answer ')
  await clock.advance(11 * 60 * 1000)
  expect(await counts()).toBe('Sign-off: 3 PRs wait for you ')
  await ui.unmount()
})

test('a failed sessions read keeps the sessions last read and says so', async ($, on) => {
  const clock = mock.clock(on, { now: 1_000_000 })
  mock.store(on, STORED)
  let reply: object = { ok: true, sessions: ASKING }
  hangingBuild(on, () => reply)
  await start($, on)
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'refresh' })
  await clock.settle()
  reply = { ok: false, error: 'no Python' }
  await clock.advance(1000)
  await ui.press({ key: 'refresh' })
  await clock.settle()
  // Said on the PR's own screen too, before the sessions are opened.
  expect(await ui.find({ type: 'Text', text: 'Claude sessions waiting: 1 (may be wrong)' })).toBeDefined()
  await ui.press({ key: 'sessions' })
  expect(await ui.find({ type: 'Text', text: '1. dev-env#1655: waiting sessions' })).toBeDefined()
  expect((await ui.find({ type: 'Text', text: /^Note: / }))?.text).toBe('Note: The waiting sessions could not be read again: no Python')
  await ui.unmount()
})

// The two reads end at different times with different lists, so what each saw last decides (review of dev-env#1883).
const NONE = { entries: [], note: '' }
const readsByHand = (on: On) => {
  const pending: { kind: string; done: (reply: object) => void }[] = []
  on('session.info', () => ({ value: { platform: 'windows' } as never }))
  on('process.run', (_, e) => new Promise(resolve => {
    const kind = e.argv.includes('--sessions') ? 'sessions' : 'json'
    pending.push({ kind, done: reply => resolve({ value: printed(JSON.stringify(reply), 0) }) })
  }))
  return pending
}
// Anchored: a plain string matches inside a longer text, so "1" would pass for "1 (may be wrong)".
const count = (n: string) => ({ type: 'Text' as const, text: new RegExp(`^Claude sessions waiting: ${n}$`) })

test('a build that read the sessions after the separate read wins, though both began together', async ($, on) => {
  const clock = mock.clock(on, { now: 1_000_000 })
  mock.store(on, STORED)
  const pending = readsByHand(on)
  await start($, on)
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'refresh' })
  await clock.settle()
  await clock.advance(1000)
  pending.find(p => p.kind === 'sessions')?.done({ ok: true, sessions: { ...NONE, readAt: 1_000_500 } })
  await clock.settle()
  expect(await ui.find(count('0'))).toBeDefined()
  await clock.advance(50_000)
  pending.find(p => p.kind === 'json')?.done({ ok: true, items: THREE, sessions: { ...ASKING, readAt: 1_050_000 } })
  await clock.settle()
  expect(await ui.find(count('1'))).toBeDefined()
  await ui.unmount()
})

test('a failed sessions read does not hide the list a later build brings', async ($, on) => {
  const clock = mock.clock(on, { now: 1_000_000 })
  mock.store(on, STORED)
  const pending = readsByHand(on)
  await start($, on)
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'refresh' })
  await clock.settle()
  pending.find(p => p.kind === 'sessions')?.done({ ok: false, error: 'no Python' })
  await clock.settle()
  expect(await ui.find(count('0 \\(may be wrong\\)'))).toBeDefined()
  await ui.press({ key: 'sessions' })
  expect(await ui.find({ type: 'Text', text: /^Note: / })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /^No Claude session/ })).toBeUndefined()
  await ui.press({ key: 'back-signoff' })
  await clock.advance(50_000)
  pending.find(p => p.kind === 'json')?.done({ ok: true, items: THREE, sessions: { ...ASKING, readAt: 1_050_000 } })
  await clock.settle()
  expect(await ui.find(count('1'))).toBeDefined()
  await ui.unmount()
})

test('an older sessions read that ends last does not replace a newer one', async ($, on) => {
  const clock = mock.clock(on, { now: 1_000_000 })
  mock.store(on, STORED)
  const pending = readsByHand(on)
  await start($, on)
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'refresh' })
  await clock.settle()
  await clock.advance(5000)
  await ui.press({ key: 'refresh' })
  await clock.settle()
  const [older, newer] = pending.filter(p => p.kind === 'sessions')
  newer?.done({ ok: true, sessions: { ...ASKING, readAt: 1_005_000 } })
  await clock.settle()
  expect(await ui.find(count('1'))).toBeDefined()
  older?.done({ ok: true, sessions: { ...NONE, readAt: 1_000_000 } })
  await clock.settle()
  expect(await ui.find(count('1'))).toBeDefined()
  await ui.unmount()
})

test('a failed build does not bring back the sessions an older mod shared', async ($, on) => {
  const clock = mock.clock(on, { now: 1_000_000 })
  // No `readAt`: a session still running the mod from before dev-env#1821 wrote this build.
  mock.store(on, { 'snapshot-4': { at: 900_000, items: THREE, sessions: ASKING } })
  const pending = readsByHand(on)
  await start($, on)
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'refresh' })
  await clock.settle()
  await clock.advance(1000)
  pending.find(p => p.kind === 'sessions')?.done({ ok: true, sessions: { ...NONE, readAt: 1_000_500 } })
  pending.find(p => p.kind === 'json')?.done({ ok: false, error: 'gh' })
  await clock.settle()
  expect(await ui.find(count('0'))).toBeDefined()
  await clock.advance(5000)
  await ui.press({ key: 'refresh' })
  await clock.settle()
  for (const p of pending.slice(2)) p.done({ ok: false, error: 'no Python' })
  await clock.settle()
  expect(await ui.find(count('0 \\(may be wrong\\)'))).toBeDefined()
  await ui.unmount()
})

test('a build an older mod shared after this read is drawn', async ($, on) => {
  const clock = mock.clock(on, { now: 1_000_000 })
  mock.store(on, { 'snapshot-4': { at: 999_000, items: THREE, sessions: ASKING } })
  const pending = readsByHand(on)
  await start($, on)
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'refresh' })
  await clock.settle()
  pending.find(p => p.kind === 'sessions')?.done({ ok: true, sessions: { ...NONE, readAt: 998_000 } })
  await clock.settle()
  expect(await ui.find(count('1'))).toBeDefined()
  await ui.unmount()
})

test('an older read that ends last does not clear or replace a newer failure', async ($, on) => {
  const clock = mock.clock(on, { now: 1_000_000 })
  mock.store(on, STORED)
  const pending = readsByHand(on)
  await start($, on)
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  for (let k = 0; k < 4; k++) {
    await ui.press({ key: 'refresh' })
    await clock.settle()
    await clock.advance(5000)
  }
  const [first, second, third, newest] = pending.filter(p => p.kind === 'sessions')
  second?.done({ ok: true, sessions: { ...ASKING, readAt: 1_005_100 } })
  newest?.done({ ok: false, error: 'no Python' })
  await clock.settle()
  expect(await ui.find(count('1 \\(may be wrong\\)'))).toBeDefined()
  first?.done({ ok: false, error: 'stopped after 45 seconds' })
  await clock.settle()
  expect(await ui.find(count('1 \\(may be wrong\\)'))).toBeDefined()
  third?.done({ ok: true, sessions: { ...ASKING, readAt: 1_010_100 } })
  await clock.settle()
  expect(await ui.find(count('1 \\(may be wrong\\)'))).toBeDefined()
  await ui.unmount()
})

test('while the sessions are being read, neither screen says that none waits', async ($, on) => {
  const clock = mock.clock(on, { now: 1_000_000 })
  mock.store(on, STORED)
  const pending = readsByHand(on)
  await start($, on)
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find(count('not read yet'))).toBeDefined()
  await ui.press({ key: 'sessions' })
  expect(await ui.find({ type: 'Text', text: /^No Claude session/ })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: 'The waiting sessions have not been read yet.' })).toBeDefined()
  await ui.press({ key: 'refresh' })
  await clock.settle()
  expect(await ui.find({ type: 'Text', text: /^No Claude session/ })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: 'Checking for waiting sessions...' })).toBeDefined()
  await ui.press({ key: 'back-signoff' })
  expect(await ui.find(count('checking'))).toBeDefined()
  pending.find(p => p.kind === 'sessions')?.done({ ok: true, sessions: { ...ASKING, readAt: 1_000_500 } })
  await clock.settle()
  expect(await ui.find(count('1'))).toBeDefined()
  await ui.press({ key: 'refresh' })
  await clock.settle()
  expect(await ui.find(count('1 \\(checking\\)'))).toBeDefined()
  await ui.unmount()
})

test('"checking" stays until the newest read ends, whichever way an older one does', async ($, on) => {
  const clock = mock.clock(on, { now: 1_000_000 })
  mock.store(on, STORED)
  const pending = readsByHand(on)
  await start($, on)
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  for (let k = 0; k < 3; k++) {
    await ui.press({ key: 'refresh' })
    await clock.settle()
    await clock.advance(5000)
  }
  const [first, second, newest] = pending.filter(p => p.kind === 'sessions')
  first?.done({ ok: true, sessions: { ...NONE, readAt: 1_000_100 } })
  await clock.settle()
  expect(await ui.find(count('checking'))).toBeDefined()
  second?.done({ ok: false, error: 'no Python' })
  await clock.settle()
  expect(await ui.find(count('checking'))).toBeDefined()
  newest?.done({ ok: true, sessions: { ...NONE, readAt: 1_010_100 } })
  await clock.settle()
  expect(await ui.find(count('0'))).toBeDefined()
  await ui.unmount()
})

test('a read cut off by a reload does not leave the pane saying "checking"', async ($, on) => {
  const clock = mock.clock(on, { now: 1_000_000 })
  mock.store(on, STORED)
  const pending = readsByHand(on)
  await start($, on)
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'refresh' })
  await clock.settle()
  expect(await ui.find(count('checking'))).toBeDefined()
  expect(pending.length).toBe(2)
  // A reload runs `session.start` again, and `$.state` outlives it.
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  await clock.settle()
  expect(await ui.find(count('not read yet'))).toBeDefined()
  await ui.unmount()
})

test('the waiting-sessions row is there before they are read, so Approve merge does not move when they are', async ($, on) => {
  const clock = mock.clock(on, { now: 1_000_000 })
  mock.store(on, { 'snapshot-4': { at: 1_000_000, items: THREE } })
  const pending = readsByHand(on)
  await start($, on)
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  const row = await ui.find(count('not read yet'))
  expect(row?.props.wrap).toBe('truncate-end') // one line however narrow the pane, as the text changes
  expect(await ui.find({ key: 'sessions' })).toBeDefined()
  await ui.press({ key: 'refresh' })
  await clock.settle()
  pending.find(p => p.kind === 'sessions')?.done({ ok: true, sessions: { ...ASKING, readAt: 1_000_500 } })
  await clock.settle()
  expect(await ui.find(count('1'))).toBeDefined()
  await ui.unmount()
})

test('the desktop app draws no hotkeys, since they do not register there; the terminal keeps them', async ($, on) => {
  mock.clock(on)
  mock.store(on)
  fakeScript(on, THREE, undefined, WAITS, ASKING)
  await start($, on)
  for (const surface of SURFACES) {
    const hot = surface === 'terminal'
    const ui = await $.ui.mount({ ...PANE, surface })
    const keyOn = async (key: string) => (await ui.find({ key }))?.props.hotkey
    for (const [key, letter] of [['approve', 'a'], ['hold', 'h'], ['refresh', 'r'], ['switchyard', 'w'], ['sessions', 'c']] as const) {
      expect(await keyOn(key)).toBe(hot ? letter : undefined)
    }
    await ui.press({ key: 'sessions' })
    expect(await keyOn('back-signoff')).toBe(hot ? 'q' : undefined)
    await ui.press({ key: 'back-signoff' })
    await ui.unmount()
  }
})

test('an answer pressed while the queue is being read writes nothing and says to press again', async ($, on) => {
  const clock = mock.clock(on, { now: 1_000_000 })
  mock.store(on, STORED)
  const runs = hangingBuild(on, () => ({ ok: true, sessions: { entries: [], note: '' } }))
  await start($, on)
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'refresh' })
  await clock.settle()
  for (const key of ['hold', 'approve']) {
    await ui.press({ key })
    expect((await ui.find({ type: 'Text', text: /^Nothing was done/ }))?.text).toContain('was still being read from GitHub')
    expect(await ui.find({ type: 'Text', text: '1 of 3: PR 1463' })).toBeDefined()
  }
  expect(runs.some(r => r.argv.includes('--approve'))).toBe(false)
  // Dimmed, Refresh looked switched off to a tester, though it works even now.
  expect((await ui.find({ key: 'refresh' }))?.props.dimColor).toBeUndefined()
  await ui.unmount()
})

test('the PR list has one PR per line, and the title and its links have lines of their own', async ($, on) => {
  mock.clock(on)
  mock.store(on)
  fakeScript(on, THREE)
  await start($, on)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  for (const line of ['1. dev-env#1463 (current)', '2. dev-env#1464 (waiting)', '3. lifting-logbook#12 (waiting)']) {
    expect(await ui.find({ type: 'Text', text: line })).toBeDefined()
  }
  // A text beside a link splits into columns when it wraps, so the title is one text with no link in its row.
  expect(await ui.find({ type: 'Text', text: '1 of 3: PR 1463' })).toBeDefined()
  expect(await ui.find({ type: 'Link', text: 'brownm09/dev-env#1463' })).toBeDefined()
  await ui.unmount()
})
