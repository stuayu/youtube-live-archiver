<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { apiUrl, request } from '../../api/client'
import { formatDate } from '../../lib/format'

interface Generation {
  id: number
  captured_at: string
  url: string
  current?: boolean
}
const props = defineProps<{ endpoint: string; title: string; round?: boolean }>()
const items = ref<Generation[]>([])
const snapshot = ref<Record<string, unknown> | null>(null)
const selected = ref<Generation | null>(null)
const failed = ref(false)

async function load() {
  failed.value = false
  try {
    const data = await request<{ items: Generation[]; stream_snapshot?: Record<string, unknown> | null }>(
      props.endpoint,
    )
    items.value = data.items
    snapshot.value = data.stream_snapshot ?? null
    selected.value = data.items[0] ?? null
  } catch {
    failed.value = true
  }
}
onMounted(load)
watch(() => props.endpoint, load)
</script>

<template>
  <section class="image-history" :aria-label="title">
    <h3>{{ title }}</h3>
    <p v-if="failed" class="meta">履歴を取得できません</p>
    <p v-else-if="!items.length" class="meta">まだ保存された画像はありません</p>
    <template v-else>
      <img
        v-if="selected"
        class="image-history-preview"
        :class="{ round }"
        :src="apiUrl(selected.url)"
        :alt="`${formatDate(selected.captured_at)} の画像`"
      />
      <p v-if="selected" class="meta">{{ formatDate(selected.captured_at) }} 保存{{ items.length > 1 ? `（全 ${items.length} 世代）` : '' }}</p>
      <ul v-if="items.length > 1" class="image-history-list">
        <li v-for="item in items" :key="item.id">
          <button
            type="button"
            :class="{ active: selected?.id === item.id }"
            :aria-label="`${formatDate(item.captured_at)} の画像を表示`"
            :aria-pressed="selected?.id === item.id"
            @click="selected = item"
          >
            <img :src="apiUrl(item.url)" alt="" loading="lazy" :class="{ round }" />
          </button>
        </li>
      </ul>
    </template>
    <details v-if="snapshot" class="image-history-snapshot">
      <summary>配信枠の情報（枠が消えても保持）</summary>
      <dl>
        <template v-for="(value, key) in snapshot" :key="key">
          <dt>{{ key }}</dt>
          <dd>{{ typeof value === 'string' ? value : JSON.stringify(value) }}</dd>
        </template>
      </dl>
    </details>
  </section>
</template>

<style scoped>
.image-history h3 { margin: 0 0 8px; font-size: 14px; }
.image-history-preview { display: block; max-width: 100%; max-height: 220px; border-radius: 6px; }
.image-history-preview.round { width: 96px; height: 96px; border-radius: 50%; object-fit: cover; }
.image-history-list { display: flex; flex-wrap: wrap; gap: 6px; padding: 0; margin: 8px 0 0; list-style: none; }
.image-history-list button { padding: 0; border: 2px solid transparent; border-radius: 6px; background: none; cursor: pointer; }
.image-history-list button.active { border-color: var(--accent, #3b82f6); }
.image-history-list img { display: block; width: 72px; height: 44px; object-fit: cover; border-radius: 4px; }
.image-history-list img.round { width: 44px; border-radius: 50%; }
.image-history-snapshot { margin-top: 8px; font-size: 13px; }
.image-history-snapshot dd { margin: 0 0 6px; white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
