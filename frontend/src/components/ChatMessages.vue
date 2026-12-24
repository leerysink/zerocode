<script setup>
// 中栏对话流：无会话空态（大标题+副标题）/ 消息渲染（user 右侧浅蓝气泡、assistant Markdown 高亮、
// tool 折叠块与预览卡、提问卡、确认卡、error 红气泡+重试）/ 流式气泡（streamingContent 非空才渲染）。
// 提问卡与确认卡都不是浮在底部的独立控件：它们是消息流的一部分，由对应工具调用行渲染
// （见 isAskCard / confirmCardState），所以刷新、切会话、重连后都能从历史原样重建。
// 滚动策略：新消息/新卡片强制滚底；流式增量仅在用户已贴底时跟随，不打断上翻阅读。
// 右缘提问导航条（prompt rail）：每根横杠对应一次用户提问，悬停看全文、点击滚过去；
// 位置映射与高亮判定在 promptRailModel，DOM 量测在 useChatPromptRail，本组件只挂锚点与接线。
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useChatStore } from '../stores/chat'
import { assistantIdOf, normalizeMessages } from '../stores/messageModel'
import { useChatPromptRail } from '../composables/useChatPromptRail'
import MarkdownView from './MarkdownView.vue'
import ToolCallBlock from './ToolCallBlock.vue'
import DelegateCard from './DelegateCard.vue'
import AskUserCard from './AskUserCard.vue'
import ConfirmCard from './ConfirmCard.vue'
import ThinkingBlock from './ThinkingBlock.vue'
import TodoCard from './TodoCard.vue'
import PreviewCard from './PreviewCard.vue'
import PageInspectCard from './PageInspectCard.vue'
import BrowserFlowCard from './BrowserFlowCard.vue'
import WebFetchCard from './WebFetchCard.vue'
import WebDownloadCard from './WebDownloadCard.vue'
import RunPythonCard from './RunPythonCard.vue'
import ImportArtifactCard from './ImportArtifactCard.vue'
import ChatPromptRail from './ChatPromptRail.vue'
import { fileExt, formatBytes } from '../utils/imageAttachments'
import { Modal, message } from 'ant-design-vue'
import { gitLog, gitRevert } from '../api'
import { commitForMessage } from '../utils/gitHistory'

// 附件两档：图片走预览组，文件走下载卡（服务端 kind 说了算，ADR-0076）
const imageAtts = (atts) => (atts || []).filter((a) => a.kind !== 'file')
const fileAtts = (atts) => (atts || []).filter((a) => a.kind === 'file')

const props = defineProps({
  messages: { type: Array, default: () => [] },
  streaming: { type: String, default: '' },
  streamingThinking: { type: String, default: '' },
  hasSession: { type: Boolean, default: false },
  loading: { type: Boolean, default: false },
})

const store = useChatStore()

// Markdown 渲染已抽至 MarkdownView.vue（markdown-it 模块级单例 + 按 content 的 computed 缓存）：
// 流式期间本组件随 token 重渲染，但历史气泡的 content 不变 → 子组件 computed 不重算，零重解析。

