<script setup>
// 工作台「下载」浮层（spec 2026-12-01）：勾选文件/目录 → 打包 zip 直链，宿主负责触发浏览器下载。
// 勾选树数据源用 /fs/tree 全树（深度 8 / 每层 500 截断即"可选入口"范围）；
// 提交前 compactSelection 压缩嵌套选择（被祖先覆盖的子路径不发）。
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { DownloadOutlined } from '@ant-design/icons-vue'
import { tree } from '../../api'
import { compactSelection, zipUrl } from '../../utils/fsNav'

const props = defineProps({
  workspaceId: { type: [Number, String], required: true },
})
const emit = defineEmits(['download'])

const open = ref(false)
const treeLoading = ref(false)
const errorText = ref('')
const treeData = ref([])
const checkedKeys = ref([])
// 同一次浮层里只触发一次导出：直链交给浏览器后浮层即刻收起，防连点重复下载
const exporting = ref(false)

const selected = computed(() => compactSelection(checkedKeys.value))

// /fs/tree 的 path 在 Windows 出反斜杠（str(Path)）：key 统一正斜杠，与 zip 直链同契约
function toNodes(nodes) {
  return (nodes || []).map((n) => ({
    key: String(n.path).replace(/\\/g, '/'),
    title: n.name,
    isLeaf: n.type !== 'dir',
    children: n.children ? toNodes(n.children) : undefined,
  }))
}

// 树重拉后把已不存在的路径从勾选集剔除：否则被删文件仍计入「已选 N 项」，导出必 404
function pruneSelection() {
  const keys = new Set()
  const walk = (nodes) => nodes.forEach((n) => {
    keys.add(n.key)
    if (n.children) walk(n.children)
  })
  walk(treeData.value)
  checkedKeys.value = checkedKeys.value.filter((k) => keys.has(k))
}

async function loadTree() {
  treeLoading.value = true
  errorText.value = ''
  try {
    treeData.value = toNodes((await tree(props.workspaceId)).data)
    pruneSelection()
  } catch (e) {
    errorText.value = e?.response?.data?.detail || '文件树加载失败'
  } finally {
    treeLoading.value = false
  }
}

function toggle() {
  open.value = !open.value
  if (!open.value) return
  exporting.value = false
  loadTree()
}

function close() {
  open.value = false
}

// 工作区切换：勾选集属于上一个工作区的路径，必须清空（工作台组件按 id 换 props 不重建）
watch(() => props.workspaceId, () => {
  checkedKeys.value = []
  close()
})

function onCheck(keys) {
  checkedKeys.value = Array.isArray(keys) ? keys : (keys?.checked || [])
}

function startExport() {
  if (!selected.value.length || exporting.value) return
  exporting.value = true
  emit('download', zipUrl(props.workspaceId, selected.value))
  close()
}

// 点浮层外 / Esc 收起；浮层与按钮各自的 click 已 stop，不会误触这里
function onDocClick() {
  if (open.value) close()
}
function onDocKeydown(e) {
  if (e.key === 'Escape') close()
}
document.addEventListener('click', onDocClick)
document.addEventListener('keydown', onDocKeydown)

onBeforeUnmount(() => {
  document.removeEventListener('click', onDocClick)
  document.removeEventListener('keydown', onDocKeydown)
})
</script>

<template>
  <div class="zc-wbd">
    <a-button size="small" class="zc-wbd-trigger" @click.stop="toggle">
      <template #icon><download-outlined /></template>
      下载
    </a-button>
    <div v-if="open" class="zc-wbd-panel" @click.stop>
      <div class="zc-wbd-title">选择要下载的文件或文件夹</div>
      <a-spin v-if="treeLoading" class="zc-wbd-loading" />
      <div v-else-if="errorText" class="zc-wbd-err">
        <span class="zc-wbd-err-text">{{ errorText }}</span>
        <a-button size="small" class="zc-wbd-retry" @click="loadTree">重试</a-button>
      </div>
      <a-empty v-else-if="!treeData.length" class="zc-wbd-empty" description="工作区为空" />
      <div v-else class="zc-wbd-tree">
        <a-tree
          :tree-data="treeData"
          :checked-keys="checkedKeys"
          checkable
          block-node
          @check="onCheck"
        />
      </div>
      <div class="zc-wbd-foot">
        <span class="zc-wbd-count">已选 {{ selected.length }} 项</span>
        <a-button
          type="primary"
          size="small"
          class="zc-wbd-export"
          :disabled="!selected.length"
          @click="startExport"
        >打包下载</a-button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.zc-wbd {
  position: relative;
  display: inline-flex;
}
.zc-wbd-panel {
  position: absolute;
  top: calc(100% + 6px);
  right: 0;
  z-index: 1200;
  width: 264px;
  padding: 8px;
  background: var(--zc-sidebar-bg);
  border: 1px solid var(--zc-border);
  border-radius: 6px;
  box-shadow: 0 6px 20px rgba(0, 0, 0, 0.28);
  color: var(--zc-text);
  font-size: 12px;
}
.zc-wbd-title {
  margin-bottom: 6px;
  color: var(--zc-text-sub);
}
.zc-wbd-tree {
  max-height: 300px;
  overflow: auto;
}
.zc-wbd-loading {
  display: block;
  margin: 20px auto;
}
.zc-wbd-err {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 0;
  color: var(--zc-text-sub);
}
.zc-wbd-err-text {
  flex: 1;
  min-width: 0;
}
.zc-wbd-empty {
  margin: 12px 0;
}
.zc-wbd-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px solid var(--zc-border);
}
.zc-wbd-count {
  color: var(--zc-text-sub);
}
</style>
