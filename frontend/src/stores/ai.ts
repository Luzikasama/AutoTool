import { defineStore } from 'pinia'
import { computed, ref, shallowRef } from 'vue'
import { aiApi, type AiContext, type AiDraft } from '../api/ai'

export const useAiStore = defineStore('ai', () => {
  const draft = shallowRef<AiDraft | null>(null)
  const list = shallowRef<AiDraft[]>([])
  const context = shallowRef<AiContext>({})
  const shared = ref(false)
  const prompt = ref('')
  const prompts = ref<{id:string;text:string}[]>([])
  const busy = ref(false)
  const activeId = ref('')
  const view = ref(false)
  const error = ref('')
  let active = false, panel = false, pending = false, counter = 0
  let timer: ReturnType<typeof setInterval> | undefined

  const generating = computed(() => !!activeId.value || busy.value)
  const preview = computed(() => view.value ? draft.value : null)

  function observe(job: AiDraft) {
    if (job.status === 'generating' && job.source === 'app') activeId.value = job.id
    if (activeId.value === job.id && job.status !== 'generating') activeId.value = ''
  }

  async function refresh() {
    if (pending || !active) return
    pending = true
    try {
      if (panel || (++counter % 4 === 0)) {
        const result = await aiApi.list()
        if (!active) return
        list.value = result.drafts || []
        shared.value = !!result.shared
        const current = list.value.find(row => row.source === 'app' && row.status === 'generating')
        if (current) activeId.value = current.id
        else if (activeId.value && !list.value.some(row => row.id === activeId.value)) activeId.value = ''
      }
      const previous = draft.value
      if (previous && previous.status === 'generating') {
        const row = await aiApi.draft(previous.id, previous.revision)
        if (!active || draft.value?.id !== previous.id) return
        draft.value = {...previous,...row}
        observe(row)
      } else if (activeId.value && !previous) {
        const row = await aiApi.draft(activeId.value)
        if (!active || draft.value) return
        draft.value = row
        observe(row)
      } else if (activeId.value) {
        const row = list.value.find(item => item.id === activeId.value)
        if (row && row.status !== 'generating') observe(row)
      }
    } catch (e: any) {
      if (active && draft.value?.status === 'generating' && /找不到草稿/.test(e.message)) {
        draft.value = {...draft.value,status:'failed',error:e.message}
        activeId.value = ''
      }
    }
    finally { pending = false }
  }

  function start() {
    if (active) return
    active = true
    timer = setInterval(() => {
      if (panel || activeId.value) void refresh()
    }, 520)
  }
  function destroy() {
    active = false
    if (timer) clearInterval(timer)
  }
  function panelOpen(open: boolean) {
    panel = open
    if (open) void refresh()
  }
  async function generate() {
    const text = prompt.value.trim()
    if (!text || generating.value) return
    busy.value = true
    error.value = ''
    try {
      const row = await aiApi.generate(text, context.value)
      prompts.value = [...prompts.value.slice(-15),{id:row.id,text}]
      draft.value = row
      observe(row)
      view.value = true
      prompt.value = ''
      void refresh()
    } catch (e: any) {
      error.value = e.message
    } finally {
      busy.value = false
    }
  }
  async function open(id: string) {
    error.value = ''
    try {
      const row = await aiApi.draft(id)
      draft.value = row
      view.value = true
      observe(row)
    } catch (e: any) { error.value = e.message }
  }
  async function stop() {
    if (!activeId.value) return
    error.value = ''
    try {
      const row = await aiApi.stop(activeId.value)
      if (draft.value?.id === row.id) draft.value = {...draft.value,...row}
      observe(row)
      void refresh()
    } catch (e: any) { error.value = e.message }
  }
  async function remove(id: string) {
    try {
      await aiApi.remove(id)
      if (draft.value?.id === id) { draft.value = null; view.value = false }
      if (activeId.value === id) activeId.value = ''
      list.value = list.value.filter(row => row.id !== id)
    } catch (e: any) { error.value = e.message }
  }
  async function share(value: AiContext | null) {
    error.value = ''
    try { shared.value = (await aiApi.share(value)).shared }
    catch (e: any) { error.value = e.message }
  }
  return { draft, list, context, shared, prompt, prompts, busy, error, generating, preview, view,
           start, destroy, panelOpen, refresh, generate, open, stop, remove, share }
})