// 预览工具（规格 2026-10-29-agent-preview-tools §8）：三个工具共用 PreviewCard。
// 名单与后端 llm.PREVIEW_TOOL_NAMES 同名同序；这里刻意不 import 后端常量（前端拿不到），
// 增删预览工具时两处一起改——名字对不上的后果是卡片落回通用折叠块，不会静默出错。
const PREVIEW_TOOL_NAMES = ['preview_status', 'preview_logs', 'preview_restart']
// preview_page 有自己的结果卡（页面文本/截图/视觉诊断）；名单与后端 BROWSER_TOOL_NAMES 同名，
// 漏改的后果是落回通用折叠块，不会静默出错。
const PAGE_TOOL_NAMES = ['preview_page']
// 交互浏览器三件套（规格 2026-11-02）：open / step / close 共用一张步骤卡。
// 名单与后端 llm.BROWSER_SESSION_TOOL_NAMES 同名同序（这里刻意不 import 后端常量，前端拿不到），
// 增删交互工具时两处一起改——名字对不上的后果是卡片落回通用折叠块，不会静默出错。
const BROWSER_SESSION_TOOL_NAMES = ['browser_open', 'browser_step', 'browser_close']
// 公网走查三件套（ADR-0053）：与 browser_* 共用 BrowserFlowCard，卡片内部按名字前缀换措辞。
const WEB_SESSION_TOOL_NAMES = ['web_open', 'web_step', 'web_close']
// 联网读取与资源下载（ADR-0053/0054）：各有自己的结果卡（正文/链接 vs url→path 落盘回执）。
const WEB_FETCH_TOOL_NAMES = ['web_fetch', 'web_download']
// 沙箱两件套（ADR-0056/0066）：名单与后端 llm.PYTHON_TOOL_NAMES 同名同序；漏改落回通用折叠块。
const PYTHON_TOOL_NAMES = ['run_python', 'run_shell']

// 渲染前统一归一化：实时事件形状与历史行形状都过这一个函数，组件只认归一化后的字段。
// 归一化后一次工具调用恒为一条记录（args 与 result 同体），所以「call 行/result 行」的
// 区分不再存在，卡片判定只看有没有结果。
const view = computed(() => normalizeMessages(props.messages))

function isPreviewTool(m) {
  return PREVIEW_TOOL_NAMES.includes(m.name || '')
}

function isPageTool(m) {
  return PAGE_TOOL_NAMES.includes(m.name || '')
}

function isBrowserTool(m) {
  const name = m.name || ''
  return BROWSER_SESSION_TOOL_NAMES.includes(name) || WEB_SESSION_TOOL_NAMES.includes(name)
}

function isWebFetchTool(m) {
  return WEB_FETCH_TOOL_NAMES.includes(m.name || '')
}

// 只读旁观（Ticket 008）：被共享者的待答卡只展示，不提供任何可点的出口
const watchOnly = computed(() => store.currentWorkspaceRole === 'collaborator')

// 对话流「回到本轮之前」（票 009 / ADR-0099）：按 message_id 对版本线里的提交，
// 找到之后给这条消息挂入口。没有对应提交（纯读的一轮 / 非应用会话 / 版本线挂了）就不渲染，
// 不给一个点了报错的死按钮。
const rollbackRows = ref([])
const rollbackBusy = ref(false)

async function loadRollbackRows() {
  const wid = store.currentWorkspaceId
  if (!wid) { rollbackRows.value = []; return }
  try {
    const { data } = await gitLog(wid, { limit: 100 })
    rollbackRows.value = data?.commits || []
  } catch {
    rollbackRows.value = []
  }
}

function rollbackParent(m) {
  const mid = assistantIdOf(m)
  if (!m || m.role !== 'assistant' || mid == null) return null
  const c = commitForMessage(rollbackRows.value, mid)
  return c?.parent || null          // 没有父提交（基线那一轮）就没有「之前」可回
}

function askRollback(m) {
  const target = rollbackParent(m)
  if (!target || rollbackBusy.value) return
  Modal.confirm({
    title: '回到本轮之前',
    content: '会把整个工作区恢复到这一轮开始之前的状态，并生成一条新提交（历史只增不减）。'
      + '不影响数据库；已发布的 prod 站点不会变化，需重新发布才生效。',
    okText: '确认回滚',
    okType: 'danger',
    cancelText: '取消',
    onOk: async () => {
      rollbackBusy.value = true
      try {
        const { data } = await gitRevert({ workspace_id: store.currentWorkspaceId, sha: target })
        message.success(data?.committed ? '已回到本轮之前，生成了一条新提交' : '工作区已是该状态，未产生变化')
        await loadRollbackRows()
      } catch (e) {
        message.error(e?.response?.data?.detail || '回滚失败')
      } finally {
        rollbackBusy.value = false
      }
    },
  })
}

