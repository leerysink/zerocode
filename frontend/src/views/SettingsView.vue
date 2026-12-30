<script setup>
// 设置中心（009 重构）：页内左侧二级导航 + 右侧分组内容，切换不碰路由。
//   分区 = 模型库 / 模型接入 / Agent 行为 / 上下文与记忆 / 联网与工具 / 环境与预览 / 外观 / 账号。
// 刻意不开 /settings/* 子路由：/skills 在 5ec4baf 就是为了避开父路径高亮串台才升为一级入口（ADR-0062 §4）。
//
// 配置行改成 SECTIONS 数据表驱动（34 个键一张表），理由有二：搬迁 8 个分区最容易出的事是漏项与
// 重复绑定，表结构能让测试逐个核；以及每行的 min/max 必须与后端夹取区间一致，抄在模板里没人对得上。
// 老写法是在模板里手写 store.form.xxx，那份守卫改成核这张表（见 SettingsView.test.js 的说明）。
//
// 模型库 api_key 契约（后端 app/api/models.py）：编辑留空 = 不改（提交时填哨兵 sk-***），
// 新建必填；GET 永远掩码回显。基础配置字段映射与保存走 config store（loadConfig / save）。
import { createVNode, computed, onMounted, ref, watch } from 'vue'
import { Modal, message } from 'ant-design-vue'
import {
  DeleteOutlined, ExclamationCircleOutlined, GithubOutlined, MenuOutlined,
} from '@ant-design/icons-vue'
import { authLogout, deleteModel, createModel, listModels, pgStatus, testLLM, updateModel } from '../api'
import { imBindings as imBindingsApi, imGenerateBindCode as imGenerateBindCodeApi } from '../api'
import { gitTokenList, gitTokenSave, gitTokenDelete } from '../api'
import { useAuthStore } from '../stores/auth'
import { useConfigStore } from '../stores/config'
import { useThemeStore } from '../stores/theme'
import { buildModelPayload, emptyModelForm, MODEL_KIND_OPTIONS, modelKindLabel, validateModelForm } from '../utils/modelForm'
import ZcPageHeader from '../components/zc/ZcPageHeader.vue'
import { openFolderModeOptions, SETTINGS_SECTIONS as SECTIONS } from '../utils/settingsSections'

const store = useConfigStore()
const themeStore = useThemeStore()
const auth = useAuthStore()
const pg = ref(null) // {ok, version|error}
const testing = ref(false)
const active = ref('models')

const current = computed(() => SECTIONS.find((s) => s.key === active.value) || SECTIONS[0])
// 只有吃 config store 的分区才需要保存条
const hasForm = computed(() => !!current.value.groups?.length)

// ---- IM 绑定（规格 2026-12-16）：绑定状态 + 一次性绑定码 ----
const imBindings = ref([])
const bindCode = ref('')
const bindCodeLoading = ref(false)

async function loadImBindings() {
  try {
    imBindings.value = (await imBindingsApi()).data.channels || []
  } catch (e) {
    imBindings.value = []
  }
}

async function genBindCode() {
  bindCodeLoading.value = true
  try {
    const data = (await imGenerateBindCodeApi()).data
    bindCode.value = data.code || ''
  } catch (e) {
    message.error(e.response?.data?.detail || '生成绑定码失败')
  } finally {
    bindCodeLoading.value = false
  }
}

// ---- Git 托管（ADR-0103 / ADR-0104）：Gitee / GitHub / GitLab 用户级令牌（加密存平台库、永不回显明文） ----
const GIT_PROVIDERS = [
  { key: 'gitee', label: 'Gitee', hint: 'gitee.com → 设置 → 私人令牌（需要仓库读写权限）' },
  { key: 'github', label: 'GitHub', hint: 'github.com → Settings → Developer settings → Personal access tokens（需要 repo 权限）' },
  { key: 'gitlab', label: 'GitLab', hasInstance: true, hint: '自建或 gitlab.com 实例：填实例地址 + 个人访问令牌（需要 api 权限）' },
]
const DEFAULT_GITLAB_INSTANCE = 'https://gitlab.com'
const emptyGitToken = (provider) => ({
  provider, configured: false, username: null, masked: null, updated_at: null,
  ...(provider === 'gitlab' ? { instance: null } : {}),
})
const gitTokens = ref({
  gitee: emptyGitToken('gitee'),
  github: emptyGitToken('github'),
  gitlab: emptyGitToken('gitlab'),
})
const gitTokenInput = ref({ gitee: '', github: '', gitlab: '' })
const gitTokenBusy = ref({ gitee: false, github: false, gitlab: false })
const gitTokenInstance = ref({ gitlab: DEFAULT_GITLAB_INSTANCE })

// 与后端同款归一（scheme/host 小写、去尾斜杠）：仅用于前端判定「实例地址是否变了」
function normalizeInstanceInput(raw) {
  const s = String(raw || '').trim()
  if (!s) return ''
  try {
    const u = new URL(s)
    return `${u.protocol}//${u.host}${u.pathname.replace(/\/+$/, '')}`
  } catch {
    return s.replace(/\/+$/, '')
  }
}

