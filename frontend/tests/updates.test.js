import test from 'node:test'
import assert from 'node:assert/strict'
import { compareRelease } from '../src/updates.js'

const release = { tag_name: 'v2.10.0', assets: [{ name: 'CodeLens-AI-Windows-x64.zip', state: 'uploaded' }] }

test('offer only newer Windows builds and construct a trusted download URL', () => {
  assert.equal(compareRelease('2.9.9', release).href,
    'https://github.com/Harish0789/CodeLens-AI/releases/download/v2.10.0/CodeLens-AI-Windows-x64.zip')
  for (const local of ['2.10.0', '2.10.1', '3.0.0']) {
    assert.equal(compareRelease(local, release).newer, false)
    assert.equal(compareRelease(local, release).href, null)
  }
  assert.equal(compareRelease('2.2.0', { ...release, assets: [] }).href, null)
})

test('reject draft, pre-release and unexpected tag formats', () => {
  for (const change of [{ draft: true }, { prerelease: true }, { tag_name: 'v3.0.0/../../x' }]) {
    assert.throws(() => compareRelease('2.2.0', { ...release, ...change }))
  }
})