watch(() => [store.currentWorkspaceId, store.currentSessionId], loadRollbackRows, { immediate: true })
watch(() => store.running, (now, prev) => { if (prev && !now) loadRollbackRows() })

// 提问卡：ask_user 调用行一律渲染成卡片，待答/已答由有没有结果行决定（见 AskUserCard）。
// 题目已在归一化阶段整形好；没有题目（模型给了空参数）就落回折叠块，不画一张空卡。
function isAskCard(m) {
  return m.name === 'ask_user' && !!m.questions?.length
}

// 有结果就画终态卡；没结果时只有「消息流最后一条」才画进行中卡——
// 更早的无结果记录只可能是进程崩溃留下的孤儿（正常中断会补写结果行），
// 画成进行中会让人以为又在重启
function isPreviewCard(m, i) {
  return isPreviewTool(m) && !!(m.result || i === view.value.length - 1)
}

// 与 isPreviewCard 同一道闸：归一化后一次调用恒为一条记录，只看有没有结果
function isPageCard(m, i) {
  return isPageTool(m) && !!(m.result || i === view.value.length - 1)
}

// 同一个去重闸的第三份用法（有结果或仍是最后一条），不另造判定：
// 实时流里一次调用是 call + result 两条记录，不设闸会常驻一张「正在执行」的假卡，
// 刷新后同一件事又画两张。三张卡的闸门写成同一形状，将来只有一处语义要改。
function isBrowserCard(m, i) {
  return isBrowserTool(m) && !!(m.result || i === view.value.length - 1)
}

// 与三张卡同一道闸：有结果或仍是最后一条（web_fetch 的进行中卡也走这里）
function isWebFetchCard(m, i) {
  return isWebFetchTool(m) && !!(m.result || i === view.value.length - 1)
}

// 资源下载（ADR-0054）：与 web_fetch 同属 web 组名单，但卡片按名字分叉；
// 模板里排在 WebFetchCard 之前，web_download 不会落进读取卡。
function isWebDownloadCard(m, i) {
  return (m.name || '') === 'web_download' && !!(m.result || i === view.value.length - 1)
}

function isPythonTool(m) {
  return PYTHON_TOOL_NAMES.includes(m.name || '')
}

// 与其余卡同一道闸：有结果或仍是最后一条
function isPythonCard(m, i) {
  return isPythonTool(m) && !!(m.result || i === view.value.length - 1)
}

// 产物导入（ADR-0066）：属 fs 组（写语义），没有分组数组，按名字单判。
function isImportArtifactCard(m, i) {
  return (m.name || m.tool_name || '') === 'import_artifact'
    && !!(m.result || m.tool_result || i === view.value.length - 1)
}

// 进度只给「消息流最后一条、还没有结果」的那张卡：历史卡片复活进度条会让人以为又在重启
function liveProgress(m, i) {
  if (m.result) return null
  if (i !== view.value.length - 1) return null
  const p = store.toolProgress
  return p && p.name === (m.name || '') ? p : null
}

// 确认卡：待答态一律接管（没有它用户无从批准/拒绝，而此时预览卡只会显示「正在重启…」，
// 把等决定的场面画成正在执行）；已答态只给非预览工具留痕——预览三件套的结果卡本来就会
// 表达重启成功/被拒/中断，再叠一张确认卡是同一件事说两遍。
// 待答态也要吃进度：preview_restart 受理后到结果行回来之间可以有几分钟的执行期（默认最多
// 等 240s），进度进不了卡片的话用户点完看到的就是「按钮还在、什么都没说」。
// 状态本身已在归一化阶段推出（m.confirmState），这里只做「画不画」的取舍。
function confirmCardState(m) {
  if (!m.confirmState || m.confirmState === 'pending') return m.confirmState || null
  return isPreviewTool(m) ? null : m.confirmState
}

