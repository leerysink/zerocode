<script setup>
// 创作首页：未选会话时占据中栏（替代原先两行文字的空态）。
// 数据全部来自 chat store（SideBar.loadAll 已写入 apps 与 sessionsByWs），不新增请求；
// 年度热力图 / 最近会话 / 应用状态的投影逻辑在 utils/homeActivity.js（纯函数，独立测试）。
import { computed, ref } from 'vue'
import { useChatStore } from '../stores/chat'
import { relativeTime } from '../utils/time'
import {
  appStatus, buildYearHeatmap, recentSessionsWithApp, HEAT_CELL, HEAT_GAP,
} from '../utils/homeActivity'

const store = useChatStore()
const year = new Date().getFullYear()
const tab = ref('sessions')

const apps = computed(() => store.apps || [])
const sessionStamps = computed(() => apps.value.flatMap((a) =>
  (store.sessionsByWs?.[a.workspace_id] || []).map((s) => s.created_at)))
const sessionsHeat = computed(() => buildYearHeatmap(sessionStamps.value, year))
const appsHeat = computed(() => buildYearHeatmap(apps.value.map((a) => a.created_at), year))
const activeHeat = computed(() => (tab.value === 'apps' ? appsHeat.value : sessionsHeat.value))
const unit = computed(() => (tab.value === 'apps' ? '应用' : '会话'))
const publishedCount = computed(() => apps.value.filter((a) => a.current_version).length)

const summary = computed(() => {
  if (tab.value === 'apps') {
    return `今年创建 ${appsHeat.value.total} 个应用 · 累计已发布 ${publishedCount.value} 个`
  }
  return `今年共 ${sessionsHeat.value.total} 个会话`
})

const hint = computed(() => {
  if (tab.value === 'apps') {
    return appsHeat.value.total
      ? '每格代表一天，颜色越深表示当天创建的应用越多'
      : '今年还没有创建应用，去「应用」页创建第一个吧'
  }
  return sessionsHeat.value.total
    ? '每格代表一天，颜色越深表示当天新建的会话越多'
    : '今年还没有会话，在左侧点击「＋ 新会话」开始创作'
})

const heatLabel = computed(() => `${year} 年${unit.value}热力图，共 ${activeHeat.value.total} 个${unit.value}`)
const gridStyle = computed(() => ({
  gridTemplateColumns: `repeat(${activeHeat.value.weeks}, ${HEAT_CELL}px)`,
  gridTemplateRows: `repeat(7, ${HEAT_CELL}px)`,
  columnGap: `${HEAT_GAP}px`,
  rowGap: `${HEAT_GAP}px`,
  '--zc-heat-cell': `${HEAT_CELL}px`,
}))
const wrapStyle = computed(() => ({
  width: `${activeHeat.value.weeks * (HEAT_CELL + HEAT_GAP) - HEAT_GAP}px`,
}))
const monthStyle = (m) => ({ left: `${m.col * (HEAT_CELL + HEAT_GAP)}px` })
const cellTitle = (c) => `${c.date} · ${c.count} 个${unit.value}`

const recent = computed(() => recentSessionsWithApp(apps.value, store.sessionsByWs, 5))
const recentApps = computed(() => {
  const at = (a) => {
    const t = new Date(a.updated_at || a.created_at || 0).getTime()
    return Number.isFinite(t) ? t : 0
  }
  return [...apps.value]
    .sort((a, b) => (at(b) - at(a)) || ((b.id || 0) - (a.id || 0)))
    .slice(0, 4)
    .map((a) => ({ ...a, status: appStatus(a) }))
})

function openSession(s) {
  store.openSession(s.id, s.workspace_id)
}
</script>

