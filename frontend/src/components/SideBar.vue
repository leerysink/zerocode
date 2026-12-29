<script setup>
// 左栏：应用分组 + 会话列表。2026-09-20 起「文件夹」即应用——分组行由 GET /apps 驱动
// （一行 = 一个应用），手动挂目录的旧工作区不再作为入口出现（记录仍在 workspace 表里，只是不展示）。
// 分组行最右侧两个入口：`+` = 在该应用下直接建会话并打开（无弹窗）；`⋯` = 重命名 / 删除应用。
// 删除按规格 08 FR8-08 走「输入 slug 才能确认」；M1 只删平台记录，工程目录与数据库保留并在文案里说明。
// 组头左侧箭头示折叠态，点击折叠/展开成员（默认展开）；按住组头上下拖可改文件夹顺序——
// 折叠态与顺序都只记在本机 localStorage（见 useSidebarFolders），换浏览器回到服务端默认序。
// 成员默认显 5 条，每次点「展开更多」再多显 5 条；「收起」回到默认 5 条；hover 出删除。
// 「共享给我」（Ticket 007 / 规格 §2.2）：自有分组下方独立区块，组头只读——不可拖、无 `+`、
// 无重命名/删除菜单、会话行无删除；会话本身可点开（只读聊天的实现在 ChatView）。
import { computed, onMounted, reactive, ref } from 'vue'
import { message } from 'ant-design-vue'
import {
  CheckCircleFilled, ClockCircleOutlined, CloseCircleFilled,
  DeleteOutlined, EllipsisOutlined, FolderOutlined, LoadingOutlined, PlusOutlined,
  RightOutlined,
} from '@ant-design/icons-vue'
import {
  createSession, deleteApp, deleteSession, listApps, listSessionsBatch, listSharedApps,
  renameApp,
} from '../api'
import { useChatStore } from '../stores/chat'
import { useSessionLiveStatus } from '../composables/useSessionLiveStatus'
import { useSidebarFolders } from '../composables/useSidebarFolders'
import { relativeTime } from '../utils/time'
import NewSessionModal from './NewSessionModal.vue'

const props = defineProps({
  width: { type: Number, default: 260 },
  collapsed: { type: Boolean, default: false },
})
const panelStyle = computed(() => ({ width: props.collapsed ? '0px' : `${props.width}px` }))

const store = useChatStore()

// ---- 会话状态角标（spec 2026-11-04）----
// 所有会话都显示（含当前会话）；结束态只提醒「本页打开之后才结束」的那一批，
// 否则历史里大量 idle 会话会被误当成刚完成。消除只活在本次页面内，不落库。
const { statuses } = useSessionLiveStatus()
const pageOpenedAt = Date.now()
const dismissed = reactive(new Set())

const BADGE_TEXT = {
  waiting: '等待你回答或确认',
  running: '运行中',
  completed: '已完成',
  failed: '已停止或失败',
}

function badgeOf(s) {
  const st = statuses.value[s.id]
  if (!st) return null
  // 挂起等人时 run 仍在跑，等待必须压过转圈，否则用户看不出是在等自己
  if (st.waiting === 'ask' || st.waiting === 'confirm') return 'waiting'
  if (st.running) return 'running'
  if (!st.last_outcome) return null
  if (!(st.finished_at * 1000 > pageOpenedAt)) return null
  if (dismissed.has(`${s.id}:${st.finished_at}`)) return null
  return st.last_outcome === 'completed' ? 'completed' : 'failed'
}

function onBadgeClick(s, wsId) {
  const state = badgeOf(s)
  if (state === 'completed' || state === 'failed') {
    dismissed.add(`${s.id}:${statuses.value[s.id].finished_at}`)
  }
  store.openSession(s.id, wsId)
}
const showNew = ref(false)
const loading = ref(true)
const apps = ref([])
const sharedApps = ref([])
const expand = reactive({}) // wsId -> 当前可见条数（缺省 = VISIBLE）
const rename = reactive({ open: false, app: null, name: '' })
const del = reactive({ open: false, app: null, typed: '' })

