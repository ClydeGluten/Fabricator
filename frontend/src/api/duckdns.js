/**
 * DuckDNS Dynamic DNS API
 *
 * Thin wrappers around /api/duckdns endpoints. Every call returns the current
 * global DuckDNS snapshot:
 *   {
 *     status, configured, enabled, token_preview, interval_minutes,
 *     default_subdomain, server_subdomains, domains,
 *     last_ip, last_ipv6, last_sync_at, last_result, last_error, syncing
 *   }
 */

import { get, post, put } from './client'

export function getDuckdnsStatus() {
  return get('/api/duckdns/status')
}

export function updateDuckdnsConfig(payload) {
  return put('/api/duckdns/config', payload)
}

export function setServerDuckdnsSubdomain(serverId, subdomain, { sync = true } = {}) {
  return put(`/api/duckdns/servers/${encodeURIComponent(serverId)}`, { subdomain, sync })
}

export function syncDuckdns() {
  return post('/api/duckdns/sync')
}

export function resetDuckdns() {
  return post('/api/duckdns/reset')
}