// 自动滚底
const scrollRef = ref(null)
function isNearBottom() {
  const el = scrollRef.value
  return !el || el.scrollHeight - el.scrollTop - el.clientHeight < 80
}
function scrollToBottom() {
  nextTick(() => {
    const el = scrollRef.value
    if (el) el.scrollTop = el.scrollHeight
  })
}
watch(() => props.messages.length, scrollToBottom) // 新消息（user/tool/error/assistant）强制滚底
watch(
  () => props.streaming,
  () => {
    if (isNearBottom()) scrollToBottom()
  }
)
watch(() => props.hasSession, scrollToBottom)
onMounted(scrollToBottom)

// 右缘导航条：量测以 scrollRef 为基准，锚点 data-prompt-index 挂在下面的 user 气泡行上
const { marks: promptMarks, onScroll, scrollToPrompt, measure } = useChatPromptRail({ scrollRef, view })

// 大会话首屏（规格 2026-11-09）：先铺最近 80 条，其余在空闲帧分批前插补齐。
// 触发点只认「消息数组被整体替换」（切会话/缓存恢复）：实时增量是原地 push，数组身份不变，
// 不会把读者正在翻的旧消息窗口重置掉。
const RENDER_STEP = 80
const renderFrom = ref(0)
const renderItems = computed(() => {
  const start = Math.min(renderFrom.value, view.value.length)
  const out = []
  for (let i = start; i < view.value.length; i++) out.push({ i, m: view.value[i] })
  return out
})

let fillTimer = null
function cancelFill() {
  if (fillTimer == null) return
  if (typeof cancelIdleCallback === 'function') cancelIdleCallback(fillTimer)
  else clearTimeout(fillTimer)
  fillTimer = null
}
function scheduleFill() {
  cancelFill()
  if (renderFrom.value <= 0) return
  const run = () => {
    fillTimer = null
    if (renderFrom.value <= 0) return
    const el = scrollRef.value
    const beforeHeight = el ? el.scrollHeight : 0
    const beforeTop = el ? el.scrollTop : 0
    renderFrom.value = Math.max(0, renderFrom.value - RENDER_STEP)
    nextTick(() => {
      // 前插会抬高滚动内容：scrollTop 补回等量高度，读者的视线才不跳
      if (el) el.scrollTop = beforeTop + (el.scrollHeight - beforeHeight)
      measure() // 新渲染出的提问锚点才量得到，导航条随之补齐
      scheduleFill()
    })
  }
  fillTimer = typeof requestIdleCallback === 'function'
    ? requestIdleCallback(run, { timeout: 200 })
    : setTimeout(run, 16)
}
watch(
  () => props.messages,
  (list) => {
    renderFrom.value = Math.max(0, (list?.length || 0) - RENDER_STEP)
    scheduleFill()
  },
  { immediate: true }
)
onBeforeUnmount(cancelFill)
</script>

