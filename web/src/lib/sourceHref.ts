const SOURCE_HOSTS = ['github.com', 'docs.google.com', 'drive.google.com']

/** Address of a cited document if it is safe to link to, else null. */
export function sourceHref(url: string | null | undefined): string | null {
  if (!url) return null
  try {
    const parsed = new URL(url)
    return parsed.protocol === 'https:' && SOURCE_HOSTS.includes(parsed.hostname) ? url : null
  } catch {
    return null
  }
}
