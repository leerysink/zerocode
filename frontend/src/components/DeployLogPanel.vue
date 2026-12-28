<script setup>
// 运行日志面板：REST 拉历史（平台步骤行 + 该环境栈的容器输出）+ /ws/deploy/{id} 追实时。
//
// 为什么两路都要：环形缓冲与容器日志回答的是「刚才那次启动走到哪一步」，
// WS 回答的是「此刻正在发生的这一步」——只有 REST 就得手点刷新，只有 WS 就看不到历史。
// 两边共用同一套 seq（DeployHub 发事件时盖的号），重叠部分按 seq 去重（见 utils/deployLog）。
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import {
  ClearOutlined, CopyOutlined, ReloadOutlined,
} from '@ant-design/icons-vue'
import { appLogs, deployWsUrl } from '../api'
import {
  appendRows, formatRow, lineKind, rowFromEvent, statusText, tsShort,
} from '../utils/deployLog'
import { copyText } from '../utils/clipboard'

const props = defineProps({
  appId: { type: [Number, String], default: null },
  appName: { type: String, default: '' },
  active: { type: Boolean, default: false },
  // 初始落点环境由入口决定（日志整页可用 ?env=prod 直达）；面板内还有 dev/prod 分段可切
  env: { type: String, default: 'dev' },
})

const lines = ref([])
const note = ref('')
const status = ref('stopped')
const url = ref('')
// 当前段：入口给初始值，用户在面板上切。envs 是**服务端**给出的可见环境
// （被共享者只有 dev），前端不自己猜 role。缺省按只给 dev 处理。
const env = ref(props.env)
const envs = ref(['dev'])
const redacted = ref(0)          // 本段被遮断的凭据处数（服务端透出，与 Agent 工具同一份）
// 时间窗：'' = 全部。只放相对量——后端白名单同一套，裸 ISO 有时区歧义。
const win = ref('')
const winOptions = [
  { value: '', label: '全部' },
  { value: '5m', label: '5 分钟' },
  { value: '30m', label: '30 分钟' },
  { value: '1h', label: '1 小时' },
]
// 服务筛选：清单来自后端（该侧 compose 的服务表）。单服务栈不出现这个控件。
const services = ref([])
const svc = ref('')
const loading = ref(false)
const live = ref(false)          // WS 是否连着（面板上的「实时 / 快照」）
const autoScroll = ref(true)
const box = ref(null)
let lastSeq = 0
let ws = null
let retryTimer = null
let retries = 0

const asText = computed(() => lines.value.map(formatRow).join('\n'))
const envOptions = computed(() => envs.value.map((v) => ({ value: v })))
const svcOptions = computed(() => [
  { value: '', label: '全部服务' },
  ...services.value.map((s) => ({ value: s, label: s })),
])
const copied = ref(false)

async function scrollBottom() {
  await nextTick()
  if (autoScroll.value && box.value) box.value.scrollTop = box.value.scrollHeight
}

function push(rows) {
  const merged = appendRows(lines.value, rows, { lastSeq })
  lines.value = merged.rows
  lastSeq = merged.lastSeq
  scrollBottom()
}

/** 拉一次日志（打开面板 / 点刷新）。整份以服务端快照为准重建，避免两套编号错位。 */
async function refresh() {
  if (!props.appId) return
  loading.value = true
  try {
    const { data } = await appLogs(props.appId, env.value, 300, 0,
                                   win.value || undefined, svc.value || undefined)
    lines.value = data.lines || []
    lastSeq = data.last_seq || 0
    note.value = data.note || ''
    status.value = data.status || 'stopped'
    url.value = data.url || ''
    envs.value = Array.isArray(data.envs) && data.envs.length ? data.envs : ['dev']
    services.value = Array.isArray(data.services) ? data.services : []
    redacted.value = data.redacted || 0
    scrollBottom()
  } catch (e) {
    note.value = e?.response?.data?.detail || '日志加载失败'
  } finally {
    loading.value = false
  }
}