<template>
  <div class="zc-chat-shell">
    <div ref="scrollRef" class="zc-chat" @scroll="onScroll">
      <!-- 空态：未选择会话 -->
      <div v-if="!hasSession" class="zc-empty">
        <h1 class="zc-empty-title">探索未至之境</h1>
        <p class="zc-empty-sub">从左侧选择一个会话继续，或新建会话开始探索</p>
      </div>
      <template v-else>
        <!-- 未缓存会话的历史还没到：显加载态，不把上一个会话的内容留在中栏 -->
        <div v-if="loading && !view.length" class="zc-empty zc-empty-lite">
          <a-spin size="small" />
          <p class="zc-empty-sub">正在加载会话…</p>
        </div>
        <div v-else-if="!view.length && !streaming" class="zc-empty zc-empty-lite">
          <p class="zc-empty-sub">开始你的第一句话吧</p>
        </div>

        <template v-for="item in renderItems" :key="item.i">
          <!-- user：右侧浅蓝气泡（图片网格在文字之前；queued = 执行中发出的插话，等下一个工具边界注入）。
               data-prompt-index 是导航条的量测与定位锚点，值必须是这条在归一化 view 里的下标。 -->
          <div v-if="item.m.role === 'user'" class="zc-msg is-user" :data-prompt-index="item.i">
            <div class="zc-bubble">
              <div v-if="item.m.attachments && item.m.attachments.length" class="zc-bubble-images">
                <a-image-preview-group v-if="imageAtts(item.m.attachments).length">
                  <a-image v-for="a in imageAtts(item.m.attachments)" :key="a.id" :src="a.url" :alt="a.filename" :width="160" />
                </a-image-preview-group>
                <a
                  v-for="a in fileAtts(item.m.attachments)"
                  :key="a.id"
                  class="zc-bubble-file"
                  :href="a.url"
                  :download="a.filename"
                  :title="a.filename"
                >
                  <span class="zc-bubble-file-ext">{{ fileExt(a.filename) || '文件' }}</span>
                  <span class="zc-bubble-file-name">{{ a.filename }}</span>
                  <span v-if="a.size_bytes" class="zc-bubble-file-size">{{ formatBytes(a.size_bytes) }}</span>
                </a>
              </div>
              <span v-if="item.m.content" class="zc-bubble-text">{{ item.m.content }}</span>
              <span v-if="item.m.queued" class="zc-queued">排队中</span>
            </div>
          </div>
          <!-- assistant：思考块（reasoning）+ Markdown 渲染（MarkdownView 按 content 缓存，
               空内容但有思考的历史消息也渲染；纯 tool_calls 空内容行仍不渲染） -->
          <div v-else-if="item.m.role === 'assistant' && (item.m.content || item.m.reasoning)" class="zc-msg is-assistant">
            <div class="zc-assistant">
              <!-- reasoning_open：这一轮收口时用户还点开着思考块，接过来才不把正在读的人折叠掉 -->
              <ThinkingBlock v-if="item.m.reasoning" :thinking="item.m.reasoning"
                             :open="item.m.reasoning_open === true" />
              <MarkdownView v-if="item.m.content" class="zc-md" :content="item.m.content" />
              <div v-if="!watchOnly && rollbackParent(item.m)" class="zc-rollback-row">
                <a-button size="small" type="link" :loading="rollbackBusy" @click="askRollback(item.m)">
                  回到本轮之前
                </a-button>
              </div>
            </div>
          </div>
          <!-- notice：压缩进行中（转圈）与完成等系统提示（灰字），居中分隔 -->
          <div v-else-if="item.m.role === 'notice'" class="zc-msg is-notice">
            <span class="zc-notice-text">
              <a-spin v-if="item.m.kind === 'compacting'" size="small" class="zc-notice-spin" />
              {{ item.m.content }}
            </span>
          </div>
          <!-- tool：ask_user 渲染提问卡；需确认的调用渲染确认卡（待答可交互／已答只读留痕）；
               todo_write 渲染任务卡；preview_* 渲染预览卡；preview_page 渲染检查卡；
               web_fetch 渲染联网读取卡；browser_* / web_* 渲染步骤流卡（都要过「有结果或仍是最后一条」那道闸）；
               其余落回通用折叠块。
               字段一律是归一化后的 name/args/result，实时与历史同形（见 messageModel.js）。 -->
          <div v-else-if="item.m.role === 'tool'" class="zc-msg is-tool">
            <AskUserCard v-if="isAskCard(item.m)" :questions="item.m.questions" :result="item.m.result"
                         :watch-only="watchOnly" />
            <ConfirmCard v-else-if="confirmCardState(item.m)" :msg="item.m" :state="confirmCardState(item.m)"
                         :progress="liveProgress(item.m, item.i)" :watch-only="watchOnly" />
            <TodoCard v-else-if="item.m.name === 'todo_write' && item.m.args && item.m.args.todos" :todos="item.m.args.todos" />
            <!-- 委派卡：delegate 一行里装一批子 run（ADR-0052），先于通用折叠块 -->
            <DelegateCard v-else-if="item.m.name === 'delegate'" :msg="item.m" />
            <PageInspectCard v-else-if="isPageCard(item.m, item.i)" :msg="item.m" :progress="liveProgress(item.m, item.i)" />
            <WebDownloadCard v-else-if="isWebDownloadCard(item.m, item.i)" :msg="item.m" :progress="liveProgress(item.m, item.i)" />
            <WebFetchCard v-else-if="isWebFetchCard(item.m, item.i)" :msg="item.m" :progress="liveProgress(item.m, item.i)" />
            <BrowserFlowCard v-else-if="isBrowserCard(item.m, item.i)" :msg="item.m" :progress="liveProgress(item.m, item.i)" />
            <PreviewCard v-else-if="isPreviewCard(item.m, item.i)" :msg="item.m" :progress="liveProgress(item.m, item.i)" />
            <RunPythonCard v-else-if="isPythonCard(item.m, item.i)" :msg="item.m" :progress="liveProgress(item.m, item.i)" />
            <ImportArtifactCard v-else-if="isImportArtifactCard(item.m, item.i)" :msg="item.m" :progress="liveProgress(item.m, item.i)" />
            <!-- 会话 id 兜空串：null 会撞在 [Number,String] 的 props 校验上刷一屏警告，
                 而空串本来就是「跳不过去」的合法取值（DiffBlock 据此不渲染入口） -->
            <ToolCallBlock v-else :msg="item.m" :session-id="store.currentSessionId ?? ''" />
          </div>
          <!-- error：红色气泡 + 尾部重试（重发最后一条 user 消息） -->
          <div v-else-if="item.m.role === 'error'" class="zc-msg is-error">
            <div class="zc-error">
              <div class="zc-error-text">{{ item.m.content }}</div>
              <a-button type="link" danger size="small" @click="store.retry()">重试</a-button>
            </div>
          </div>
        </template>

        <!-- 流式思考：reasoning_delta 累积期间展示。默认折叠，只显「思考中…」；
             展开态写回 store，收口时由 message_done 接到固化后的那条记录上（ADR-0065）。 -->
        <div v-if="streamingThinking" class="zc-msg is-assistant">
          <ThinkingBlock :thinking="streamingThinking" streaming v-model:open="store.streamingThinkingOpen" />
        </div>

        <!-- 流式气泡：streamingContent 非空才渲染（仅此气泡随 token 重算 Markdown） -->
        <div v-if="streaming" class="zc-msg is-assistant">
          <MarkdownView class="zc-md is-streaming" :content="streaming" />
        </div>
      </template>
    </div>
    <ChatPromptRail
      v-if="promptMarks.length"
      :marks="promptMarks"
      @select="scrollToPrompt"
    />
  </div>