const gitlabInstanceChanged = (token) => (
  !!token?.configured
  && normalizeInstanceInput(gitTokenInstance.value.gitlab) !== normalizeInstanceInput(token.instance)
)

function canSaveGitToken(p) {
  if (p.key !== 'gitlab') return !!gitTokenInput.value[p.key]?.trim()
  const inst = (gitTokenInstance.value.gitlab || '').trim()
  if (!inst) return false
  if (gitTokenInput.value.gitlab?.trim()) return true
  return !!gitTokens.value.gitlab?.configured
    && normalizeInstanceInput(inst) === normalizeInstanceInput(gitTokens.value.gitlab.instance)
}

async function loadGitTokens() {
  try {
    const res = await gitTokenList()
    const data = res?.data || {}
    gitTokens.value = {
      gitee: data.gitee || emptyGitToken('gitee'),
      github: data.github || emptyGitToken('github'),
      gitlab: data.gitlab || emptyGitToken('gitlab'),
    }
    gitTokenInstance.value.gitlab = data.gitlab?.instance || DEFAULT_GITLAB_INSTANCE
  } catch {
    /* 拉不到就停在未配置默认，不影响设置页其他分区 */
  }
}

async function saveGitToken(provider) {
  const token = (gitTokenInput.value[provider] || '').trim()
  const isGitlab = provider === 'gitlab'
  const instance = isGitlab ? (gitTokenInstance.value.gitlab || '').trim() : undefined
  if (isGitlab && !instance) {
    message.warning('请先填写实例地址')
    return
  }
  const keepExisting = isGitlab && !!gitTokens.value.gitlab?.configured
    && normalizeInstanceInput(instance) === normalizeInstanceInput(gitTokens.value.gitlab.instance)
  if (!token && !keepExisting) {
    message.warning(isGitlab && gitTokens.value.gitlab?.configured
      ? '更换实例地址需重新填写令牌'
      : '请先填写访问令牌')
    return
  }
  gitTokenBusy.value[provider] = true
  try {
    const payload = isGitlab ? { provider, token, instance } : { provider, token }
    const res = await gitTokenSave(payload)
    const next = res?.data || emptyGitToken(provider)
    gitTokens.value = { ...gitTokens.value, [provider]: next }
    if (isGitlab) gitTokenInstance.value.gitlab = next.instance || instance
    gitTokenInput.value[provider] = ''
    message.success('令牌已保存')
  } catch (e) {
    message.error(e?.response?.data?.detail || '令牌保存失败')
  } finally {
    gitTokenBusy.value[provider] = false
  }
}

async function clearGitToken(provider) {
  try {
    await gitTokenDelete(provider)
    gitTokens.value = { ...gitTokens.value, [provider]: emptyGitToken(provider) }
    gitTokenInput.value[provider] = ''
    if (provider === 'gitlab') gitTokenInstance.value.gitlab = DEFAULT_GITLAB_INSTANCE
    message.success('已清除令牌')
  } catch (e) {
    message.error(e?.response?.data?.detail || '清除令牌失败')
  }
}

// ---- 模型库管理 ----
const models = ref([])
const modelsLoading = ref(false)
const modelModal = ref(false)
const modelSaving = ref(false)
const editingId = ref(null)
const modelForm = ref(emptyModelForm())
// 表格约定：columns + bodyCell 模板渲染（默认标记与操作列）
// 类型列（Ticket 005）：chat 与 embedding 两类档案同居一个列表，不分栏就必须看得出来哪条是向量档案，
// 否则用户设了「默认」却不知道默认的是哪一类。
const modelColumns = [
  { title: '名称', dataIndex: 'name' },
  { title: '模型', dataIndex: 'model' },
  { title: '类型', dataIndex: 'kind', width: 110 },
  { title: '能力', dataIndex: 'supports_vision', width: 90 },
  { title: 'Base URL', dataIndex: 'base_url' },
  { title: '默认', dataIndex: 'is_default', width: 80 },
  { title: '操作', key: 'action', width: 130 },
]

async function loadModels() {
  modelsLoading.value = true
  try {
    models.value = (await listModels()).data
  } catch (e) {
    message.error(e?.response?.data?.detail || '模型列表加载失败')
  } finally {
    modelsLoading.value = false
  }
}

function openCreate() {
  editingId.value = null
  modelForm.value = emptyModelForm()
  modelModal.value = true
}

function openEdit(record) {
  editingId.value = record.id
  // api_key 掩码不入表单：留空提交 = 保留原密钥（saveModel 里填哨兵）
  // kind 必须从行里带回来：后端「不传 = 不改类型」，但表单是个完整载荷，缺值会被归一成 chat
  modelForm.value = {
    name: record.name,
    base_url: record.base_url,
    api_key: '',
    model: record.model,
    kind: record.kind,
    is_default: record.is_default,
    supports_vision: !!record.supports_vision,
  }
  modelModal.value = true
}

