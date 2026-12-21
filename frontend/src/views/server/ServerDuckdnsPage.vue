<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import Panel from '../../components/ui/Panel.vue'
import AppButton from '../../components/ui/AppButton.vue'
import ConfirmModal from '../../components/modals/ConfirmModal.vue'
import { useServerStore } from '../../stores/server'
import { useDuckdnsStore } from '../../stores/duckdns'
import { useAuthStore } from '../../stores/auth'
import { useToast } from '../../composables/useToast'
import { copyToClipboard } from '../../utils/clipboard'
import { t } from '../../i18n'

const DUCKDNS_DASHBOARD_URL = 'https://www.duckdns.org'
const INTERVAL_OPTIONS = [5, 10, 15, 30, 60]

const route = useRoute()
const store = useServerStore()
const duckdns = useDuckdnsStore()
const auth = useAuthStore()
const toast = useToast()

let _unsubscribe = null

const serverId = computed(() => String(route.params.id || store.server?.id || ''))
const port = computed(() => {
  const p = Number(store.server?.port)
  return Number.isFinite(p) && p > 0 ? p : null
})

// ─── Section A — account onboarding / settings form ─────────────────────────
const setupToken = ref('')
const setupDefaultSubdomain = ref('')
const setupInterval = ref(5)
const setupError = ref('')

const editingAccount = ref(false)
const editToken = ref('')
const editDefaultSubdomain = ref('')
const editInterval = ref(5)
const editError = ref('')

function openEditAccount() {
  editToken.value = ''
  editDefaultSubdomain.value = duckdns.defaultSubdomain || ''
  editInterval.value = duckdns.intervalMinutes || 5
  editError.value = ''
  editingAccount.value = true
}

function closeEditAccount() {
  editingAccount.value = false
  editError.value = ''
}

async function submitOnboarding() {
  setupError.value = ''
  const token = setupToken.value.trim()
  if (!token) {
    setupError.value = t('duckdns.errors.tokenRequired')
    return
  }
  try {
    const snap = await duckdns.saveConfig({
      token,
      default_subdomain: setupDefaultSubdomain.value.trim(),
      interval_minutes: Number(setupInterval.value),
      enabled: true,
      sync: true,
    })
    setupToken.value = ''
    if (snap?.last_error) {
      toast.error(snap.last_error, t('duckdns.title'))
    } else {
      toast.success(t('duckdns.toasts.connected'), t('duckdns.title'))
    }
  } catch (err) {
    setupError.value = err?.message || t('errors.networkShort')
  }
}

async function submitEditAccount() {
  editError.value = ''
  const payload = {
    default_subdomain: editDefaultSubdomain.value.trim(),
    interval_minutes: Number(editInterval.value),
    sync: true,
  }
  if (editToken.value.trim()) {
    payload.token = editToken.value.trim()
  }
  try {
    const snap = await duckdns.saveConfig(payload)
    editingAccount.value = false
    editToken.value = ''
    if (snap?.last_error) {
      toast.error(snap.last_error, t('duckdns.title'))
    } else {
      toast.success(t('duckdns.toasts.saved'), t('duckdns.title'))
    }
  } catch (err) {
    editError.value = err?.message || t('errors.networkShort')
  }
}

async function toggleEnabled() {
  const nextEnabled = !duckdns.enabled
  try {
    await duckdns.saveConfig({ enabled: nextEnabled, sync: nextEnabled })
    toast.success(
      nextEnabled ? t('duckdns.toasts.resumed') : t('duckdns.toasts.paused'),
      t('duckdns.title')
    )
  } catch (err) {
    toast.error(err?.message || t('errors.networkShort'), t('duckdns.title'))
  }
}

async function triggerSync() {
  try {
    const snap = await duckdns.sync()
    if (snap?.last_error) {
      toast.error(snap.last_error, t('duckdns.title'))
    } else {
      toast.success(t('duckdns.toasts.synced'), t('duckdns.title'))
    }
  } catch (err) {
    toast.error(err?.message || t('errors.networkShort'), t('duckdns.title'))
  }
}

// ─── Destructive confirm for Disconnect ─────────────────────────────────────
const showDisconnectConfirm = ref(false)