const VISIBLE = 5 // brief：默认每组显 5 个
const BATCH = 5 // 每次点击再展开 5 个

// 拖拽落点按组行的实际几何算；读不到 DOM 时给空数组，让 startDrag 直接放弃而不是猜位置
const groupsEl = ref(null)
function getGroupRects() {
  const root = groupsEl.value
  if (!root) return []
  return [...root.children]
    .filter((el) => el.classList.contains('zc-group'))
    .map((el) => {
      const box = el.getBoundingClientRect()
      return { top: box.top, height: box.height }
    })
}
const { applyOrder, syncOrder, setFolded, isFolded, startDrag, onHeadClick, draggingId } =
  useSidebarFolders({ getGroupRects })
const groups = computed(() => applyOrder(apps.value))

const sessionsOf = (wsId) => store.sessionsByWs[wsId] || []
function limitOf(wsId) {
  return expand[wsId] || VISIBLE
}
function visibleSessions(wsId) {
  return sessionsOf(wsId).slice(0, limitOf(wsId))
}
function remainingCount(wsId) {
  return Math.max(0, sessionsOf(wsId).length - limitOf(wsId))
}
function hasMore(wsId) {
  return remainingCount(wsId) > 0
}
function isExpanded(wsId) {
  return limitOf(wsId) > VISIBLE
}
function expandMore(wsId) {
  expand[wsId] = limitOf(wsId) + BATCH
}
function collapse(wsId) {
  delete expand[wsId]
}
function moreLabel(wsId) {
  const rest = remainingCount(wsId)
  return rest <= BATCH ? `展开其余 ${rest} 个会话` : `展开更多（还有 ${rest} 个会话）`
}

// 拉应用 + 一次批量拉全部应用的会话填 sessionsByWs（逐应用发 N 个请求会随应用数线性变慢）。
// loadWorkspaces 仍要跑：文件面板面包屑与输入区的工作区名回显读的是 store.workspaces
// （按 id 查，含旧工作区），改名后也要靠它刷新。
async function loadAll() {
  loading.value = true
  try {
    const [res, sharedRes] = await Promise.all([
      listApps(), listSharedApps(), store.loadWorkspaces(),
    ])
    apps.value = res.data
    store.apps = res.data // 创作首页（ChatHome）读同一份，不重复请求
    sharedApps.value = sharedRes.data
    syncOrder(res.data) // 补进新建的应用、剔掉已删的，存的顺序才跟真实行对得上
    const all = [...res.data, ...sharedRes.data]
    const wsIds = [...new Set(all.map((a) => a.workspace_id))]
    const grouped = wsIds.length ? (await listSessionsBatch(wsIds)).data : {}
    for (const a of all) {
      store.sessionsByWs[a.workspace_id] = grouped[a.workspace_id] || []
    }
  } catch (e) {
    message.error(e?.response?.data?.detail || '加载失败')
  } finally {
    loading.value = false
  }
}
onMounted(loadAll)

async function removeSession(wsId, s) {
  try {
    await deleteSession(s.id)
    store.forgetSession(s.id) // 删掉的会话不再留在切回缓存里
    store.sessionsByWs[wsId] = sessionsOf(wsId).filter((x) => x.id !== s.id)
    if (store.currentSessionId === s.id) store.currentSessionId = null
    message.success('会话已删除')
  } catch (e) {
    message.error(e?.response?.data?.detail || '删除失败')
  }
}

// ---- 行内操作：+ 建会话 ----
async function addSession(app) {
  try {
    const { data: s } = await createSession({ workspace_id: app.workspace_id })
    store.sessionsByWs[app.workspace_id] = [s, ...sessionsOf(app.workspace_id)]
    setFolded(app.id, false) // 新会话必须看得见：顺手展开被折叠的组
    await store.openSession(s.id, app.workspace_id)
  } catch (e) {
    message.error(e?.response?.data?.detail || '新建会话失败')
  }
}