// 类型切到向量模型时同步关掉视觉开关（开关同时置灰，载荷层再强制 false）
watch(
  () => modelForm.value.kind,
  (k) => { if (k === 'embedding') modelForm.value.supports_vision = false }
)

async function saveModel() {
  const isEdit = editingId.value != null
  const err = validateModelForm(modelForm.value, isEdit)
  if (err) {
    message.warning(err)
    return
  }
  modelSaving.value = true
  try {
    const payload = buildModelPayload(modelForm.value, isEdit)
    if (isEdit) await updateModel(editingId.value, payload)
    else await createModel(payload)
    modelModal.value = false
    message.success('已保存')
    await loadModels()
  } catch (e) {
    message.error(e?.response?.data?.detail || '保存失败')
  } finally {
    modelSaving.value = false
  }
}

// 删除是这一行唯一的破坏性动作，收进 ☰（同应用页的分层纪律）；编辑留在行上直点
function removeModel(record) {
  Modal.confirm({
    title: '删除模型',
    icon: createVNode(ExclamationCircleOutlined),
    content: `确认删除「${record.name}」？引用它的会话将回退到默认模型。`,
    async onOk() {
      try {
        await deleteModel(record.id)
        message.success('已删除')
        await loadModels()
      } catch (e) {
        message.error(e?.response?.data?.detail || '删除失败')
      }
    },
  })
}

async function doLogout() {
  try { await authLogout() } catch { /* 服务端本就无会话：当作登出成功 */ }
  window.location.assign('/login') // token 已轮换，留在原地只会处处 401
}

onMounted(async () => {
  try {
    await store.loadConfig()
  } catch (e) {
    message.error('配置加载失败')
  }
  try {
    pg.value = (await pgStatus()).data
  } catch (e) {
    pg.value = { ok: false, error: '无法获取状态' }
  }
  await loadModels()
  await loadImBindings()
  await loadGitTokens()
})

// 测试连接：用表单当前值发一条最小消息（后端构造 OpenAICompatLLM，10s 超时收集流式回复）
async function runTest() {
  // 掩码哨兵并非真实密钥，原样发出必然鉴权失败；提示重新输入后再测（自采决策，见 task-14-report）
  if (store.form.apiKey === 'sk-***') {
    message.warning('api_key 为掩码占位，请重新输入真实密钥后再测试')
    return
  }
  testing.value = true
  try {
    const { data } = await testLLM({
      base_url: store.form.baseUrl,
      api_key: store.form.apiKey,
      model: store.form.model,
    })
    if (data.ok) message.success(`连接成功：${data.reply}`)
    else message.error(`连接失败：${data.error}`)
  } catch (e) {
    message.error(e?.response?.data?.detail || '连接失败')
  } finally {
    testing.value = false
  }
}

async function save() {
  try {
    await store.save()
    message.success('已保存')
  } catch (e) {
    message.error(e?.response?.data?.detail || '保存失败')
  }
}
</script>