async function confirmDisconnect() {
  showDisconnectConfirm.value = false
  try {
    await duckdns.reset()
    editingAccount.value = false
    serverSubdomainInput.value = ''
    toast.success(t('duckdns.toasts.disconnected'), t('duckdns.title'))
  } catch (err) {
    toast.error(err?.message || t('errors.networkShort'), t('duckdns.title'))
  }
}

// ─── Status display helpers ─────────────────────────────────────────────────
const statusDotClass = computed(() => {
  if (duckdns.syncing) return 'dd-dot--syncing'
  if (duckdns.isPaused) return 'dd-dot--paused'
  if (duckdns.isError) return 'dd-dot--error'
  return 'dd-dot--active'
})

const statusLabel = computed(() => {
  if (duckdns.syncing) return t('duckdns.status.syncing')
  if (duckdns.isPaused) return t('duckdns.status.paused')
  if (duckdns.isError) return t('duckdns.status.error')
  if (!duckdns.domains.length) return t('duckdns.status.waitingForDomain')
  return t('duckdns.status.active')
})

const lastSyncDisplay = computed(() => {
  if (!duckdns.lastSyncAt) return '—'
  const d = new Date(duckdns.lastSyncAt)
  if (Number.isNaN(d.getTime())) return duckdns.lastSyncAt
  return d.toLocaleString()
})

// ─── Section B — per-server subdomain binding ───────────────────────────────
const serverBinding = computed(() => duckdns.bindingForServer(serverId.value))
const serverAddress = computed(() => duckdns.addressForServer(serverId.value, port.value))
const explicitServerSubdomain = computed(() => (duckdns.serverSubdomains || {})[serverId.value] || '')

const serverSubdomainInput = ref('')
const serverSubdomainError = ref('')

watch(
  [serverId, explicitServerSubdomain],
  ([, explicit]) => {
    serverSubdomainInput.value = explicit || ''
    serverSubdomainError.value = ''
  },
  { immediate: true }
)

async function saveServerSubdomain() {
  if (!serverId.value) return
  serverSubdomainError.value = ''
  try {
    const snap = await duckdns.setServerSubdomain(
      serverId.value,
      serverSubdomainInput.value.trim(),
      { sync: true }
    )
    if (snap?.last_error) {
      toast.error(snap.last_error, t('duckdns.title'))
    } else {
      toast.success(t('duckdns.toasts.serverSaved'), t('duckdns.title'))
    }
  } catch (err) {
    serverSubdomainError.value = err?.message || t('errors.networkShort')
  }
}

async function clearServerOverride() {
  if (!serverId.value) return
  serverSubdomainError.value = ''
  try {
    await duckdns.setServerSubdomain(serverId.value, '', { sync: false })
    serverSubdomainInput.value = ''
    toast.success(t('duckdns.toasts.serverCleared'), t('duckdns.title'))
  } catch (err) {
    serverSubdomainError.value = err?.message || t('errors.networkShort')
  }
}

// Copy-with-2s-check, matching ServerPlayitPage.vue
const copied = ref(false)
let _copyTimeout = null

async function copyAddress() {
  const addr = serverAddress.value
  if (!addr) return
  const ok = await copyToClipboard(addr)
  if (!ok) return
  copied.value = true
  if (_copyTimeout) clearTimeout(_copyTimeout)
  _copyTimeout = setTimeout(() => { copied.value = false; _copyTimeout = null }, 2000)
}

onMounted(() => {
  if (auth.managed) return
  _unsubscribe = duckdns.subscribe()
})

onUnmounted(() => {
  if (_unsubscribe) {
    _unsubscribe()
    _unsubscribe = null
  }
  if (_copyTimeout) clearTimeout(_copyTimeout)
})
</script>