/** WS 帧处理：单独列出来既给测试用，也让「忽略 ping/hello」只有一处定义。 */
function handleEvent(ev) {
  if (!ev || typeof ev !== 'object') return
  // 状态事件按环境分流：prod 的 prod_status 不该改 dev 段的读数（反之亦然）
  if (ev.type === 'dev_status' && env.value === 'dev') {
    status.value = ev.status || status.value
    return
  }
  if (ev.type === 'prod_status' && env.value === 'prod') {
    status.value = ev.status || status.value
    return
  }
  if (ev.type === 'migrate_result') {
    if ((ev.env || 'dev') !== env.value) return      // 另一侧库的迁移结果不属于当前段
    push([{ seq: 0, ts: new Date().toISOString(), source: 'platform', service: '平台',
            line: `[zerocode] ${ev.ok ? '✓' : '✗'} 迁移${ev.ok ? '成功' : '失败'}（${ev.env || 'dev'}）` }])
    return
  }
  if (ev.type === 'dev_reset_result') {
    if (env.value !== 'dev') return                  // 重建 dev 库是 dev 专属动作
    push([{ seq: 0, ts: new Date().toISOString(), source: 'platform', service: '平台',
            line: `[zerocode] ${ev.ok ? '✓' : '✗'} dev 库重建${ev.ok ? '完成' : '失败'}（${ev.env || 'dev'}）` }])
    return
  }
  const row = rowFromEvent(ev, undefined, env.value)
  if (row) push([row])
}

function connect() {
  if (!props.appId || ws || typeof WebSocket === 'undefined') return
  ws = new WebSocket(deployWsUrl(props.appId))
  ws.onopen = () => { live.value = true; retries = 0 }
  ws.onmessage = (m) => {
    try {
      handleEvent(JSON.parse(m.data))
    } catch { /* 非 JSON 帧忽略 */ }
  }
  ws.onclose = (ev) => {
    live.value = false
    ws = null
    // WS 认证收口（Ticket 009）：4401=未登录拒→登录页；4404=资源不可用；
    // 被拒的握手不是断线，排重连只会无限循环。
    if (ev?.code === 4401) { window.location.assign('/login'); return }
    if (ev?.code === 4404) return
    // 面板还开着就续上：预览启动过程往往正是最需要看的时候，断一次就永远停在快照很难看。
    if (props.active && retries < 3) {
      retries += 1
      retryTimer = setTimeout(connect, Math.min(500 * retries, 2000))
    }
  }
  ws.onerror = () => { /* onclose 紧接着来，重连统一在那儿收口 */ }
}

function disconnect() {
  if (retryTimer) { clearTimeout(retryTimer); retryTimer = null }
  retries = 0
  if (ws) {
    const sock = ws
    ws = null                 // 先摘引用：这里主动 close 不该再排一次重连
    sock.onclose = null
    sock.onmessage = null
    try { sock.close() } catch { /* 已关就忽略 */ }
  }
  live.value = false
}

async function copyAll() {
  // 走统一工具：http + IP 直连控制台时 navigator.clipboard 是 undefined，只有 execCommand 这条路。
  if (await copyText(asText.value)) {
    copied.value = true
    setTimeout(() => { copied.value = false }, 1500)
    return
  }
  // 日志本身在面板里就是可选中正文，所以兜底是「教用户怎么手选」，不是让人干等权限
  note.value = '复制失败：浏览器没给剪贴板权限，请在下方日志区手动选中后按 Ctrl+C'
}

function clearView() {
  lines.value = []
  note.value = ''
}

watch(() => [props.active, props.appId], async ([open]) => {
  if (open) {
    await refresh()
    connect()
  } else {
    disconnect()
  }
}, { immediate: true })

// 入口带 query 换初始环境（如 prod 失败提示直达 ?env=prod）→ 跟着切段
watch(() => props.env, (next) => { env.value = next })

// 换段就是换一整套数据：先清干净再整份重建。refresh 不带 since_seq，服务端给什么就是什么，
// 但 lastSeq 仍要归零——它是 WS 增量并桶的去重基准，留着上一个环境的号会让新帧被误判成重复。
watch(env, async () => {
  lines.value = []
  note.value = ''
  redacted.value = 0
  svc.value = ''            // 服务名是分栈的：换段后旧的筛选名可能在新栈里不存在
  lastSeq = 0
  if (props.active) await refresh()
})

