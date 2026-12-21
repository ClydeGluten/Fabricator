<script setup>
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { getItemIconUrl } from '../../api/players'
import { t, te } from '../../i18n'

const props = defineProps({
  items: { type: Array, default: () => [] },
  slots: { type: Array, required: true },
  label: { type: String, required: true },
  serverId: { type: String, default: '' },
  variant: { type: String, default: 'inventory' }, // 'inventory' | 'equipment' | 'ender'
})

const selectedSlot = ref(null)
const hoveredItem = ref(null)
const tooltipPos = reactive({ x: 0, y: 0 })
const failedIcons = reactive({})

const bySlot = computed(() => new Map(props.items.map(item => [item.slot, item])))
const selected = computed(() => bySlot.value.get(selectedSlot.value))

// For the main player inventory (27 backpack + 9 hotbar), split into two visual sections
// with Minecraft's classic gap above the hotbar.
const isSplitInventory = computed(() => props.variant === 'inventory' && props.slots.length === 36)
const backpackSlots = computed(() => (isSplitInventory.value ? props.slots.slice(0, 27) : props.slots))
const hotbarSlots = computed(() => (isSplitInventory.value ? props.slots.slice(27, 36) : []))

const slotDisplayLabel = (slot) => {
  const key = `playerCard.slots.${slot}`
  return te(key) ? t(key) : String(slot)
}

const itemTitle = (item) => {
  if (!item) return ''
  if (item.customName) return item.customName
  if (item.displayName) return item.displayName
  return String(item.id || '').split(':').at(-1).replaceAll('_', ' ')
}

const fallbackAbbrev = (item) => {
  const name = itemTitle(item).trim()
  if (!name) return '?'
  const words = name.split(/\s+/).filter(Boolean)
  if (words.length >= 2) return (words[0][0] + words[1][0]).toUpperCase()
  return name.slice(0, 3).toUpperCase()
}

const iconSrc = (item) => {
  if (!item || !props.serverId) return ''
  if (failedIcons[item.id]) return ''
  return getItemIconUrl(props.serverId, item)
}

const markIconFailed = (item) => {
  if (item?.id) failedIcons[item.id] = true
}

const durabilityInfo = (item) => {
  if (!item || !item.maxDamage || !item.damage || item.damage <= 0) return null
  const remaining = Math.max(0, item.maxDamage - item.damage)
  const ratio = Math.max(0, Math.min(1, remaining / item.maxDamage))
  // Minecraft interpolates durability hue from 120deg (green) -> 0deg (red)
  const hue = Math.round(ratio * 120)
  return {
    remaining,
    max: item.maxDamage,
    pct: Math.max(4, Math.round(ratio * 100)),
    color: `hsl(${hue}, 95%, 50%)`,
  }
}

const rarityClass = (item) => `mc-tooltip__title--${item?.rarity || 'common'}`

const formatModNamespace = (ns) => {
  if (!ns || ns === 'minecraft') return ''
  return ns.replaceAll('_', ' ').replace(/\b\w/g, (c) => c.toUpperCase())
}

function updateTooltipPosition(event) {
  if (!event) return
  const offset = 16
  const estWidth = 280
  const estHeight = 200
  const vw = typeof window !== 'undefined' ? window.innerWidth : 1200
  const vh = typeof window !== 'undefined' ? window.innerHeight : 800

  let x = event.clientX + offset
  let y = event.clientY - 14
  if (x + estWidth > vw - 12) {
    x = Math.max(12, event.clientX - estWidth - 12)
  }
  if (y + estHeight > vh - 12) {
    y = Math.max(12, vh - estHeight - 12)
  }
  if (y < 12) y = 12
  tooltipPos.x = x
  tooltipPos.y = y
}

function onSlotEnter(slot, event) {
  const item = bySlot.value.get(slot)
  if (!item) {
    hoveredItem.value = null
    return
  }
  hoveredItem.value = item
  updateTooltipPosition(event)
}

function onSlotMove(slot, event) {
  if (!hoveredItem.value) return
  updateTooltipPosition(event)
}

function onSlotLeave() {
  hoveredItem.value = null
}