<template>
  <div v-if="!auth.managed" class="duckdns-page">
    <!-- ─── Section A: global DuckDNS account & DDNS updater ─────────────── -->
    <Panel :title="$t('duckdns.accountTitle')">
      <template #action>
        <a
          :href="DUCKDNS_DASHBOARD_URL"
          target="_blank"
          rel="noopener noreferrer"
          class="dd-dashlink"
          :aria-label="$t('duckdns.openDashboard')"
        >
          {{ $t('duckdns.dashboard') }}
          <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>
            <polyline points="15 3 21 3 21 9"/>
            <line x1="10" y1="14" x2="21" y2="3"/>
          </svg>
        </a>
      </template>

      <i18n-t keypath="duckdns.scope" tag="p" class="dd-scope">
        <template #shared><strong>{{ $t('duckdns.scopeShared') }}</strong></template>
        <template #all><strong>{{ $t('duckdns.scopeAll') }}</strong></template>
      </i18n-t>

      <!-- Unconfigured → guided 3-step token setup -->
      <div v-if="duckdns.isUnconfigured" class="dd-onboarding">
        <div class="dd-step">
          <span class="dd-step__num">1</span>
          <span>{{ $t('duckdns.step1') }}</span>
        </div>
        <a
          :href="DUCKDNS_DASHBOARD_URL"
          target="_blank"
          rel="noopener noreferrer"
          class="dd-step__link"
        >
          {{ DUCKDNS_DASHBOARD_URL }}
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>
            <polyline points="15 3 21 3 21 9"/>
            <line x1="10" y1="14" x2="21" y2="3"/>
          </svg>
        </a>

        <div class="dd-step">
          <span class="dd-step__num">2</span>
          <span>{{ $t('duckdns.step2') }}</span>
        </div>

        <div class="dd-step">
          <span class="dd-step__num">3</span>
          <span>{{ $t('duckdns.step3') }}</span>
        </div>

        <form class="dd-form dd-form--indented" @submit.prevent="submitOnboarding">
          <div class="dd-field">
            <label class="dd-label" for="dd-setup-token">{{ $t('duckdns.fields.token') }}</label>
            <input
              id="dd-setup-token"
              v-model="setupToken"
              type="password"
              autocomplete="off"
              spellcheck="false"
              class="dd-input dd-input--mono"
              :placeholder="$t('duckdns.fields.tokenPlaceholder')"
              required
            />
          </div>

          <div class="dd-form-row">
            <div class="dd-field dd-field--grow">
              <label class="dd-label" for="dd-setup-domain">{{ $t('duckdns.fields.defaultSubdomain') }}</label>
              <div class="dd-domain-input">
                <input
                  id="dd-setup-domain"
                  v-model="setupDefaultSubdomain"
                  type="text"
                  autocomplete="off"
                  spellcheck="false"
                  class="dd-input dd-input--mono"
                  :placeholder="$t('duckdns.fields.subdomainPlaceholder')"
                />
                <span class="dd-domain-suffix">.duckdns.org</span>
              </div>
              <p class="dd-field-hint">{{ $t('duckdns.fields.defaultSubdomainHint') }}</p>
            </div>

            <div class="dd-field dd-field--interval">
              <label class="dd-label" for="dd-setup-interval">{{ $t('duckdns.fields.interval') }}</label>
              <select id="dd-setup-interval" v-model.number="setupInterval" class="dd-select">
                <option v-for="mins in INTERVAL_OPTIONS" :key="mins" :value="mins">
                  {{ $t('duckdns.intervalMinutes', { count: mins }) }}
                </option>
              </select>
            </div>
          </div>

          <p v-if="setupError" class="dd-inline-error" role="alert">{{ setupError }}</p>

          <div class="dd-form-actions">
            <AppButton type="submit" variant="primary" :loading="duckdns.busy">
              {{ $t('duckdns.connect') }}
            </AppButton>
          </div>
        </form>

        <p class="dd-note-inline">{{ $t('duckdns.oauthNote') }}</p>
      </div>

      <!-- Configured → live status, metadata, actions, optional edit form -->
      <div v-else class="dd-connected-panel">
        <div class="dd-status-row">
          <span class="dd-dot" :class="statusDotClass" aria-hidden="true"></span>
          <span class="dd-status-text">{{ statusLabel }}</span>
          <div class="dd-status-actions">
            <button
              type="button"
              class="dd-pillbtn"
              :disabled="duckdns.busy || !duckdns.domains.length"
              @click="triggerSync"
            >
              {{ duckdns.syncing ? $t('duckdns.syncing') : $t('duckdns.updateNow') }}
            </button>
            <button
              type="button"
              class="dd-pillbtn"
              :disabled="duckdns.busy"
              @click="toggleEnabled"
            >
              {{ duckdns.enabled ? $t('duckdns.pause') : $t('duckdns.resume') }}
            </button>
            <button
              type="button"
              class="dd-pillbtn"
              :disabled="duckdns.busy"
              @click="editingAccount ? closeEditAccount() : openEditAccount()"
            >
              {{ editingAccount ? $t('common.cancel') : $t('duckdns.editAccount') }}
            </button>
            <button
              type="button"
              class="dd-pillbtn dd-pillbtn--danger"
              :disabled="duckdns.busy"
              @click="showDisconnectConfirm = true"
            >
              {{ $t('duckdns.disconnect.confirm') }}
            </button>
          </div>
        </div>

        <div v-if="duckdns.lastError" class="dd-error-banner" role="alert">
          <svg class="dd-error-banner__icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <circle cx="12" cy="12" r="10"/>
            <line x1="12" y1="8" x2="12" y2="12"/>
            <line x1="12" y1="16" x2="12.01" y2="16"/>
          </svg>
          <div class="dd-error-banner__text">
            <p class="dd-error-banner__title">{{ $t('duckdns.failedTitle') }}</p>
            <p class="dd-error-banner__reason">{{ duckdns.lastError }}</p>
          </div>
        </div>

        <dl class="dd-meta">
          <div class="dd-meta__item">
            <dt class="dd-meta__label">{{ $t('duckdns.meta.token') }}</dt>
            <dd class="dd-meta__value"><code>{{ duckdns.tokenPreview || '••••' }}</code></dd>
          </div>
          <div class="dd-meta__item">
            <dt class="dd-meta__label">{{ $t('duckdns.meta.publicIp') }}</dt>
            <dd class="dd-meta__value"><code>{{ duckdns.lastIp || '—' }}</code></dd>
          </div>
          <div class="dd-meta__item">
            <dt class="dd-meta__label">{{ $t('duckdns.meta.lastSync') }}</dt>
            <dd class="dd-meta__value">
              <span>{{ lastSyncDisplay }}</span>
              <span v-if="duckdns.lastResult" class="dd-badge">{{ duckdns.lastResult }}</span>
            </dd>
          </div>
          <div class="dd-meta__item">
            <dt class="dd-meta__label">{{ $t('duckdns.meta.interval') }}</dt>
            <dd class="dd-meta__value">
              {{ duckdns.enabled ? $t('duckdns.intervalMinutes', { count: duckdns.intervalMinutes }) : $t('duckdns.pausedShort') }}
            </dd>
          </div>
          <div class="dd-meta__item">
            <dt class="dd-meta__label">{{ $t('duckdns.meta.defaultSubdomain') }}</dt>
            <dd class="dd-meta__value">
              <code v-if="duckdns.defaultSubdomain">{{ duckdns.defaultSubdomain }}.duckdns.org</code>
              <span v-else class="dd-muted">{{ $t('duckdns.notSet') }}</span>
            </dd>
          </div>
        </dl>

        <form v-if="editingAccount" class="dd-form dd-edit-box" @submit.prevent="submitEditAccount">
          <div class="dd-field">
            <label class="dd-label" for="dd-edit-token">{{ $t('duckdns.fields.newToken') }}</label>
            <input
              id="dd-edit-token"
              v-model="editToken"
              type="password"
              autocomplete="off"
              spellcheck="false"
              class="dd-input dd-input--mono"
              :placeholder="$t('duckdns.fields.keepTokenPlaceholder')"
            />
          </div>

          <div class="dd-form-row">
            <div class="dd-field dd-field--grow">
              <label class="dd-label" for="dd-edit-domain">{{ $t('duckdns.fields.defaultSubdomain') }}</label>
              <div class="dd-domain-input">
                <input
                  id="dd-edit-domain"
                  v-model="editDefaultSubdomain"
                  type="text"
                  autocomplete="off"
                  spellcheck="false"
                  class="dd-input dd-input--mono"
                  :placeholder="$t('duckdns.fields.subdomainPlaceholder')"
                />
                <span class="dd-domain-suffix">.duckdns.org</span>
              </div>
            </div>

            <div class="dd-field dd-field--interval">
              <label class="dd-label" for="dd-edit-interval">{{ $t('duckdns.fields.interval') }}</label>
              <select id="dd-edit-interval" v-model.number="editInterval" class="dd-select">
                <option v-for="mins in INTERVAL_OPTIONS" :key="mins" :value="mins">
                  {{ $t('duckdns.intervalMinutes', { count: mins }) }}
                </option>
              </select>
            </div>
          </div>

          <p v-if="editError" class="dd-inline-error" role="alert">{{ editError }}</p>

          <div class="dd-form-actions">
            <AppButton type="submit" variant="primary" size="sm" :loading="duckdns.busy">
              {{ $t('common.save') }}
            </AppButton>
            <AppButton type="button" variant="ghost" size="sm" @click="closeEditAccount">
              {{ $t('common.cancel') }}
            </AppButton>
          </div>
        </form>
      </div>
    </Panel>

    <!-- ─── Section B: this server's DuckDNS address ─────────────────────── -->
    <Panel :title="$t('duckdns.addressTitle')">
      <p v-if="duckdns.isUnconfigured" class="dd-hint">
        {{ $t('duckdns.deferralUnconfigured') }}
      </p>

      <div v-else class="dd-server-section">
        <div v-if="serverAddress" class="dd-address-box">
          <div class="dd-connected-row">
            <span class="dd-dot" :class="statusDotClass" aria-hidden="true"></span>
            <span class="dd-addr" :title="serverAddress">{{ serverAddress }}</span>
            <span class="dd-source-tag">
              {{ serverBinding?.source === 'server' ? $t('duckdns.sourceServer') : $t('duckdns.sourceDefault') }}
            </span>
            <button
              class="dd-copy"
              :class="{ 'dd-copy--confirmed': copied }"
              type="button"
              :aria-label="copied ? $t('duckdns.copied') : $t('duckdns.copyAddress')"
              @click="copyAddress"
            >
              <svg v-if="!copied" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <rect x="9" y="2" width="6" height="4" rx="1"/>
                <path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/>
              </svg>
              <svg v-else width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <polyline points="20 6 9 17 4 12"/>
              </svg>
            </button>
          </div>
          <p v-if="port" class="dd-port-note">
            {{ $t('duckdns.portForwardNote', { port }) }}
          </p>
        </div>

        <p v-else class="dd-hint">
          {{ $t('duckdns.noSubdomainYet') }}
        </p>

        <form class="dd-server-form" @submit.prevent="saveServerSubdomain">
          <label class="dd-label" for="dd-server-subdomain">
            {{ $t('duckdns.fields.serverSubdomain') }}
          </label>
          <div class="dd-server-form__row">
            <div class="dd-domain-input dd-field--grow">
              <input
                id="dd-server-subdomain"
                v-model="serverSubdomainInput"
                type="text"
                autocomplete="off"
                spellcheck="false"
                class="dd-input dd-input--mono"
                :placeholder="duckdns.defaultSubdomain || $t('duckdns.fields.subdomainPlaceholder')"
              />
              <span class="dd-domain-suffix">.duckdns.org</span>
            </div>
            <AppButton type="submit" variant="primary" size="md" :loading="duckdns.busy">
              {{ $t('common.save') }}
            </AppButton>
            <AppButton
              v-if="explicitServerSubdomain"
              type="button"
              variant="ghost"
              size="md"
              :disabled="duckdns.busy"
              @click="clearServerOverride"
            >
              {{ duckdns.defaultSubdomain ? $t('duckdns.useDefault') : $t('duckdns.unbind') }}
            </AppButton>
          </div>
          <p class="dd-field-hint">
            {{ duckdns.defaultSubdomain
              ? $t('duckdns.fields.serverSubdomainHintWithDefault', { domain: `${duckdns.defaultSubdomain}.duckdns.org` })
              : $t('duckdns.fields.serverSubdomainHint') }}
          </p>
          <p v-if="serverSubdomainError" class="dd-inline-error" role="alert">{{ serverSubdomainError }}</p>
        </form>
      </div>
    </Panel>

    <ConfirmModal
      :show="showDisconnectConfirm"
      :title="$t('duckdns.disconnect.title')"
      :message="$t('duckdns.disconnect.message')"
      type="danger"
      :confirm-text="$t('duckdns.disconnect.confirm')"
      @confirm="confirmDisconnect"
      @cancel="showDisconnectConfirm = false"
    />
  </div>
