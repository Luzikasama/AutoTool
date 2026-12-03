<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { NButton, NInput, NSwitch, useMessage } from 'naive-ui'
import { aiApi, type AiSettings, type ModelInput } from '../api/ai'

const message = useMessage()
const settings = ref<AiSettings | null>(null)
const endpoint = ref('')
const model = ref('')
const key = ref('')
const tools = ref(true)
const busy = ref('')
const error = ref('')
const mcpSecret = ref('')

function update(s: AiSettings, replaceForm: boolean) {
  settings.value = s
  if (replaceForm) {
    endpoint.value = s.base_url
    model.value = s.model
    tools.value = s.tools
    key.value = ''
  }
  if (!s.mcp_enabled) mcpSecret.value = ''
}

function form(): ModelInput {
  return {base_url:endpoint.value.trim(),model:model.value.trim(),tools:tools.value,
          ...(key.value.trim() ? {api_key:key.value.trim()} : {})}
}

async function act(kind: string, work: () => Promise<void>) {
  if (busy.value) return
  busy.value = kind
  error.value = ''
  try { await work() }
  catch (e: any) { error.value = e.message }
  finally { busy.value = '' }
}

onMounted(() => act('load', async () => update(await aiApi.settings(), true)))
onBeforeUnmount(() => { key.value = ''; mcpSecret.value = '' })

function save() {
  void act('save', async () => { update(await aiApi.saveModel(form()), true); message.success('已保存模型设置') })
}
function test() {
  void act('test', async () => { await aiApi.testModel(form()); message.success('模型连接正常') })
}
function deleteKey() {
  if (!settings.value) return
  const current = settings.value
  void act('delete', async () => update(await aiApi.saveModel({
    base_url:current.base_url,model:current.model,tools:current.tools,api_key:'',
  }), true))
}
function changeMcp(enabled: boolean, rotate = false) {
  void act('mcp', async () => {
    update(await aiApi.configureMcp(enabled,rotate),false)
    if (rotate) mcpSecret.value = ''
  })
}
function toggleSecret() {
  if (mcpSecret.value) { mcpSecret.value = ''; return }
  void act('token', async () => { mcpSecret.value = (await aiApi.mcpToken()).token })
}
</script>

<template>
  <div class="ai-settings">
    <p v-if="error" class="ai-error" role="alert">{{ error }}</p>
    <template v-if="settings">
      <section>
        <h3>应用内模型</h3>
        <p>使用 OpenAI 兼容的 Chat Completions 接口。测试连接只向填入的地址发送一条短消息。</p>
        <label>API 基础地址<n-input v-model:value="endpoint" placeholder="https://api.example.com/v1" aria-label="API 基础地址" /></label>
        <label>模型名称<n-input v-model:value="model" placeholder="填写服务商提供的模型名" aria-label="模型名称" /></label>
        <label>API 密钥<n-input v-model:value="key" type="password" autocomplete="off" aria-label="API 密钥"
          :placeholder="settings.has_key ? '已保存，留空保留' : '本机无鉴权模型可留空'" /></label>
        <div class="ai-setting-row">
          <span>分批生成 <small>模型不支持工具调用时可关闭</small></span>
          <n-switch v-model:value="tools" aria-label="分批生成" />
        </div>
        <div class="ai-setting-buttons">
          <n-button size="small" :disabled="!endpoint.trim() || !model.trim() || !!busy" @click="test">测试连接</n-button>
          <n-button size="small" type="primary" :disabled="!endpoint.trim() || !model.trim() || !!busy" @click="save">保存模型</n-button>
          <n-button v-if="settings.has_key" size="small" :disabled="!!busy" @click="deleteKey">移除密钥</n-button>
        </div>
      </section>
      <section>
        <div class="ai-setting-row"><h3>本机 MCP</h3>
          <n-switch :value="settings.mcp_enabled" :disabled="!!busy" aria-label="启用本机 MCP" @update:value="changeMcp($event)" />
        </div>
        <p>外部客户端使用自己的模型，只能读取已分享的摘要和提交草稿。关闭时撤销已分享的上下文。</p>
        <template v-if="settings.mcp_enabled">
          <label>连接地址（Streamable HTTP）<n-input :value="settings.mcp_url" readonly aria-label="MCP 地址" /></label>
          <div class="ai-setting-buttons">
            <n-button size="small" :disabled="!!busy" @click="toggleSecret">{{ mcpSecret ? '隐藏访问令牌' : '显示访问令牌' }}</n-button>
            <n-button size="small" :disabled="!!busy" @click="changeMcp(true,true)">重置访问令牌</n-button>
          </div>
          <label v-if="mcpSecret">请求头 <code>Authorization: Bearer …</code>
            <n-input :value="mcpSecret" readonly aria-label="MCP 访问令牌" autocomplete="off" />
          </label>
        </template>
      </section>
    </template>
    <n-button v-else size="small" :loading="busy === 'load'" @click="act('load', async () => update(await aiApi.settings(),true))">重新读取 AI 设置</n-button>
  </div>
</template>

<style scoped>
.ai-settings { display:grid;gap:14px }
.ai-settings section { display:grid;gap:10px;border:1px solid var(--border);padding:14px;border-radius:10px }
.ai-settings h3,.ai-settings p { margin:0 }
.ai-settings p,.ai-settings small { color:var(--text-dim);font-size:12px }
.ai-settings label { display:grid;gap:5px;font-size:13px }
.ai-settings .ai-error { color:var(--danger) }
.ai-setting-row { display:flex;align-items:center;justify-content:space-between;gap:10px }
.ai-setting-buttons { display:flex;flex-wrap:wrap;gap:6px }
</style>
