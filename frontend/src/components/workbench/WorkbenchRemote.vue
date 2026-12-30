<script setup>
// 工作台「历史」抽屉顶部的「远端」区（ADR-0103）。
// 未配置时只是一行引导（不配置远端 = 版本线只留本机，一切照旧）；已配置显示地址 / 令牌归属 /
// 同步状态 / 推送 / 拉取 / 自动推开关 / 断开；未配置态还提供「代建仓」。
import { computed, onMounted, ref } from 'vue'
import { Modal, message } from 'ant-design-vue'
import {
  gitRemoteGet, gitRemoteSave, gitRemoteDelete, gitRemoteStatus, gitPush, gitPull,
  gitRemoteCreate,
} from '../../api'
import {
  authLabel, compactUrl, deriveRepoName, formatSyncStatus, providerLabel, pullFailText,
  pushFailText, scanConfirmText,
} from '../../utils/gitRemote'

const props = defineProps({
  workspaceId: { type: [Number, String], required: true },
  readOnly: { type: Boolean, default: false },
  defaultRepoName: { type: String, default: '' },
})
const emit = defineEmits(['pulled'])

const cfg = ref({ configured: false })
const loading = ref(false)
const loadError = ref('')
const formOpen = ref(false)
const saving = ref(false)
const autoPushBusy = ref(false)
const form = ref({ url: '', auth_provider: 'gitee' })
const status = ref(null)
const statusLoading = ref(false)
const pushing = ref(false)
const pulling = ref(false)
const createOpen = ref(false)
const creating = ref(false)
const createForm = ref({ provider: 'gitee', name: '', public: false })

const errText = (e, fallback) => e?.response?.data?.detail || fallback
const syncText = computed(() => formatSyncStatus(status.value))

async function loadStatus() {
  if (!cfg.value?.configured) {
    status.value = null
    return
  }
  statusLoading.value = true
  try {
    const { data } = await gitRemoteStatus(props.workspaceId)
    status.value = data && typeof data === 'object' ? data : null
  } catch (e) {
    status.value = { known: false, detail: errText(e, '状态查询失败') }
  } finally {
    statusLoading.value = false
  }
}

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    const { data } = await gitRemoteGet(props.workspaceId)
    cfg.value = data && typeof data === 'object' ? data : { configured: false }
  } catch (e) {
    loadError.value = errText(e, '远端配置加载失败')
  } finally {
    loading.value = false
  }
  await loadStatus()
}

function openForm() {
  form.value = { url: cfg.value?.url || '', auth_provider: cfg.value?.auth_provider || 'gitee' }
  formOpen.value = true
}

async function save() {
  const url = (form.value.url || '').trim()
  if (!url) {
    message.warning('请填写远端仓库地址')
    return
  }
  saving.value = true
  try {
    const { data } = await gitRemoteSave({
      workspace_id: props.workspaceId,
      url,
      auth_provider: form.value.auth_provider,
    })
    cfg.value = data
    formOpen.value = false
    message.success('远端已配置')
    await loadStatus()
  } catch (e) {
    message.error(errText(e, '保存远端失败'))
  } finally {
    saving.value = false
  }
}

function openCreate() {
  createForm.value = { provider: 'gitee', name: deriveRepoName(props.defaultRepoName), public: false }
  createOpen.value = true
}

async function doCreate() {
  const name = (createForm.value.name || '').trim()
  if (!name) {
    message.warning('请填写仓库名')
    return
  }
  creating.value = true
  try {
    const { data } = await gitRemoteCreate({
      workspace_id: props.workspaceId,
      provider: createForm.value.provider,
      name,
      private: !createForm.value.public,
    })
    cfg.value = data
    createOpen.value = false
    message.success('已创建并绑定远端仓库')
    await loadStatus()
  } catch (e) {
    message.error(errText(e, '创建仓库失败'))
  } finally {
    creating.value = false
  }
}

async function doPull() {
  pulling.value = true
  try {
    const { data } = await gitPull({ workspace_id: props.workspaceId })
    if (data?.ok) {
      if (data.pulled) {
        message.success(`已拉取 ${data.commits ?? 0} 个提交`)
        emit('pulled')
      } else {
        message.info('已是最新')
      }
      await loadStatus()
      return
    }
    message.error(pullFailText(data?.code, data?.detail, data))
  } catch (e) {
    message.error(errText(e, '拉取失败'))
  } finally {
    pulling.value = false
  }
}

