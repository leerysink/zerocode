<script setup>
// 会话起始页：已选中会话但还没消息时占据中栏（替代原先一行「开始你的第一句话吧」）。
// 展示当前应用上下文与 4 张示例提问卡；点击只把提问写进 store.draftRequest 交给 ChatInput
// 填入并聚焦，不自动发送（避免误消耗）。被共享只读旁观时只给等待提示。
import { computed } from 'vue'
import {
  AppstoreAddOutlined, AppstoreOutlined, FormatPainterOutlined, FolderOutlined,
  ProfileOutlined, RocketOutlined,
} from '@ant-design/icons-vue'
import { useChatStore } from '../stores/chat'
import { appStatus } from '../utils/homeActivity'
import { cardStackTag } from '../utils/importForm'

const store = useChatStore()

const SUGGESTIONS = [
  {
    key: 'explore', title: '先熟悉一下', icon: ProfileOutlined, tone: 'primary',
    prompt: '帮我看看这个项目现在的结构和功能，用几句话讲清楚。',
  },
  {
    key: 'feature', title: '加个功能', icon: AppstoreAddOutlined, tone: 'success',
    prompt: '给这个应用的首页加一个概览区，展示关键数字和最近记录。',
  },
  {
    key: 'polish', title: '修修样式', icon: FormatPainterOutlined, tone: 'warning',
    prompt: '检查一下这个应用的页面样式和交互，把明显的问题修一修。',
  },
  {
    key: 'release', title: '准备发布', icon: RocketOutlined, tone: 'purple',
    prompt: '帮我做一次发布前体检，看看有没有会阻断发布的问题。',
  },
]

const app = computed(() => (store.apps || []).find((a) => a.workspace_id === store.currentWorkspaceId) || null)
const workspace = computed(() => (store.workspaces || []).find((w) => w.id === store.currentWorkspaceId) || null)
const appName = computed(() => app.value?.name || workspace.value?.name || '')
const badgeChar = computed(() => (appName.value ? [...appName.value][0] : ''))
const status = computed(() => (app.value ? appStatus(app.value) : null))
const stackTag = computed(() => (app.value ? cardStackTag(app.value) : ''))
const readOnly = computed(() => store.currentWorkspaceRole === 'collaborator')

function pick(item) {
  store.fillDraft(item.prompt)
}
</script>

<template>
  <div class="zc-start" data-test="session-start">
    <div class="zc-start-badge" aria-hidden="true">
      <template v-if="badgeChar">{{ badgeChar }}</template>
      <appstore-outlined v-else />
    </div>
    <h1 class="zc-start-title">{{ readOnly ? '等待所有者开始对话' : '开始你的第一句话吧' }}</h1>
    <p class="zc-start-sub">
      <template v-if="readOnly">你正在只读旁观这个会话，所有者发出第一句话后会显示在这里。</template>
      <template v-else-if="appName">在「<b>{{ appName }}</b>」里，描述你想做的改动，或让我先熟悉一下这个应用。</template>
      <template v-else>描述你想做的改动，或让我先熟悉一下这个应用。</template>
    </p>

    <div v-if="appName" class="zc-start-chips" data-test="start-context">
      <span class="zc-start-chip"><folder-outlined />{{ appName }}</span>
      <span v-if="stackTag" class="zc-start-chip">{{ stackTag }}</span>
      <span v-if="status" class="zc-start-chip zc-start-status" :class="`is-${status.tone}`">
        <i />{{ status.text }}
      </span>
    </div>

    <template v-if="!readOnly">
      <section class="zc-start-suggest" aria-label="示例提问">
        <div class="zc-start-suggest-head">
          <span class="zc-start-suggest-title">试试这样问</span>
          <span class="zc-start-suggest-tip">点击填入输入框，可继续修改</span>
        </div>
        <div class="zc-start-cards">
          <button
            v-for="(s, i) in SUGGESTIONS" :key="s.key" type="button"
            class="zc-panel zc-start-card" :data-test="`start-suggest-${i}`"
            :title="`点击填入输入框：${s.prompt}`" @click="pick(s)"
          >
            <span class="zc-start-card-icon" :class="`is-${s.tone}`"><component :is="s.icon" /></span>
            <span class="zc-start-card-body">
              <span class="zc-start-card-title">{{ s.title }}</span>
              <span class="zc-start-card-prompt">{{ s.prompt }}</span>
            </span>
          </button>
        </div>
      </section>
      <p class="zc-start-tips">
        输入 <kbd>@</kbd> 引用工作区文件
        <span class="zc-start-dot">·</span>支持粘贴图片或上传文档
        <span class="zc-start-dot">·</span>Enter 发送，Shift+Enter 换行
      </p>
    </template>
  </div>
</template>

