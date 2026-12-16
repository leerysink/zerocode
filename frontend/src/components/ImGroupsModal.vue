<script setup>
// 应用页「IM 群绑定」弹框（规格 2026-12-16 US-08/US-23）：登记 渠道 + 群 ID → 该群 @ 路由到本应用。
// 自持 <a-modal>（同 ExternalComponentsModal 模式）；owner 才可调用（后端 403/404 兜底）。
import { ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { listImGroups, addImGroup, deleteImGroup } from '../api'

const props = defineProps({
  app: { type: Object, required: true },
  open: { type: Boolean, default: false },
})
const emit = defineEmits(['update:open'])

const CHANNELS = [
  { value: 'feishu', label: '飞书（外部群可用）' },
  { value: 'dingtalk', label: '钉钉（仅内部群）' },
  { value: 'wecom', label: '企业微信（仅内部群）' },
]
const LABELS = { feishu: '飞书', dingtalk: '钉钉', wecom: '企业微信' }
const channelLabel = (v) => LABELS[v] || v

const columns = [
  { title: '渠道', dataIndex: 'channel', width: 100 },
  { title: '群 ID', dataIndex: 'chat_id' },
  { title: '操作', key: 'action', width: 90 },
]

const loading = ref(false)
const saving = ref(false)
const bindings = ref([])
const form = ref({ channel: 'feishu', chat_id: '' })

function close() { emit('update:open', false) }

async function load() {
  loading.value = true
  try {
    bindings.value = (await listImGroups(props.app.id)).data.bindings || []
  } catch (e) {
    message.error(e?.response?.data?.detail || '读取群绑定失败')
    bindings.value = []
  } finally {
    loading.value = false
  }
}

watch(() => props.open, (isOpen) => {
  if (!isOpen) return
  form.value = { channel: 'feishu', chat_id: '' }
  load()
}, { immediate: true })

async function submit() {
  const chatId = (form.value.chat_id || '').trim()
  if (!chatId) { message.warning('请填写群 ID'); return }
  saving.value = true
  try {
    await addImGroup(props.app.id, { channel: form.value.channel, chat_id: chatId })
    message.success('群绑定已添加')
    form.value = { channel: 'feishu', chat_id: '' }
    await load()
  } catch (e) {
    message.error(e?.response?.data?.detail || '添加群绑定失败')
  } finally {
    saving.value = false
  }
}

async function remove(b) {
  try {
    await deleteImGroup(props.app.id, b.id)
    message.success('群绑定已删除')
    await load()
  } catch (e) {
    message.error(e?.response?.data?.detail || '删除群绑定失败')
  }
}
</script>

<template>
  <a-modal :open="open" :title="`IM 群绑定 · ${app.name || ''}`" :footer="null" centered
           width="600px" @cancel="close">
    <div data-test="im-groups-modal">
      <p class="zc-im-groups-note">
        绑定后的群里，只有绑定平台账号且是应用 owner 的成员 @ 机器人才会触发本应用的 Agent；
        外部客户群仅飞书可用。
      </p>
      <a-table :data-source="bindings" :loading="loading" :columns="columns"
               :pagination="false" size="small" row-key="id" data-test="im-groups-table">
        <template #emptyText><span>尚未绑定任何群</span></template>
        <template #bodyCell="{ column, record }">
          <template v-if="column.dataIndex === 'channel'">{{ channelLabel(record.channel) }}</template>
          <template v-else-if="column.key === 'action'">
            <a-button danger size="small" :data-test="`im-group-del-${record.id}`"
                      @click="remove(record)">删除</a-button>
          </template>
        </template>
      </a-table>
      <div class="zc-im-group-add">
        <a-select v-model:value="form.channel" :options="CHANNELS" style="width: 190px"
                  data-test="im-group-channel" />
        <a-input v-model:value="form.chat_id" placeholder="群 ID（如 oc_xxx）"
                 data-test="im-group-chat" />
        <a-button type="primary" :loading="saving" data-test="im-group-add" @click="submit">
          添加绑定
        </a-button>
      </div>
    </div>
  </a-modal>
</template>

<style scoped>
.zc-im-groups-note { color: var(--zc-text-sub); font-size: 12px; line-height: 1.6; margin-bottom: 12px; }
.zc-im-group-add { display: flex; gap: 8px; margin-top: 12px; }
</style>
