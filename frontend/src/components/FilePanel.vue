<script setup>
// 右栏文件面板（Task 14 / 工作台 008）：宽度与收起状态由聊天页记忆并受控传入，
// 收起/拖拽入口在面板左缘的手柄（SidePanelHandle），antd 自带 trigger 不再挂。
// 「文件」tab：工作区文件树（GET /fs/tree → treeData）+ 顶部刷新按钮 + 打开文件夹按钮；
//   点击文件 → 只读内容预览（pre）；后端对二进制/超 200KB 文件拒读（400），错误详情展示在预览区即「>200KB 提示」；
//   编辑收口到工作台：这里只给「查看具体」，新标签带 ?name=&file= 跳到工作台整页并定位该文件。
// 「打开文件夹」按 fs.open_folder_mode 分流：默认直接新标签打开内置文件管理器整页（/workspaces/{id}/files）；
//   显式选 auto 时同机访问才调后端本机文件管理器（POST /api/fs/open-folder），直开失败也降级到内置，见 utils/openFolder.js。
// 「变更记录」tab：GET /api/sessions/{id}/file-changes（id 倒序），逐条 DiffBlock 显示 path+action+diff；
//   侧栏那么宽放不下两侧全文，所以每条右上给「查看具体」，新标签打开整页对比（地址收口在 utils/openFolder）。
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { FolderOpenOutlined, ReloadOutlined } from '@ant-design/icons-vue'
import { getFileChanges, openFolder, readFile, tree } from '../api'
import { useChatStore } from '../stores/chat'
import { useConfigStore } from '../stores/config'
import { openWorkspaceFilesPage, resolveOpenFolderMode } from '../utils/openFolder'
import DiffBlock from './DiffBlock.vue'
import MemoryPanel from './MemoryPanel.vue'

const props = defineProps({
  workspaceId: { type: Number, required: true },
  width: { type: Number, default: 300 },
  collapsed: { type: Boolean, default: false },
  // 被共享工作区（Ticket 007）：文件与变更可读，「打开文件夹」与记忆页签收掉——
  // 后者不属共享范围（规格 §2.6），前者服务端也 403。
  readOnly: { type: Boolean, default: false },
})

const store = useChatStore()
const cfg = useConfigStore()
const tab = ref('files')
const treeData = ref([])
const treeLoading = ref(false)
const expandedKeys = ref([])
const opening = ref(false)

// 预览状态：previewError 非空表示读失败（二进制/超 200KB/越界等）
const selectedPath = ref('')
const content = ref('')
const previewError = ref('')
const loading = ref(false)

// 变更记录
const changes = ref([])
const changesLoading = ref(false)

// /fs/tree 的 {name,path,type,children} → a-tree 的 {title,key,isLeaf,children}
// 顺带建 key→节点 映射：a-tree select 事件参数里取自定义字段不可靠，用映射判定叶子
const nodeMap = {}
function toTreeData(nodes) {
  return (nodes || []).map((n) => {
    nodeMap[n.path] = n
    return {
      title: n.name,
      key: n.path,
      isLeaf: n.type !== 'dir',
      children: n.children ? toTreeData(n.children) : undefined,
    }
  })
}

async function loadTree() {
  treeLoading.value = true
  try {
    Object.keys(nodeMap).forEach((k) => delete nodeMap[k]) // 重拉前清映射，防跨工作区/重载后的陈旧条目
    treeData.value = toTreeData((await tree(props.workspaceId)).data)
  } catch (e) {
    message.error('文件树加载失败')
  } finally {
    treeLoading.value = false
  }
}

// 仅文件叶子可选；读取失败（二进制/超 200KB）在预览区展示后端 detail
async function onSelect(keys) {
  const path = keys[0]
  if (!path || nodeMap[path]?.type === 'dir') return
  selectedPath.value = keys[0]
  previewError.value = ''
  content.value = ''
  loading.value = true
  try {
    content.value = (await readFile(props.workspaceId, keys[0])).data.content
  } catch (e) {
    previewError.value = e?.response?.data?.detail || '读取失败'
  } finally {
    loading.value = false
  }
}

function warnBlocked() {
  message.warning('新标签没能打开（可能被浏览器拦截），请允许本站弹出窗口后重试')
}

