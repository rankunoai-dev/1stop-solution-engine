import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { FeedbackBar } from './FeedbackBar'

// Mock the api module so we don't make real HTTP calls
vi.mock('../api/client', () => ({
  api: {
    submitFeedback: vi.fn(() => Promise.resolve({ ok: true })),
  },
}))

import { api } from '../api/client'

describe('FeedbackBar', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('renders thumbs up and thumbs down buttons', () => {
    render(<FeedbackBar messageId="msg-1" conversationId="conv-1" />)
    expect(screen.getByLabelText('Thumbs up')).toBeTruthy()
    expect(screen.getByLabelText('Thumbs down')).toBeTruthy()
  })

  it('calls submitFeedback with rating 1 on thumbs up click', async () => {
    render(<FeedbackBar messageId="msg-1" conversationId="conv-1" />)
    fireEvent.click(screen.getByLabelText('Thumbs up'))
    await waitFor(() => {
      expect(api.submitFeedback).toHaveBeenCalledWith('conv-1', 1, undefined)
    })
  })

  it('calls submitFeedback with rating -1 on thumbs down click', async () => {
    render(<FeedbackBar messageId="msg-1" conversationId="conv-1" />)
    fireEvent.click(screen.getByLabelText('Thumbs down'))
    await waitFor(() => {
      expect(api.submitFeedback).toHaveBeenCalledWith('conv-1', -1, undefined)
    })
  })

  it('shows confirmation text after successful submission', async () => {
    render(<FeedbackBar messageId="msg-1" conversationId="conv-1" />)
    fireEvent.click(screen.getByLabelText('Thumbs up'))
    await waitFor(() => {
      expect(screen.getByText(/thanks for your feedback/i)).toBeTruthy()
    })
  })

  it('does not submit twice on double click', async () => {
    render(<FeedbackBar messageId="msg-1" conversationId="conv-1" />)
    const btn = screen.getByLabelText('Thumbs up')
    fireEvent.click(btn)
    await waitFor(() => screen.getByText(/thanks for your feedback/i))
    // After submission the buttons are gone — clicking again would throw
    expect(screen.queryByLabelText('Thumbs up')).toBeNull()
    expect(api.submitFeedback).toHaveBeenCalledTimes(1)
  })
})
