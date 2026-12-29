<script setup>
// 工作台「历史」面板（票 008 / ADR-0099）：版本线时间线 + 单条 diff + 源码回滚。
// 分层沿用 WorkbenchDownload：组件只管取数与意图，人话映射在 utils/gitHistory，
// 回滚之后的刷新交宿主（页签内容得从磁盘重读，否则用户看到的是回滚前的缓存）。
import { computed, ref } from 'vue'
import { HistoryOutlined } from '@ant-design/icons-vue'
import { Modal, message } from 'ant-design-vue'
import { gitLog, gitDiff, gitRevert } from '../../api'
import { changedFiles, groupCommits, historyNotice, originLabel } from '../../utils/gitHistory'
import WorkbenchRemote from './WorkbenchRemote.vue'

const props = defineProps({
  workspaceId: { type: [Number, String], required: true },
  // 被共享者只读：看得见历史与 diff，回滚入口不渲染（后端同样 owner_only 判权）
  readOnly: { type: Boolean, default: false },
  workspaceName: { type: String, default: '' },
})
const emit = defineEmits(['rolled-back'])

const open = ref(false)
const loading = ref(false)
const errorText = ref('')
const rows = ref([])
const flags = ref({})
const selected = ref(null)
const diffText = ref('')
const diffLoading = ref(false)
const diffError = ref('')
const busy = ref(false)

const groups = computed(() => groupCommits(rows.value))
const notice = computed(() => historyNotice(flags.value))
const files = computed(() => changedFiles(diffText.value))

const errText = (e, fallback) => e?.response?.data?.detail || fallback

async function show() {
  open.value = true
  await load()
}

async function load() {
  loading.value = true
  errorText.value = ''
  try {
    const { data } = await gitLog(props.workspaceId, { limit: 100 })
    rows.value = data?.commits || []
    flags.value = data || {}
    selected.value = null
    diffText.value = ''
  } catch (e) {
    errorText.value = errText(e, '历史加载失败')
  } finally {
    loading.value = false
  }
}

async function pick(row) {
  if (!row || selected.value?.sha === row.sha) return
  selected.value = row
  diffLoading.value = true
  diffError.value = ''
  diffText.value = ''
  try {
    const { data } = await gitDiff(props.workspaceId, row.sha)
    diffText.value = data?.diff || ''
    if (data?.truncated) diffError.value = '改动过大，仅显示前一部分'
  } catch (e) {
    diffError.value = errText(e, 'diff 加载失败')
  } finally {
    diffLoading.value = false
  }
}

function confirmRevert(row, path) {
  if (props.readOnly || busy.value) return
  const scope = path ? `文件 ${path}` : '整个工作区'
  Modal.confirm({
    title: path ? '回滚这个文件' : '回到这一版之前',
    content: `会把${scope}写回 ${row.short} 那一版的内容。`
      + '平台会先生成一条新提交（历史只增不减，回滚还能再回滚）。'
      + '不影响数据库；已发布的 prod 站点不会变化，需重新发布才生效。',
    okText: '确认回滚',
    okType: 'danger',
    cancelText: '取消',
    onOk: () => doRevert(row.sha, path),
  })
}

// 拉取把远端提交带进工作区：与回滚同一套刷新链（重读历史 + 让宿主清非脏页签缓冲）
async function onPulled() {
  emit('rolled-back')
  await load()
}

async function doRevert(sha, path) {
  busy.value = true
  try {
    const { data } = await gitRevert({ workspace_id: props.workspaceId, sha, path: path || undefined })
    message.success(data?.committed ? '已回滚并生成一条新提交' : '工作区已是该版本，未产生变化')
    emit('rolled-back')
    await load()
  } catch (e) {
    message.error(errText(e, '回滚失败'))
  } finally {
    busy.value = false
  }
}

// 对话流「回到本轮之前」（票 009）不在这里做：聊天页与工作台是两个页面，
// 拿不到本组件的实例。它复用同一批 utils（commitForMessage）与同一组 API，自己发确认框。
</script>