</template>

<style scoped>
.duckdns-page {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
  min-width: 0;
  max-width: 100%;
  box-sizing: border-box;
}

.dd-dashlink {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: var(--text-xs);
  color: var(--text-muted);
  text-decoration: none;
  white-space: nowrap;
  transition: color 0.12s ease;
}

.dd-dashlink:hover { color: var(--primary); }
.dd-dashlink:focus-visible { outline: 2px solid var(--primary); outline-offset: 2px; }

.dd-scope {
  margin: 0 0 var(--space-3) 0;
  font-size: var(--text-xs);
  color: var(--text-muted);
  line-height: var(--leading-normal);
}

.dd-scope strong {
  color: var(--text-secondary);
  font-weight: 600;
}

/* ─── Onboarding ────────────────────────────────────────────────────────── */
.dd-onboarding {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}

.dd-step {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  font-size: var(--text-sm);
  color: var(--text-secondary);
  line-height: var(--leading-normal);
}

.dd-step__num {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: var(--primary);
  color: var(--text-on-primary);
  font-size: 11px;
  font-weight: 700;
}

.dd-step__link {
  display: inline-flex;
  align-items: center;
  align-self: flex-start;
  gap: var(--space-2);
  margin-left: 34px;
  padding: var(--space-2) var(--space-3);
  border: 1px solid var(--primary);
  border-radius: var(--radius-sm);
  background: color-mix(in oklch, var(--primary) 6%, transparent);
  color: var(--primary);
  font-family: var(--font-mono);
  font-size: var(--text-sm);
  font-weight: 500;
  text-decoration: none;
  word-break: break-all;
  transition: background 0.12s ease;
}