// 换时间窗同理：整份重建，别在旧窗口的行上叠加
watch(win, async () => {
  if (props.active) await refresh()
})

watch(svc, async () => {
  if (props.active) await refresh()
})

onUnmounted(disconnect)

defineExpose({ refresh, handleEvent, connect, disconnect, lines, status, note, live })
</script>

<template>
  <div class="zc-dlog">
    <div class="zc-dlog-bar">
      <a-space>
        <!-- 分段只在服务端给了两个环境时出现：被共享者连入口都看不见，而不是点了报错 -->
        <a-segmented v-if="envs.length > 1" v-model:value="env" :options="envOptions"
                     class="zc-dlog-env" />
        <a-segmented v-model:value="win" :options="winOptions" class="zc-dlog-win" />
        <a-select v-if="services.length > 1" v-model:value="svc" :options="svcOptions"
                  class="zc-dlog-svc" style="min-width: 120px" />
        <a-tag :color="status === 'running' ? 'green' : (status === 'error' ? 'red' : 'default')">
          {{ statusText(status) }}
        </a-tag>
        <span class="zc-dlog-mode">{{ live ? '实时' : '快照' }}</span>
        <span v-if="redacted" class="zc-dlog-redact">本段已遮断 {{ redacted }} 处</span>
        <a v-if="url && status === 'running'" :href="url" target="_blank">{{ url }}</a>
      </a-space>
      <a-space>
        <a-button size="small" :loading="loading" @click="refresh">
          <reload-outlined /> 刷新
        </a-button>
        <a-button size="small" @click="copyAll">
          <copy-outlined /> {{ copied ? '已复制' : '复制全部' }}
        </a-button>
        <a-button size="small" @click="clearView"><clear-outlined /> 清空视图</a-button>
        <a-checkbox v-model:checked="autoScroll">自动滚底</a-checkbox>
      </a-space>
    </div>
    <p v-if="note" class="zc-dlog-note">{{ note }}</p>
    <div ref="box" class="zc-dlog-body">
      <p v-if="!lines.length && !loading" class="zc-dlog-empty">
        {{ env === 'prod'
          ? '暂无日志。prod 栈没在跑、或这个应用还没发布过——先启动生产或走一次发布，再回来看这里。'
          : '暂无日志。点「启动预览」后再看这里，或先确认 Docker Desktop 已启动。' }}
      </p>
      <pre v-for="(l, i) in lines" :key="`${l.seq || 0}-${i}`" class="zc-dlog-line" :class="lineKind(l)">
        <span class="zc-dlog-ts">{{ tsShort(l.ts) }}</span><span
          class="zc-dlog-svc">{{ l.service || (l.source === 'container' ? '容器' : '平台') }}</span><span
          class="zc-dlog-txt">{{ l.line }}</span>
      </pre>
    </div>
  </div>
</template>

<style scoped>
/* 素雅低饱和：深灰底 + 灰蓝/灰绿/灰红，长时间盯着不刺眼；等宽字体保证日志对齐 */
.zc-dlog { display: flex; flex-direction: column; height: 100%; gap: 8px; }
.zc-dlog-bar { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; }
.zc-dlog-mode { font-size: 12px; color: var(--zc-text-weak); }
.zc-dlog-note { margin: 0; font-size: 12px; color: var(--zc-warning); }
.zc-dlog-body {
  flex: 1; overflow: auto; background: #23272e; border-radius: 6px; padding: 10px 12px;
  font-family: ui-monospace, Consolas, Menlo, monospace; font-size: 12px; line-height: 1.7;
  max-height: calc(100vh - 200px);
}
.zc-dlog-empty { color: var(--zc-neutral); margin: 0; }
.zc-dlog-line { margin: 0; white-space: pre-wrap; word-break: break-all; color: #d8dade; }
.zc-dlog-ts { color: #7c8590; margin-right: 8px; }
.zc-dlog-svc { color: #8b95a1; margin-right: 8px; }
.zc-dlog-line.step { color: #b9c2cc; }
.zc-dlog-line.out { color: #9aa0a6; }
.zc-dlog-line.ok { color: #7fa88f; }
.zc-dlog-line.err { color: #c98a8a; }
</style>