</template>

<style scoped>
/* 外壳：滚动区与右缘导航条并排。导航条不覆盖在滚动区上，否则挡住原生滚动条 */
.zc-chat-shell {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
}
.zc-chat {
  /* 定位基准：提问行的 offsetTop 要相对滚动内容算，不能跟着外层壳子走 */
  position: relative;
  flex: 1 1 auto;
  min-width: 0;
  min-height: 0;
  overflow-y: auto;
  padding: 24px 28px 16px;
}

/* 空态 */
.zc-empty {
  padding-top: 18vh;
  text-align: center;
}
.zc-empty-lite {
  padding-top: 10vh;
}
.zc-empty-title {
  margin: 0;
  font-size: 30px;
  font-weight: 600;
  letter-spacing: 4px;
  color: var(--zc-text);
}
.zc-empty-sub {
  margin: 12px 0 0;
  font-size: 13px;
  color: var(--zc-text-sub);
}

/* 消息行 */
.zc-msg {
  display: flex;
  margin-bottom: 14px;
  min-width: 0;
}
.zc-msg.is-user {
  justify-content: flex-end;
}
.zc-msg.is-tool,
.zc-msg.is-ask {
  width: 100%;
}
.zc-msg.is-tool {
  margin-bottom: 4px;
}
/* assistant 内容容器（思考块 + Markdown 堆叠） */
.zc-assistant {
  width: 100%;
  min-width: 0;
}
/* notice：系统提示条居中 */
.zc-msg.is-notice {
  justify-content: center;
  margin: 4px 0 12px;
}
.zc-notice-text {
  font-size: 12px;
  color: var(--zc-text-sub);
  background: rgba(var(--zc-primary-rgb), 0.06);
  border-radius: 999px;
  padding: 3px 12px;
}
.zc-notice-spin {
  margin-right: 6px;
  vertical-align: -2px;
}

