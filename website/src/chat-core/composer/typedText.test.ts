import { describe, expect, it } from 'vitest'
import { forgetTyped, noteTypedEdit, takeTyped } from './typedText'

const type = (slot: string | null, before: string, after: string, inputType: string | undefined = 'insertText') =>
  noteTypedEdit(slot, before, after, inputType)

describe('typedText', () => {
  it('counts keys, an input method, a line break, a deletion and a short paste', () => {
    let text = ''
    for (const [next, how] of [
      ['delete the ', 'insertText'], ['delete the old', 'insertCompositionText'], ['delete the old\n', 'insertLineBreak'],
      ['delete the old', 'deleteContentBackward'], ['delete the old folder', 'insertFromPaste'],
    ]) { type('a', text, next, how); text = next }
    expect(takeTyped('a', 'delete the old folder')).toBe(true)
  })

  it('compares with what the agent reads, so anything added to the message takes the mark off', () => {
    type('a', '', 'look at this')
    expect(takeTyped('a', '> quoted\n\nlook at this')).toBe(false)
  })

  it('answers once: the same text put back by something else is not typed', () => {
    type('a', '', 'yes')
    expect(takeTyped('a', 'yes')).toBe(true)
    expect(takeTyped('a', 'yes')).toBe(false)
  })

  it('never counts an edit it cannot name, nor any edit after it until the box is empty', () => {
    noteTypedEdit('a', '', 'x', undefined)
    type('a', 'x', 'xy')
    expect(takeTyped('a', 'xy')).toBe(false)
    noteTypedEdit('a', '', 'x', 'historyUndo')
    type('a', 'x', ''); type('a', '', 'z')
    expect(takeTyped('a', 'z')).toBe(true)
  })

  it('drops the record when the browser\'s own insert wrote text for something else', () => {
    type('a', 'draft', 'a better draft')
    type('a', '', 'draft'); type('a', 'draft', 'a better draft')
    forgetTyped('a')
    expect(takeTyped('a', 'a better draft')).toBe(false)
  })

  it('keeps each chat\'s record, and follows the text into the chat that opens while they type', () => {
    type('a', '', 'for a'); type('b', '', 'for b')
    expect([takeTyped('a', 'for a'), takeTyped('a', 'for b')]).toEqual([true, false])
    type(null, '', 'first'); type('new', 'first', 'first message')
    expect(takeTyped('new', 'first message')).toBe(true)
  })
})