function onSlotFocus(slot, event) {
  const item = bySlot.value.get(slot)
  if (!item || !event?.currentTarget) return
  hoveredItem.value = item
  const rect = event.currentTarget.getBoundingClientRect()
  updateTooltipPosition({ clientX: rect.right, clientY: rect.top + 8 })
}

watch(() => props.items, () => {
  if (!bySlot.value.has(selectedSlot.value)) selectedSlot.value = null
  hoveredItem.value = null
})

onBeforeUnmount(() => {
  hoveredItem.value = null
})
</script>

<template>
  <section class="mc-inv" :class="`mc-inv--${variant}`" :aria-label="label">
    <div class="mc-inv__head">
      <h3>{{ label }}</h3>
      <span class="mc-inv__readonly">{{ $t('playerCard.readOnly') }}</span>
    </div>

    <div class="mc-gui">
      <div
        class="mc-grid"
        :class="{ 'mc-grid--equipment': variant === 'equipment' }"
      >
        <button
          v-for="slot in backpackSlots"
          :key="slot"
          type="button"
          class="mc-slot"
          :class="{
            'mc-slot--filled': bySlot.has(slot),
            'mc-slot--selected': selectedSlot === slot,
            'mc-slot--enchanted': bySlot.get(slot)?.enchanted,
          }"
          :aria-label="`${label}, ${slotDisplayLabel(slot)}: ${bySlot.has(slot) ? `${itemTitle(bySlot.get(slot))} × ${bySlot.get(slot).count}` : $t('playerCard.emptySlot')}`"
          :aria-pressed="selectedSlot === slot"
          @click="selectedSlot = selectedSlot === slot ? null : slot"
          @mouseenter="onSlotEnter(slot, $event)"
          @mousemove="onSlotMove(slot, $event)"
          @mouseleave="onSlotLeave"
          @focus="onSlotFocus(slot, $event)"
          @blur="onSlotLeave"
        >
          <!-- Subtle empty equipment silhouette icon -->
          <span v-if="!bySlot.has(slot) && variant === 'equipment'" class="mc-slot__ghost" aria-hidden="true">
            <svg v-if="slot === 'head'" viewBox="0 0 16 16" fill="currentColor"><path d="M4 3h8v2h1v6h-2V7H5v4H3V5h1V3z"/></svg>
            <svg v-else-if="slot === 'chest'" viewBox="0 0 16 16" fill="currentColor"><path d="M3 3h3l1 2h2l1-2h3l1 4-2 1v5H4V8L2 7l1-4z"/></svg>
            <svg v-else-if="slot === 'legs'" viewBox="0 0 16 16" fill="currentColor"><path d="M4 2h8v12H9V8H7v6H4V2z"/></svg>
            <svg v-else-if="slot === 'feet'" viewBox="0 0 16 16" fill="currentColor"><path d="M3 5h4v5h2V5h4v7H8v-1H7v1H3V5z"/></svg>
            <svg v-else-if="slot === 'offhand'" viewBox="0 0 16 16" fill="currentColor"><path d="M4 2h8v7l-4 5-4-5V2z"/></svg>
            <span v-else class="mc-slot__ghost-text">{{ slotDisplayLabel(slot) }}</span>
          </span>

          <template v-if="bySlot.has(slot)">
            <img
              v-if="iconSrc(bySlot.get(slot))"
              class="mc-slot__icon"
              :src="iconSrc(bySlot.get(slot))"
              alt=""
              loading="lazy"
              decoding="async"
              @error="markIconFailed(bySlot.get(slot))"
            />
            <span v-else class="mc-slot__fallback">{{ fallbackAbbrev(bySlot.get(slot)) }}</span>

            <span v-if="bySlot.get(slot).enchanted" class="mc-slot__glint" aria-hidden="true"></span>

            <span
              v-if="durabilityInfo(bySlot.get(slot))"
              class="mc-slot__durability"
              aria-hidden="true"
            >
              <span
                class="mc-slot__durability-fill"
                :style="{
                  width: `${durabilityInfo(bySlot.get(slot)).pct}%`,
                  backgroundColor: durabilityInfo(bySlot.get(slot)).color,
                }"
              ></span>
            </span>

            <span v-if="bySlot.get(slot).count > 1" class="mc-slot__count">
              {{ bySlot.get(slot).count }}
            </span>
          </template>
        </button>
      </div>

      <!-- Hotbar separated by Minecraft's classic gap -->
      <div v-if="hotbarSlots.length" class="mc-grid mc-grid--hotbar" :aria-label="$t('playerCard.hotbar')">
        <button
          v-for="slot in hotbarSlots"
          :key="slot"
          type="button"
          class="mc-slot"
          :class="{
            'mc-slot--filled': bySlot.has(slot),
            'mc-slot--selected': selectedSlot === slot,
            'mc-slot--enchanted': bySlot.get(slot)?.enchanted,
          }"
          :aria-label="`${$t('playerCard.hotbar')}, ${slot + 1}: ${bySlot.has(slot) ? `${itemTitle(bySlot.get(slot))} × ${bySlot.get(slot).count}` : $t('playerCard.emptySlot')}`"
          :aria-pressed="selectedSlot === slot"
          @click="selectedSlot = selectedSlot === slot ? null : slot"
          @mouseenter="onSlotEnter(slot, $event)"
          @mousemove="onSlotMove(slot, $event)"
          @mouseleave="onSlotLeave"
          @focus="onSlotFocus(slot, $event)"
          @blur="onSlotLeave"
        >
          <template v-if="bySlot.has(slot)">
            <img
              v-if="iconSrc(bySlot.get(slot))"
              class="mc-slot__icon"
              :src="iconSrc(bySlot.get(slot))"
              alt=""
              loading="lazy"
              decoding="async"
              @error="markIconFailed(bySlot.get(slot))"
            />
            <span v-else class="mc-slot__fallback">{{ fallbackAbbrev(bySlot.get(slot)) }}</span>

            <span v-if="bySlot.get(slot).enchanted" class="mc-slot__glint" aria-hidden="true"></span>

            <span
              v-if="durabilityInfo(bySlot.get(slot))"
              class="mc-slot__durability"
              aria-hidden="true"
            >
              <span
                class="mc-slot__durability-fill"
                :style="{
                  width: `${durabilityInfo(bySlot.get(slot)).pct}%`,
                  backgroundColor: durabilityInfo(bySlot.get(slot)).color,
                }"
              ></span>
            </span>

            <span v-if="bySlot.get(slot).count > 1" class="mc-slot__count">
              {{ bySlot.get(slot).count }}
            </span>
          </template>
        </button>
      </div>
    </div>

    <!-- Clicked-slot inspector (for mobile / inspecting raw SNBT) -->
    <div v-if="selected" class="mc-detail">
      <div class="mc-detail__header">
        <img
          v-if="iconSrc(selected)"
          class="mc-detail__icon"
          :src="iconSrc(selected)"
          alt=""
          @error="markIconFailed(selected)"
        />
        <div class="mc-detail__meta">
          <strong :class="rarityClass(selected)">
            {{ itemTitle(selected) }}
            <span v-if="selected.count > 1" class="mc-detail__qty">× {{ selected.count }}</span>
          </strong>
          <span class="mc-detail__id">{{ selected.id }}</span>
        </div>
      </div>

      <ul v-if="selected.enchantments?.length" class="mc-detail__enchants">
        <li
          v-for="ench in selected.enchantments"
          :key="ench.id"
          :class="{ 'is-cursed': ench.cursed }"
        >
          {{ ench.name }}<template v-if="ench.roman"> {{ ench.roman }}</template>
        </li>
      </ul>

      <p v-if="durabilityInfo(selected)" class="mc-detail__durability">
        {{ $t('playerCard.durability', { remaining: durabilityInfo(selected).remaining, max: durabilityInfo(selected).max }) }}
      </p>

      <details>
        <summary>{{ $t('playerCard.itemData') }}</summary>
        <pre>{{ selected.data }}</pre>
      </details>
    </div>

    <!-- Authentic floating Minecraft hover tooltip -->
    <Teleport to="body">
      <div
        v-if="hoveredItem"
        class="mc-tooltip"
        role="tooltip"
        :style="{ left: `${tooltipPos.x}px`, top: `${tooltipPos.y}px` }"
      >
        <div
          class="mc-tooltip__title"
          :class="[rarityClass(hoveredItem), { 'is-custom': Boolean(hoveredItem.customName) }]"
        >
          {{ itemTitle(hoveredItem) }}
          <span v-if="hoveredItem.count > 1" class="mc-tooltip__count">×{{ hoveredItem.count }}</span>
        </div>

        <div
          v-for="ench in hoveredItem.enchantments || []"
          :key="ench.id"
          class="mc-tooltip__line"
          :class="ench.cursed ? 'mc-tooltip__line--curse' : 'mc-tooltip__line--enchant'"
        >
          {{ ench.name }}<template v-if="ench.roman"> {{ ench.roman }}</template>
        </div>

        <template v-if="hoveredItem.trim">
          <div class="mc-tooltip__line mc-tooltip__line--muted mc-tooltip__spacer">
            {{ $t('playerCard.armorTrim') }}
          </div>
          <div v-if="hoveredItem.trim.patternName" class="mc-tooltip__line mc-tooltip__line--trim">
            &nbsp;{{ hoveredItem.trim.patternName }}
          </div>
          <div v-if="hoveredItem.trim.materialName" class="mc-tooltip__line mc-tooltip__line--trim">
            &nbsp;{{ hoveredItem.trim.materialName }}
          </div>
        </template>

        <div
          v-for="(line, idx) in hoveredItem.lore || []"
          :key="idx"
          class="mc-tooltip__line mc-tooltip__line--lore"
        >
          {{ line }}
        </div>

        <template v-if="hoveredItem.contents?.length">
          <div class="mc-tooltip__line mc-tooltip__line--muted mc-tooltip__spacer">
            {{ $t('playerCard.contents') }}
          </div>
          <div
            v-for="(entry, idx) in hoveredItem.contents.slice(0, 5)"
            :key="`${entry.id}-${idx}`"
            class="mc-tooltip__line mc-tooltip__line--content"
          >
            {{ entry.displayName }} × {{ entry.count }}
          </div>
          <div v-if="hoveredItem.contents.length > 5" class="mc-tooltip__line mc-tooltip__line--muted">
            …+{{ hoveredItem.contents.length - 5 }}
          </div>
        </template>

        <div v-if="hoveredItem.unbreakable" class="mc-tooltip__line mc-tooltip__line--unbreakable mc-tooltip__spacer">
          {{ $t('playerCard.unbreakable') }}
        </div>

        <div v-if="durabilityInfo(hoveredItem)" class="mc-tooltip__line mc-tooltip__line--muted mc-tooltip__spacer">
          {{ $t('playerCard.durability', { remaining: durabilityInfo(hoveredItem).remaining, max: durabilityInfo(hoveredItem).max }) }}
        </div>

        <div class="mc-tooltip__line mc-tooltip__line--id mc-tooltip__spacer">
          {{ hoveredItem.id }}
        </div>

        <div v-if="formatModNamespace(hoveredItem.namespace)" class="mc-tooltip__line mc-tooltip__line--mod">
          {{ formatModNamespace(hoveredItem.namespace) }}
        </div>
      </div>
    </Teleport>
  </section>