<template>
  <div class="zc-settings">
    <zc-page-header title="设置" subtitle="模型、Agent 行为、工具量闸与外观偏好" />

    <div class="zc-set-body zc-panel">
      <nav class="zc-set-nav" aria-label="设置分区">
        <button v-for="s in SECTIONS" :key="s.key" type="button"
                :aria-current="active === s.key ? 'true' : undefined"
                :data-test="`set-nav-${s.key}`"
                class="zc-set-nav-item" :class="{ on: active === s.key }"
                @click="active = s.key">
          {{ s.label }}
        </button>
      </nav>

      <main class="zc-set-main">
        <h3 class="zc-sec-title">{{ current.label }}</h3>
        <p class="zc-sec-desc">{{ current.desc }}</p>
        <!-- 原页签版有一条页首 alert 说明「哪些按账户生效」，分区化后不能丢：
             用户看不出某项改了会不会影响别人，就会拿它当个人偏好乱调 -->
        <p v-if="hasForm" class="zc-set-note" data-test="set-note-scope">
          除标注「账户级、只影响自己」的项外，本页其余项都是平台级配置：保存后对所有账号的会话生效。
          数值框的上下限与后端夹取区间一致，超出的值后端会回落。
        </p>

        <template v-if="active === 'models'">
          <div class="zc-toolbar">
            <a-button type="primary" data-test="set-model-new" @click="openCreate">新增模型</a-button>
          </div>
          <a-table
            class="zc-models"
            :data-source="models"
            :loading="modelsLoading"
            :columns="modelColumns"
            row-key="id"
            :pagination="false"
            size="small"
          >
            <template #bodyCell="{ column, record }">
              <template v-if="column.dataIndex === 'kind'">
                <a-tag :color="record.kind === 'embedding' ? 'purple' : 'default'">{{ modelKindLabel(record.kind) }}</a-tag>
              </template>
              <template v-else-if="column.dataIndex === 'supports_vision'">
                <a-tag v-if="record.kind === 'chat' && record.supports_vision" color="cyan">图片</a-tag>
                <span v-else>—</span>
              </template>
              <template v-else-if="column.dataIndex === 'is_default'">
                <a-tag v-if="record.is_default" color="blue">默认</a-tag>
              </template>
              <template v-else-if="column.key === 'action'">
                <a-button type="link" size="small" @click="openEdit(record)">编辑</a-button>
                <a-dropdown :trigger="['click']" placement="bottomRight">
                  <menu-outlined class="zc-set-menu-btn" title="更多操作" @click.stop />
                  <template #overlay>
                    <div class="zc-set-menu">
                      <div class="zc-set-menu-item danger" @click.stop="removeModel(record)">
                        <delete-outlined /> 删除模型
                      </div>
                    </div>
                  </template>
                </a-dropdown>
              </template>
            </template>
          </a-table>
        </template>

        <template v-else-if="active === 'im'">
          <div data-test="im-bind-panel">
            <p class="zc-set-note">
              在平台生成一次性绑定码（10 分钟内有效），然后在 IM 里<b>私聊机器人</b>发送「绑定 &lt;码&gt;」。
              只有绑定后的账号在已绑定群里的 @ 才会触发 Agent。
            </p>

            <section class="zc-group">
              <h3 class="zc-group-title">渠道绑定状态</h3>
              <div v-for="b in imBindings" :key="b.channel" class="zc-row zc-im-bind-row"
                   :data-test="`im-bind-${b.channel}`">
                <div class="zc-row-label">
                  <span class="zc-im-bind-badge" aria-hidden="true">{{ b.label.slice(0, 1) }}</span>
                  <span class="zc-row-name">{{ b.label }}</span>
                </div>
                <div class="zc-row-control">
                  <a-tag :color="b.bound ? 'green' : 'default'" :data-test="`im-bind-state-${b.channel}`">
                    {{ b.bound ? '已绑定' : '未绑定' }}
                  </a-tag>
                </div>
              </div>
            </section>

            <section class="zc-group">
              <h3 class="zc-group-title">绑定码</h3>
              <div class="zc-row">
                <div class="zc-row-label">
                  <span class="zc-row-name">生成一次性绑定码</span>
                  <span class="zc-row-desc">在 IM 中私聊机器人发送「绑定 &lt;码&gt;」完成绑定，过期后重新生成即可。</span>
                </div>
                <div class="zc-row-control">
                  <a-button type="primary" :loading="bindCodeLoading" data-test="im-bind-code-btn"
                            @click="genBindCode">生成绑定码</a-button>
                </div>
              </div>
              <div v-if="bindCode" class="zc-im-code" data-test="im-bind-code">
                <div class="zc-im-code-head">
                  <span class="zc-im-code-label">本次绑定码</span>
                  <span class="zc-im-code-hint">10 分钟内有效，过期请重新生成</span>
                </div>
                <b class="zc-im-code-value">{{ bindCode }}</b>
              </div>
            </section>
          </div>
        </template>

        <template v-else-if="active === 'git'">
          <div data-test="git-tokens-panel">
            <p class="zc-set-note">
              给版本线远端推送 / 代建仓用的访问令牌（HTTPS + PAT）。按当前账号保存，加密存平台库，
              接口永不回显明文；不配置远端时不使用它们，也不影响任何既有功能。
            </p>
            <section class="zc-group zc-git-group">
              <h3 class="zc-group-title">访问令牌</h3>
              <div v-for="p in GIT_PROVIDERS" :key="p.key" class="zc-git-card"
                   :data-test="`git-token-row-${p.key}`">
                <div class="zc-git-head">
                  <span class="zc-git-badge" aria-hidden="true">
                    <github-outlined v-if="p.key === 'github'" />
                    <template v-else-if="p.key === 'gitlab'">GL</template>
                    <template v-else>G</template>
                  </span>
                  <div class="zc-git-meta">
                    <div class="zc-git-title-row">
                      <span class="zc-git-name">{{ p.label }}</span>
                      <span class="zc-git-status" :class="{ on: gitTokens[p.key]?.configured }"
                            :data-test="`git-token-state-${p.key}`">
                        <span class="zc-git-dot" aria-hidden="true"></span>
                        <template v-if="gitTokens[p.key]?.configured">
                          <span>已验证</span>
                          <span class="zc-git-cred">
                            <span v-if="gitTokens[p.key].username" class="zc-git-user"
                                  :title="gitTokens[p.key].username">{{ gitTokens[p.key].username }}</span>
                            <code class="zc-git-mask">{{ gitTokens[p.key].masked }}</code>
                          </span>
                        </template>
                        <template v-else>未配置</template>
                      </span>
                    </div>
                    <span class="zc-git-hint">{{ p.hint }}</span>
                    <span v-if="p.hasInstance && gitTokens[p.key]?.configured" class="zc-git-hint"
                          data-test="git-token-instance-echo">
                      实例：{{ gitTokens[p.key].instance }}
                    </span>
                  </div>
                </div>
                <div v-if="p.hasInstance" class="zc-git-form zc-git-instance-form">
                  <div class="zc-git-field">
                    <a-input v-model:value="gitTokenInstance[p.key]"
                             :placeholder="DEFAULT_GITLAB_INSTANCE"
                             :aria-label="`${p.label} 实例地址`"
                             :data-test="`git-token-instance-${p.key}`" />
                  </div>
                  <span v-if="gitlabInstanceChanged(gitTokens[p.key])" class="zc-git-warn"
                        data-test="git-token-instance-warn-gitlab">
                    更换实例地址需重新填写令牌
                  </span>
                  <span v-else class="zc-git-hint">实例地址（默认 {{ DEFAULT_GITLAB_INSTANCE }}，可带子路径）</span>
                </div>
                <div class="zc-git-form">
                  <div class="zc-git-field">
                    <a-input-password v-model:value="gitTokenInput[p.key]"
                                      :placeholder="gitTokens[p.key]?.configured ? '输入新令牌以覆盖' : '粘贴访问令牌'"
                                      :aria-label="`${p.label} 访问令牌`"
                                      :data-test="`git-token-input-${p.key}`" />
                  </div>
                  <a-button type="primary" :loading="gitTokenBusy[p.key]"
                            :disabled="!canSaveGitToken(p)"
                            :data-test="`git-token-save-${p.key}`" @click="saveGitToken(p.key)">
                    保存
                  </a-button>
                  <a-button v-if="gitTokens[p.key]?.configured"
                            :data-test="`git-token-clear-${p.key}`" @click="clearGitToken(p.key)">
                    清除
                  </a-button>
                </div>
              </div>
            </section>
          </div>
        </template>

        <template v-else-if="active === 'appearance'">
          <section class="zc-group">
            <h3 class="zc-group-title">主题</h3>
            <div class="zc-row">
              <div class="zc-row-label">
                <span class="zc-row-name">当前配色</span>
                <span class="zc-row-desc">深浅色即时生效并记住；与右上角账户栏的开关是同一个偏好。登录页固定深色，不随这项变化（ADR-0058）。</span>
              </div>
              <div class="zc-row-control">
                <a-button data-test="set-theme-toggle" @click="themeStore.toggle()">
                  切到{{ themeStore.theme === 'dark' ? '浅色' : '深色' }}
                </a-button>
                <a-tag class="zc-set-theme-now" :color="themeStore.theme === 'dark' ? 'default' : 'gold'">
                  当前：{{ themeStore.theme === 'dark' ? '深色' : '浅色' }}
                </a-tag>
              </div>
            </div>
          </section>
        </template>

        <template v-else-if="active === 'account'">
          <section class="zc-group">
            <h3 class="zc-group-title">当前身份</h3>
            <div class="zc-row">
              <div class="zc-row-label">
                <span class="zc-row-name">昵称</span>
              </div>
              <div class="zc-row-control">
                <span class="zc-set-value" data-test="set-account-name">{{ auth.user?.nickname || '未登录' }}</span>
                <a-tag v-if="auth.user?.is_founder" color="gold">创始人</a-tag>
              </div>
            </div>
            <div class="zc-row">
              <div class="zc-row-label">
                <span class="zc-row-name">登出</span>
                <span class="zc-row-desc">登出后令牌即失效，会跳到登录页；本机的工作区与数据不受影响。</span>
              </div>
              <div class="zc-row-control">
                <a-button danger data-test="set-logout" @click="doLogout">登出</a-button>
              </div>
            </div>
          </section>
        </template>

        <template v-else>
          <section class="zc-form-card zc-panel" data-test="set-form-card">
            <section v-for="g in current.groups" :key="g.title" class="zc-group">
              <h3 class="zc-group-title">{{ g.title }}</h3>
              <div v-for="row in g.rows" :key="row.form" class="zc-row">
                <div class="zc-row-label">
                  <span class="zc-row-name">{{ row.label }}</span>
                  <span v-if="row.desc" class="zc-row-desc">{{ row.desc }}</span>
                  <!-- 只读不隐藏：隐藏会让人以为平台没这个开关，而不是「轮不到我改」（ADR-0068） -->
                  <span v-if="store.fieldLocked(row.form)" class="zc-row-desc zc-locked"
                        data-test="set-locked-hint">由管理员统一维护，对所有账号生效</span>
                </div>
                <div class="zc-row-control">
                  <a-switch v-if="row.type === 'switch'" v-model:checked="store.form[row.form]"
                            :disabled="store.fieldLocked(row.form)" />
                  <a-input-number v-else-if="row.type === 'number'" v-model:value="store.form[row.form]"
                                  :min="row.min" :max="row.max" :step="row.step || 1" style="width: 180px"
                                  :disabled="store.fieldLocked(row.form)" />
                  <a-input v-else-if="row.type === 'text'" v-model:value="store.form[row.form]"
                           :placeholder="row.placeholder" :disabled="store.fieldLocked(row.form)" />
                  <a-input-password v-else-if="row.type === 'password'" v-model:value="store.form[row.form]"
                                    :placeholder="row.placeholder" :disabled="store.fieldLocked(row.form)" />
                  <a-select v-else-if="row.type === 'select'" v-model:value="store.form[row.form]"
                            :options="row.options" style="width: 260px"
                            :disabled="store.fieldLocked(row.form)" />
                </div>
              </div>

              <div v-if="g.title === '模型接入'" class="zc-group-actions">
                <a-button type="primary" :loading="testing" data-test="set-test" @click="runTest">测试连接</a-button>
              </div>
              <div v-if="g.title === '执行与预览'" class="zc-row">
                <div class="zc-row-label">
                  <span class="zc-row-name">PostgreSQL</span>
                  <span class="zc-row-desc">平台库读数，只看不改</span>
                </div>
                <div class="zc-row-control">
                  <a-spin v-if="!pg" />
                  <template v-else>
                    <a-tag :color="pg.ok ? 'green' : 'red'">{{ pg.ok ? '正常' : '异常' }}</a-tag>
                    <span class="zc-pg-version">{{ pg.ok ? pg.version : pg.error }}</span>
                  </template>
                </div>
              </div>
            </section>

            <div v-if="hasForm" class="zc-save-bar">
              <a-button type="primary" :loading="store.saving" data-test="set-save" @click="save">保存</a-button>
            </div>
          </section>
        </template>
      </main>
    </div>

    <a-modal
      v-model:open="modelModal"
      :title="editingId == null ? '新增模型' : '编辑模型'"
      :confirm-loading="modelSaving"
      @ok="saveModel"
    >
      <a-form layout="vertical">
        <a-form-item label="名称" required>
          <a-input v-model:value="modelForm.name" placeholder="如 DeepSeek 官方" />
        </a-form-item>
        <a-form-item label="Base URL" required>
          <a-input v-model:value="modelForm.base_url" placeholder="https://api.deepseek.com/v1" />
        </a-form-item>
        <a-form-item label="模型名" required>
          <a-input v-model:value="modelForm.model" placeholder="deepseek-chat" />
        </a-form-item>
        <a-form-item label="类型" required extra="向量模型只参与工作区记忆的语义召回，不会出现在对话模型下拉里">
          <a-select v-model:value="modelForm.kind" :options="MODEL_KIND_OPTIONS" style="width: 220px" />
        </a-form-item>
        <a-form-item label="支持图片输入" extra="开启后该模型可用于聊天图片识别">
          <a-switch
            v-model:checked="modelForm.supports_vision"
            :disabled="modelForm.kind === 'embedding'"
          />
        </a-form-item>
        <a-form-item label="API Key" :required="editingId == null" extra="新建必填；编辑留空表示保留原密钥">
          <a-input-password v-model:value="modelForm.api_key" placeholder="sk-..." />
        </a-form-item>
        <a-form-item label="设为默认">
          <a-switch v-model:checked="modelForm.is_default" />
        </a-form-item>
      </a-form>
    </a-modal>
  </div>
