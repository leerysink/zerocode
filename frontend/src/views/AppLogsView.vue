<script setup>
// 应用运行日志整页（新标签打开 /apps/:id/logs）。
// 为什么是整页不是抽屉：日志要长时间盯着看、滚动和复制，压在聊天页/应用页上两边都只剩半宽；
// 独立地址还能收藏、能与应用页并排开在第二个屏幕。环境分段由面板自己从服务端读（共享者只给 dev）。
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { getApp } from '../api'
import DeployLogPanel from '../components/DeployLogPanel.vue'

const route = useRoute()
const appId = computed(() => String(route.params.id ?? ''))

// 入口只在 prod 段失败直达时带 ?env=prod；其余（含手改的脏值）落 dev 段
const initialEnv = computed(() => {
  const raw = Array.isArray(route.query.env) ? route.query.env[0] : route.query.env
  return raw === 'prod' ? 'prod' : 'dev'
})

const appName = ref('')
onMounted(async () => {
  try {
    const { data } = await getApp(appId.value)
    appName.value = data?.name || ''
  } catch {
    // 名字只影响标题：日志接口自身有权限闸门，不为标题把整页判死
  }
})

const heading = computed(() => (appName.value
  ? `运行日志 · ${appName.value}`
  : `运行日志 · 应用 ${appId.value}`))
</script>

<template>
  <div class="zc-logs-view">
    <div class="zc-logs-head">
      <h2 :title="heading">{{ heading }}</h2>
    </div>
    <div class="zc-logs-body">
      <DeployLogPanel :app-id="appId" :app-name="appName" :active="true" :env="initialEnv" />
    </div>
  </div>
</template>

<style scoped>
.zc-logs-view {
  box-sizing: border-box;
  height: calc(100vh - 40px);
  display: flex;
  flex-direction: column;
  padding: 0 16px 16px;
  overflow: hidden;
}
.zc-logs-head {
  flex: 0 0 auto;
  display: flex;
  align-items: baseline;
  gap: 12px;
  padding: 12px 0;
  border-bottom: 1px solid var(--zc-border);
}
.zc-logs-head h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  min-width: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.zc-logs-body {
  flex: 1;
  min-height: 0;
  padding-top: 12px;
}
.zc-logs-body :deep(.zc-dlog) {
  height: 100%;
}
.zc-logs-body :deep(.zc-dlog-body) {
  max-height: none;
}
</style>