</template>

<style scoped>
.mc-inv__head {
  display: flex;
  align-items: baseline;
  gap: var(--space-2);
  margin-bottom: var(--space-2);
}

.mc-inv__head h3 {
  margin: 0;
  color: var(--text-primary);
  font-size: var(--text-sm);
}

.mc-inv__readonly {
  color: var(--text-muted);
  font-size: var(--text-xs);
}

/* Minecraft GUI container frame */
.mc-gui {
  display: inline-flex;
  flex-direction: column;
  width: 100%;
  padding: 10px;
  border-radius: 6px;
  background: #232327;
  border: 2px solid #141417;
  box-shadow:
    inset 2px 2px 0 rgba(255, 255, 255, 0.08),
    inset -2px -2px 0 rgba(0, 0, 0, 0.45);
  box-sizing: border-box;
}

.mc-inv--ender .mc-gui {
  background: #1f1b28;
  border-color: #2c1e44;
  box-shadow:
    inset 2px 2px 0 rgba(168, 85, 247, 0.14),
    inset -2px -2px 0 rgba(0, 0, 0, 0.5);
}

.mc-grid {
  display: grid;
  grid-template-columns: repeat(9, minmax(0, 1fr));
  gap: 3px;
}

.mc-grid--hotbar {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid rgba(255, 255, 255, 0.07);
}

