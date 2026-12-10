<script setup>
// 导入向导（票 002 / 规格 US-01~04）：上传 zip → 看探测出的服务清单草稿 → 确认。
//
// 组件只负责「收集与呈现」：探测与校验的判据都在后端（app/importer），前端的 validateDraft
// 只是为了把按钮按住、把话说给人看。创建动作在票 003 接入，这里 emit `confirmed` 交回父级。
import { computed, reactive, ref } from 'vue'
import { message } from 'ant-design-vue'
import { probeImport, probeImportConnections } from '../api'
import {
  DB_MODES, confirmCount, connectionPayload, connectionProblems, createPayload, draftRows,
  emptyConn, formatBytes, preflightLines, skippedGroups, validateDraft,
} from '../utils/importForm'

const props = defineProps({ open: { type: Boolean, default: false } })
const emit = defineEmits(['update:open', 'confirmed'])

const step = ref(0)
const busy = ref(false)
const draft = ref(null)
const probeId = ref('')
const form = ref({ name: '', slug: '', dbMode: '' })
// 外部直连的两个库（票 010-E）：口令与连接描述分开存，口令永不进清单载荷。
const conns = reactive({ dev: emptyConn(), prod: emptyConn() })
const passwords = reactive({ dev: '', prod: '' })
const checking = ref(false)
const report = ref(null)

const rows = computed(() => draftRows(draft.value))
const skipped = computed(() => skippedGroups(draft.value?.skipped || []))
const isExternal = computed(() => form.value.dbMode === 'external')
const connProblems = computed(() => (isExternal.value
  ? connectionProblems(conns, passwords) : []))
const problems = computed(() => [
  ...(draft.value ? validateDraft(draft.value, form.value) : []),
  ...(step.value === 1 ? connProblems.value : []),
])
const pending = computed(() => confirmCount(draft.value))
const skippedTotal = computed(() => skipped.value.artifact.length + skipped.value.secret.length
  + skipped.value.reserved.length)
const preflight = computed(() => preflightLines(report.value))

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
  form.value = { name: '', slug: '', dbMode: '' }
  Object.assign(conns, { dev: emptyConn(), prod: emptyConn() })
  Object.assign(passwords, { dev: '', prod: '' })
  report.value = null
}

function close() {
  emit('update:open', false)
  reset()
}

/**
 * 两侧各探一次（ADR-0084 决策 4）：平台进程在宿主命名空间，应用容器在另一个命名空间，
 * 同一个地址串在两边会给出相反的答案。只探一边就是交付「预检全绿、起栈后连不上」。
 * 预检失败**不拦提交**（用户可能明知内网限制要强行登记），但结果必须摊开显示。
 */
async function checkConnections() {
  if (connProblems.value.length) {
    message.error(connProblems.value[0])
    return
  }
  checking.value = true
  try {
    const { data } = await probeImportConnections(connectionPayload(conns, passwords))
    report.value = data
    if (!data.ok) message.warning(data.message || '预检未通过')
  } catch (e) {
    report.value = null
    message.error(e?.response?.data?.detail || '预检请求失败')
  } finally {
    checking.value = false
  }
}

function submit() {
  if (problems.value.length) return
  emit('confirmed', createPayload({
    probeId: probeId.value, name: form.value.name, slug: form.value.slug, draft: draft.value,
    dbMode: form.value.dbMode, conns, passwords,
  }))
}