// 编辑收口到工作台：带 ?name=&file= 新标签打开并定位；没开成给可操作提示
function openInEditor() {
  if (!openWorkspaceFilesPage(props.workspaceId, workspaceName.value, selectedPath.value)) warnBlocked()
}

async function loadChanges() {
  if (!store.currentSessionId) return
  changesLoading.value = true
  try {
    changes.value = (await getFileChanges(store.currentSessionId)).data
  } catch (e) {
    message.error('变更记录加载失败')
  } finally {
    changesLoading.value = false
  }
}

// 切到「变更记录」tab 时按当前会话拉取（a-tab-click 回传 key）
function onTabClick(key) {
  if (key === 'changes') loadChanges()
}

// 内置文件管理器的面包屑根与整页标题用工作区名；没加载到名字时传空串，页面自己兜底显示 #id
const workspaceName = computed(
  () => store.workspaces.find((w) => w.id === props.workspaceId)?.name || '',
)

// 「打开文件夹」：能直开就直开——同机访问时 explorer 的窗口就开在用户眼前；
// 远端 / 远端桌面访问时服务端开窗口用户根本看不见，直接给内置文件管理器整页。
// 直开请求失败（容器里没有 explorer/xdg-open、目录被移走等）也算"打不开"：当场降级，不把用户卡在原地。
// 整页走新标签：聊天页与右栏展开态都不被打断，地址还能收藏。
function openFilesPage() {
  if (!openWorkspaceFilesPage(props.workspaceId, workspaceName.value)) warnBlocked()
}

async function openWorkspaceFolder() {
  if (opening.value) return
  opening.value = true
  try {
    await cfg.ensureLoaded()
    if (resolveOpenFolderMode(cfg.form.openFolderMode, window.location.hostname) === 'web') {
      openFilesPage()
      return
    }
    await openFolder(props.workspaceId)
    message.success('已在系统文件管理器中打开工作区目录')
  } catch {
    openFilesPage()
    message.info('无法直接打开文件夹，已改用内置文件管理器')
  } finally {
    opening.value = false
  }
}

// 文件树右键「引用 @」（规格 2026-12-28）：只对文件叶子出菜单；
// 只读旁观没有输入框也不出菜单。点菜单项把路径交给 chat store，由 ChatInput 追加到草稿并聚焦。
const nodeMenu = ref({ open: false, x: 0, y: 0, path: '' })
function onNodeContext(e, path) {
  e.preventDefault()
  closeNodeMenu()
  if (props.readOnly || !path || nodeMap[path]?.type === 'dir') return
  nodeMenu.value = { open: true, x: e.clientX, y: e.clientY, path }
}
function closeNodeMenu() {
  if (nodeMenu.value.open) nodeMenu.value = { ...nodeMenu.value, open: false }
}
function referenceNode() {
  const path = nodeMenu.value.path
  closeNodeMenu()
  if (!path) return
  store.referenceFile(path)
}
function onDocKeydown(e) {
  if (e.key === 'Escape') closeNodeMenu()
}

// 工作区切换：清空预览状态并重拉文件树（内置文件管理器是独立标签，不在这里联动关闭）
watch(() => props.workspaceId, () => {
  selectedPath.value = ''
  content.value = ''
  previewError.value = ''
  closeNodeMenu()
  loadTree()
})

onMounted(() => {
  loadTree()
  document.addEventListener('click', closeNodeMenu)
  document.addEventListener('keydown', onDocKeydown)
})

onUnmounted(() => {
  document.removeEventListener('click', closeNodeMenu)
  document.removeEventListener('keydown', onDocKeydown)
})
</script>