.dd-step__link:hover { background: color-mix(in oklch, var(--primary) 12%, transparent); }
.dd-step__link:focus-visible { outline: 2px solid var(--primary); outline-offset: 2px; }

.dd-note-inline {
  margin: var(--space-1) 0 0 0;
  padding: var(--space-2) var(--space-3);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  color: var(--text-muted);
  font-size: var(--text-xs);
  line-height: var(--leading-normal);
}

/* ─── Forms ─────────────────────────────────────────────────────────────── */
.dd-form {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}

.dd-form--indented {
  margin-left: 34px;
}

.dd-form-row {
  display: flex;
  gap: var(--space-3);
  flex-wrap: wrap;
}

.dd-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.dd-field--grow {
  flex: 1;
  min-width: 200px;
}

.dd-field--interval {
  width: 170px;
}

.dd-label {
  font-size: var(--text-xs);
  font-weight: 500;
  color: var(--text-secondary);
}

.dd-input,
.dd-select {
  width: 100%;
  box-sizing: border-box;
  height: 34px;
  padding: 0 var(--space-3);
  background: var(--bg-tertiary);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  color: var(--text-primary);
  font-family: inherit;
  font-size: var(--text-sm);
  transition: border-color 0.15s ease;
}

.dd-input--mono {
  font-family: var(--font-mono);
}

