<script setup>
import { reactive, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { authChangePassword } from '../api'

const props = defineProps({ open: Boolean })
const emit = defineEmits(['update:open'])

const form = reactive({ oldPassword: '', newPassword: '', confirmPassword: '' })
const saving = ref(false)

function reset() {
  form.oldPassword = ''
  form.newPassword = ''
  form.confirmPassword = ''
}

watch(() => props.open, (v) => {
  if (v) reset()
})

function close() {
  if (!saving.value) emit('update:open', false)
}

async function submit() {
  if (saving.value) return
  if (!form.oldPassword || !form.newPassword || !form.confirmPassword) {
    message.warning('请填写完整')
    return
  }
  if (form.newPassword !== form.confirmPassword) {
    message.warning('两次输入的新口令不一致')
    return
  }
  saving.value = true
  try {
    await authChangePassword({
      old_password: form.oldPassword,
      new_password: form.newPassword,
    })
    message.success('密码已修改，其他设备需重新登录')
    reset()
    emit('update:open', false)
  } catch (e) {
    message.error(e?.response?.data?.detail || '修改密码失败')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <a-modal
    :open="open"
    title="修改密码"
    width="420px"
    ok-text="保存"
    cancel-text="取消"
    :confirm-loading="saving"
    @ok="submit"
    @cancel="close"
  >
    <div class="zc-cp-field">
      <label class="zc-cp-label" for="zc-cp-old">原口令</label>
      <a-input-password
        id="zc-cp-old"
        v-model:value="form.oldPassword"
        data-test="old-password"
        autocomplete="current-password"
      />
    </div>
    <div class="zc-cp-field">
      <label class="zc-cp-label" for="zc-cp-new">新口令</label>
      <a-input-password
        id="zc-cp-new"
        v-model:value="form.newPassword"
        data-test="new-password"
        autocomplete="new-password"
      />
    </div>
    <div class="zc-cp-field">
      <label class="zc-cp-label" for="zc-cp-confirm">确认新口令</label>
      <a-input-password
        id="zc-cp-confirm"
        v-model:value="form.confirmPassword"
        data-test="confirm-password"
        autocomplete="new-password"
      />
    </div>
    <p class="zc-cp-hint">修改成功后，其他设备上的登录会话将失效。</p>
  </a-modal>
</template>

<style scoped>
.zc-cp-field {
  margin-bottom: 12px;
}
.zc-cp-label {
  display: block;
  margin-bottom: 4px;
  color: var(--zc-text-sub);
  font-size: 12px;
}
.zc-cp-hint {
  margin: 4px 0 0;
  color: var(--zc-text-sub);
  font-size: 12px;
}
</style>
