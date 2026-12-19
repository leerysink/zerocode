<script setup>
// 应用页「外部组件」区（票 005 / ADR-0090）：声明使用者已有的中间件连接
// （RabbitMQ / Kafka / Elasticsearch / MongoDB）。自持 <a-modal>（与 MobileModal 同形）。
// 口令只写不读：读面只报「已登记 / 未登记」；保存时空口令 = 不改既有口令。
import { ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { getAppComponents, probeImportComponents, putAppComponents } from '../api'
import {
  COMP_ENGINES, compDrafts, compPayload, compProblems, compReportLines, emptyComp,
  emptyCompConn, engineOf, isBuiltinEngine,
} from '../utils/importForm'

const props = defineProps({
  app: { type: Object, required: true },
  open: { type: Boolean, default: false },
})
const emit = defineEmits(['update:open', 'saved'])

const ENVS = ['dev', 'prod']
const loading = ref(false)
const saving = ref(false)
const probing = ref(false)
const items = ref([])
const warnings = ref([])
const problems = ref([])
const report = ref({})

function close() { emit('update:open', false) }

async function load() {
  loading.value = true
  problems.value = []
  report.value = {}
  try {
    const { data } = await getAppComponents(props.app.id)
    items.value = compDrafts(data.comps, data.credentials)
    warnings.value = data.warnings || []
  } catch (e) {
    message.error(e?.response?.data?.detail || '读取外部组件失败')
  } finally {
    loading.value = false
  }
}

watch(() => props.open, (isOpen) => { if (isOpen) load() }, { immediate: true })

function addItem() {
  items.value = [...items.value, emptyComp()]
}

function removeItem(idx) {
  items.value = items.value.filter((_, i) => i !== idx)
}

function changeEngine(item, engine) {
  item.engine = engine
  // 隔离单位字段跟着引擎走：换引擎时两侧连接按新引擎重置（端口取该引擎默认端口）
  item.dev = emptyCompConn(engine)
  item.prod = emptyCompConn(engine)
}

// 自定义引擎没有平台内置的默认端口：这里填一次，预填两侧（仅表单便利，不落盘）
function prefillCompPorts(item, v) {
  item.defaultPort = v
  const s = String(v).trim()
  if (/^\d+$/.test(s)) {
    item.dev.port = s
    item.prod.port = s
  }
}

function reportOf(name) {
  const key = String(name || '').trim()
  if (!key) return []
  return compReportLines(report.value?.[key])
}

async function save() {
  const bad = compProblems(items.value)
  if (bad.length) { problems.value = bad; return }
  saving.value = true
  problems.value = []
  try {
    const { data } = await putAppComponents(props.app.id, compPayload(items.value))
    items.value = compDrafts(data.comps, data.credentials)
    warnings.value = data.warnings || []
    report.value = {}
    message.success('外部组件已保存')
    emit('saved', data)
  } catch (e) {
    const detail = e?.response?.data?.detail
    problems.value = [detail || '保存失败']
    message.error(detail || '保存失败')
  } finally {
    saving.value = false
  }
}

async function probe() {
  const bad = compProblems(items.value)
  if (bad.length) { problems.value = bad; return }
  probing.value = true
  problems.value = []
  try {
    const { data } = await probeImportComponents(compPayload(items.value))
    report.value = data || {}
  } catch (e) {
    const detail = e?.response?.data?.detail
    problems.value = [detail || '预检失败']
  } finally {
    probing.value = false
  }
}
</script>

<template>
  <a-modal :open="open" :width="880" :centered="true" :footer="null" destroy-on-close
           :title="`外部组件 · ${app?.name || ''}`" @cancel="close">
    <div class="zc-comp-panel">
      <p class="zc-comp-tip">
        连接你已有的外部中间件（内置：RabbitMQ / Kafka / Elasticsearch / MongoDB；其它引擎选
        「自定义」并填引擎标识，如 ollama）。平台不起这些容器、不建它们的库；口令只写不读，
        保存在平台凭据库。内置引擎由平台按 Spring 标准键注入环境变量；自定义引擎不自动注入，
        用 ${ZC_&lt;组件名&gt;_HOST/PORT/USER/PASSWORD} 在服务清单环境变量里接线。
      </p>
      <div v-if="loading" class="zc-comp-loading">读取中…</div>
      <template v-else>
        <div v-for="(item, idx) in items" :key="idx" class="zc-comp-card">
          <div class="zc-comp-head">
            <input class="zc-comp-name" :value="item.name" placeholder="组件名（如 mq）"
                   data-test="comp-name" @input="item.name = $event.target.value" />
            <select class="zc-comp-engine" :value="isBuiltinEngine(item.engine) ? item.engine : 'custom'"
                    data-test="comp-engine"
                    @change="changeEngine(item, $event.target.value)">
              <option v-for="e in COMP_ENGINES" :key="e.value" :value="e.value">{{ e.label }}</option>
            </select>
            <input v-if="!isBuiltinEngine(item.engine)" class="zc-comp-engine-id"
                   :value="item.engine === 'custom' ? '' : item.engine"
                   placeholder="引擎标识（如 ollama）" data-test="comp-engine-id"
                   @input="item.engine = $event.target.value" />
            <input v-if="!isBuiltinEngine(item.engine)" class="zc-comp-default-port"
                   :value="item.defaultPort || ''" placeholder="默认端口（预填两侧）"
                   data-test="comp-default-port"
                   @input="prefillCompPorts(item, $event.target.value)" />
            <button type="button" class="zc-comp-remove" data-test="comp-remove"
                    @click="removeItem(idx)">删除</button>
          </div>
          <div v-for="env in ENVS" :key="env" class="zc-comp-side">
            <span class="zc-comp-env">{{ env }}</span>
            <label>地址
              <input :value="item[env].host" placeholder="10.0.0.5" :data-test="`host-${env}`"
                     @input="item[env].host = $event.target.value" />
            </label>
            <label>端口
              <input :value="item[env].port" :data-test="`port-${env}`"
                     @input="item[env].port = $event.target.value" />
            </label>
            <label>账号
              <input :value="item[env].user" :data-test="`user-${env}`"
                     @input="item[env].user = $event.target.value" />
            </label>
            <label v-if="engineOf(item.engine).isoKey">{{ engineOf(item.engine).isoLabel }}
              <input :value="item[env][engineOf(item.engine).isoKey]"
                     :data-test="`iso-${env}`"
                     @input="item[env][engineOf(item.engine).isoKey] = $event.target.value" />
            </label>
            <label>容器视角地址
              <input :value="item[env].container_host"
                     @input="item[env].container_host = $event.target.value" />
            </label>
            <label>口令
              <input type="password" :value="item.passwords[env]" placeholder="留空=不改"
                     :data-test="`pw-${env}`"
                     @input="item.passwords[env] = $event.target.value" />
            </label>
            <span class="zc-comp-cred" :data-test="`cred-${env}`">
              {{ item.hasPassword?.[env] ? '口令已登记' : '口令未登记' }}
            </span>
          </div>
          <div v-if="reportOf(item.name).length" class="zc-comp-report">
            <div v-for="(r, i) in reportOf(item.name)" :key="i"
                 :class="['zc-comp-line', r.ok ? 'is-ok' : 'is-bad']">{{ r.text }}</div>
          </div>
        </div>

        <button type="button" class="zc-comp-add" data-test="comp-add"
                @click="addItem">＋ 添加组件</button>

        <ul v-if="problems.length" class="zc-comp-problems" data-test="comp-problems">
          <li v-for="(p, i) in problems" :key="i">{{ p }}</li>
        </ul>
        <ul v-if="warnings.length" class="zc-comp-warnings" data-test="comp-warnings">
          <li v-for="(w, i) in warnings" :key="i">{{ w }}</li>
        </ul>

        <div class="zc-comp-actions">
          <button type="button" class="zc-comp-probe" :disabled="probing"
                  data-test="comp-probe" @click="probe">
            {{ probing ? '预检中…' : '预检' }}
          </button>
          <button type="button" class="zc-comp-save" :disabled="saving"
                  data-test="comp-save" @click="save">
            {{ saving ? '保存中…' : '保存' }}
          </button>
        </div>
      </template>
    </div>
  </a-modal>
</template>

<style scoped>
.zc-comp-panel { display: flex; flex-direction: column; gap: 12px; }
.zc-comp-tip { margin: 0; color: var(--zc-muted, #666); font-size: 13px; line-height: 1.6; }
.zc-comp-card { border: 1px solid var(--zc-border, #e8e8e8); border-radius: 8px; padding: 10px 12px; }
.zc-comp-head { display: flex; gap: 8px; align-items: center; margin-bottom: 8px; }
.zc-comp-name { flex: 1; }
.zc-comp-engine-id { width: 170px; }
.zc-comp-default-port { width: 140px; }
.zc-comp-side { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 6px; }
.zc-comp-side label { display: inline-flex; gap: 4px; align-items: center; font-size: 12px; }
.zc-comp-env { font-weight: 600; font-size: 12px; min-width: 34px; }
.zc-comp-cred { font-size: 12px; color: var(--zc-muted, #666); }
.zc-comp-report { display: flex; flex-direction: column; gap: 2px; margin-top: 4px; }
.zc-comp-line { font-size: 12px; }
.zc-comp-line.is-ok { color: var(--zc-success, #389e0d); }
.zc-comp-line.is-bad { color: var(--zc-danger, #cf1322); }
.zc-comp-problems, .zc-comp-warnings { margin: 0; padding-left: 18px; font-size: 12px; }
.zc-comp-problems { color: var(--zc-danger, #cf1322); }
.zc-comp-warnings { color: var(--zc-warning, #d48806); }
.zc-comp-actions { display: flex; gap: 8px; justify-content: flex-end; }
</style>
