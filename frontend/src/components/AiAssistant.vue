<script setup lang="ts">
import { computed } from 'vue'
import { NButton, NInput } from 'naive-ui'
import { useAiStore } from '../stores/ai'

defineProps<{canAttach:boolean;canAttachRecording:boolean;templateCount:number;connected:boolean}>()
const emit = defineEmits<{settings:[];attach:[];recording:[];templates:[];apply:[]}>()
const ai = useAiStore()
const request = computed(() => ai.prompts.find(p => p.id === ai.draft?.id)?.text)
const statuses = {generating:'正在生成',ready:'待审阅',cancelled:'已停止',failed:'生成失败'}
</script>

<template>
  <div class="ai-assistant">
    <div class="ai-heading"><strong>脚本助手</strong><n-button size="tiny" @click="emit('settings')">AI 设置</n-button></div>
    <form class="ai-generation" @submit.prevent="ai.generate()">
      <n-input v-model:value="ai.prompt" type="textarea" :rows="5" maxlength="6000"
        aria-label="描述要生成的脚本" placeholder="例如：找图‘确认’，找到时点击，3 秒未找到就结束。" />
      <div class="ai-buttons">
        <n-button size="tiny" :disabled="!canAttach" @click="emit('attach')">加入所选节点摘要</n-button>
        <n-button size="tiny" :disabled="!canAttachRecording" @click="emit('recording')">加入所选录制</n-button>
        <n-button size="tiny" :disabled="!templateCount" @click="emit('templates')">加入模板名称</n-button>
      </div>
      <div v-if="ai.context.nodes?.length || ai.context.recording || ai.context.template_ids?.length" class="ai-context">
        <span v-if="ai.context.nodes?.length">{{ ai.context.nodes.length }} 个节点摘要</span>
        <span v-if="ai.context.recording">{{ ai.context.recording.events.length }} 个录制事件（仅摘要发给模型）</span>
        <span v-if="ai.context.template_ids?.length">{{ ai.context.template_ids.length }} 个模板</span>
        <n-button size="tiny" text @click="ai.context={}">清除上下文</n-button>
      </div>
      <div class="ai-buttons">
        <n-button type="primary" size="small" attr-type="submit"
          :disabled="!connected || !ai.prompt.trim() || ai.generating">生成草稿</n-button>
        <n-button v-if="ai.generating" size="small" @click="ai.stop()">停止生成</n-button>
      </div>
    </form>

    <p v-if="ai.error || ai.draft?.error" class="ai-error" role="alert">{{ ai.error || ai.draft?.error }}</p>
    <section v-if="ai.draft" class="ai-result">
      <p v-if="request" class="ai-request">{{ request }}</p>
      <strong>{{ ai.draft.name }}</strong>
      <span class="ai-muted" role="status">{{ statuses[ai.draft.status] }}<template v-if="ai.draft.revision"> · 第 {{ ai.draft.revision }} 批 · {{ ai.draft.flow?.nodes.length || 0 }} 个节点</template></span>
      <ul v-if="ai.draft.warnings?.length" class="ai-warnings"><li v-for="w in ai.draft.warnings" :key="w.node_id">{{ w.message }}</li></ul>
      <div class="ai-buttons">
        <n-button size="tiny" :disabled="!ai.draft.flow" @click="ai.view=!ai.view">{{ ai.view ? '返回工程画布' : '查看画布预览' }}</n-button>
        <n-button size="tiny" type="primary" :disabled="!ai.draft.flow || ai.draft.status==='generating'" @click="emit('apply')">应用到新脚本</n-button>
        <n-button size="tiny" :disabled="ai.draft.status==='generating'" @click="ai.remove(ai.draft.id)">丢弃</n-button>
      </div>
    </section>
    <section class="ai-inbox">
      <div class="ai-heading"><strong>待审草稿</strong><n-button size="tiny" text :disabled="!connected" @click="ai.refresh()">刷新</n-button></div>
      <button type="button" v-for="row in ai.list" :key="row.id" class="ai-draft"
        :aria-pressed="ai.draft?.id === row.id" @click="ai.open(row.id)">
        <strong>{{ row.name }}</strong>
        <small>{{ row.source === 'mcp' ? '外部 MCP' : '应用内' }} · {{ statuses[row.status] }}</small>
      </button>
      <span v-if="!ai.list.length" class="ai-muted">暂无草稿</span>
    </section>
    <section>
      <p class="ai-muted">外部 MCP 只能读取你主动分享的这份摘要。</p>
      <div class="ai-buttons">
        <n-button size="tiny" :disabled="!connected || !Object.keys(ai.context).length" @click="ai.share(ai.context)">分享给本机 MCP</n-button>
        <n-button v-if="ai.shared" size="tiny" @click="ai.share(null)">撤回分享</n-button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.ai-assistant { height:100%;box-sizing:border-box;overflow:auto;display:flex;flex-direction:column;gap:13px;padding:12px;font-size:13px }
.ai-assistant section,.ai-generation { display:grid;gap:7px }
.ai-heading,.ai-buttons,.ai-context { display:flex;align-items:center;flex-wrap:wrap;gap:6px }
.ai-heading { justify-content:space-between }
.ai-assistant p { margin:0 }
.ai-muted,.ai-context,.ai-assistant small { color:var(--text-dim);font-size:12px }
.ai-result,.ai-inbox { padding-top:10px;border-top:1px solid var(--border) }
.ai-error { color:var(--danger);overflow-wrap:anywhere }
.ai-request { white-space:pre-wrap;overflow-wrap:anywhere;max-height:7em;overflow:auto }
.ai-warnings { padding-left:19px;color:var(--warn);margin:0 }
.ai-draft { display:grid;text-align:left;gap:3px;cursor:pointer;border:1px solid var(--border);border-radius:6px;padding:6px;background:transparent;color:inherit }
.ai-draft[aria-pressed="true"] { border-color:var(--accent) }
</style>