.dd-input:focus,
.dd-select:focus {
  outline: none;
  border-color: var(--primary);
}

.dd-domain-input {
  display: flex;
  align-items: center;
  min-width: 0;
}

.dd-domain-input .dd-input {
  border-top-right-radius: 0;
  border-bottom-right-radius: 0;
  border-right: none;
}

.dd-domain-suffix {
  display: inline-flex;
  align-items: center;
  height: 34px;
  padding: 0 var(--space-3);
  background: var(--bg-primary);
  border: 1px solid var(--border-color);
  border-top-right-radius: var(--radius-sm);
  border-bottom-right-radius: var(--radius-sm);
  color: var(--text-muted);
  font-family: var(--font-mono);
  font-size: var(--text-xs);
  white-space: nowrap;
  flex-shrink: 0;
}

.dd-field-hint {
  margin: 0;
  font-size: var(--text-xs);
  color: var(--text-muted);
  line-height: var(--leading-normal);
}

.dd-inline-error {
  margin: 0;
  font-size: var(--text-xs);
  color: var(--danger);
}

.dd-form-actions {
  display: flex;
  gap: var(--space-2);
  flex-wrap: wrap;
}

/* ─── Connected status & metadata ───────────────────────────────────────── */
.dd-connected-panel {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}

.dd-status-row {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  flex-wrap: wrap;
  font-size: var(--text-sm);
  color: var(--text-secondary);
}

.dd-status-text {
  flex: 1;
  min-width: 140px;
}

.dd-status-actions {
  display: flex;
  gap: var(--space-2);
  flex-wrap: wrap;
}

.dd-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
}

.dd-dot--active { background: var(--success); }
.dd-dot--paused { background: var(--text-disabled); }
.dd-dot--error  { background: var(--danger); }
.dd-dot--syncing {
  background: var(--warning);
  animation: dd-pulse 1.2s ease-in-out infinite;
}