<template>
  <a-layout-sider class="zc-fp" :width="width" :collapsed="collapsed" :collapsed-width="0" theme="light">
    <a-tabs v-model:activeKey="tab" size="middle" class="zc-fp-tabs" @tab-click="onTabClick">
      <a-tab-pane key="files" tab="文件">
        <div class="zc-fp-toolbar">
          <a-button size="small" :loading="treeLoading" @click="loadTree">
            <template #icon><reload-outlined /></template>
            刷新
          </a-button>
          <a-button v-if="!readOnly" size="small" :loading="opening" @click="openWorkspaceFolder">
            <template #icon><folder-open-outlined /></template>
            打开文件夹
          </a-button>
        </div>
        <a-spin v-if="treeLoading" class="zc-fp-loading" />
        <a-empty v-else-if="!treeData.length" description="工作区为空" />
        <a-tree
          v-else
          :tree-data="treeData"
          v-model:expanded-keys="expandedKeys"
          block-node
          @select="onSelect"
        >
          <template #title="node">
            <span
              class="zc-fp-node"
              :data-path="node.key"
              :title="node.title"
              @contextmenu="onNodeContext($event, node.key)"
            >{{ node.title }}</span>
          </template>
        </a-tree>
        <div v-if="selectedPath" class="zc-fp-preview">
          <div class="zc-fp-preview-head">
            <span class="zc-fp-file" :title="selectedPath">{{ selectedPath }}</span>
            <a-button
              v-if="!previewError"
              size="small"
              class="zc-fp-open-editor"
              title="在新标签打开该文件的整页查看"
              @click="openInEditor"
            >查看具体</a-button>
          </div>
          <a-spin v-if="loading" class="zc-fp-loading" />
          <template v-else>
            <a-alert v-if="previewError" type="warning" :message="previewError" show-icon />
            <pre v-else class="zc-fp-content">{{ content }}</pre>
          </template>
        </div>
      </a-tab-pane>
      <a-tab-pane key="changes" tab="变更记录">
        <div class="zc-fp-toolbar">
          <a-button size="small" :loading="changesLoading" @click="loadChanges">
            <template #icon><reload-outlined /></template>
            刷新
          </a-button>
        </div>
        <a-empty v-if="!store.currentSessionId" description="打开会话后可查看变更记录" />
        <a-spin v-else-if="changesLoading" class="zc-fp-loading" />
        <a-empty v-else-if="!changes.length" description="暂无变更" />
        <div v-else class="zc-fp-changes">
          <DiffBlock
            v-for="c in changes"
            :key="c.id"
            :diff="c.diff"
            :path="c.path"
            :action="c.action"
            :session-id="store.currentSessionId"
            :change-id="c.id"
          />
        </div>
      </a-tab-pane>
      <a-tab-pane v-if="!readOnly" key="memory" tab="记忆">
        <MemoryPanel :workspace-id="props.workspaceId" />
      </a-tab-pane>
    </a-tabs>
    <div
      v-if="nodeMenu.open"
      class="zc-fp-node-menu"
      :style="{ left: nodeMenu.x + 'px', top: nodeMenu.y + 'px' }"
      @click.stop
      @contextmenu.prevent
    >
      <button type="button" class="zc-fp-node-menu-item" @click="referenceNode">引用 @</button>
    </div>
  </a-layout-sider>
</template>

<style scoped>
.zc-fp {
  background: var(--zc-sidebar-bg) !important;
  border-left: 1px solid var(--zc-border);
  overflow-y: auto;
}
.zc-fp-tabs {
  padding: 0 10px;
}
.zc-fp-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 4px 0 8px;
}
.zc-fp-loading {
  display: block;
  margin: 24px auto;
}
.zc-fp-preview {
  border-top: 1px solid var(--zc-border);
  padding-top: 8px;
  margin-top: 4px;
}
.zc-fp-preview-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
}
.zc-fp-file {
  font-size: 12px;
  color: var(--zc-text-sub);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.zc-fp-content {
  margin: 0;
  padding: 8px;
  max-height: 40vh;
  overflow: auto;
  background: var(--zc-bg);
  border: 1px solid var(--zc-border);
  border-radius: 4px;
  font-family: ui-monospace, SFMono-Regular, Consolas, 'Courier New', monospace;
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-all;
  color: var(--zc-text);
}
.zc-fp-changes {
  padding-bottom: 8px;
}
.zc-fp-node-menu {
  position: fixed;
  z-index: 1050;
  min-width: 110px;
  padding: 4px;
  background: var(--zc-bg-card);
  border: 1px solid var(--zc-border);
  border-radius: 6px;
  box-shadow: 0 6px 20px rgba(0, 0, 0, 0.16);
}
.zc-fp-node-menu-item {
  display: block;
  width: 100%;
  padding: 5px 10px;
  border: 0;
  border-radius: 4px;
  background: transparent;
  color: var(--zc-text);
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}
.zc-fp-node-menu-item:hover {
  background: var(--zc-bg);
}
</style>
