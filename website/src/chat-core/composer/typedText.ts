/**
 * Which composer text is the person's own typing, letter for letter.
 *
 * In Approve for me, a dangerous command runs when the person asked for it, so text they did
 * not write must never be sent as theirs. A composer's text comes from many places: keys, a
 * suggestion, a widget's prefill, a card, dictation, a template, the optimizer, a recalled
 * message. Only an edit the browser reports as typing (or as a short paste, which nobody can
 * tell from typing) is recorded here, and only on top of text that was itself recorded or an
 * empty box. A write from any other place leaves the box holding text that is not the record,
 * so it does not count, and neither does what is typed after it until the box is empty again.
 * A source nobody listed therefore never counts.
 *
 * The record is what a send compares its finished text with: a quote, a file marker or an
 * expanded paste makes the two differ. It lives in this page only; a draft that comes back
 * after a reload is not typed. The server reads the mark as `TYPED_ONLY_META_KEY`
 * (`dashboard/turn_own_words.py`).
 */
import { shouldCollapse } from '../../utils/pasteTokens'
import { registerModuleStateReset } from '../../lib/moduleStateReset'

/** What a browser calls an edit made with the keyboard, an input method or a paste. Not a drop,
 *  not an undo or a redo (either can bring back text from another source). */
const TYPING = new Set([
  'insertText', 'insertCompositionText', 'insertFromComposition', 'insertReplacementText',
  'insertLineBreak', 'insertParagraph', 'insertFromPaste',
])

/** Records kept at most; one lives until its text is sent or its box is emptied. */
const MAX_RECORDS = 50

/** Per session, the whole text of its composer while all of it is typing. `''` is a chat with no session yet. */
const typed = new Map<string, string>()
/** The last record written. A new chat gets its session while the person types, and the text moves along. */
let last = ''

const keyOf = (slot: string | null | undefined): string => slot ?? ''

/** What one edit put in: the part between the common start and the common end. */
function inserted(before: string, after: string): string {
  let start = 0
  while (start < before.length && start < after.length && before[start] === after[start]) start++
  let end = 0
  while (end < before.length - start && end < after.length - start
    && before[before.length - 1 - end] === after[after.length - 1 - end]) end++
  return after.slice(start, after.length - end)
}

/** One edit the browser made in `slot`'s composer: the text before it, the text after it, and
 *  the event's own `inputType`. */
export function noteTypedEdit(slot: string | null | undefined, before: string, after: string, inputType: string | undefined): void {
  const key = keyOf(slot)
  const onRecord = !before.trim() || typed.get(key) === before || last === before
  typed.delete(key)
  last = ''
  const typing = !!inputType && (TYPING.has(inputType) || inputType.startsWith('delete'))
  // A paste long enough to become a chip is not a short one, also where chips are off.
  if (!onRecord || !typing || !after.trim() || shouldCollapse(inserted(before, after))) return
  typed.set(key, after)
  last = after
  if (typed.size > MAX_RECORDS) typed.delete(typed.keys().next().value as string)
}

/** Something else wrote `slot`'s composer through the browser's own insert, which looks like typing. */
export function forgetTyped(slot: string | null | undefined): void {
  typed.delete(keyOf(slot))
  last = ''
}

/** A send takes `slot`'s composer: whether `wire`, all the agent is about to read, is what the
 *  person typed there. The record goes with it. */
export function takeTyped(slot: string | null | undefined, wire: string): boolean {
  const text = typed.get(keyOf(slot)) ?? last
  forgetTyped(slot)
  return !!wire && text.trim() === wire
}

export function __resetTypedTextForTests(): void { typed.clear(); last = '' }
registerModuleStateReset(__resetTypedTextForTests)
