/**
 * DuckDNS Store (Pinia setup syntax).
 *
 * Single source of truth for the panel-wide DuckDNS account token, auto-update
 * schedule, and per-server subdomain bindings. Mirrors usePlayitStore's
 * ref-counted polling contract so multiple consumers (Overview + DuckDNS page)
 * share one poller and stop polling once all consumers unmount.
 */

import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import {
  getDuckdnsStatus,
  updateDuckdnsConfig,
  setServerDuckdnsSubdomain,
  syncDuckdns,
  resetDuckdns
} from '../api/duckdns'

const POLL_MS = 15000
const DEFAULT_MINECRAFT_PORT = 25565

export const useDuckdnsStore = defineStore('duckdns', () => {
  // ---------- State ----------
  const status           = ref('unconfigured')
  const configured       = ref(false)
  const enabled          = ref(true)
  const tokenPreview     = ref(null)
  const intervalMinutes  = ref(5)
  const defaultSubdomain = ref('')
  const serverSubdomains = ref({})
  const domains          = ref([])
  const lastIp           = ref('')
  const lastIpv6         = ref('')
  const lastSyncAt       = ref(null)
  const lastResult       = ref(null)
  const lastError        = ref(null)
  const syncing          = ref(false)
  const busy             = ref(false)

  const _consumers     = ref(0)
  const _pollHandle    = ref(null)
  const _inFlightFetch = ref(null)

  // ---------- Getters ----------
  const isUnconfigured = computed(() => !configured.value)
  const isPaused       = computed(() => configured.value && !enabled.value)
  const isActive       = computed(() => configured.value && enabled.value && !lastError.value)
  const isError        = computed(() => configured.value && enabled.value && Boolean(lastError.value))

  /**
   * Resolve the effective subdomain for a server.
   * Returns `{ subdomain: string, source: 'server' | 'default' }` or `null`.
   */
  function bindingForServer(serverId) {
    if (!configured.value) return null
    const map = serverSubdomains.value || {}
    if (serverId && map[serverId]) {
      return { subdomain: map[serverId], source: 'server' }
    }
    if (defaultSubdomain.value) {
      return { subdomain: defaultSubdomain.value, source: 'default' }
    }
    return null
  }

  /**
   * Return the full DuckDNS join address for a server (omitting :25565 since
   * Minecraft clients default to 25565), or null when unbound.
   */
  function addressForServer(serverId, port) {
    const binding = bindingForServer(serverId)
    if (!binding) return null
    const host = `${binding.subdomain}.duckdns.org`
    const p = Number(port)
    if (!Number.isFinite(p) || p <= 0 || p === DEFAULT_MINECRAFT_PORT) {
      return host
    }
    return `${host}:${p}`
  }

  // ---------- Internals ----------
  function _applySnapshot(data) {
    if (!data || typeof data !== 'object') return
    status.value           = data.status ?? 'unconfigured'
    configured.value       = Boolean(data.configured)
    enabled.value          = data.enabled !== false
    tokenPreview.value     = data.token_preview ?? null
    intervalMinutes.value  = Number(data.interval_minutes) || 5
    defaultSubdomain.value = data.default_subdomain || ''
    serverSubdomains.value = data.server_subdomains && typeof data.server_subdomains === 'object'
      ? { ...data.server_subdomains }
      : {}
    domains.value          = Array.isArray(data.domains) ? [...data.domains] : []
    lastIp.value           = data.last_ip || ''
    lastIpv6.value         = data.last_ipv6 || ''
    lastSyncAt.value       = data.last_sync_at ?? null
    lastResult.value       = data.last_result ?? null
    lastError.value        = data.last_error ?? null
    syncing.value          = Boolean(data.syncing)
  }

  // ---------- Actions ----------
  async function fetch() {
    if (_inFlightFetch.value) return _inFlightFetch.value
    const promise = (async () => {
      try {
        _applySnapshot(await getDuckdnsStatus())
      } catch {
        // Network hiccup — preserve last known state.
      } finally {
        _inFlightFetch.value = null
      }
    })()
    _inFlightFetch.value = promise
    return promise
  }

  async function saveConfig(payload) {
    busy.value = true
    try {
      const snapshot = await updateDuckdnsConfig(payload)
      _applySnapshot(snapshot)
      return snapshot
    } finally {
      busy.value = false
    }
  }

  async function setServerSubdomain(serverId, subdomain, options = {}) {
    busy.value = true
    try {
      const snapshot = await setServerDuckdnsSubdomain(serverId, subdomain, options)
      _applySnapshot(snapshot)
      return snapshot
    } finally {
      busy.value = false
    }
  }

  async function sync() {
    busy.value = true
    syncing.value = true
    try {
      const snapshot = await syncDuckdns()
      _applySnapshot(snapshot)
      return snapshot
    } finally {
      busy.value = false
      syncing.value = false
    }
  }

  async function reset() {
    busy.value = true
    try {
      const snapshot = await resetDuckdns()
      _applySnapshot(snapshot)
      return snapshot
    } finally {
      busy.value = false
    }
  }

  function subscribe() {
    _consumers.value += 1
    if (_consumers.value === 1) {
      fetch()
      _pollHandle.value = setInterval(fetch, POLL_MS)
    }
    let released = false
    return function unsubscribe() {
      if (released) return
      released = true
      _consumers.value -= 1
      if (_consumers.value <= 0) {
        _consumers.value = 0
        if (_pollHandle.value) {
          clearInterval(_pollHandle.value)
          _pollHandle.value = null
        }
      }
    }
  }

  return {
    // state
    status, configured, enabled, tokenPreview, intervalMinutes,
    defaultSubdomain, serverSubdomains, domains,
    lastIp, lastIpv6, lastSyncAt, lastResult, lastError, syncing, busy,
    // getters
    isUnconfigured, isPaused, isActive, isError,
    bindingForServer, addressForServer,
    // actions
    fetch, saveConfig, setServerSubdomain, sync, reset, subscribe,
  }
})
