<script setup lang="ts">
import { ref, watch } from 'vue'
import { NButton, NCheckbox, NModal, useMessage } from 'naive-ui'
import { engine, type RunSummary } from '../api/client'

const show = defineModel<boolean>('show', { default: false })
const rows = ref<RunSummary[]>([])
const loading = ref(false)
const includeFrames = ref(false)
const exportId = ref('')
const error = ref('')
const message = useMessage()

const status: Record<string, string> = {
  running: '运行中', completed: '完成', completed_with_errors: '完成，有错误',
  failed: '失败', stopped: '已停止', interrupted: '异常中断',
}

async function refresh() {
  loading.value = true
  error.value = ''
  try {
    rows.value = (await engine.runHistory()).runs ?? []
  } catch (e: any) {
    error.value = `读取运行记录失败：${e.message}`
  } finally {
    loading.value = false
  }
}

watch(show, (open) => {
  if (open) {
    includeFrames.value = false
    void refresh()
  }
})

async function download(run: RunSummary) {
  exportId.value = run.run_id
  try {
    const file = await engine.exportRun(run.run_id, includeFrames.value && run.has_frames)
    const url = URL.createObjectURL(file)
    const link = document.createElement('a')
    link.href = url
    link.download = `AutoTool-${run.run_id.slice(0, 8)}.zip`
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (e: any) {
    message.error(`导出失败：${e.message}`)
  } finally {
    exportId.value = ''
  }
}
</script>

<template>
  <n-modal v-model:show="show" preset="card" title="运行记录" style="width: min(700px, 92vw)">
    <div class="history-controls">
      <n-checkbox v-model:checked="includeFrames">导出时包含已保存的失败截图</n-checkbox>
      <n-button size="small" :loading="loading" @click="refresh">刷新</n-button>
    </div>
    <p class="history-hint">本机保留最近 20 次。诊断包可能包含脚本名称、日志或画面，请检查后再分享。</p>
    <p v-if="error" role="status">{{ error }}</p>
    <p v-else-if="!loading && !rows.length">暂无记录。</p>
    <ul v-else class="history-list">
      <li v-for="run in rows" :key="run.run_id">
        <div>
          <strong>{{ run.name }}</strong>
          <div class="history-hint">
            {{ new Date(run.started_at * 1000).toLocaleString() }} · {{ status[run.status] || run.status }}
            <span v-if="run.errors"> · {{ run.errors }} 条错误</span>
            <span v-if="run.has_frames"> · 有失败截图</span>
          </div>
        </div>
        <n-button size="small" :loading="exportId === run.run_id"
          :disabled="!!exportId || run.status === 'running'" @click="download(run)">导出</n-button>
      </li>
    </ul>
  </n-modal>
</template>

<style scoped>
.history-controls, .history-list li { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.history-hint { color: var(--text-dim); font-size: 12px; }
.history-list { list-style: none; margin: 0; padding: 0; max-height: 48vh; overflow: auto; }
.history-list li { padding: 9px 3px; border-top: 1px solid var(--border); overflow-wrap: anywhere; }
.history-list li > div { min-width: 0; }
</style>