<template>
  <div class="zc-home" data-test="chat-home">
    <header class="zc-home-hero">
      <div class="zc-home-art" aria-hidden="true">
        <svg viewBox="0 0 160 112" fill="none" xmlns="http://www.w3.org/2000/svg">
          <ellipse class="zc-home-art-shadow" cx="80" cy="100" rx="46" ry="6" />
          <g class="zc-home-tile zc-home-tile-a">
            <rect x="30" y="24" width="42" height="42" rx="12" transform="rotate(-12 51 45)" fill="var(--zc-primary)" />
          </g>
          <g class="zc-home-tile zc-home-tile-b">
            <rect x="90" y="28" width="36" height="36" rx="10" transform="rotate(12 108 46)" fill="var(--zc-success)" />
          </g>
          <g class="zc-home-tile zc-home-tile-c">
            <rect x="54" y="46" width="50" height="50" rx="14" transform="rotate(-3 79 71)" fill="var(--zc-warning-bright)" />
            <path d="M79 58l3.2 7.2 7.8 1-5.8 5.4 1.6 7.6-6.8-3.9-6.8 3.9 1.6-7.6-5.8-5.4 7.8-1z" fill="#fff" fill-opacity=".9" />
          </g>
          <path class="zc-home-spark zc-home-spark-1" d="M124 12l1.8 4.2L130 18l-4.2 1.8L124 24l-1.8-4.2L118 18l4.2-1.8z" fill="var(--zc-primary)" />
          <path class="zc-home-spark zc-home-spark-2" d="M22 68l1.4 3.2 3.2 1.4-3.2 1.4L22 77.2l-1.4-3.2L17.4 72.6l3.2-1.4z" fill="var(--zc-warning)" />
          <path class="zc-home-spark zc-home-spark-3" d="M140 62l1.2 2.8 2.8 1.2-2.8 1.2-1.2 2.8-1.2-2.8-2.8-1.2 2.8-1.2z" fill="var(--zc-success)" />
        </svg>
      </div>
      <h1 class="zc-home-title">把想法变成应用</h1>
      <p class="zc-home-sub">在 <b>zerocode</b>，用一句话描述你的应用</p>
    </header>

    <section class="zc-panel zc-home-card" data-test="home-activity">
      <div class="zc-home-card-head">
        <div class="zc-home-tabs" role="tablist" aria-label="创作记录">
          <button
            type="button" role="tab" class="zc-home-tab" :class="{ 'is-on': tab === 'sessions' }"
            :aria-selected="tab === 'sessions'" data-test="home-tab-sessions"
            @click="tab = 'sessions'"
          >会话</button>
          <button
            type="button" role="tab" class="zc-home-tab" :class="{ 'is-on': tab === 'apps' }"
            :aria-selected="tab === 'apps'" data-test="home-tab-apps"
            @click="tab = 'apps'"
          >应用</button>
        </div>
        <span class="zc-home-summary" data-test="home-summary">{{ summary }}</span>
      </div>

      <div class="zc-home-heat-scroll">
        <div class="zc-home-heat-wrap" :style="wrapStyle">
          <div class="zc-home-heat" :style="gridStyle" role="img" :aria-label="heatLabel">
            <i
              v-for="c in activeHeat.cells" :key="c.key" class="zc-home-cell"
              :class="c.inYear ? `is-l${c.level}` : 'is-out'"
              :title="c.inYear ? cellTitle(c) : ''"
            />
          </div>
          <div class="zc-home-months" aria-hidden="true">
            <span v-for="m in activeHeat.monthLabels" :key="m.label" class="zc-home-month"
                  :style="monthStyle(m)">{{ m.label }}</span>
          </div>
        </div>
      </div>

      <div class="zc-home-card-foot">
        <span class="zc-home-hint" data-test="home-hint">{{ hint }}</span>
        <span class="zc-home-legend" aria-hidden="true">
          少
          <i v-for="l in 5" :key="l" class="zc-home-cell" :class="`is-l${l - 1}`" />
          多
        </span>
      </div>
    </section>

    <div v-if="apps.length" class="zc-home-grid">
      <section class="zc-panel zc-home-list" data-test="home-recent">
        <header class="zc-home-list-head">
          <h2>最近会话</h2>
        </header>
        <div v-if="recent.length" class="zc-home-sessions">
          <button
            v-for="s in recent" :key="s.id" type="button" class="zc-home-session"
            :title="`${s.app_name} · ${s.title}`" @click="openSession(s)"
          >
            <span class="zc-home-session-app">{{ s.app_name }}</span>
            <span class="zc-home-session-title">{{ s.title }}</span>
            <span class="zc-home-session-time">{{ relativeTime(s.updated_at) }}</span>
          </button>
        </div>
        <p v-else class="zc-home-list-empty">
          还没有会话，在左侧点击「＋ 新会话」，用一句话描述你想做的应用。
        </p>
      </section>

      <section class="zc-panel zc-home-list" data-test="home-apps">
        <header class="zc-home-list-head">
          <h2>我的应用</h2>
          <router-link class="zc-home-more" to="/apps">管理应用 →</router-link>
        </header>
        <div class="zc-home-apps">
          <router-link
            v-for="a in recentApps" :key="a.id" class="zc-home-app" to="/apps"
            :title="`前往应用页管理「${a.name}」`"
          >
            <span class="zc-home-app-name">{{ a.name }}</span>
            <span class="zc-home-app-status" :class="`is-${a.status.tone}`">
              <i />{{ a.status.text }}
            </span>
          </router-link>
        </div>
      </section>
    </div>

    <section v-else class="zc-panel zc-home-start" data-test="home-no-apps">
      <p>还没有应用。先去「应用」页创建第一个应用，再回来开始你的第一段对话。</p>
      <router-link class="zc-home-start-btn" to="/apps">去新建应用 →</router-link>
    </section>
  </div>
