import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const en = JSON.parse(readFileSync(new URL('../locales/en.json', import.meta.url), 'utf8'))
const ru = JSON.parse(readFileSync(new URL('../locales/ru.json', import.meta.url), 'utf8'))

function flattenKeys(obj, prefix = '') {
  const out = {}
  for (const [k, v] of Object.entries(obj)) {
    const key = prefix ? `${prefix}.${k}` : k
    if (v && typeof v === 'object' && !Array.isArray(v)) {
      Object.assign(out, flattenKeys(v, key))
    } else {
      out[key] = v
    }
  }
  return out
}

function placeholders(str) {
  const matches = String(str).match(/\{[a-zA-Z0-9_]+\}/g) || []
  return [...new Set(matches)].sort()
}

describe('i18n locale parity (en <-> ru)', () => {
  const enFlat = flattenKeys(en)
  const ruFlat = flattenKeys(ru)

  it('has identical keys in en.json and ru.json with non-empty values', () => {
    const enKeys = Object.keys(enFlat).sort()
    const ruKeys = Object.keys(ruFlat).sort()
    const missingInRu = enKeys.filter((k) => !(k in ruFlat))
    const extraInRu = ruKeys.filter((k) => !(k in enFlat))

    assert.deepEqual(missingInRu, [], `Missing keys in ru.json: ${missingInRu.join(', ')}`)
    assert.deepEqual(extraInRu, [], `Extra keys in ru.json: ${extraInRu.join(', ')}`)

    for (const [key, val] of Object.entries(ruFlat)) {
      assert.equal(typeof val, 'string', `ru.json key ${key} must be a string`)
      assert.ok(val.trim().length > 0, `ru.json key ${key} must not be empty`)
    }
  })

  it('preserves all interpolation placeholders across en.json and ru.json', () => {
    for (const [key, enVal] of Object.entries(enFlat)) {
      const ruVal = ruFlat[key]
      assert.deepEqual(
        placeholders(ruVal),
        placeholders(enVal),
        `Placeholder mismatch for key "${key}": en=${JSON.stringify(enVal)} vs ru=${JSON.stringify(ruVal)}`
      )
    }
  })
})