async function doPush(confirm = false) {
  pushing.value = true
  try {
    const { data } = await gitPush({ workspace_id: props.workspaceId, confirm })
    if (data?.ok) {
      if (data.pushed) message.success('已推送到远端')
      else message.info('远端已是最新')
      await loadStatus()
      return
    }
    if (data?.code === 'needs_confirm') {
      Modal.confirm({
        title: '仍要推送吗？',
        content: scanConfirmText(data.blocked),
        okText: '仍要推送',
        okType: 'danger',
        cancelText: '取消',
        onOk: () => doPush(true),
      })
      return
    }
    message.error(pushFailText(data?.code, data?.detail))
  } catch (e) {
    message.error(errText(e, '推送失败'))
  } finally {
    pushing.value = false
  }
}

async function toggleAutoPush(val) {
  autoPushBusy.value = true
  try {
    const { data } = await gitRemoteSave({ workspace_id: props.workspaceId, auto_push: !!val })
    cfg.value = data
  } catch (e) {
    message.error(errText(e, '自动推设置保存失败'))
    await load()
  } finally {
    autoPushBusy.value = false
  }
}

function disconnect() {
  Modal.confirm({
    title: '断开远端',
    content: '只会删除平台的远端配置；不会删除远端仓库，也不改工作区的 git 仓库与历史。',
    okText: '断开',
    okType: 'danger',
    cancelText: '取消',
    onOk: async () => {
      try {
        await gitRemoteDelete(props.workspaceId)
        cfg.value = { configured: false }
        status.value = null
        message.success('已断开远端')
      } catch (e) {
        message.error(errText(e, '断开失败'))
      }
    },
  })
}

onMounted(load)
defineExpose({ load })
</script>