</template>

<style scoped>
/* 页体两栏：左窄导航 + 右内容区。整体宽度比旧版放宽——导航占了 168px，
   内容区再挤在 720px 里会让长说明换行成三段 */
.zc-settings {
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  /* 壳层账户栏占 40px（App.vue/AccountBar）：整页定高占满视口，滚动收进右侧内容区 */
  height: calc(100vh - 40px);
  overflow: hidden;
  width: 86%;
  max-width: 1080px;
  min-width: 320px;
  margin: 0 auto;
  padding: var(--zc-space-5) 0 var(--zc-space-4);
}
/* 正文整块住进面卡（外壳由全局 .zc-panel 给）：左导航与右分区同卡，两栏之间一条细分隔线 */
.zc-set-body { flex: 1; min-height: 0; display: flex; align-items: stretch;
  gap: var(--zc-space-5); padding: var(--zc-space-4); }
/* 导航列撑满卡高让分隔线到底；分区多到放不下时导航自身滚动 */
.zc-set-nav { display: flex; flex-direction: column; gap: var(--zc-space-1);
  flex: 0 0 168px; padding-right: var(--zc-space-3); overflow-y: auto;
  border-right: 1px solid var(--zc-border-soft); }
.zc-set-nav-item { text-align: left; border: none; cursor: pointer; padding: 6px 12px;
  border-radius: var(--zc-radius-inner); background: transparent;
  color: var(--zc-text-sub); font-size: var(--zc-font-sm);
  transition: background 0.15s, color 0.15s; }
