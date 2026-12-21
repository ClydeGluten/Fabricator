/**
 * Player Management API Client
 *
 * Wraps the per-server player endpoints exposed by backend/server/players/routes.py.
 */

import { get, post, patch, del } from './client'
import { i18n } from '../i18n'

export function getPlayerDetails(serverId, name, options = {}) {
  const lang = i18n?.global?.locale?.value || 'en'
  return get(`/api/servers/${serverId}/players/${encodeURIComponent(name)}/details`, { lang }, options)
}

export function getItemIconUrl(serverId, item) {
  if (!serverId || !item?.id) return ''
  const raw = String(item.id)
  const sep = raw.indexOf(':')
  const ns = sep >= 0 ? raw.slice(0, sep) : 'minecraft'
  const path = sep >= 0 ? raw.slice(sep + 1) : raw
  if (!ns || !path) return ''
  const encodedPath = path.split('/').map(encodeURIComponent).join('/')
  return `/api/servers/${encodeURIComponent(serverId)}/items/icon/${encodeURIComponent(ns)}/${encodedPath}?v=3`
}

export function sendPlayerAction(serverId, name, action) {
  return post(`/api/servers/${serverId}/players/${encodeURIComponent(name)}/actions`, action)
}

export function addWhitelistBatch(serverId, names) {
  return post(`/api/servers/${serverId}/players/whitelist/batch`, { names })
}

export async function getPlayersState(serverId) {
  return get(`/api/servers/${serverId}/players/state`)
}

export async function getOnlinePlayers(serverId) {
  return get(`/api/servers/${serverId}/players/online`)
}

export async function addToWhitelist(serverId, name) {
  return post(`/api/servers/${serverId}/players/whitelist`, { name })
}

export async function removeFromWhitelist(serverId, name) {
  return del(`/api/servers/${serverId}/players/whitelist`, { name })
}

export async function setWhitelistActive(serverId, active) {
  return patch(`/api/servers/${serverId}/players/whitelist/active`, { active })
}

export async function addOp(serverId, name, level) {
  return post(`/api/servers/${serverId}/players/ops`, { name, level })
}

export async function setOpLevel(serverId, name, level) {
  return patch(`/api/servers/${serverId}/players/ops`, { name, level })
}

export async function removeOp(serverId, name) {
  return del(`/api/servers/${serverId}/players/ops`, { name })
}

export async function banPlayer(serverId, name, reason) {
  return post(`/api/servers/${serverId}/players/bans`, { name, reason })
}

export async function unbanPlayer(serverId, name) {
  return del(`/api/servers/${serverId}/players/bans`, { name })
}

export async function kickPlayer(serverId, name, reason = null) {
  return post(`/api/servers/${serverId}/players/kick`, { name, ...(reason ? { reason } : {}) })
}

export async function banIp(serverId, ip, reason = null) {
  return post(`/api/servers/${serverId}/players/bans/ip`, { ip, ...(reason ? { reason } : {}) })
}

export async function unbanIp(serverId, ip) {
  return del(`/api/servers/${serverId}/players/bans/ip`, { ip })
}

export async function forgetPlayer(serverId, name) {
  return del(`/api/servers/${serverId}/players/known`, { name })
}

export async function setEnforceWhitelist(serverId, active) {
  return patch(`/api/servers/${serverId}/players/whitelist/enforce`, { active })
}