defineExpose({
  step, draft, probeId, form, problems, pending, upload, onPick, submit, reset, close,
  conns, passwords, report, checking, preflight, isExternal, connProblems, checkConnections,
})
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
        <a-form-item label="数据库" required>
          <div class="zc-import-modes">
            <label v-for="m in DB_MODES" :key="m.value" :class="{ on: form.dbMode === m.value }">
              <input v-model="form.dbMode" type="radio" name="zc-import-dbmode" :value="m.value">
              <span>{{ m.label }}</span>
            </label>
          </div>
          <p v-if="form.dbMode === 'external'" class="zc-tip">
            平台不会新建数据库，也不会往你的库里写任何平台自己的表；
            迁移的执行记录记在平台侧。需要已经有 dev 与 prod 两个库，且不能是同一个。
          </p>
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
        包里发现 {{ draft.sql.length }} 个 .sql 文件（最大
        {{ formatBytes(Math.max(...draft.sql.map((s) => s.bytes))) }}），
        已列出供参考——平台不会自动执行它们。
      </p>
      <p v-else class="zc-import-sql">包里未发现 .sql 文件。</p>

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

      <div v-if="isExternal" class="zc-import-conns">
        <h4>外部数据库连接</h4>
        <div v-for="env in ['dev', 'prod']" :key="env" class="zc-import-conn">
          <span class="zc-import-conn-env">{{ env }}</span>
          <label>地址<input v-model="conns[env].host" placeholder="10.0.0.5"></label>
          <label>端口<input v-model="conns[env].port" placeholder="5432" size="6"></label>
          <label>库名<input v-model="conns[env].database" placeholder="orders"></label>
          <label>账号<input v-model="conns[env].user"></label>
          <label>口令<input v-model="passwords[env]" type="password"></label>
          <label>引擎
            <select v-model="conns[env].engine">
              <option v-for="e in ['postgres', 'mysql']" :key="e" :value="e">{{ e }}</option>
            </select>
          </label>
          <label class="wide">容器视角地址<input v-model="conns[env].container_host"></label>
        </div>
        <p class="zc-tip">
          「平台进程地址」给控制台的查询与预检用；「容器视角地址」给应用容器与迁移容器用
          ——同一个 <code>127.0.0.1</code> 在这两个位置指向的不是同一台机器。
          Linux 部署时 <code>host.docker.internal</code> 需要 compose 里额外声明
          <code>extra_hosts</code>，或直接填宿主在容器网里的地址。
        </p>
        <a-button :disabled="checking" @click="checkConnections">
          {{ checking ? '预检中…' : '测试两侧连通性' }}
        </a-button>
        <ul v-if="preflight.length" class="zc-import-preflight">
          <li v-for="(l, i) in preflight" :key="i" :class="[l.kind, l.ok ? 'ok' : 'bad']">
            <template v-if="l.kind === 'probe'">[{{ l.env }} · {{ l.label }}]</template>
            {{ l.text }}
          </li>
        </ul>
        <p v-if="connProblems.length" class="zc-import-conn-bad">
          {{ connProblems.join('；') }}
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
.zc-import-modes { display: flex; gap: 14px }
.zc-import-modes label { display: inline-flex; align-items: center; gap: 5px; cursor: pointer }
.zc-import-modes label.on { font-weight: 600 }
.zc-import-conns { margin: 14px 0; display: grid; gap: 8px }
.zc-import-conns h4 { margin: 0; font-size: 13px }
.zc-import-conn {
  display: grid; grid-template-columns: 46px repeat(4, minmax(0, 1fr)) minmax(0, 1.2fr);
  gap: 8px; align-items: end
}
.zc-import-conn-env { font-weight: 600; font-size: 13px }
.zc-import-conn label { display: grid; gap: 2px; font-size: 12px; color: var(--zc-text-2, #666) }
.zc-import-conn label.wide { grid-column: span 2 }
.zc-import-conn input, .zc-import-conn select {
  border: 1px solid var(--zc-border, #ddd); border-radius: 4px; padding: 4px 6px; font-size: 13px
}
.zc-import-preflight { margin: 6px 0; padding-left: 18px; font-size: 12px }
.zc-import-preflight .ok { color: var(--zc-success, #2e7d32) }
.zc-import-preflight .bad { color: var(--zc-danger, #c62828) }
.zc-import-preflight .fix { color: var(--zc-text-2, #666) }
.zc-import-conn-bad { color: #cf1322; font-size: 13px; margin: 4px 0 }
.zc-import-skip.secret { color: #cf1322 }
.zc-wizard-foot { display: flex; justify-content: flex-end; gap: 8px; margin-top: 16px }
.zc-tip { font-size: 12px; color: var(--zc-text-2, #888) }
</style>