.mc-grid--equipment {
  grid-template-columns: repeat(auto-fill, minmax(46px, 54px));
  gap: 6px;
}

/* Classic recessed square Minecraft slot */
.mc-slot {
  position: relative;
  aspect-ratio: 1 / 1;
  width: 100%;
  min-width: 0;
  padding: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  background: #313137;
  border: 1px solid #16161a;
  border-radius: 2px;
  box-shadow:
    inset 2px 2px 0 rgba(0, 0, 0, 0.55),
    inset -2px -2px 0 rgba(255, 255, 255, 0.12);
  color: var(--text-muted);
  cursor: pointer;
  overflow: hidden;
  user-select: none;
  transition: background-color 80ms ease;
}

.mc-inv--ender .mc-slot {
  background: #2b2438;
}

.mc-slot:hover::after {
  content: '';
  position: absolute;
  inset: 2px;
  background: rgba(255, 255, 255, 0.22);
  pointer-events: none;
}

.mc-slot--selected {
  outline: 2px solid var(--primary);
  outline-offset: -1px;
  z-index: 1;
}

.mc-slot:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 1px;
  z-index: 2;
}

.mc-slot__ghost {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 56%;
  height: 56%;
  color: rgba(255, 255, 255, 0.16);
  pointer-events: none;
}