// ---- 行内操作：⋯ 重命名 / 删除 ----
function openRename(app) {
  rename.app = app
  rename.name = app.name
  rename.open = true
}
const renameOk = computed(() => !!rename.name.trim())
async function doRename() {
  if (!rename.app || !renameOk.value) return
  try {
    await renameApp(rename.app.id, rename.name.trim())
    message.success('已重命名')
    rename.open = false
    await loadAll() // app_project.name 与 workspace.name 同步变了，两侧名字都要重新拉
  } catch (e) {
    message.error(e?.response?.data?.detail || '重命名失败')
  }
}

function openDelete(app) {
  del.app = app
  del.typed = ''
  del.open = true
}
const deleteOk = computed(() => !!del.app && del.typed === del.app.slug)
async function doDelete() {
  if (!del.app || !deleteOk.value) return
  const app = del.app
  try {
    const { data } = await deleteApp(app.id)
    const kept = data?.kept
    message.success(kept?.root_path ? `应用已删除，工程目录保留在 ${kept.root_path}` : '应用已删除')
    del.open = false
    if (store.currentWorkspaceId === app.workspace_id) {
      store.currentSessionId = null // 正在聊的就是这个应用：右栏渲染门与消息流一起收口
      store.currentWorkspaceId = null
    }
    delete store.sessionsByWs[app.workspace_id]
    await loadAll()
  } catch (e) {
    message.error(e?.response?.data?.detail || '删除失败')
  }
}
</script>