</template>

<style scoped>
.zc-home {
  max-width: 880px;
  margin: 0 auto;
  padding: 28px 8px 24px;
  box-sizing: border-box;
}

/* Hero：插画 + 标题 + 副标题，背后一层极淡的主色光晕 */
.zc-home-hero {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  padding: var(--zc-space-2) 0 var(--zc-space-5);
  background: radial-gradient(420px 180px at 50% 22%, rgba(var(--zc-primary-rgb), 0.08), transparent 72%);
}
.zc-home-art {
  width: 160px;
  height: 112px;
}
.zc-home-art svg {
  display: block;
  width: 100%;
  height: 100%;
  overflow: visible;
  filter: drop-shadow(0 8px 16px rgba(var(--zc-shadow-rgb), 0.12));
}
.zc-home-art-shadow { fill: rgba(var(--zc-primary-rgb), 0.12); }
.zc-home-tile {
  transform-box: fill-box;
  transform-origin: center;
  animation: zc-home-float 6s ease-in-out infinite;
}
.zc-home-tile-b { animation-duration: 7s; animation-delay: -1.5s; }
.zc-home-tile-c { animation-duration: 8s; animation-delay: -3s; }
.zc-home-spark { opacity: 0.55; animation: zc-home-twinkle 4s ease-in-out infinite; }
.zc-home-spark-2 { animation-delay: -1.2s; }
.zc-home-spark-3 { animation-delay: -2.4s; }
@keyframes zc-home-float {
  0%, 100% { transform: translateY(0); }
  50% { transform: translateY(-4px); }
}
@keyframes zc-home-twinkle {
  0%, 100% { opacity: 0.35; }
  50% { opacity: 0.75; }
}
@media (prefers-reduced-motion: reduce) {
  .zc-home-tile, .zc-home-spark { animation: none; }
}
.zc-home-title {
  margin: var(--zc-space-3) 0 0;
  font-size: 28px;
  font-weight: 600;
  letter-spacing: 2px;
  color: var(--zc-text);
}
.zc-home-sub {
  margin: var(--zc-space-2) 0 0;
  font-size: var(--zc-font-md);
  color: var(--zc-text-sub);
}
.zc-home-sub b {
  font-weight: 500;
  color: var(--zc-text);
}

/* 活动热力图卡片 */
.zc-home-card {
  padding: var(--zc-space-5);
  margin-bottom: var(--zc-space-5);
}
.zc-home-card-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--zc-space-3);
  flex-wrap: wrap;
  margin-bottom: var(--zc-space-4);
}
.zc-home-tabs {
  display: flex;
  gap: var(--zc-space-5);
}
.zc-home-tab {
  position: relative;
  padding: 0 0 var(--zc-space-1);
  border: 0;
  background: none;
  cursor: pointer;
  font: inherit;
  font-size: var(--zc-font-md);
  font-weight: 500;
  color: var(--zc-text-sub);
}
.zc-home-tab:hover { color: var(--zc-text); }
.zc-home-tab.is-on {
  color: var(--zc-text);
  font-weight: 600;
}
.zc-home-tab.is-on::after {
  content: '';
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  height: 2px;
  border-radius: 1px;
  background: var(--zc-primary);
}
.zc-home-tab:focus-visible {
  outline: 2px solid var(--zc-primary);
  outline-offset: 2px;
  border-radius: 2px;
}
.zc-home-summary {
  font-size: var(--zc-font-sm);
  color: var(--zc-text-sub);
}
.zc-home-heat-scroll {
  overflow-x: auto;
  padding-bottom: 2px;
}
.zc-home-heat {
  display: grid;
  grid-auto-flow: column;
}
.zc-home-cell {
  display: block;
  width: var(--zc-heat-cell, 11px);
  height: var(--zc-heat-cell, 11px);
  border-radius: 3px;
  background: rgba(var(--zc-primary-rgb), 0.1);
}
.zc-home-cell.is-l1 { background: rgba(var(--zc-success-rgb), 0.28); }
.zc-home-cell.is-l2 { background: rgba(var(--zc-success-rgb), 0.48); }
.zc-home-cell.is-l3 { background: rgba(var(--zc-success-rgb), 0.7); }
.zc-home-cell.is-l4 { background: rgba(var(--zc-success-rgb), 0.92); }
.zc-home-cell.is-out { visibility: hidden; }
.zc-home-heat .zc-home-cell:hover {
  box-shadow: 0 0 0 1px rgba(var(--zc-text-rgb), 0.45);
}
.zc-home-months {
  position: relative;
  height: 18px;
  margin-top: var(--zc-space-2);
}
.zc-home-month {
  position: absolute;
  top: 0;
  font-size: var(--zc-font-xs);
  line-height: 1;
  color: var(--zc-text-sub);
  white-space: nowrap;
}
.zc-home-card-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zc-space-3);
  flex-wrap: wrap;
  margin-top: var(--zc-space-4);
}
.zc-home-hint {
  font-size: var(--zc-font-xs);
  color: var(--zc-text-sub);
}
.zc-home-legend {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-size: var(--zc-font-xs);
  color: var(--zc-text-sub);
}
.zc-home-legend .zc-home-cell {
  --zc-heat-cell: 9px;
  border-radius: 2px;
}