.mc-slot__ghost svg {
  width: 100%;
  height: 100%;
}

.mc-slot__ghost-text {
  font-size: 9px;
  text-transform: uppercase;
  letter-spacing: 0.02em;
}

.mc-slot__icon {
  width: 76%;
  height: 76%;
  object-fit: contain;
  image-rendering: pixelated;
  image-rendering: crisp-edges;
  pointer-events: none;
  position: relative;
  z-index: 1;
}

.mc-slot__fallback {
  font-family: 'Minecraft', var(--font-mono), monospace;
  font-size: 11px;
  font-weight: 700;
  color: #e4e4e7;
  text-shadow: 1px 1px 0 #000;
  letter-spacing: 0.02em;
  pointer-events: none;
  z-index: 1;
}

/* Subtle animated Minecraft enchantment glint */
.mc-slot__glint {
  position: absolute;
  inset: 2px;
  background: linear-gradient(
    125deg,
    rgba(168, 85, 247, 0.08) 15%,
    rgba(192, 132, 252, 0.34) 45%,
    rgba(168, 85, 247, 0.08) 75%
  );
  background-size: 220% 220%;
  animation: mc-glint 3.2s linear infinite;
  mix-blend-mode: screen;
  pointer-events: none;
  z-index: 2;
}

@keyframes mc-glint {
  0%   { background-position: 0% 0%; }
  100% { background-position: 200% 200%; }
}

@media (prefers-reduced-motion: reduce) {
  .mc-slot__glint { animation: none; }
}

/* Minecraft durability bar */
.mc-slot__durability {
  position: absolute;
  left: 12%;
  right: 12%;
  bottom: 4px;
  height: 3px;
  background: #000;
  pointer-events: none;
  z-index: 3;
}

.mc-slot__durability-fill {
  display: block;
  height: 2px;
}

/* Stack count with crisp black pixel shadow */
.mc-slot__count {
  position: absolute;
  right: 3px;
  bottom: 1px;
  font-family: 'Minecraft', var(--font-mono), monospace;
  font-size: 12px;
  font-weight: 700;
  line-height: 1;
  color: #ffffff;
  text-shadow:
    1.5px 1.5px 0 #000,
    -0.5px 0 0 #000,
    0 -0.5px 0 #000;
  pointer-events: none;
  z-index: 4;
}

