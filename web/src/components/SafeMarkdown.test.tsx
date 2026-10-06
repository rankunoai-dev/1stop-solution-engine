import { render, screen } from '@testing-library/react'
import { SafeMarkdown } from './SafeMarkdown'

describe('SafeMarkdown', () => {
  it('renders plain text unchanged', () => {
    const { container } = render(<SafeMarkdown text="Hello world" />)
    expect(container.textContent).toBe('Hello world')
  })

  it('renders bold via **text**', () => {
    const { container } = render(<SafeMarkdown text="this is **bold** text" />)
    const strong = container.querySelector('strong')
    expect(strong).not.toBeNull()
    expect(strong?.textContent).toBe('bold')
  })

  it('renders inline code via backticks', () => {
    const { container } = render(<SafeMarkdown text="run `npm install` now" />)
    const code = container.querySelector('code')
    expect(code).not.toBeNull()
    expect(code?.textContent).toBe('npm install')
  })

  it('renders https links as <a> elements', () => {
    const { container } = render(
      <SafeMarkdown text="see [docs](https://example.com) here" />,
    )
    const a = container.querySelector('a')
    expect(a).not.toBeNull()
    expect(a?.getAttribute('href')).toBe('https://example.com')
    expect(a?.getAttribute('rel')).toContain('noopener')
  })

  it('does not render javascript: links as anchors', () => {
    const { container } = render(
      <SafeMarkdown text="[click](javascript:alert(1))" />,
    )
    expect(container.querySelector('a')).toBeNull()
    // The link text should still be visible
    expect(container.textContent).toContain('click')
  })

  it('does not render data: links as anchors', () => {
    const { container } = render(
      <SafeMarkdown text="[img](data:text/html,<h1>xss</h1>)" />,
    )
    expect(container.querySelector('a')).toBeNull()
  })

  it('renders raw <script> text as text, never as a DOM element', () => {
    const { container } = render(
      <SafeMarkdown text="<script>alert(1)</script>" />,
    )
    // No script element should be present
    expect(container.querySelector('script')).toBeNull()
    // The text should appear verbatim
    expect(container.textContent).toContain('<script>')
  })

  it('renders raw <img> tag as text, never as an image', () => {
    const { container } = render(
      <SafeMarkdown text='<img src="x" onerror="alert(1)">' />,
    )
    expect(container.querySelector('img')).toBeNull()
    expect(container.textContent).toContain('<img')
  })

  it('renders fenced code blocks as <pre><code>', () => {
    const text = 'before\n```\nconst x = 1\n```\nafter'
    const { container } = render(<SafeMarkdown text={text} />)
    const pre = container.querySelector('pre')
    expect(pre).not.toBeNull()
    expect(pre?.querySelector('code')?.textContent).toContain('const x = 1')
  })
})