.zc-set-nav-item:hover { background: var(--zc-bg-inset); color: var(--zc-text); }
.zc-set-nav-item.on { background: rgba(var(--zc-primary-rgb), 0.12);
  color: var(--zc-primary); font-weight: 500; }
.zc-set-main { flex: 1; min-width: 0; min-height: 0; overflow-y: auto; }
/* 内容区/导航列自己滚时的滚动条收细：系统默认 17px 带箭头在面卡里太粗（与登录页同口径） */
.zc-set-main::-webkit-scrollbar, .zc-set-nav::-webkit-scrollbar { width: 8px; height: 8px; }
.zc-set-main::-webkit-scrollbar-track, .zc-set-nav::-webkit-scrollbar-track {
  background: transparent;
}
.zc-set-main::-webkit-scrollbar-thumb, .zc-set-nav::-webkit-scrollbar-thumb {
  background: rgba(var(--zc-text-rgb), 0.22);
  border-radius: var(--zc-radius-pill);
}
.zc-set-main::-webkit-scrollbar-thumb:hover, .zc-set-nav::-webkit-scrollbar-thumb:hover {
  background: rgba(var(--zc-text-rgb), 0.4);
}
/* Firefox 不支持伪元素滚动条，用标准属性兜底；Chromium 一旦设了标准属性会反过来忽略伪元素样式 */
@supports not selector(::-webkit-scrollbar) {
  .zc-set-main, .zc-set-nav {
    scrollbar-width: thin;
    scrollbar-color: rgba(var(--zc-text-rgb), 0.22) transparent;
  }
}
.zc-sec-title { margin: 0; font-size: var(--zc-font-lg); font-weight: 600; color: var(--zc-text); }
.zc-sec-desc { margin: var(--zc-space-1) 0 var(--zc-space-4); font-size: var(--zc-font-sm);
  color: var(--zc-text-sub); }
