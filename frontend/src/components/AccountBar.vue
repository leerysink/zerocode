<script setup>
// 顶栏账户区（原 SideBar 页脚账户行迁移至此）：昵称回显 + 主题切换 + 登出，常驻页面右上角。
// 身份单源 /api/auth/me，与商店页同一接缝；authMe 在拦截器豁免名单里，
// 未登录不会自动跳，这里收到 401（被踢/会话过期）时兜底引导回登录页。
// 主题切换是全局偏好的规范入口（ADR-0055），拨 theme store，与工作台状态栏按钮同源。
import { computed, onMounted, ref } from 'vue'
import { LogoutOutlined, UserOutlined } from '@ant-design/icons-vue'
import { authLogout, authMe } from '../api'
import { useThemeStore } from '../stores/theme'
import ChangePasswordModal from './ChangePasswordModal.vue'

const themeStore = useThemeStore()
const themeLabel = computed(() => (themeStore.theme === 'dark' ? '浅色' : '深色'))
const passwordOpen = ref(false)

const me = ref(null)
async function loadMe() {
  try {
    me.value = (await authMe()).data
  } catch (e) {
    if (e?.response?.status === 401) window.location.assign('/login')
  }
}
async function doLogout() {
  try { await authLogout() } catch { /* 服务端本就无会话：当作登出成功 */ }
  window.location.assign('/login') // token 已轮换，留在原地只会处处 401
}
onMounted(loadMe)
</script>

<template>
  <a-layout-header class="zc-account-bar">
    <span class="zc-account-name" data-test="account-nickname"><user-outlined /> {{ me?.nickname || '' }}</span>
    <a
      class="zc-manual-link"
      data-test="manual-link"
      href="https://www.leerysink.com/docs/user-manual"
      target="_blank"
      rel="noopener noreferrer"
    >操作手册</a>
    <a
      class="zc-theme-toggle"
      data-test="theme-toggle"
      :title="`切换到${themeLabel}主题`"
      :aria-label="`切换到${themeLabel}主题`"
      @click="themeStore.toggle()"
    >{{ themeLabel }}</a>
    <a class="zc-password-link" data-test="change-password-btn" @click="passwordOpen = true">修改密码</a>
    <a class="zc-logout" data-test="logout-btn" @click="doLogout"><logout-outlined /> 登出</a>
  </a-layout-header>
  <change-password-modal v-model:open="passwordOpen" />
</template>

<style scoped>
.zc-account-bar {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 16px;
  height: 40px;
  line-height: 40px;
  padding: 0 16px;
  background: var(--zc-sidebar-bg);
  border-bottom: 1px solid var(--zc-border);
  font-size: 12px;
  color: var(--zc-text-sub);
}
.zc-account-name {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.zc-logout {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
  color: var(--zc-text-sub);
}
.zc-logout:hover {
  color: var(--zc-primary);
}
.zc-manual-link,
.zc-theme-toggle,
.zc-password-link {
  flex-shrink: 0;
  color: var(--zc-text-sub);
}
.zc-manual-link:hover,
.zc-theme-toggle:hover,
.zc-password-link:hover {
  color: var(--zc-primary);
}
</style>