/* 最近会话 + 我的应用 */
.zc-home-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.25fr) minmax(0, 1fr);
  gap: var(--zc-space-4);
}
@media (max-width: 720px) {
  .zc-home-grid { grid-template-columns: 1fr; }
}
.zc-home-list {
  min-width: 0;
  padding: var(--zc-space-4);
}
.zc-home-list-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--zc-space-2);
  margin-bottom: var(--zc-space-2);
}
.zc-home-list-head h2 {
  margin: 0;
  font-size: var(--zc-font-sm);
  font-weight: 600;
  letter-spacing: 0.5px;
  color: var(--zc-text);
}
.zc-home-more {
  font-size: var(--zc-font-xs);
  color: var(--zc-text-sub);
  text-decoration: none;
}
.zc-home-more:hover { color: var(--zc-primary); }
.zc-home-sessions,
.zc-home-apps {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.zc-home-session {
  display: flex;
  align-items: center;
  gap: var(--zc-space-2);
  width: 100%;
  padding: var(--zc-space-2);
  border: 0;
  border-radius: var(--zc-radius-inner);
  background: transparent;
  cursor: pointer;
  text-align: left;
  font: inherit;
  color: var(--zc-text);
}
.zc-home-session:hover { background: var(--zc-bg-inset); }
.zc-home-session:focus-visible,
.zc-home-app:focus-visible {
  outline: 2px solid var(--zc-primary);
  outline-offset: -2px;
}
.zc-home-session-app {
  flex: none;
  max-width: 110px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 1px var(--zc-space-2);
  border-radius: var(--zc-radius-pill);
  font-size: var(--zc-font-xs);
  color: var(--zc-primary);
  background: rgba(var(--zc-primary-rgb), 0.1);
}
.zc-home-session-title {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--zc-font-sm);
}
.zc-home-session-time {
  flex: none;
  font-size: var(--zc-font-xs);
  color: var(--zc-text-sub);
}
.zc-home-list-empty {
  margin: var(--zc-space-3) 0 var(--zc-space-1);
  font-size: var(--zc-font-sm);
  line-height: 1.7;
  color: var(--zc-text-sub);
}
.zc-home-app {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zc-space-2);
  padding: var(--zc-space-2);
  border-radius: var(--zc-radius-inner);
  color: var(--zc-text);
  text-decoration: none;
}
.zc-home-app:hover { background: var(--zc-bg-inset); }
.zc-home-app-name {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--zc-font-sm);
}
.zc-home-app-status {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: var(--zc-font-xs);
  color: var(--zc-text-sub);
}
.zc-home-app-status i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--zc-neutral);
}
.zc-home-app-status.is-success i { background: var(--zc-success); }
.zc-home-app-status.is-primary i { background: var(--zc-primary); }

/* 没有任何自有应用时的单块引导 */
.zc-home-start {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--zc-space-3);
  padding: var(--zc-space-5);
  text-align: center;
}
.zc-home-start p {
  margin: 0;
  font-size: var(--zc-font-sm);
  line-height: 1.7;
  color: var(--zc-text-sub);
}
.zc-home-start-btn {
  padding: 6px var(--zc-space-4);
  border-radius: var(--zc-radius-pill);
  background: var(--zc-primary);
  color: #fff;
  font-size: var(--zc-font-sm);
  text-decoration: none;
}
.zc-home-start-btn:hover { opacity: 0.9; }
</style>