.zc-set-note { margin: 0 0 var(--zc-space-4); padding: var(--zc-space-2) var(--zc-space-3);
  font-size: var(--zc-font-xs); color: var(--zc-text-sub); line-height: 1.6;
  background: var(--zc-bg-inset); border-left: 3px solid rgba(var(--zc-primary-rgb), 0.45);
  border-radius: var(--zc-radius-inner); }
/* 分组：标题 + 细线替代卡片外壳，组间大留白 */
.zc-form-card { padding: var(--zc-space-4); }
.zc-form-card > .zc-group:first-child > .zc-group-title { margin-top: 0; }
.zc-group + .zc-group { margin-top: var(--zc-space-5); }
.zc-locked { color: var(--zc-text-sub); font-style: normal; }
.zc-group-title {
  font-size: var(--zc-font-md);
  font-weight: 600;
  color: var(--zc-text);
}
.zc-row {
  display: flex;
  align-items: flex-start;
  gap: var(--zc-space-4);
  padding: var(--zc-space-3) 0;
  border-top: 1px solid var(--zc-border-soft);
}
.zc-row-label { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: var(--zc-space-1); }
.zc-row-name { font-size: var(--zc-font-sm); color: var(--zc-text); }
.zc-row-desc { font-size: var(--zc-font-xs); color: var(--zc-text-sub); line-height: 1.6; }
.zc-row-control { flex: 0 0 auto; display: flex; align-items: center; gap: var(--zc-space-2); }
.zc-group-actions { margin-top: var(--zc-space-3); }
.zc-set-value { font-size: var(--zc-font-sm); color: var(--zc-text); }
.zc-pg-version { font-size: var(--zc-font-xs); color: var(--zc-text-sub); }
.zc-toolbar { display: flex; justify-content: flex-end; margin-bottom: var(--zc-space-3); }
/* 保存条吸底：分区内容长短不一，滚到哪都能存 */
.zc-save-bar {
  position: sticky;
  bottom: 0;
  display: flex;
  justify-content: flex-end;
  gap: var(--zc-space-2);
  padding: var(--zc-space-3) 0 0;
  margin-top: var(--zc-space-4);
  background: var(--zc-bg-card);
  border-top: 1px solid var(--zc-border-soft);
}
.zc-models { font-size: var(--zc-font-xs); }
.zc-set-menu-btn { font-size: var(--zc-font-md); line-height: 1; padding: 3px 4px; cursor: pointer;
  opacity: 0.7; color: var(--zc-text-sub); }
.zc-set-menu-btn:hover { opacity: 1; color: var(--zc-primary); }
.zc-set-menu { min-width: 148px; padding: 4px 0; background: var(--zc-bg-card);
  border-radius: var(--zc-radius-inner); box-shadow: 0 6px 16px rgba(var(--zc-shadow-rgb), 0.12); }
.zc-set-menu-item { display: flex; align-items: center; gap: var(--zc-space-2);
  padding: 6px 14px; font-size: var(--zc-font-sm); color: var(--zc-text); cursor: pointer; }
.zc-set-menu-item:hover { background: rgba(var(--zc-primary-rgb), 0.08); }
.zc-set-menu-item.danger { color: var(--zc-danger); }
.zc-set-menu-item.danger:hover { background: var(--zc-danger-bg-alt); }
.zc-im-bind-row { align-items: center; }
.zc-im-bind-row .zc-row-label { flex-direction: row; align-items: center; gap: var(--zc-space-3); }
.zc-im-bind-badge {
  display: inline-flex; align-items: center; justify-content: center;
  flex: none; width: 28px; height: 28px;
  border-radius: var(--zc-radius-inner);
  background: rgba(var(--zc-primary-rgb), 0.12);
  color: var(--zc-primary);
  font-size: var(--zc-font-xs); font-weight: 600;
}
.zc-im-code {
  display: flex; flex-direction: column; gap: var(--zc-space-1);
  margin-top: var(--zc-space-2); padding: var(--zc-space-3) var(--zc-space-4);
  background: var(--zc-bg-info);
  border: 1px solid rgba(var(--zc-primary-rgb), 0.28);
  border-radius: var(--zc-radius-inner);
}
.zc-im-code-head { display: flex; align-items: baseline; justify-content: space-between;
  flex-wrap: wrap; gap: var(--zc-space-2); }
