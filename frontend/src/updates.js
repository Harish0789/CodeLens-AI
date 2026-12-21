const repo = 'Harish0789/CodeLens-AI'
export const releases = 'https://github.com/' + repo + '/releases'
const zip = 'CodeLens-AI-Windows-x64.zip'

function version(text) {
  if (!/^v?\d{1,8}\.\d{1,8}\.\d{1,8}$/.test(text)) throw new Error('Unrecognized version')
  return text.replace(/^v/, '').split('.').map(Number)
}

export function compareRelease(current, release) {
  const tag = release.tag_name
  if (release.draft || release.prerelease || !tag?.startsWith('v')) throw new Error('No stable release')
  const local = version(current)
  const remote = version(tag)
  const first = remote.findIndex((part, i) => part !== local[i])
  const newer = first !== -1 && remote[first] > local[first]
  // Construct the link ourselves. Never follow a URL supplied in release metadata.
  const available = newer && release.assets?.some(a => a.name === zip && a.state === 'uploaded')
  return { tag, newer, href: available ? releases + '/download/' + tag + '/' + zip : null }
}

export async function checkRelease(current) {
  const response = await fetch('https://api.github.com/repos/' + repo + '/releases/latest', {
    referrerPolicy: 'no-referrer', credentials: 'omit', cache: 'no-store', signal: AbortSignal.timeout(10000),
  })
  if (!response.ok) throw new Error('GitHub unavailable')
  return compareRelease(current, await response.json())
}
