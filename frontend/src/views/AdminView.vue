<script setup>
// 账号治理台（仅管理员）：账号名册与封禁/解封。规格 2026-11-23 §3 C/F。
// 门禁双层：视图 + 后端 403（app/api/admin.py 的 require_admin）。
// 主语与设置页分明：设置页 = 对我自己配东西，这里 = 对别人的账号做事（ADR-0062 的分区纪律）。
import { computed, onMounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { PlusOutlined, ReloadOutlined, SaveOutlined, StopOutlined, UndoOutlined } from '@ant-design/icons-vue'
import * as api from '../api'
import { useAuthStore } from '../stores/auth'
import ZcPageHeader from '../components/zc/ZcPageHeader.vue'
import ZcEmptyState from '../components/zc/ZcEmptyState.vue'

const auth = useAuthStore()
const isFounder = computed(() => !!auth.user?.is_founder)
const myId = computed(() => auth.user?.id)
const PAGE_SIZE = 10
const showTotal = (total) => `共 ${total} 条`
const activeTab = ref('account')

const accounts = ref([])
const accountPage = ref(1)
const pagedAccounts = computed(() => {
  const current = Math.min(accountPage.value, Math.max(1, Math.ceil(accounts.value.length / PAGE_SIZE)))
  const start = (current - 1) * PAGE_SIZE
  return accounts.value.slice(start, start + PAGE_SIZE)
})
const currentAccountPage = computed(() =>
  Math.min(accountPage.value, Math.max(1, Math.ceil(accounts.value.length / PAGE_SIZE))))
const loading = ref(false)
const refreshing = ref(false)
const banOpen = ref(false)
const banTarget = ref(null)
const banReason = ref('')
const banStopStacks = ref(false)
const working = ref(false)
const quotaOpen = ref(false)
const quotaTarget = ref(null)
const quotaForm = ref({ max_apps: null, max_running_stacks: null })
const quotaSaving = ref(false)

const inviteColumns = [
  { title: '码', dataIndex: 'code_masked', width: 120 },
  { title: '状态', dataIndex: 'status', width: 90 },
  { title: '使用者', dataIndex: 'used_by_nickname', width: 120 },
  { title: '签发于', dataIndex: 'created_at', width: 170 },
  { title: '操作', key: 'action', width: 80 },
]

const columns = [
  { title: '昵称', dataIndex: 'nickname' },
  { title: '身份', dataIndex: 'is_founder', width: 90 },
  { title: '注册于', dataIndex: 'created_at', width: 170 },
  { title: '应用 已用/上限', key: 'apps', width: 140 },
  { title: '运行栈 已用/上限', key: 'stacks', width: 140 },
  { title: '状态', dataIndex: 'banned_at', width: 200 },
  { title: '操作', key: 'action', width: 190 },
]

// 上限为 null 有两种来源：管理员豁免（不该显示数字），与该档未设限。这里都渲染成「不限」，
// 但管理员那行额外标一句「不受闸」，免得读数骗人（ADR-0070）。
const fmtLimit = (row, value) => {
  if (row.is_founder) return '不限（管理员）'
  return value === null || value === undefined ? '不限' : value
}
const overLimit = (row, used, limit) => !row.is_founder
  && limit !== null && limit !== undefined && used > limit

const fmtTime = (iso) => (iso ? new Date(iso).toLocaleString('zh-CN', { hour12: false }) : '')

const stats = computed(() => [
  { label: '账号', value: accounts.value.length },
  { label: '已封禁', value: accounts.value.filter((a) => a.banned_at).length },
])

async function load() {
  if (!isFounder.value) return
  loading.value = true
  try {
    accounts.value = (await api.adminAccounts()).data
  } catch (e) {
    message.error(e.response?.data?.detail || '账号列表加载失败')
  } finally {
    loading.value = false
  }
}

function openBan (row) {
  banTarget.value = row
  banReason.value = ''
  banStopStacks.value = false   // 每次回到「不停栈」：破坏性动作不做跨次记忆
  banOpen.value = true
}

async function confirmBan () {
  working.value = true
  try {
    const { data } = await api.adminBan(banTarget.value.id, {
      reason: banReason.value.trim(), stop_stacks: banStopStacks.value,
    })
    // 停栈是异步受理的：说「已受理 N 套」而不是「已停止 N 套」，别替用户脑补结果
    const extra = data.stacks_stopped ? `，并已受理停止 ${data.stacks_stopped} 套容器栈` : ''
    const busy = data.stacks_skipped
      ? `（${data.stacks_skipped} 个应用上有发布/迁移在跑，未强行插入）` : ''
    message.success(`已封禁 ${banTarget.value.nickname}，他的所有设备已下线${extra}${busy}`)
    banOpen.value = false
    await load()
  } catch (e) {
    message.error(e.response?.data?.detail || '封禁失败')
  } finally {
    working.value = false
  }
}

async function unban (row) {
  try {
    await api.adminUnban(row.id)
    message.success(`已解封 ${row.nickname}`)
    await load()
  } catch (e) {
    message.error(e.response?.data?.detail || '解封失败')
  }
}

function openQuota (row) {
  quotaTarget.value = row
  // null 原样带上：输入框留空就是「不限」，把它折成 0 或空串会改变语义
  quotaForm.value = { max_apps: row.apps_limit, max_running_stacks: row.stacks_limit }
  quotaOpen.value = true
}

async function saveQuota () {
  quotaSaving.value = true
  try {
    await api.adminPutQuota(quotaTarget.value.id, {
      max_apps: quotaForm.value.max_apps ?? null,
      max_running_stacks: quotaForm.value.max_running_stacks ?? null,
    })
    message.success(`已更新 ${quotaTarget.value.nickname} 的额度`)
    quotaOpen.value = false
    await load()
  } catch (e) {
    message.error(e.response?.data?.detail || '额度保存失败')
  } finally {
    quotaSaving.value = false
  }
}

// ---- 邀请码（ADR-0069）：关门后平台唯一的入口凭据 ----
const invites = ref([])
const invitePage = ref(1)
const pagedInvites = computed(() => {
  const current = Math.min(invitePage.value, Math.max(1, Math.ceil(invites.value.length / PAGE_SIZE)))
  const start = (current - 1) * PAGE_SIZE
  return invites.value.slice(start, start + PAGE_SIZE)
})
const currentInvitePage = computed(() =>
  Math.min(invitePage.value, Math.max(1, Math.ceil(invites.value.length / PAGE_SIZE))))
const inviteOpen = ref(false)
const issued = ref(null)
const inviteWorking = ref(false)
const INVITE_LABEL = { unused: '未使用', used: '已使用', revoked: '已作废' }

async function loadInvites () {
  if (!isFounder.value) return   // 非管理员不发治理请求：后端会 403，前端不该先挨一下
  try {
    invites.value = (await api.adminInvites()).data
  } catch (e) {
    message.error(e.response?.data?.detail || '邀请码列表加载失败')
  }
}

async function issueInvite () {
  inviteWorking.value = true
  try {
    // 明文只在这里出现一次：不进列表状态、不进日志、不进 URL
    issued.value = (await api.adminIssueInvite()).data
    inviteOpen.value = true
    invitePage.value = 1
    await loadInvites()
  } catch (e) {
    message.error(e.response?.data?.detail || '签发失败')
  } finally {
    inviteWorking.value = false
  }
}

async function copyInvite () {
  try {
    await navigator.clipboard.writeText(issued.value.code)
    message.success('已复制邀请码')
  } catch {
    message.warning('复制未成功，请手动选中复制')
  }
}

async function revokeInvite (row) {
  try {
    await api.adminRevokeInvite(row.id)
    message.success('该码已作废')
    await loadInvites()
  } catch (e) {
    message.error(e.response?.data?.detail || '作废失败')
  }
}

// ---- 平台默认（ADR-0068）：owner NULL 打底行，普通账号的设置页对这些键是只读的 ----
const DEFAULT_KEYS = ['quota.max_apps', 'quota.max_running_stacks',
  'llm.base_url', 'llm.model', 'llm.api_key']
const defaults = ref({})
const defaultsRaw = ref({})
const defaultsSaving = ref(false)
const defaultsDirty = computed(() =>
  DEFAULT_KEYS.some((k) => JSON.stringify(defaults.value[k]) !== JSON.stringify(defaultsRaw.value[k])))

async function loadDefaults () {
  if (!isFounder.value) return
  try {
    const data = (await api.adminConfig()).data
    defaults.value = Object.fromEntries(DEFAULT_KEYS.map((k) => [k, data[k] ?? null]))
    defaultsRaw.value = { ...defaults.value }
  } catch (e) {
    message.error(e.response?.data?.detail || '平台默认加载失败')
  }
}

async function saveDefaults () {
  defaultsSaving.value = true
  try {
    // 只发改动过的键：全量提交会把没看的字段一起按当前读数写回去
    const body = Object.fromEntries(DEFAULT_KEYS
      .filter((k) => JSON.stringify(defaults.value[k]) !== JSON.stringify(defaultsRaw.value[k]))
      .map((k) => [k, defaults.value[k]]))
    await api.adminPutConfig(body)
    message.success('平台默认已更新，未自配覆盖的账号即刻生效')
    await Promise.all([loadDefaults(), load()])
  } catch (e) {
    message.error(e.response?.data?.detail || '平台默认保存失败')
  } finally {
    defaultsSaving.value = false
  }
}

onMounted(() => { load(); loadDefaults(); loadInvites(); loadImChannels() })

// ---- IM 渠道（规格 2026-12-16）：渠道开关 + client_id + secret（只写不读）----
const IM_HINTS = {
  feishu: '自建应用 · 长连接 · 支持外部客户群',
  dingtalk: '企业内部应用机器人 · Stream 模式',
  wecom: '智能机器人 · 长连接',
}
const imChannels = ref([])
const imSaving = ref({})
// 每个渠道记一份初始快照：enabled / client_id / secret 任一变动才允许保存
const imOrigin = ref({})
const imSig = (c) => ({ enabled: !!c.enabled, client_id: c.client_id || '', secret: c.secret || '' })
const imDirty = (ch) => {
  const o = imOrigin.value[ch.channel] || { enabled: false, client_id: '', secret: '' }
  const cur = imSig(ch)
  return cur.enabled !== o.enabled || cur.client_id !== o.client_id || cur.secret !== o.secret
}

async function loadImChannels () {
  if (!isFounder.value) return
  try {
    const data = (await api.adminImChannels()).data
    imChannels.value = (data.channels || []).map((c) => ({ ...c, secret: '' }))
    imOrigin.value = Object.fromEntries(imChannels.value.map((c) => [c.channel, imSig(c)]))
  } catch (e) {
    message.error(e.response?.data?.detail || 'IM 渠道加载失败')
  }
}

async function saveImChannel (ch) {
  imSaving.value = { ...imSaving.value, [ch.channel]: true }
  try {
    const body = { enabled: !!ch.enabled, client_id: ch.client_id || '' }
    if (ch.secret) body.secret = ch.secret
    const data = (await api.adminPutImChannel(ch.channel, body)).data
    Object.assign(ch, data, { secret: '' })
    imOrigin.value = { ...imOrigin.value, [ch.channel]: imSig(ch) }
    message.success(`${ch.label}渠道已保存`)
  } catch (e) {
    message.error(e.response?.data?.detail || 'IM 渠道保存失败')
  } finally {
    imSaving.value = { ...imSaving.value, [ch.channel]: false }
  }
}

// 页头刷新跟当前页签走：四个页签数据源各不相同，只重拉账号会让其余页签点刷新没反应
async function refreshActive () {
  refreshing.value = true
  try {
    if (activeTab.value === 'invites') await loadInvites()
    else if (activeTab.value === 'im') await loadImChannels()
    else if (activeTab.value === 'defaults') await loadDefaults()
    else await load()
  } finally {
    refreshing.value = false
  }
}
</script>

<template>
  <div class="zc-admin">
    <a-empty v-if="!isFounder" data-test="admin-denied" description="治理台仅管理员可见" />
    <template v-else>
      <zc-page-header data-test="admin-head" title="账号治理"
                      subtitle="账号封禁与解封、按人配额、邀请码签发与平台默认配置"
                      :stats="stats">
        <template #actions>
          <a-button data-test="admin-refresh" :loading="refreshing" @click="refreshActive">
            <reload-outlined /> 刷新
          </a-button>
        </template>
      </zc-page-header>

      <a-tabs v-model:activeKey="activeTab" data-test="admin-config-tabs">
        <a-tab-pane key="account" tab="账号">
          <div class="zc-panel zc-admin-panel">
            <a-table data-test="admin-accounts" class="zc-accounts" :data-source="pagedAccounts"
                     :loading="loading" :columns="columns" row-key="id" :pagination="false" size="small">
              <template #bodyCell="{ column, record }">
                <template v-if="column.dataIndex === 'is_founder'">
                  <a-tag :color="record.is_founder ? 'blue' : 'default'" data-test="acct-role">
                    {{ record.is_founder ? '管理员' : '普通账号' }}
                  </a-tag>
                </template>
                <template v-else-if="column.dataIndex === 'created_at'">
                  {{ fmtTime(record.created_at) }}
                </template>
                <template v-else-if="column.key === 'apps'">
                  <span :class="{ 'zc-over': overLimit(record, record.apps_used, record.apps_limit) }"
                        data-test="acct-apps">
                    {{ record.apps_used }} / {{ fmtLimit(record, record.apps_limit) }}
                  </span>
                </template>
                <template v-else-if="column.key === 'stacks'">
                  <span :class="{ 'zc-over': overLimit(record, record.stacks_running, record.stacks_limit) }"
                        data-test="acct-stacks">
                    {{ record.stacks_running }} / {{ fmtLimit(record, record.stacks_limit) }}
                  </span>
                </template>
                <template v-else-if="column.dataIndex === 'banned_at'">
                  <span v-if="record.banned_at" class="zc-banned" data-test="acct-banned">
                    已封禁 · {{ fmtTime(record.banned_at) }}
                    <span v-if="record.banned_reason" class="zc-banned-reason">（{{ record.banned_reason }}）</span>
                  </span>
                  <span v-else class="zc-ok" data-test="acct-active">正常</span>
                </template>
                <template v-else-if="column.key === 'action'">
                  <a-button type="link" size="small" :data-test="`acct-quota-${record.nickname}`"
                            @click="openQuota(record)">额度</a-button>
                  <a-button v-if="record.id === myId" type="link" size="small" disabled
                            data-test="acct-self">本人</a-button>
                  <a-button v-else-if="record.banned_at" type="link" size="small"
                            data-test="acct-unban" @click="unban(record)">
                    <undo-outlined /> 解封
                  </a-button>
                  <a-button v-else type="link" danger size="small"
                            :data-test="`acct-ban-${record.nickname}`" @click="openBan(record)">
                    <stop-outlined /> 封禁
                  </a-button>
                </template>
              </template>
            </a-table>
            <a-pagination v-if="accounts.length > PAGE_SIZE" class="zc-admin-pager"
                          data-test="account-pagination" :current="currentAccountPage"
                          :total="accounts.length" :page-size="PAGE_SIZE" :show-size-changer="false"
                          :show-total="showTotal" @change="accountPage = $event" />
            <zc-empty-state v-if="!loading && !accounts.length" description="还没有账号" />
          </div>
        </a-tab-pane>

        <a-tab-pane key="invites" tab="邀请码">
          <div class="zc-panel zc-admin-panel" data-test="admin-invites">
            <div class="zc-invite-head">
              <a-button type="primary" :loading="inviteWorking" data-test="invite-issue"
                        @click="issueInvite"><plus-outlined /> 签发一枚</a-button>
              <p class="zc-quota-note">
                自助注册已关闭（ADR-0069）：新人必须凭一枚一次性码进来。码用掉即失效，未使用的可随时作废。
              </p>
            </div>
            <a-table :data-source="pagedInvites" :columns="inviteColumns" row-key="id" size="small"
                     :pagination="false" data-test="invite-table">
              <template #bodyCell="{ column, record }">
                <template v-if="column.dataIndex === 'status'">
                  <a-tag :color="record.status === 'unused' ? 'blue' : 'default'"
                         data-test="invite-status">{{ INVITE_LABEL[record.status] || record.status }}</a-tag>
                </template>
                <template v-else-if="column.dataIndex === 'created_at'">
                  {{ fmtTime(record.created_at) }}
                </template>
                <template v-else-if="column.key === 'action'">
                  <a-button v-if="record.status === 'unused'" type="link" danger size="small"
                            :data-test="`invite-revoke-${record.id}`" @click="revokeInvite(record)">
                    作废
                  </a-button>
                </template>
              </template>
            </a-table>
            <a-pagination v-if="invites.length > PAGE_SIZE" class="zc-admin-pager"
                          data-test="invite-pagination" :current="currentInvitePage"
                          :total="invites.length" :page-size="PAGE_SIZE" :show-size-changer="false"
                          :show-total="showTotal" @change="invitePage = $event" />
          </div>
        </a-tab-pane>

        <a-tab-pane key="im" tab="IM 渠道">
          <div class="zc-panel zc-admin-panel zc-im-panel" data-test="admin-im-channels">
            <h3 class="zc-group-title">IM 渠道</h3>
            <p class="zc-im-note">
              群内 @ 机器人提问/指派 → ZeroCode Agent 在应用的专用会话里执行 → 最终回答回到群里，
              并私聊指派人完整汇报（含自评待确认）。
              渠道<b>默认关闭</b>；凭据只写不读，留空表示不改。外部客户群仅飞书可用。
            </p>
            <div class="zc-im-list">
              <section v-for="ch in imChannels" :key="ch.channel" class="zc-im-card"
                       :class="{ 'is-on': ch.enabled }" :data-test="`im-row-${ch.channel}`">
                <div class="zc-im-card-head">
                  <span class="zc-im-badge" aria-hidden="true">{{ ch.label.slice(0, 1) }}</span>
                  <div class="zc-im-title">
                    <span class="zc-im-name">{{ ch.label }}</span>
                    <span class="zc-im-desc">{{ IM_HINTS[ch.channel] || '' }}</span>
                  </div>
                  <span class="zc-im-tag" :class="{ 'is-set': ch.secret_set }"
                        :data-test="`im-secret-state-${ch.channel}`">{{ ch.secret_set ? '凭据已设置' : '凭据未设置' }}</span>
                  <a-switch v-model:checked="ch.enabled" :data-test="`im-enabled-${ch.channel}`" />
                  <a-button type="primary" :disabled="!imDirty(ch)" :loading="!!imSaving[ch.channel]"
                            :data-test="`im-save-${ch.channel}`" @click="saveImChannel(ch)">保存</a-button>
                </div>
                <div class="zc-im-fields">
                  <label class="zc-im-field">
                    <span class="zc-field-label">AppID / Client ID / BotID</span>
                    <a-input v-model:value="ch.client_id" placeholder="AppID / Client ID / BotID"
                             :data-test="`im-client-${ch.channel}`" />
                  </label>
                  <label class="zc-im-field">
                    <span class="zc-field-label">Secret</span>
                    <a-input-password v-model:value="ch.secret"
                                      :placeholder="ch.secret_set ? '已设置，留空不改' : 'Secret（只写不读）'"
                                      :data-test="`im-secret-${ch.channel}`" />
                  </label>
                </div>
              </section>
            </div>
          </div>
        </a-tab-pane>

        <a-tab-pane key="defaults" tab="平台默认">
          <div class="zc-panel zc-admin-panel zc-defaults-panel" data-test="admin-defaults">
            <div class="zc-defaults-head">
              <h3 class="zc-group-title">平台默认</h3>
              <p class="zc-quota-note">
                账号在设置中心没有自配覆盖的项目，一律回落到这里的打底值；保存后即刻生效。
              </p>
            </div>

            <div class="zc-defaults-groups">
              <section class="zc-defaults-card" data-test="def-quota-group">
                <h4 class="zc-defaults-subtitle">额度默认</h4>
                <div class="zc-defaults-grid">
                  <label>
                    <span class="zc-field-label">默认创建上限</span>
                    <a-input-number v-model:value="defaults['quota.max_apps']" :min="0" :precision="0"
                                    allow-clear placeholder="不限" data-test="def-max-apps" />
                  </label>
                  <label>
                    <span class="zc-field-label">默认启动上限</span>
                    <a-input-number v-model:value="defaults['quota.max_running_stacks']" :min="0"
                                    :precision="0" allow-clear placeholder="不限"
                                    data-test="def-max-stacks" />
                  </label>
                </div>
                <p class="zc-defaults-hint">留空 = 该档不限；填 0 = 一个都不许。</p>
              </section>

              <section class="zc-defaults-card" data-test="def-model-group">
                <h4 class="zc-defaults-subtitle">模型接入</h4>
                <div class="zc-defaults-grid">
                  <label>
                    <span class="zc-field-label">Base URL</span>
                    <a-input v-model:value="defaults['llm.base_url']"
                             placeholder="https://api.example.com/v1" data-test="def-base-url" />
                  </label>
                  <label>
                    <span class="zc-field-label">模型</span>
                    <a-input v-model:value="defaults['llm.model']" placeholder="deepseek-chat"
                             data-test="def-model" />
                  </label>
                  <label>
                    <span class="zc-field-label">API Key</span>
                    <a-input-password v-model:value="defaults['llm.api_key']" placeholder="sk-***"
                                      data-test="def-api-key" />
                    <span class="zc-field-hint">已设置时显示为 sk-***，保持不动即不覆盖；重新输入即覆盖。</span>
                  </label>
                </div>
                <p class="zc-defaults-warn">
                  填在这里的模型密钥由全平台共用——所有未自配密钥的账号都会拿它去请求。
                </p>
              </section>
            </div>

            <div class="zc-defaults-foot">
              <span class="zc-defaults-state" data-test="def-state">
                {{ defaultsDirty ? '有未保存的改动' : '已是最新' }}
              </span>
              <a-button type="primary" :loading="defaultsSaving" :disabled="!defaultsDirty"
                        data-test="def-save" @click="saveDefaults">
                <save-outlined /> 保存平台默认
              </a-button>
            </div>
          </div>
        </a-tab-pane>
      </a-tabs>

      <a-modal v-model:open="inviteOpen" :footer="null" title="邀请码已签发" data-test="invite-reveal">
        <p class="zc-quota-note">
          完整码<b>只在这里出现一次</b>，列表里往后只有掩码。发给谁、谁就能建一个账号，请自行确认。
        </p>
        <a-input-group compact>
          <a-input :value="issued?.code" readonly data-test="invite-plain" style="width: calc(100% - 88px)" />
          <a-button type="primary" data-test="invite-copy" @click="copyInvite">复制</a-button>
        </a-input-group>
      </a-modal>

      <a-modal v-model:open="banOpen" :confirm-loading="working" ok-text="确认封禁"
               :ok-button-props="{ danger: true }" data-test="ban-modal"
               title="封禁账号" @ok="confirmBan">
        <p>
          封禁 <b>{{ banTarget?.nickname }}</b> 后，他的<b>所有设备立即下线</b>且无法再登录，
          正在运行的容器栈默认不受影响。应用、数据与配置都保留，解封后原样可用。
        </p>
        <a-textarea v-model:value="banReason" :maxlength="200" show-count
                    placeholder="封禁原因（可选，会展示在账号列表里）"
                    :auto-size="{ minRows: 2, maxRows: 4 }" data-test="ban-reason" />
        <a-checkbox v-model:checked="banStopStacks" data-test="ban-stop-stacks"
                    class="zc-ban-stop">同时停止他正在跑的容器栈</a-checkbox>
        <p v-if="banStopStacks" class="zc-quota-note zc-danger-hint">
          这会<b>中断</b>他正在进行的预览、发布与迁移，且解封不会自动把栈起回来。
        </p>
      </a-modal>

      <a-modal v-model:open="quotaOpen" :confirm-loading="quotaSaving" ok-text="保存"
               data-test="quota-modal" :title="`设置额度 · ${quotaTarget?.nickname || ''}`"
               @ok="saveQuota">
        <p class="zc-quota-note">
          留空 = <b>不限</b>（回落到平台默认）；填 <b>0</b> = 一个都不许。
          下调额度<b>不会</b>动他已有的应用与正在跑的栈，只是下一次创建/启动前得自己降下来。
          管理员自己不受这两把闸约束。
        </p>
        <a-form layout="vertical">
          <a-form-item label="可创建应用数">
            <a-input-number v-model:value="quotaForm.max_apps" :min="0" :precision="0"
                            allow-clear placeholder="不限" style="width: 100%"
                            data-test="quota-max-apps" />
          </a-form-item>
          <a-form-item label="可同时运行的容器栈数（dev 与 prod 各算一个）">
            <a-input-number v-model:value="quotaForm.max_running_stacks" :min="0" :precision="0"
                            allow-clear placeholder="不限" style="width: 100%"
                            data-test="quota-max-stacks" />
          </a-form-item>
        </a-form>
      </a-modal>
    </template>
  </div>
</template>

<style scoped>
.zc-admin {
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  gap: var(--zc-space-4);
  padding: var(--zc-space-5);
  /* 壳层账户栏占 40px：撑满视口剩余高度，页签面板直达页底而不是只在顶部占一条 */
  min-height: calc(100vh - 40px);
}
/* 把高度从 tabs 一路传到激活的 tabpane：面板卡片才能 flex 撑满 */
.zc-admin :deep(.ant-tabs) { flex: 1; display: flex; flex-direction: column; min-height: 0; }
.zc-admin :deep(.ant-tabs-content-holder) { flex: 1; display: flex; flex-direction: column; min-height: 0; }
.zc-admin :deep(.ant-tabs-content) { flex: 1; min-height: 0; }
.zc-admin :deep(.ant-tabs-tabpane-active) { display: flex; flex-direction: column; }
.zc-admin-panel {
  flex: 1;
  min-height: 0;
  box-sizing: border-box;
  padding: var(--zc-space-4);
  display: flex;
  flex-direction: column;
}
.zc-accounts :deep(.ant-table-cell) { vertical-align: middle; }
.zc-admin-pager { margin-top: var(--zc-space-3); display: flex; justify-content: flex-end; }
.zc-banned { color: var(--zc-danger); }
.zc-banned-reason { color: var(--zc-text-sub); }
.zc-ok { color: var(--zc-text-sub); }
/* 超额是「已用量 > 上限」的既成事实（下调造成的），只标红提示，不禁用任何既有操作 */
.zc-over { color: var(--zc-danger); font-weight: 500; }
.zc-quota-note { color: var(--zc-text-sub); font-size: 12px; line-height: 1.6; }
.zc-ban-stop { display: block; margin-top: var(--zc-space-3); }
.zc-danger-hint { color: var(--zc-danger); margin-top: 4px; }
.zc-group-title { margin: 0 0 var(--zc-space-3); font-size: 14px; }
.zc-invite-head { display: flex; align-items: center; justify-content: space-between; gap: var(--zc-space-3); margin-bottom: var(--zc-space-3); }
.zc-invite-head .zc-quota-note { margin: 0; text-align: right; }
.zc-defaults-panel { gap: var(--zc-space-4); }
.zc-defaults-head .zc-group-title { margin: 0 0 var(--zc-space-1); }
.zc-defaults-head .zc-quota-note { margin: 0; }
.zc-defaults-groups {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(340px, 1fr));
  gap: var(--zc-space-4);
  align-items: start;
}
.zc-defaults-card {
  padding: var(--zc-space-4);
  background: var(--zc-bg-card-soft);
  border: 1px solid var(--zc-border-soft);
  border-radius: var(--zc-radius-inner);
}
.zc-defaults-subtitle {
  margin: 0 0 var(--zc-space-3);
  font-size: var(--zc-font-sm);
  font-weight: 600;
  color: var(--zc-text);
}
.zc-defaults-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 300px));
  gap: var(--zc-space-3) var(--zc-space-4);
  align-items: start;
}
.zc-defaults-grid label { display: flex; flex-direction: column; gap: 6px; font-size: var(--zc-font-sm); }
.zc-defaults-grid .ant-input-number { width: 100%; }
.zc-field-label { font-weight: 500; color: var(--zc-text); }
.zc-field-hint { font-size: var(--zc-font-xs); color: var(--zc-text-sub); line-height: 1.5; }
.zc-defaults-hint { margin: var(--zc-space-3) 0 0; font-size: var(--zc-font-xs); color: var(--zc-text-sub); line-height: 1.6; }
.zc-defaults-warn {
  margin: var(--zc-space-3) 0 0;
  padding: var(--zc-space-2) var(--zc-space-3);
  font-size: var(--zc-font-xs);
  line-height: 1.6;
  color: var(--zc-warning-deep);
  background: var(--zc-warning-bg);
  border: 1px solid var(--zc-warning-border);
  border-left: 3px solid var(--zc-warning);
  border-radius: var(--zc-radius-inner);
}
/* 保存条沉到面板底部：有改动才可点，状态文字说明当前是否已保存 */
.zc-defaults-foot {
  margin-top: auto;
  padding-top: var(--zc-space-4);
  border-top: 1px solid var(--zc-border-soft);
  display: flex;
  align-items: center;
  gap: var(--zc-space-3);
}
.zc-defaults-state { margin-right: auto; font-size: var(--zc-font-xs); color: var(--zc-text-sub); }
/* IM 渠道：每渠道一张子卡片；说明做成提示条（与设置页 zc-set-note 同款） */
.zc-im-panel { gap: var(--zc-space-4); }
.zc-im-panel .zc-group-title { margin: 0; }
.zc-im-note {
  margin: 0;
  max-width: 1080px;
  padding: var(--zc-space-2) var(--zc-space-3);
  font-size: var(--zc-font-xs);
  color: var(--zc-text-sub);
  line-height: 1.6;
  background: var(--zc-bg-inset);
  border-left: 3px solid rgba(var(--zc-primary-rgb), 0.45);
  border-radius: var(--zc-radius-inner);
}
.zc-im-list {
  display: flex;
  flex-direction: column;
  gap: var(--zc-space-3);
  max-width: 1080px;
}
.zc-im-card {
  padding: var(--zc-space-3) var(--zc-space-4);
  background: var(--zc-bg-card-soft);
  border: 1px solid var(--zc-border);
  border-radius: var(--zc-radius-inner);
  transition: border-color 0.2s;
}
.zc-im-card.is-on { border-color: rgba(var(--zc-primary-rgb), 0.4); }
.zc-im-card-head { display: flex; align-items: center; gap: var(--zc-space-3); flex-wrap: wrap; }
.zc-im-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: 28px;
  height: 28px;
  border-radius: var(--zc-radius-inner);
  background: rgba(var(--zc-primary-rgb), 0.12);
  color: var(--zc-primary);
  font-size: var(--zc-font-xs);
  font-weight: 600;
}
.zc-im-card.is-on .zc-im-badge { background: rgba(var(--zc-primary-rgb), 0.2); }
.zc-im-title { flex: 1 1 220px; min-width: 0; display: flex; flex-direction: column; gap: var(--zc-space-hair); }
.zc-im-name { font-size: var(--zc-font-sm); font-weight: 600; color: var(--zc-text); }
.zc-im-desc { font-size: var(--zc-font-xs); color: var(--zc-text-sub); }
.zc-im-tag {
  display: inline-flex;
  align-items: center;
  gap: var(--zc-space-1);
  height: 22px;
  padding: 0 var(--zc-space-2);
  white-space: nowrap;
  border: 1px solid var(--zc-border);
  border-radius: var(--zc-radius-pill);
  background: var(--zc-bg-inset);
  color: var(--zc-text-sub);
  font-size: var(--zc-font-xs);
}
.zc-im-tag::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  opacity: 0.75;
}
.zc-im-tag.is-set {
  color: var(--zc-success);
  background: var(--zc-success-bg);
  border-color: rgba(var(--zc-success-rgb), 0.3);
}
.zc-im-fields {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: var(--zc-space-3);
  margin-top: var(--zc-space-3);
}
.zc-im-field { display: flex; flex-direction: column; gap: var(--zc-space-1); min-width: 0; font-size: var(--zc-font-sm); }
@media (max-width: 720px) {
  .zc-im-card-head { gap: var(--zc-space-2); }
}
</style>