<template>
  <aside class="zc-sidebar" :class="{ 'is-collapsed': collapsed }" :style="panelStyle">
    <div class="zc-logo">
      <span class="zc-logo-mark" aria-hidden="true">
        <svg viewBox="0 0 24 24" width="14" height="14" fill="none">
          <path
            d="M12 3c.5 5 4 8.5 9 9-5 .5-8.5 4-9 9-.5-5-4-8.5-9-9 5-.5 8.5-4 9-9z"
            fill="currentColor"
          />
        </svg>
      </span>
      <span class="zc-logo-text">造坞</span>
    </div>
    <a-button type="primary" block class="zc-new-btn" @click="showNew = true">＋ 新会话</a-button>
    <div ref="groupsEl" class="zc-groups">
      <a-spin v-if="loading" class="zc-loading" />
      <a-empty v-else-if="!apps.length" description="还没有应用">
        <router-link class="zc-empty-link" to="/apps">去「应用」页新建应用</router-link>
      </a-empty>
      <div v-for="app in groups" :key="app.id" class="zc-group" :class="{ 'is-dragging': draggingId === app.id }">
        <div
          class="zc-group-head"
          title="点击折叠/展开；按住上下拖动可调整顺序"
          @pointerdown="startDrag($event, app.id)"
          @click="onHeadClick(app.id)"
        >
          <right-outlined class="zc-fold-arrow" :class="{ 'is-open': !isFolded(app.id) }" />
          <folder-outlined class="zc-folder-icon" />
          <span class="zc-ws-name">{{ app.name }}</span>
          <span class="zc-count">{{ sessionsOf(app.workspace_id).length }}</span>
          <plus-outlined class="zc-add" title="在该应用下新建会话"
                         @pointerdown.stop @click.stop="addSession(app)" />
          <a-dropdown :trigger="['click']" placement="bottomRight">
            <ellipsis-outlined class="zc-menu-btn" @pointerdown.stop @click.stop />
            <template #overlay>
              <div class="zc-app-menu">
                <div class="zc-app-menu-item zc-menu-rename" @click.stop="openRename(app)">重命名</div>
                <div class="zc-app-menu-item zc-app-menu-danger zc-menu-del" @click.stop="openDelete(app)">
                  删除应用
                </div>
              </div>
            </template>
          </a-dropdown>
        </div>
        <div v-show="!isFolded(app.id)" class="zc-group-body">
          <div v-if="!sessionsOf(app.workspace_id).length" class="zc-none">暂无会话</div>
          <template v-for="s in visibleSessions(app.workspace_id)" :key="s.id">
            <div
              class="zc-session"
              :class="{ active: s.id === store.currentSessionId }"
              @click="store.openSession(s.id, app.workspace_id)"
            >
              <span class="zc-title">{{ s.title }}</span>
              <span
                v-if="badgeOf(s)"
                class="zc-session-status"
                :class="`is-${badgeOf(s)}`"
                :title="BADGE_TEXT[badgeOf(s)]"
                :aria-label="BADGE_TEXT[badgeOf(s)]"
                @click.stop="onBadgeClick(s, app.workspace_id)"
              >
                <loading-outlined v-if="badgeOf(s) === 'running'" spin />
                <clock-circle-outlined v-else-if="badgeOf(s) === 'waiting'" />
                <check-circle-filled v-else-if="badgeOf(s) === 'completed'" />
                <close-circle-filled v-else />
              </span>
              <span class="zc-time">{{ relativeTime(s.updated_at) }}</span>
              <a-popconfirm title="删除该会话？" @confirm="removeSession(app.workspace_id, s)">
                <delete-outlined class="zc-del" @click.stop />
              </a-popconfirm>
            </div>
          </template>
          <div v-if="hasMore(app.workspace_id) || isExpanded(app.workspace_id)" class="zc-more-row">
            <a v-if="hasMore(app.workspace_id)" class="zc-more" @click="expandMore(app.workspace_id)">
              {{ moreLabel(app.workspace_id) }}
            </a>
            <a v-if="isExpanded(app.workspace_id)" class="zc-more zc-more-collapse"
               @click="collapse(app.workspace_id)">
              收起
            </a>
          </div>
        </div>
      </div>
      <template v-if="sharedApps.length">
        <div class="zc-shared-title">共享给我</div>
        <div v-for="app in sharedApps" :key="`shared-${app.id}`" class="zc-shared-group">
          <div class="zc-shared-head" :title="`所有者：${app.owner_nickname}`">
            <folder-outlined class="zc-folder-icon" />
            <span class="zc-ws-name">{{ app.name }}</span>
            <span class="zc-owner">{{ app.owner_nickname }}</span>
            <span class="zc-count">{{ sessionsOf(app.workspace_id).length }}</span>
            <plus-outlined class="zc-add" title="在该应用下新建会话"
                           @pointerdown.stop @click.stop="addSession(app)" />
          </div>
          <div class="zc-group-body">
            <div v-if="!sessionsOf(app.workspace_id).length" class="zc-none">暂无会话</div>
            <div
              v-for="s in visibleSessions(app.workspace_id)"
              :key="`shared-session-${s.id}`"
              class="zc-session"
              :class="{ active: s.id === store.currentSessionId }"
              @click="store.openSession(s.id, app.workspace_id)"
            >
              <span class="zc-title">{{ s.title }}</span>
              <span
                v-if="badgeOf(s)"
                class="zc-session-status"
                :class="`is-${badgeOf(s)}`"
                :title="BADGE_TEXT[badgeOf(s)]"
                :aria-label="BADGE_TEXT[badgeOf(s)]"
                @click.stop="onBadgeClick(s, app.workspace_id)"
              >
                <loading-outlined v-if="badgeOf(s) === 'running'" spin />
                <clock-circle-outlined v-else-if="badgeOf(s) === 'waiting'" />
                <check-circle-filled v-else-if="badgeOf(s) === 'completed'" />
                <close-circle-filled v-else />
              </span>
              <span class="zc-time">{{ relativeTime(s.updated_at) }}</span>
              <a-popconfirm v-if="s.access === 'full'" title="删除该会话？"
                            @confirm="removeSession(app.workspace_id, s)">
                <delete-outlined class="zc-del" @click.stop />
              </a-popconfirm>
            </div>
            <div v-if="hasMore(app.workspace_id) || isExpanded(app.workspace_id)" class="zc-more-row">
              <a v-if="hasMore(app.workspace_id)" class="zc-more" @click="expandMore(app.workspace_id)">
                {{ moreLabel(app.workspace_id) }}
              </a>
              <a v-if="isExpanded(app.workspace_id)" class="zc-more zc-more-collapse"
                 @click="collapse(app.workspace_id)">
                收起
              </a>
            </div>
          </div>
        </div>
      </template>
    </div>
    <NewSessionModal v-model:open="showNew" :apps="apps" @created="loadAll" />

    <a-modal v-model:open="rename.open" title="重命名应用" ok-text="保存" destroy-on-close
             :ok-button-props="{ disabled: !renameOk }" @ok="doRename">
      <a-input v-model:value="rename.name" placeholder="应用名称" class="zc-rename-input" />
      <p class="zc-modal-tip">只改显示名；应用标识（{{ rename.app?.slug }}）与工程目录保持不变。</p>
    </a-modal>

    <a-modal v-model:open="del.open" title="删除应用" ok-text="确认删除" ok-type="danger" destroy-on-close
             :ok-button-props="{ disabled: !deleteOk }" @ok="doDelete">
      <p class="zc-modal-warn">
        将删除应用「{{ del.app?.name }}」及其下 {{ sessionsOf(del.app?.workspace_id ?? 0).length }} 个会话记录。
      </p>
      <p class="zc-modal-tip">
        工程目录保留在 {{ del.app?.root_path }}，数据库 {{ del.app?.slug }}_dev / {{ del.app?.slug }}_prod
        也保留；如需彻底清理，请自行删除目录与库。
      </p>
      <p class="zc-modal-tip">请输入应用标识 <b>{{ del.app?.slug }}</b> 以确认：</p>
      <a-input v-model:value="del.typed" :placeholder="del.app?.slug" />
    </a-modal>
  </aside>
