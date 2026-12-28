<script setup>
// 过程组：相邻思考行与普通工具行折叠成的一组（ADR-0059 / CONTEXT「过程组」）。
// 历史组默认折叠，运行中最后一组默认展开；展开后逐条呈现 ThinkingBlock / ToolCallBlock 原样。
import { computed, ref, watch } from 'vue'
import { DownOutlined, RightOutlined } from '@ant-design/icons-vue'
import ThinkingBlock from './ThinkingBlock.vue'
import ToolCallBlock from './ToolCallBlock.vue'

const props = defineProps({
  items: { type: Array, default: () => [] },
  summary: { type: String, default: '' },
  live: { type: Boolean, default: false },
  sessionId: { type: [Number, String], default: '' },
})

// manual=null 跟随默认值（live 展开 / 历史折叠）；用户点过就按用户的来，live 变了再复位
const manual = ref(null)
watch(() => props.live, () => { manual.value = null })
const open = computed(() => (manual.value === null ? props.live : manual.value))

function toggle() {
  manual.value = !open.value
}
</script>

<template>
  <div class="zc-process" :class="{ 'is-live': live }" data-test="process-group">
    <button type="button" class="zc-process-head" :aria-expanded="open" @click="toggle">
      <component :is="open ? DownOutlined : RightOutlined" class="zc-process-arrow" />
      <span class="zc-process-summary">{{ summary }}</span>
    </button>
    <div v-show="open" class="zc-process-body">
      <template v-for="item in items" :key="item.i">
        <ThinkingBlock
          v-if="item.m.role === 'assistant'"
          :thinking="item.m.reasoning"
          :open="item.m.reasoning_open === true"
        />
        <ToolCallBlock v-else :msg="item.m" :session-id="sessionId" />
      </template>
    </div>
  </div>
</template>

<style scoped>
.zc-process {
  margin-bottom: var(--zc-space-2);
  min-width: 0;
}
.zc-process-head {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-left: -6px;
  padding: 4px 6px;
  border: 0;
  border-radius: var(--zc-radius-inner);
  background: transparent;
  color: var(--zc-text-sub);
  font: inherit;
  font-size: var(--zc-font-xs);
  cursor: pointer;
  transition: color 0.12s ease, background-color 0.12s ease;
}
.zc-process-head:hover {
  color: var(--zc-text);
  background: var(--zc-bg-inset);
}
.zc-process-head:focus-visible {
  outline: 2px solid var(--zc-primary);
  outline-offset: 1px;
}
.zc-process-arrow {
  font-size: 10px;
  color: var(--zc-text-weak);
}
.zc-process-body {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: var(--zc-space-1);
  padding-left: var(--zc-space-3);
  border-left: 1px dashed var(--zc-border);
}
</style>