<template>
  <span class="zc-wb-history">
    <a-button size="small" class="zc-wb-history-btn" @click="show">
      <template #icon><history-outlined /></template>
      历史
    </a-button>
    <a-drawer v-model:open="open" title="版本历史" placement="right" :width="720">
      <WorkbenchRemote :workspace-id="workspaceId" :read-only="readOnly"
                       :default-repo-name="workspaceName" @pulled="onPulled" />
      <a-alert v-if="notice" type="warning" show-icon :message="notice" class="zc-wb-h-notice" />
      <a-spin :spinning="loading">
        <p v-if="errorText" class="zc-wb-h-error">{{ errorText }}
          <a @click="load">重试</a>
        </p>
        <p v-else-if="!rows.length" class="zc-wb-h-empty">还没有版本点：改动一次工作区文件后自动建立。</p>
        <div v-for="g in groups" :key="g.key" class="zc-wb-h-group">
          <div class="zc-wb-h-day">{{ g.label }}</div>
          <div
            v-for="r in g.items"
            :key="r.sha"
            :class="['zc-wb-h-row', selected?.sha === r.sha ? 'is-on' : '']"
            @click="pick(r)"
          >
            <span class="zc-wb-h-origin">{{ originLabel(r.origin) }}</span>
            <span class="zc-wb-h-subject" :title="r.subject">{{ r.subject }}</span>
            <span class="zc-wb-h-sha">{{ r.short }}</span>
            <span class="zc-wb-h-time">{{ (r.date || '').slice(11, 16) }}</span>
          </div>
        </div>
      </a-spin>
      <div v-if="selected" class="zc-wb-h-diff">
        <div class="zc-wb-h-diff-head">
          <span>改动内容</span>
          <a-button
            v-if="!readOnly"
            size="small"
            danger
            :loading="busy"
            @click="confirmRevert(selected, null)"
          >回到这一版之前</a-button>
        </div>
        <a-spin :spinning="diffLoading">
          <p v-if="diffError" class="zc-wb-h-error">{{ diffError }}</p>
          <ul v-if="files.length" class="zc-wb-h-files">
            <li v-for="f in files" :key="f">
              <span class="zc-wb-h-file" :title="f">{{ f }}</span>
              <a v-if="!readOnly" class="zc-wb-h-file-revert" @click="confirmRevert(selected, f)">回滚此文件</a>
            </li>
          </ul>
          <pre class="zc-wb-h-patch">{{ diffText }}</pre>
        </a-spin>
      </div>
    </a-drawer>
  </span>
</template>

<style scoped>
.zc-wb-history-btn { flex: none; }
.zc-wb-h-notice { margin-bottom: 12px; }
.zc-wb-h-empty, .zc-wb-h-error { color: var(--zc-text-3, #888); font-size: 12px; }
.zc-wb-h-group { margin-bottom: 14px; }
.zc-wb-h-day { font-size: 12px; color: var(--zc-text-3, #888); margin-bottom: 4px; }
.zc-wb-h-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border-radius: 6px;
  cursor: pointer;
  font-size: 13px;
}
.zc-wb-h-row:hover { background: var(--zc-bg-2, rgba(0, 0, 0, 0.04)); }
.zc-wb-h-row.is-on { background: var(--zc-bg-3, rgba(0, 0, 0, 0.07)); }
.zc-wb-h-origin { flex: none; font-size: 12px; color: var(--zc-text-2, #666); }
.zc-wb-h-subject { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.zc-wb-h-sha, .zc-wb-h-time { flex: none; font-size: 12px; color: var(--zc-text-3, #888); }
.zc-wb-h-diff { margin-top: 16px; border-top: 1px solid var(--zc-border, #eee); padding-top: 10px; }
.zc-wb-h-diff-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; }
.zc-wb-h-files { list-style: none; padding: 0; margin: 0 0 8px; font-size: 12px; }
.zc-wb-h-files li { display: flex; gap: 10px; align-items: center; }
.zc-wb-h-file { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.zc-wb-h-file-revert { flex: none; }
.zc-wb-h-patch {
  max-height: 360px;
  overflow: auto;
  font-size: 12px;
  line-height: 1.5;
  background: var(--zc-bg-2, rgba(0, 0, 0, 0.03));
  padding: 8px;
  border-radius: 6px;
  white-space: pre-wrap;
}
</style>
