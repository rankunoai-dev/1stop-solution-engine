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
      expect(api.submitFeedback).toHaveBeenCalledWith('conv-1', 'msg-1', 1)
    })
  })

  it('opens optional reason box on thumbs down and submits without reason', async () => {
    render(<FeedbackBar messageId="msg-1" conversationId="conv-1" />)
    fireEvent.click(screen.getByLabelText('Thumbs down'))
    expect(screen.getByLabelText('Feedback reason')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => {
      expect(api.submitFeedback).toHaveBeenCalledWith('conv-1', 'msg-1', -1)
    })
  })

  it('submits optional reason text on thumbs down', async () => {
    render(<FeedbackBar messageId="msg-1" conversationId="conv-1" />)
    fireEvent.click(screen.getByLabelText('Thumbs down'))
    fireEvent.change(screen.getByLabelText('Feedback reason'), {
      target: { value: 'Outdated deploy steps' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => {
      expect(api.submitFeedback).toHaveBeenCalledWith('conv-1', 'msg-1', -1, 'Outdated deploy steps')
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
    expect(screen.queryByLabelText('Thumbs up')).toBeNull()
    expect(api.submitFeedback).toHaveBeenCalledTimes(1)
  })
})
