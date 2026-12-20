import { useState } from 'react'
import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { initialTab } from '../state'
import type { FifoData, ViewProps } from '../types'
import { CycleInspector, FifoView } from './Fifo'
import { readStimulus } from './bytes'

afterEach(cleanup)

it('links keyboard, sampled output, reset and table selection without a live request', async () => {
  // Synthetic projection for presentation only. Its digest is deliberately outside the closed fixture.
  const fifo = {
    stimulus_bytes: 1313, stimulus_sha256: 'a'.repeat(64), record_key: 'b'.repeat(64),
    trace: Array.from({ length: 18 }, (_, cycle) => ({
      cycle, operation_index: cycle, reset: cycle === 14, read: true, write: cycle !== 17, value: cycle,
      read_accepted: cycle !== 14, write_accepted: false,
      expected_empty: cycle === 14, observed_empty: cycle === 14, expected_full: cycle === 7, observed_full: cycle === 7,
      expected_data: cycle * 2, observed_data: cycle * 2,
    })),
  } as FifoData
  const session = new AbortController().signal
  function Fixture() {
    const [tab, navigate] = useState(initialTab('fifo'))
    const view = { tab, session, navigate } as ViewProps
    return <><FifoView view={view} fifo={fifo} /><CycleInspector view={view} fifo={fifo} /></>
  }
  const request = vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('Unexpected request'))
  try {
    render(<Fixture />)
    const cursor = screen.getByRole('button', { name: 'Cycle 8, data out 16' })
    expect(cursor).toHaveAttribute('aria-pressed', 'true')
    cursor.focus()
    await userEvent.keyboard('{ArrowRight}')
    expect(screen.getByRole('button', { name: 'Cycle 9, data out 18' })).toHaveFocus()
    await userEvent.click(screen.getByRole('button', { name: /Reset takes priority/ }))
    expect(screen.getByRole('heading', { name: 'Cycle 14' })).toBeVisible()
    const table = within(screen.getByRole('table'))
    expect(table.getAllByRole('row')).toHaveLength(19)
    await userEvent.click(table.getByRole('button', { name: 'Select cycle 17' }))
    expect(screen.getByRole('button', { name: 'Cycle 17, data out 34' })).toHaveAttribute('aria-pressed', 'true')
    await expect(readStimulus(fifo, session)).rejects.toThrow('Unrecognized recording')
    expect(request).not.toHaveBeenCalled()
  } finally { request.mockRestore() }
})