@keyframes dd-pulse {
  0%, 100% { opacity: 0.45; }
  50%      { opacity: 1; }
}

.dd-pillbtn {
  background: transparent;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  padding: 4px 10px;
  font: inherit;
  font-size: var(--text-xs);
  color: var(--text-muted);
  cursor: pointer;
  transition: color 0.12s ease, border-color 0.12s ease;
}

.dd-pillbtn:hover:not(:disabled) {
  color: var(--text-secondary);
  border-color: var(--text-muted);
}

.dd-pillbtn--danger:hover:not(:disabled) {
  color: var(--danger);
  border-color: var(--danger);
}

.dd-pillbtn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.dd-error-banner {
  display: flex;
  align-items: flex-start;
  gap: var(--space-3);
  padding: var(--space-3) var(--space-4);
  border: 1px solid var(--danger);
  border-radius: var(--radius-sm);
  background: color-mix(in oklch, var(--danger) 10%, transparent);
}

.dd-error-banner__icon { flex-shrink: 0; color: var(--danger); margin-top: 1px; }
.dd-error-banner__text { min-width: 0; }

.dd-error-banner__title {
  margin: 0 0 var(--space-1) 0;
  font-size: var(--text-sm);
  font-weight: 600;
  color: var(--text-primary);
}

.dd-error-banner__reason {
  margin: 0;
  font-size: var(--text-sm);
  color: var(--text-secondary);
  word-wrap: break-word;
}

.dd-meta {
  margin: 0;
  padding-top: var(--space-3);
  border-top: 1px solid var(--border-color);
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: var(--space-3);
}

.dd-meta__item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.dd-meta__label {
  font-size: var(--text-xs);
  color: var(--text-muted);
  text-transform: uppercase;
  letter-spacing: 0.05em;
}

.dd-meta__value {
  margin: 0;
  display: flex;
  align-items: center;
  gap: var(--space-2);
  font-size: var(--text-sm);
  color: var(--text-secondary);
  min-width: 0;
  flex-wrap: wrap;
}

.dd-meta__value code {
  font-family: var(--font-mono);
  font-size: var(--text-xs);
  color: var(--text-primary);
}

.dd-badge {
  font-family: var(--font-mono);
  font-size: 10px;
  padding: 1px 6px;
  border-radius: var(--radius-sm);
  background: var(--bg-tertiary);
  border: 1px solid var(--border-color);
  color: var(--text-muted);
}

.dd-muted {
  color: var(--text-disabled);
}

.dd-edit-box {
  padding-top: var(--space-3);
  border-top: 1px solid var(--border-color);
}

/* ─── Section B: per-server address ─────────────────────────────────────── */
.dd-hint {
  margin: 0;
  font-size: var(--text-sm);
  color: var(--text-muted);
  line-height: var(--leading-normal);
}

.dd-server-section {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}

.dd-address-box {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}

.dd-connected-row {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  min-width: 0;
}

.dd-addr {
  flex: 1;
  min-width: 0;
  font-family: var(--font-mono);
  font-size: var(--text-sm);
  font-weight: 600;
  color: var(--text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.dd-source-tag {
  flex-shrink: 0;
  font-size: var(--text-xs);
  padding: 2px 7px;
  border-radius: var(--radius-sm);
  background: var(--bg-tertiary);
  border: 1px solid var(--border-color);
  color: var(--text-muted);
}

.dd-copy {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  padding: 0;
  background: transparent;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  color: var(--text-muted);
  cursor: pointer;
  transition: color 0.12s ease, background 0.12s ease, border-color 0.12s ease;
}

.dd-copy:hover {
  color: var(--text-secondary);
  background: var(--bg-tertiary);
  border-color: var(--border-color);
}

.dd-copy:focus-visible { outline: 2px solid var(--primary); outline-offset: 2px; }
.dd-copy--confirmed { color: var(--success); }

.dd-port-note {
  margin: 0;
  font-size: var(--text-xs);
  color: var(--text-muted);
  line-height: var(--leading-normal);
}

.dd-server-form {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-top: var(--space-3);
  border-top: 1px solid var(--border-color);
}

.dd-server-form__row {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  flex-wrap: wrap;
}

@media (max-width: 640px) {
  .dd-step__link,
  .dd-form--indented {
    margin-left: 0;
  }
}
</style>