</template>

<style scoped>
.zc-sidebar {
  flex: 0 0 auto;
  width: 260px;
  display: flex;
  flex-direction: column;
  background: var(--zc-sidebar-bg);
  border-right: 1px solid var(--zc-border);
  padding: 12px 10px 10px;
  box-sizing: border-box;
  overflow: hidden;
  transition: width 0.2s ease, padding 0.2s ease;
}
/* 0 宽 + 内边距会被 border-box 撑成 24px，必须一并归零；内容留在 DOM 里，收起不丢状态 */
.zc-sidebar.is-collapsed {
  padding-left: 0;
  padding-right: 0;
  border-right-width: 0;
}
.zc-logo {
  display: flex;
  align-items: center;
  gap: var(--zc-space-2);
  padding: 2px 4px 12px;
  color: var(--zc-primary);
  font-size: 18px;
  font-weight: 700;
  letter-spacing: 0.6px;
  line-height: 1;
  user-select: none;
}
/* 品牌标：与创作首页插画 / 登录页同一套主色圆角块 + 星形记号 */
.zc-logo-mark {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  border-radius: 7px;
  color: #fff;
  background: linear-gradient(135deg, var(--zc-primary), rgba(var(--zc-primary-rgb), 0.72));
  box-shadow: 0 2px 6px rgba(var(--zc-primary-rgb), 0.28);
}
.zc-logo-mark svg {
  display: block;
}
/* 新建按钮改圆角卡片态并带一层主色投影；字号/字重沿用按钮默认，只做几何与阴影 */
.zc-new-btn {
  height: 36px;
  border-radius: var(--zc-radius-card);
  font-size: var(--zc-font-sm);
  font-weight: 500;
  letter-spacing: 0.5px;
  box-shadow: 0 2px 8px rgba(var(--zc-primary-rgb), 0.22);
  transition: transform 0.15s ease, box-shadow 0.15s ease;
}
.zc-new-btn:hover {
  transform: translateY(-1px);
  box-shadow: 0 4px 12px rgba(var(--zc-primary-rgb), 0.28);
}
.zc-new-btn:active {
  transform: translateY(0);
  box-shadow: 0 2px 6px rgba(var(--zc-primary-rgb), 0.22);
}
.zc-groups {
  flex: 1;
  overflow-y: auto;
  margin-top: 14px;
  padding-right: 2px;
  min-height: 0;
  scrollbar-width: thin;
  scrollbar-color: rgba(var(--zc-text-rgb), 0.18) transparent;
}
.zc-groups::-webkit-scrollbar {
  width: 6px;
}
.zc-groups::-webkit-scrollbar-thumb {
  border-radius: var(--zc-radius-pill);
  background: rgba(var(--zc-text-rgb), 0.16);
}
.zc-groups::-webkit-scrollbar-track {
  background: transparent;
}
.zc-loading {
  display: block;
  margin: 24px auto;
}
.zc-empty-link {
  color: var(--zc-primary);
}
.zc-group {
  margin-bottom: 4px;
}
/* 拖动中的那一组：抬起来一点，跟其它行拉开层次（换位是实时提交的，不补位移动画） */
.zc-group.is-dragging .zc-group-head {
  background: var(--zc-bg-card);
  box-shadow: 0 6px 18px rgba(var(--zc-shadow-rgb), 0.16);
}
.zc-group-head {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border-radius: var(--zc-radius-inner);
  cursor: pointer;
  font-size: var(--zc-font-sm);
  font-weight: 500;
  color: var(--zc-text);
  user-select: none;
  /* 触屏下按住组头是拖拽排序，不能让浏览器顺手把这段当成滚动/文字选择 */
  touch-action: none;
  transition: background 0.15s ease;
}
.zc-group-head:hover {
  background: var(--zc-bg);
}
/* 折叠指示箭头：默认朝右=已折叠，转 90° 朝下=已展开 */
.zc-fold-arrow {
  flex-shrink: 0;
  width: 10px;
  font-size: 9px;
  color: var(--zc-text-sub);
  opacity: 0.75;
  transition: transform 0.18s ease, color 0.15s ease, opacity 0.15s ease;
}
.zc-group-head:hover .zc-fold-arrow {
  color: var(--zc-text);
  opacity: 1;
}
.zc-fold-arrow.is-open {
  transform: rotate(90deg);
}
.zc-folder-icon {
  flex-shrink: 0;
  font-size: 13px;
  color: var(--zc-text-sub);
  transition: color 0.15s ease;
}
.zc-group-head:hover .zc-folder-icon,
.zc-shared-head:hover .zc-folder-icon {
  color: var(--zc-primary);
}
.zc-ws-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 会话数做成胶囊计数：与行尾「+ / ⋯」拉开层次，组头 hover 时随主色提亮 */
.zc-count {
  flex-shrink: 0;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  box-sizing: border-box;
  border-radius: var(--zc-radius-pill);
  background: rgba(var(--zc-text-rgb), 0.06);
  color: var(--zc-text-sub);
  font-size: 11px;
  font-weight: 500;
  line-height: 18px;
  text-align: center;
  font-variant-numeric: tabular-nums;
  transition: background 0.15s ease, color 0.15s ease;
}
.zc-group-head:hover .zc-count {
  background: rgba(var(--zc-primary-rgb), 0.12);
  color: var(--zc-primary);
}
/* 行尾操作常驻但压暗（用户要的是「看得见 + 和 ⋯」，纯 hover 显形容易被当成没做），
   hover 到组头才提亮；与既有会话删除图标的 hover 语言同一套。 */