/* Selected item detail panel (click for mobile / SNBT inspection) */
.mc-detail {
  margin-top: var(--space-2);
  padding: var(--space-3);
  background: var(--bg-tertiary);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  overflow-wrap: anywhere;
}

.mc-detail__header {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}

.mc-detail__icon {
  width: 28px;
  height: 28px;
  image-rendering: pixelated;
  flex-shrink: 0;
}

.mc-detail__meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.mc-detail__qty {
  color: var(--text-muted);
  font-weight: 400;
}

.mc-detail__id {
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--text-muted);
}

.mc-detail__enchants {
  list-style: none;
  margin: var(--space-2) 0 0;
  padding: 0;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.mc-detail__enchants li {
  font-size: var(--text-xs);
  padding: 2px 7px;
  border-radius: var(--radius-sm);
  background: rgba(168, 85, 247, 0.14);
  border: 1px solid rgba(168, 85, 247, 0.3);
  color: #d8b4fe;
}

.mc-detail__enchants li.is-cursed {
  background: rgba(239, 68, 68, 0.14);
  border-color: rgba(239, 68, 68, 0.35);
  color: #fca5a5;
}

.mc-detail__durability {
  margin: var(--space-2) 0 0;
  font-size: var(--text-xs);
  color: var(--text-muted);
}

.mc-detail pre {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-size: 11px;
  max-height: 180px;
  overflow: auto;
  margin: var(--space-2) 0 0;
}

.mc-detail summary {
  cursor: pointer;
  margin-top: var(--space-2);
  font-size: var(--text-xs);
  color: var(--text-muted);
}

@media (max-width: 540px) {
  .mc-gui { padding: 6px; }
  .mc-grid { gap: 2px; }
  .mc-slot__count { font-size: 10px; right: 2px; }
  .mc-slot__fallback { font-size: 9px; }
}
</style>

<style>
/* Global styles for Teleported Minecraft hover tooltip */
.mc-tooltip {
  position: fixed;
  z-index: 9999;
  pointer-events: none;
  max-width: 310px;
  min-width: 150px;
  padding: 7px 10px;
  background: rgba(16, 0, 16, 0.94);
  border: 2px solid #28007f;
  border-radius: 3px;
  box-shadow:
    0 0 0 2px #100010,
    inset 0 0 0 1px #5000ff,
    0 8px 24px rgba(0, 0, 0, 0.65);
  font-family: 'Minecraft', 'DM Sans Variable', ui-sans-serif, system-ui, sans-serif;
  font-size: 13px;
  line-height: 1.38;
  color: #ffffff;
  text-shadow: 1.5px 1.5px 0 #181818;
}

.mc-tooltip__title {
  font-weight: 600;
  margin-bottom: 2px;
}

.mc-tooltip__title.is-custom {
  font-style: italic;
}

.mc-tooltip__title--common   { color: #ffffff; }
.mc-tooltip__title--uncommon { color: #ffff55; }
.mc-tooltip__title--rare     { color: #55ffff; }
.mc-tooltip__title--epic     { color: #ff55ff; }

.mc-tooltip__count {
  margin-left: 5px;
  font-weight: 400;
  font-style: normal;
  font-size: 12px;
  color: #aaaaaa;
}

.mc-tooltip__line {
  font-size: 12px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.mc-tooltip__spacer {
  margin-top: 5px;
}

.mc-tooltip__line--enchant     { color: #aaaaaa; }
.mc-tooltip__line--curse       { color: #ff5555; }
.mc-tooltip__line--trim        { color: #55ff55; }
.mc-tooltip__line--lore        { color: #aa00aa; font-style: italic; }
.mc-tooltip__line--content     { color: #d4d4d8; }
.mc-tooltip__line--unbreakable { color: #5555ff; }
.mc-tooltip__line--muted       { color: #aaaaaa; }
.mc-tooltip__line--id          { color: #666666; font-family: ui-monospace, SFMono-Regular, monospace; font-size: 11px; text-shadow: none; }
.mc-tooltip__line--mod         { color: #5555ff; font-style: italic; margin-top: 2px; }
</style>
