<script setup>
// 导入向导（票 002 / 规格 US-01~04）：上传 zip → 看探测出的服务清单草稿 → 确认。
//
// 组件只负责「收集与呈现」：探测与校验的判据都在后端（app/importer），前端的 validateDraft
// 只是为了把按钮按住、把话说给人看。创建动作在票 003 接入，这里 emit `confirmed` 交回父级。
import { computed, ref } from 'vue'
import { message } from 'ant-design-vue'
import { probeImport } from '../api'
import {
  confirmCount, createPayload, draftRows, formatBytes, skippedGroups, validateDraft,
} from '../utils/importForm'

const props = defineProps({ open: { type: Boolean, default: false } })
const emit = defineEmits(['update:open', 'confirmed'])

const step = ref(0)
const busy = ref(false)
const draft = ref(null)
const probeId = ref('')
const form = ref({ name: '', slug: '' })

const rows = computed(() => draftRows(draft.value))
const skipped = computed(() => skippedGroups(draft.value?.skipped || []))
const problems = computed(() => (draft.value ? validateDraft(draft.value, form.value) : []))
const pending = computed(() => confirmCount(draft.value))
const skippedTotal = computed(() => skipped.value.artifact.length + skipped.value.secret.length
  + skipped.value.reserved.length)

// a-upload 自带的 XHR 我们不想要：before-upload 返回 false 拦住它，自己走 probeImport。
function onPick(file) {
  upload(file)
  return false
}

async function upload(file) {
  busy.value = true
  try {
    const { data } = await probeImport(file)
    draft.value = data
    probeId.value = data.probe_id
    step.value = 1
  } catch (e) {
    message.error(e?.response?.data?.detail || '探测失败，请确认这是一个项目源码包')
  } finally {
    busy.value = false
  }
}

function reset() {
  step.value = 0
  draft.value = null
  probeId.value = ''
  form.value = { name: '', slug: '' }
}

function close() {
  emit('update:open', false)
  reset()
}

function submit() {
  if (problems.value.length) return
  emit('confirmed', createPayload({
    probeId: probeId.value, name: form.value.name, slug: form.value.slug, draft: draft.value,
  }))
}

defineExpose({ step, draft, probeId, form, problems, pending, upload, onPick, submit, reset, close })
</script>

<template>
  <a-modal :open="open" title="导入现有项目" :footer="null" width="720px"
           @update:open="close()">
    <a-steps :current="step" size="small"
             :items="[{ title: '上传项目包' }, { title: '确认服务清单' }]" />

    <div v-if="step === 0" class="zc-import-pick">
      <a-form layout="vertical">
        <a-form-item label="应用名称" required>
          <a-input v-model:value="form.name" placeholder="如：订单中心" />
        </a-form-item>
        <a-form-item label="应用标识" required help="小写字母开头，仅小写字母/数字，2-40 位">
          <a-input v-model:value="form.slug" placeholder="如：order" />
        </a-form-item>
      </a-form>
      <a-upload :before-upload="onPick" :show-upload-list="false" accept=".zip">
        <a-button type="primary" :loading="busy">选择 zip 并探测</a-button>
      </a-upload>
      <p class="zc-tip">
        构建产物（node_modules、target、dist 等）不会导入，平台会自己装依赖；
        凭据类文件（.env、私钥）也不会导入，请在清单的环境变量里重填。
      </p>
    </div>

    <div v-else class="zc-import-draft">
      <a-alert v-if="problems.length" type="error" show-icon
               :message="`清单还有 ${problems.length} 处问题`" :description="problems.join('；')" />
      <a-alert v-if="pending" type="warning" show-icon
               :message="`有 ${pending} 处探测结果需要确认`"
               description="端口与健康路径是按框架默认推断的，改成你项目里真实的那个。" />

      <table class="zc-import-table">
        <thead>
          <tr><th>服务</th><th>源码目录</th><th>对外</th><th>端口</th><th>预览方式</th><th>健康路径</th></tr>
        </thead>
        <tbody>
          <tr v-for="r in rows" :key="r.key" :class="{ on: r.entry }">
            <td>
              {{ r.name }}
              <span v-if="r.needsConfirm.length" class="zc-import-tag warn">
                待确认 {{ r.needsConfirm.length }}
              </span>
            </td>
            <td>{{ r.context }}</td>
            <td>{{ r.entry ? '入口' : '内部' }}</td>
            <td>{{ r.port }}</td>
            <td>{{ r.devMode === 'mount' ? '挂卷热更新' : '构建镜像' }}</td>
            <td>{{ r.health }}</td>
          </tr>
        </tbody>
      </table>

      <p v-if="draft.sql && draft.sql.length" class="zc-import-sql">
        发现 {{ draft.sql.length }} 个 .sql 文件（最大
        {{ formatBytes(Math.max(...draft.sql.map((s) => s.bytes))) }}），
        下一步选择作为初始化 SQL 导入。
      </p>
      <p v-else class="zc-import-sql">未发现 .sql 文件：将建空库，表结构由后续数据轨建立。</p>

      <div v-if="skippedTotal" class="zc-import-skipped">
        <p v-if="skipped.secret.length" class="zc-import-skip secret">
          未导入凭据 {{ skipped.secret.length }} 个：{{ skipped.secret.map((s) => s.path).join('、') }}
          —— 请在清单的环境变量里填真实值。
        </p>
        <p v-if="skipped.reserved.length" class="zc-import-skip">
          未导入平台保留名 {{ skipped.reserved.length }} 个：
          {{ skipped.reserved.map((s) => s.path).join('、') }}
        </p>
        <p v-if="skipped.artifact.length" class="zc-import-skip">
          跳过构建产物 {{ skipped.artifact.length }} 项。
        </p>
      </div>

      <div class="zc-wizard-foot">
        <a-button @click="step = 0">重新上传</a-button>
        <a-button type="primary" :disabled="problems.length > 0" @click="submit">确认清单</a-button>
      </div>
    </div>
  </a-modal>
</template>

<style scoped>
.zc-import-pick { margin-top: 20px }
.zc-import-draft { margin-top: 20px }
.zc-import-table { width: 100%; border-collapse: collapse; margin: 12px 0; font-size: 13px }
.zc-import-table th, .zc-import-table td {
  border-bottom: 1px solid var(--zc-border, #eee); padding: 6px 8px; text-align: left
}
.zc-import-table tr.on td { font-weight: 600 }
.zc-import-tag.warn { color: #d48806; font-size: 12px; margin-left: 6px }
.zc-import-sql, .zc-import-skipped { font-size: 13px; color: var(--zc-text-2, #666) }
.zc-import-skip.secret { color: #cf1322 }
.zc-wizard-foot { display: flex; justify-content: flex-end; gap: 8px; margin-top: 16px }
.zc-tip { font-size: 12px; color: var(--zc-text-2, #888) }
</style>