.zc-add,
.zc-menu-btn {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: 5px;
  font-size: 12px;
  opacity: 0.45;
  color: var(--zc-text-sub);
  transition: opacity 0.15s ease, background 0.15s ease, color 0.15s ease;
}
.zc-add:hover,
.zc-menu-btn:hover {
  opacity: 1;
  color: var(--zc-primary);
  background: rgba(var(--zc-primary-rgb), 0.12);
}
.zc-group-head:hover .zc-add,
.zc-group-head:hover .zc-menu-btn,
.zc-menu-btn:focus {
  opacity: 1;
}
.zc-app-menu {
  min-width: 128px;
  padding: 4px;
  background: var(--zc-bg-card);
  border: 1px solid var(--zc-border);
  border-radius: var(--zc-radius-card);
  box-shadow: 0 6px 20px rgba(var(--zc-shadow-rgb), 0.16);
}
.zc-app-menu-item {
  padding: 6px 10px;
  font-size: var(--zc-font-sm);
  color: var(--zc-text);
  border-radius: var(--zc-radius-inner);
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
}
.zc-app-menu-item:hover {
  background: rgba(var(--zc-primary-rgb), 0.1);
  color: var(--zc-primary);
}
.zc-app-menu-danger {
  color: var(--zc-danger);
}
.zc-app-menu-danger:hover {
  background: rgba(var(--zc-danger-rgb), 0.1);
  color: var(--zc-danger);
}
/* 组内成员沿一条淡引导线缩进，会话行不再各自手写左内距 */
.zc-group-body {
  position: relative;
  margin: 2px 0 2px 13px;
  padding: 2px 0 2px 7px;
  border-left: 1px solid var(--zc-border);
}
.zc-session {
  position: relative;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border-radius: var(--zc-radius-inner);
  cursor: pointer;
  font-size: var(--zc-font-sm);
  line-height: 1.45;
  color: var(--zc-text);
  transition: background 0.15s ease, color 0.15s ease;
}
.zc-session:hover {
  background: var(--zc-bg);
}
.zc-session.active {
  background: rgba(var(--zc-primary-rgb), 0.11);
  color: var(--zc-primary);
  font-weight: 500;
}
/* 选中项在引导线上点一段主色竖条，不额外占行内空间 */
.zc-session.active::before {
  content: '';
  position: absolute;
  left: -9px;
  top: 5px;
  bottom: 5px;
  width: 2px;
  border-radius: 1px;
  background: var(--zc-primary);
}
.zc-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.zc-session-status {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  font-size: 13px;
  line-height: 1;
  cursor: pointer;
}
.zc-session-status.is-running {
  color: var(--zc-primary);
}
.zc-session-status.is-waiting {
  color: var(--zc-status-waiting);
}
.zc-session-status.is-completed {
  color: var(--zc-status-done);
}
.zc-session-status.is-failed {
  color: var(--zc-status-failed);
}
.zc-time {
  flex-shrink: 0;
  color: var(--zc-text-sub);
  font-size: var(--zc-font-xs);
  font-variant-numeric: tabular-nums;
}
.zc-session.active .zc-time {
  color: var(--zc-primary);
  opacity: 0.72;
}
.zc-del {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  border-radius: 5px;
  font-size: 12px;
  opacity: 0;
  color: var(--zc-text-sub);
  transition: opacity 0.15s ease, background 0.15s ease, color 0.15s ease;
}
.zc-del:hover {
  color: var(--zc-danger);
  background: rgba(var(--zc-danger-rgb), 0.12);
}
.zc-session:hover .zc-del {
  opacity: 1;
}
.zc-more-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0 2px;
}
.zc-more {
  display: inline-block;
  margin: 2px 0 0;
  padding: 4px 8px;
  border-radius: var(--zc-radius-inner);
  font-size: var(--zc-font-xs);
  color: var(--zc-text-sub);
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
}
.zc-more:hover {
  color: var(--zc-primary);
  background: rgba(var(--zc-primary-rgb), 0.08);
}
.zc-none {
  padding: 4px 8px;
  font-size: var(--zc-font-xs);
  color: var(--zc-text-sub);
}
/* 「共享给我」区块（Ticket 007）：与自有分组同形，但组头只读——不可拖、无 +、无 ⋯ */
.zc-shared-title {
  margin: 14px 4px 6px;
  padding-top: 12px;
  border-top: 1px solid var(--zc-border);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 1px;
  color: var(--zc-text-sub);
}
.zc-shared-head {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border-radius: var(--zc-radius-inner);
  font-size: var(--zc-font-sm);
  font-weight: 500;
  color: var(--zc-text);
  user-select: none;
  transition: background 0.15s ease;
}
.zc-shared-head:hover {
  background: var(--zc-bg);
}
.zc-owner {
  flex-shrink: 0;
  max-width: 72px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 0 6px;
  font-size: 11px;
  line-height: 16px;
  color: var(--zc-text-sub);
  background: var(--zc-bg);
  border: 1px solid var(--zc-border);
  border-radius: var(--zc-radius-pill);
}
.zc-modal-tip {
  margin: 8px 0 0;
  color: var(--zc-text-sub);
  font-size: 12px;
  line-height: 1.6;
  word-break: break-all;
}
.zc-modal-warn {
  margin: 0 0 4px;
  font-size: 13px;
  color: var(--zc-text);
}
</style>