/* user 浅蓝气泡 */
.zc-bubble {
  max-width: 72%;
  background: var(--zc-bg-bubble);
  border-radius: 10px 10px 2px 10px;
  padding: 8px 12px;
  font-size: 14px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
  color: var(--zc-text);
}

/* user 气泡内附件图片网格：固定 2 列 160px 缩略图，图片在前文字在后 */
.zc-bubble-images {
  display: grid;
  grid-template-columns: repeat(2, 160px);
  gap: 6px;
  margin-bottom: 6px;
}
.zc-bubble-images :deep(.ant-image) {
  width: 160px;
  height: 160px;
  overflow: hidden;
  border-radius: 8px;
}
/* 文件附件卡：整行铺开，文件名要看得全；href 即下载（服务端回 attachment） */
.zc-bubble-file {
  grid-column: 1 / -1;
  display: flex; align-items: center; gap: 8px;
  padding: 6px 8px; border-radius: 8px;
  border: 1px solid var(--zc-border); background: var(--zc-bg-attach);
  color: inherit; text-decoration: none;
}
.zc-bubble-file:hover { border-color: var(--zc-primary); }
.zc-bubble-file-ext {
  flex: none; min-width: 30px; height: 22px; padding: 0 4px; border-radius: 4px;
  display: inline-flex; align-items: center; justify-content: center;
  font-size: 10px; font-weight: 600; text-transform: uppercase;
  color: var(--zc-primary); background: var(--zc-overlay-light);
}
.zc-bubble-file-name {
  flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  font-size: 12px;
}
.zc-bubble-file-size { flex: none; font-size: 10px; color: var(--zc-text-sub); }
.zc-bubble-images :deep(img) {
  width: 160px;
  height: 160px;
  object-fit: cover;
  display: block;
}
.zc-bubble-text {
  display: block;
}

/* 插话排队中的角标：低饱和暖色小标签，只表状态不抢内容 */
.zc-queued {
  margin-left: 8px;
  padding: 1px 6px;
  border-radius: 8px;
  font-size: 11px;
  color: var(--zc-warning-brown);
  background: rgba(var(--zc-brown-rgb), 0.1);
  white-space: nowrap;
}

.zc-error {
  display: flex;
  align-items: center;
  gap: 4px;
  max-width: 72%;
  background: var(--zc-danger-bg);
  border: 1px solid var(--zc-danger-border-soft);
  border-radius: 8px;
  padding: 8px 12px;
}
.zc-error-text {
  flex: 1;
  min-width: 0;
  color: var(--zc-danger-text);
  font-size: 13px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}

/* Markdown 正文排版已上收至 styles/markdown.less 的 .md（多处页面共用，不再各留一份）。
   这里只剩聊天气泡独有的流式光标。 */

/* 流式光标：追加在最后一个块级元素尾部 */
.zc-md.is-streaming :deep(> :last-child)::after {
  content: '▍';
  margin-left: 2px;
  color: var(--zc-primary);
  animation: zc-blink 1.2s steps(2, start) infinite;
}
@keyframes zc-blink {
  to {
    visibility: hidden;
  }
}
</style>
