import { render } from '@testing-library/react'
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

  it('allows https links on rankuno.com and our GitHub organisation', () => {
    const { container } = render(
      <SafeMarkdown text="[internal](https://docs.rankuno.com/a) and [repo](https://github.com/rankunoai-dev/1stop)" />,
    )
    const links = Array.from(container.querySelectorAll('a'))
    expect(links).toHaveLength(2)
    expect(links[0]?.getAttribute('href')).toBe('https://docs.rankuno.com/a')
    expect(links[0]?.getAttribute('rel')).toContain('noopener')
    expect(links[1]?.getAttribute('href')).toBe('https://github.com/rankunoai-dev/1stop')
  })

  it('blocks arbitrary external https links and renders plain label text', () => {
    const { container } = render(
      <SafeMarkdown text="see [docs](https://example.com) and [evil](https://rankuno.com.evil.test)" />,
    )
    expect(container.querySelector('a')).toBeNull()
    expect(container.textContent).toContain('docs')
    expect(container.textContent).toContain('evil')
  })

  it('blocks GitHub links outside our organisation', () => {
    const { container } = render(
      <SafeMarkdown text="[a](https://github.com/evil/repo) [b](https://gist.github.com/rankunoai-dev/1) [c](https://github.com/)" />,
    )
    expect(container.querySelector('a')).toBeNull()
  })

  it('does not render javascript: links as anchors', () => {
    const { container } = render(
      <SafeMarkdown text="[click](javascript:alert(1))" />,
    )
    expect(container.querySelector('a')).toBeNull()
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
    expect(container.querySelector('script')).toBeNull()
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

  it('renders matching inline [n] citations as badges outside code', () => {
    const { container } = render(
      <SafeMarkdown
        text="Use deploy [1] and `arr[1]` not [9]."
        citations={[
          { label: 1, chunk_id: 'c1', tool: 'rae', title: 'Deploy', path: 'docs/deploy.md' },
        ]}
      />,
    )
    const badges = Array.from(container.querySelectorAll('sup.md-citation'))
    expect(badges).toHaveLength(1)
    expect(badges[0]?.textContent).toBe('[1]')
    expect(badges[0]?.getAttribute('title')).toContain('rae')
    expect(badges[0]?.getAttribute('title')).toContain('docs/deploy.md')
    expect(container.textContent).toContain('arr[1]')
    expect(container.textContent).toContain('[9]')
  })

  it('links a citation to its document in a new tab', () => {
    const url = 'https://docs.google.com/document/d/abc/edit'
    const { container } = render(
      <SafeMarkdown
        text="Yes [1], no [2]."
        citations={[
          { label: 1, chunk_id: 'a', title: 'Guide', url },
          { label: 2, chunk_id: 'b', title: 'Card', url: null },
        ]}
      />,
    )
    const links = container.querySelectorAll('a')
    expect(links).toHaveLength(1)
    expect(links[0]).toHaveAttribute('href', url)
    expect(links[0]).toHaveAttribute('target', '_blank')
    expect(container.textContent).toBe('Yes [1], no [2].')
  })

  it('links a marker that has no space before it at the end of a claim', () => {
    const url = 'https://github.com/acme/bot/blob/main/README.md'
    const { container } = render(
      <SafeMarkdown
        text={'Tracks brands[1].\nLists pages[1]\nUses arr[1] here'}
        citations={[{ label: 1, chunk_id: 'a', title: 'Readme', url }]}
      />,
    )
    expect(container.querySelectorAll('a')).toHaveLength(2)
    expect(container.textContent).toContain('arr[1] here')
  })
})