<style scoped>
.zc-start {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-height: calc(100% - 8px);
  max-width: 720px;
  margin: 0 auto;
  padding: 24px 0 16px;
  box-sizing: border-box;
  text-align: center;
  background: radial-gradient(460px 190px at 50% 16%, rgba(var(--zc-primary-rgb), 0.07), transparent 72%);
}

.zc-start-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 52px;
  height: 52px;
  border-radius: 14px;
  border: 1px solid rgba(var(--zc-primary-rgb), 0.2);
  background: linear-gradient(135deg, rgba(var(--zc-primary-rgb), 0.2), rgba(var(--zc-success-rgb), 0.16));
  color: var(--zc-text);
  font-size: 22px;
  font-weight: 600;
  line-height: 1;
  box-shadow: 0 6px 16px rgba(var(--zc-shadow-rgb), 0.08);
}
.zc-start-badge .anticon { font-size: 22px; }

.zc-start-title {
  margin: var(--zc-space-4) 0 0;
  font-size: 24px;
  font-weight: 600;
  letter-spacing: 1px;
  color: var(--zc-text);
}
.zc-start-sub {
  margin: var(--zc-space-2) 0 0;
  max-width: 520px;
  font-size: var(--zc-font-md);
  line-height: 1.7;
  color: var(--zc-text-sub);
}
.zc-start-sub b {
  font-weight: 500;
  color: var(--zc-text);
}

.zc-start-chips {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: var(--zc-space-2);
  margin-top: var(--zc-space-4);
}
.zc-start-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 26px;
  padding: 0 var(--zc-space-3);
  box-sizing: border-box;
  border: 1px solid var(--zc-border);
  border-radius: var(--zc-radius-pill);
  background: var(--zc-bg-card-soft);
  font-size: var(--zc-font-xs);
  color: var(--zc-text-sub);
  white-space: nowrap;
}
.zc-start-status i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--zc-neutral);
}
.zc-start-status.is-success i { background: var(--zc-success); }
.zc-start-status.is-primary i { background: var(--zc-primary); }

.zc-start-suggest {
  width: 100%;
  margin-top: var(--zc-space-5);
  text-align: left;
}
.zc-start-suggest-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--zc-space-2);
  margin-bottom: var(--zc-space-2);
  padding: 0 var(--zc-space-1);
}
.zc-start-suggest-title {
  font-size: var(--zc-font-sm);
  font-weight: 600;
  letter-spacing: 0.5px;
  color: var(--zc-text);
}
.zc-start-suggest-tip {
  font-size: var(--zc-font-xs);
  color: var(--zc-text-sub);
}
.zc-start-cards {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--zc-space-3);
}
@media (max-width: 700px) {
  .zc-start-cards { grid-template-columns: 1fr; }
}
.zc-start-card {
  display: flex;
  align-items: flex-start;
  gap: var(--zc-space-2);
  padding: var(--zc-space-3);
  font: inherit;
  text-align: left;
  color: inherit;
  cursor: pointer;
  transition: border-color 0.15s ease, transform 0.15s ease, box-shadow 0.15s ease;
}
.zc-start-card:hover {
  border-color: rgba(var(--zc-primary-rgb), 0.5);
  transform: translateY(-1px);
  box-shadow: 0 4px 12px rgba(var(--zc-shadow-rgb), 0.08);
}
.zc-start-card:active { transform: translateY(0); }
.zc-start-card:focus-visible {
  outline: 2px solid var(--zc-primary);
  outline-offset: 1px;
}
.zc-start-card-icon {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: 8px;
  font-size: 15px;
}
.zc-start-card-icon.is-primary { color: var(--zc-primary); background: var(--zc-bg-info); }
.zc-start-card-icon.is-success { color: var(--zc-success); background: var(--zc-success-bg); }
.zc-start-card-icon.is-warning { color: var(--zc-warning); background: var(--zc-warning-bg); }
.zc-start-card-icon.is-purple { color: var(--zc-purple); background: var(--zc-bg-cover); }
.zc-start-card-body {
  display: flex;
  flex-direction: column;
  gap: var(--zc-space-1);
  min-width: 0;
}
.zc-start-card-title {
  font-size: var(--zc-font-sm);
  font-weight: 600;
  color: var(--zc-text);
}
.zc-start-card-prompt {
  font-size: var(--zc-font-xs);
  line-height: 1.65;
  color: var(--zc-text-sub);
}

.zc-start-tips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 6px;
  margin: var(--zc-space-5) 0 0;
  font-size: var(--zc-font-xs);
  color: var(--zc-text-sub);
}
.zc-start-tips kbd {
  display: inline-block;
  padding: 0 5px;
  border: 1px solid var(--zc-border);
  border-radius: 4px;
  background: var(--zc-bg-inset);
  font-family: inherit;
  font-size: 11px;
  line-height: 18px;
  color: var(--zc-text);
}
.zc-start-dot { opacity: 0.55; }
</style>
