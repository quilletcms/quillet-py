// Regenerates tests/fixtures/heading-markdown.json from quillet-js's renderer.
//
//   node scripts/heading_fixture.mjs ../quillet-js
//
// Each Markdown document in tests/fixtures/heading-markdown.cases.json is rendered
// with `renderMarkdown(markdown, { headingIds: true })`, and the id of every
// `<h2`/`<h3` in the output is recorded in order. The footnotes section is cut
// first: its `h2` is the renderer's own "Footnotes" label, not a heading of the
// document, and the Python renderer does not write one.
//
// Run `npm run build` in quillet-js first if its dist/ is stale.

import { readFile, writeFile } from 'node:fs/promises'
import { dirname, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const js = process.argv[2]
if (!js) {
  console.error('usage: node scripts/heading_fixture.mjs <path to quillet-js>')
  process.exit(2)
}

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const fixtures = resolve(root, 'tests/fixtures')
const { renderMarkdown } = await import(pathToFileURL(resolve(js, 'dist/core/index.js')).href)

const cases = JSON.parse(await readFile(resolve(fixtures, 'heading-markdown.cases.json'), 'utf8'))
const out = []
for (const markdown of cases) {
  const html = (await renderMarkdown(markdown, { headingIds: true })).replace(
    /<section data-footnotes[\s\S]*?<\/section>/g,
    '',
  )
  const ids = [...html.matchAll(/<h[23] id="([^"]*)"/g)].map((match) => match[1])
  out.push({ markdown, ids })
}
await writeFile(resolve(fixtures, 'heading-markdown.json'), `${JSON.stringify(out, null, 2)}\n`)
console.log(`${out.length} cases written`)
