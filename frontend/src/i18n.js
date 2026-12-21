import { createI18n } from 'vue-i18n'
import en from './locales/en.json'
import ru from './locales/ru.json'

export const SUPPORTED_LOCALES = [
  { code: 'en', label: 'English' },
  { code: 'ru', label: 'Русский' }
]

const SUPPORTED_CODES = new Set(SUPPORTED_LOCALES.map((item) => item.code))
const PREFERENCES_STORAGE_KEY = 'fabricator.preferences'

/**
 * Slavic pluralisation rule for Russian.
 * - 2-choice messages (e.g. "Мод | Моды"): 1 -> 0, everything else -> 1.
 * - 3-choice messages (e.g. "1 файл | 2 файла | 5 файлов"):
 *     *1 (not *11) -> 0
 *     *2..*4 (not *12..*14) -> 1
 *     everything else (including 0, 5..20) -> 2
 */
export function russianPluralRule(choice, choicesLength) {
  const n = Math.abs(Number(choice)) || 0
  if (choicesLength <= 1) return 0
  if (choicesLength === 2) {
    return n === 1 ? 0 : 1
  }
  const mod10 = n % 10
  const mod100 = n % 100
  if (mod10 === 1 && mod100 !== 11) return 0
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return 1
  return 2
}

export function normalizeLocale(code) {
  if (typeof code !== 'string') return null
  const base = code.trim().toLowerCase().split(/[-_]/)[0]
  return SUPPORTED_CODES.has(base) ? base : null
}

export function resolveInitialLocale() {
  try {
    if (typeof localStorage !== 'undefined') {
      const saved = JSON.parse(localStorage.getItem(PREFERENCES_STORAGE_KEY) || '{}')
      const persisted = normalizeLocale(saved?.locale)
      if (persisted) return persisted
    }
  } catch {
    // Ignore storage errors (private mode / SSR / tests)
  }

  try {
    if (typeof navigator !== 'undefined') {
      const candidates = Array.isArray(navigator.languages) && navigator.languages.length
        ? navigator.languages
        : [navigator.language]
      for (const candidate of candidates) {
        const matched = normalizeLocale(candidate)
        if (matched) return matched
      }
    }
  } catch {
    // Ignore navigator access errors
  }

  return 'en'
}

const initialLocale = resolveInitialLocale()

export const i18n = createI18n({
  legacy: false,
  locale: initialLocale,
  fallbackLocale: 'en',
  messages: { en, ru },
  pluralRules: {
    ru: russianPluralRule
  }
})

export function applyLocale(code) {
  const next = normalizeLocale(code) || 'en'
  i18n.global.locale.value = next
  if (typeof document !== 'undefined' && document.documentElement) {
    document.documentElement.lang = next
  }
  return next
}

if (typeof document !== 'undefined' && document.documentElement) {
  document.documentElement.lang = initialLocale
}

// For stores, utils and other plain modules, which have no component to call
// useI18n() from. Components use $t in templates and this same `t` in scripts.
export const { t, te } = i18n.global

/** "a, b and c" (or "a, b or c" with type 'disjunction') in the UI language. */
export const formatList = (items, type = 'conjunction') =>
  new Intl.ListFormat(i18n.global.locale.value, { type }).format(items)