.zc-im-code-label { font-size: var(--zc-font-xs); font-weight: 500; color: var(--zc-text); }
.zc-im-code-hint { font-size: var(--zc-font-xs); color: var(--zc-text-sub); }
.zc-im-code-value { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: var(--zc-font-lg); font-weight: 600; letter-spacing: 0.12em;
  line-height: 1.5; color: var(--zc-primary); user-select: all; }
/* Git 托管：每个平台一张小卡——身份/状态与令牌输入分层，状态与掩码不再和输入框抢同一行 */
.zc-git-group .zc-group-title { margin: 0 0 var(--zc-space-3); }
.zc-git-card {
  padding: var(--zc-space-3) var(--zc-space-4);
  background: var(--zc-bg-inset);
  border: 1px solid var(--zc-border-soft);
  border-radius: var(--zc-radius-card);
}
.zc-git-card + .zc-git-card { margin-top: var(--zc-space-3); }
.zc-git-head { display: flex; align-items: flex-start; gap: var(--zc-space-3); }
.zc-git-badge {
  flex: none;
  display: inline-flex; align-items: center; justify-content: center;
  width: 28px; height: 28px;
  border-radius: var(--zc-radius-inner);
  background: rgba(var(--zc-primary-rgb), 0.12);
  color: var(--zc-primary);
  font-size: var(--zc-font-sm); font-weight: 600;
}
.zc-git-badge :deep(.anticon) { font-size: var(--zc-font-md); }
.zc-git-meta { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: var(--zc-space-1); }
.zc-git-title-row { display: flex; align-items: center; justify-content: space-between;
  flex-wrap: wrap; gap: var(--zc-space-2); }
.zc-git-name { font-size: var(--zc-font-sm); font-weight: 600; color: var(--zc-text); }
.zc-git-hint { font-size: var(--zc-font-xs); color: var(--zc-text-sub); line-height: 1.6; }
.zc-git-status {
  display: inline-flex; align-items: center; gap: var(--zc-space-1);
  padding: var(--zc-space-hair) var(--zc-space-2);
  border: 1px solid var(--zc-border-soft);
  border-radius: var(--zc-radius-pill);
  background: var(--zc-bg-card);
  font-size: var(--zc-font-xs); line-height: 1.6; color: var(--zc-text-sub);
  white-space: nowrap;
}
.zc-git-status.on {
  border-color: rgba(var(--zc-success-rgb), 0.3);
  background: var(--zc-success-bg);
  color: var(--zc-success-deep);
}
.zc-git-dot { flex: none; width: 6px; height: 6px;
  border-radius: var(--zc-radius-pill); background: var(--zc-neutral); }
.zc-git-status.on .zc-git-dot { background: var(--zc-success); }
.zc-git-cred { display: inline-flex; align-items: center; gap: var(--zc-space-1);
  min-width: 0; margin-left: var(--zc-space-1); }
.zc-git-user { max-width: 140px; overflow: hidden; text-overflow: ellipsis; font-weight: 500; }
.zc-git-mask {
  padding: 0 var(--zc-space-1);
  border-radius: var(--zc-radius-inner);
  background: rgba(var(--zc-success-rgb), 0.14);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.zc-git-form { display: flex; align-items: center; gap: var(--zc-space-2);
  margin-top: var(--zc-space-3); padding-left: calc(28px + var(--zc-space-3)); }
.zc-git-instance-form { margin-top: var(--zc-space-2); flex-wrap: wrap; }
.zc-git-warn { font-size: var(--zc-font-xs); color: var(--zc-danger-text); }
.zc-git-field { flex: 0 1 320px; min-width: 0; }
.zc-git-field :deep(.ant-input-affix-wrapper) { width: 100%; }
.zc-git-field :deep(.ant-input) { width: 100%; }
@media (max-width: 640px) {
  .zc-git-form { padding-left: 0; flex-wrap: wrap; }
  .zc-git-field { flex: 1 1 100%; }
}
@media (max-width: 900px) {
  .zc-set-body { flex-direction: column; }
  /* 堆叠后分隔线从两栏之间挪到两栏之上 */
  .zc-set-nav { flex: none; flex-direction: row; flex-wrap: wrap; overflow-y: visible;
    padding-right: 0; padding-bottom: var(--zc-space-3);
    border-right: none; border-bottom: 1px solid var(--zc-border-soft); }
}
</style>