<template>
  <div class="zc-wb-remote" data-test="wb-remote">
    <div class="zc-wb-remote-head">
      <span class="zc-wb-remote-title">远端</span>
      <a-spin v-if="loading" size="small" />
    </div>
    <p v-if="loadError" class="zc-wb-remote-err">{{ loadError }} <a @click="load">重试</a></p>
    <template v-else-if="!cfg.configured">
      <p class="zc-wb-remote-hint">未配置远端：版本线只保存在本机，历史与回滚照常。</p>
      <div v-if="!readOnly" class="zc-wb-remote-actions">
        <a-button size="small" data-test="wb-remote-config-btn" @click="openForm">绑定已有仓库</a-button>
        <a-button size="small" data-test="wb-remote-create-btn" @click="openCreate">代建仓</a-button>
      </div>
    </template>
    <template v-else>
      <div class="zc-wb-remote-row">
        <span class="zc-wb-remote-url" :title="cfg.url" data-test="wb-remote-url">
          {{ compactUrl(cfg.url) }}
        </span>
        <a-tag>{{ providerLabel(cfg.provider) }}</a-tag>
        <a-tag v-if="authLabel(cfg)" data-test="wb-remote-auth-tag">{{ authLabel(cfg) }}</a-tag>
      </div>
      <div class="zc-wb-remote-status" data-test="wb-remote-status">
        <a-spin v-if="statusLoading" size="small" />
        <span v-else>{{ syncText }}</span>
      </div>
      <div class="zc-wb-remote-actions">
        <a-button size="small" type="primary" :loading="pushing" :disabled="readOnly"
                  data-test="wb-remote-push" @click="doPush(false)">推送</a-button>
        <a-button size="small" :loading="pulling" :disabled="readOnly"
                  data-test="wb-remote-pull" @click="doPull">拉取</a-button>
        <a-button size="small" :disabled="readOnly" data-test="wb-remote-edit" @click="openForm">
          修改
        </a-button>
        <a-button size="small" danger :disabled="readOnly" data-test="wb-remote-disconnect"
                  @click="disconnect">
          断开
        </a-button>
        <span class="zc-wb-remote-toggle">
          <a-switch :checked="!!cfg.auto_push" :loading="autoPushBusy" :disabled="readOnly"
                    data-test="wb-remote-autopush" @change="toggleAutoPush" />
          <span class="zc-wb-remote-toggle-label">每轮收口自动推（逐次确认）</span>
        </span>
      </div>
      <p v-if="readOnly" class="zc-wb-remote-hint">只读模式：看不到写动作。</p>
    </template>

    <div v-if="createOpen" class="zc-wb-remote-form" data-test="wb-remote-create-form">
      <div class="zc-wb-remote-field">
        <label class="zc-wb-remote-label">托管平台</label>
        <a-select v-model:value="createForm.provider" size="small" style="width: 140px"
                  data-test="wb-remote-create-provider">
          <a-select-option value="gitee">Gitee</a-select-option>
          <a-select-option value="github">GitHub</a-select-option>
          <a-select-option value="gitlab">GitLab</a-select-option>
        </a-select>
      </div>
      <div class="zc-wb-remote-field">
        <label class="zc-wb-remote-label">仓库名</label>
        <a-input v-model:value="createForm.name" size="small" data-test="wb-remote-create-name"
                 placeholder="my-app" />
      </div>
      <div class="zc-wb-remote-field">
        <a-checkbox v-model:checked="createForm.public" data-test="wb-remote-create-public">
          公开仓库（默认不勾 = 私有）
        </a-checkbox>
      </div>
      <p class="zc-wb-remote-hint">用当前账号在「设置 → Git 托管」里的对应令牌新建并绑定。</p>
      <div class="zc-wb-remote-form-actions">
        <a-button size="small" type="primary" :loading="creating" data-test="wb-remote-create-save"
                  @click="doCreate">创建并绑定</a-button>
        <a-button size="small" data-test="wb-remote-create-cancel"
                  @click="createOpen = false">取消</a-button>
      </div>
    </div>
    <div v-if="formOpen" class="zc-wb-remote-form" data-test="wb-remote-form">
      <div class="zc-wb-remote-field">
        <label class="zc-wb-remote-label">仓库地址（HTTPS）</label>
        <a-input v-model:value="form.url" size="small" data-test="wb-remote-url-input"
                 placeholder="https://gitee.com/<账号>/<仓库>.git" />
      </div>
      <div class="zc-wb-remote-field">
        <label class="zc-wb-remote-label">使用哪个平台的令牌</label>
        <a-radio-group v-model:value="form.auth_provider" size="small" data-test="wb-remote-auth">
          <a-radio value="gitee">Gitee 令牌</a-radio>
          <a-radio value="github">GitHub 令牌</a-radio>
        </a-radio-group>
        <p class="zc-wb-remote-hint">
          gitee.com / github.com 主机自动使用对应平台令牌；GitLab 主机按其已存实例地址自动识别；
          其它 HTTPS 主机需在这里二选一。令牌在「设置 → Git 托管」里配置。
        </p>
      </div>
      <div class="zc-wb-remote-form-actions">
        <a-button size="small" type="primary" :loading="saving" data-test="wb-remote-save"
                  @click="save">保存</a-button>
        <a-button size="small" data-test="wb-remote-cancel" @click="formOpen = false">取消</a-button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.zc-wb-remote { border: 1px solid var(--zc-border, #eee); border-radius: 8px; padding: 10px 12px; margin-bottom: 12px; }
.zc-wb-remote-head { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.zc-wb-remote-title { font-size: 13px; font-weight: 600; }
.zc-wb-remote-hint { color: var(--zc-text-3, #888); font-size: 12px; margin: 4px 0; }
.zc-wb-remote-err { color: #d4380d; font-size: 12px; margin: 4px 0; }
.zc-wb-remote-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 8px; }
.zc-wb-remote-status { font-size: 12px; color: var(--zc-text-2, #666); margin-bottom: 8px; min-height: 16px; }
.zc-wb-remote-url { font-size: 13px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 100%; }
.zc-wb-remote-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.zc-wb-remote-toggle { display: inline-flex; align-items: center; gap: 6px; margin-left: auto; }
.zc-wb-remote-toggle-label { font-size: 12px; color: var(--zc-text-2, #666); }
.zc-wb-remote-form { margin-top: 8px; padding-top: 8px; border-top: 1px dashed var(--zc-border, #eee); }
.zc-wb-remote-field { margin-bottom: 6px; }
.zc-wb-remote-label { display: block; font-size: 12px; color: var(--zc-text-2, #666); margin-bottom: 4px; }
.zc-wb-remote-form-actions { display: flex; gap: 8px; margin-top: 6px; }
</style>
