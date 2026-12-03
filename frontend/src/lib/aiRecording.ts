import type { FlowFile } from '../types'
import { flattenGraph, regionBranches } from './flatFlow'
import { layoutRecording } from './graphPresentation'
import { mergeWithDefaults } from './nodeSchema'
import { recordingFlow, splitRecording } from './timedSegment'
import type { NodeType } from '../types'

/** Only local code expands the original recording; the model sees a summary. */
export function materializeAiDraft(flow: FlowFile): {flow:FlowFile; warnings:{node_id:string;message:string}[]} {
  const warnings: {node_id:string;message:string}[] = []
  const copies: {id:string;starts:Map<string,number>}[] = []
  const prepared = flow.nodes.map(node => {
    if (node.data?.nodeType !== 'record') return node
    const p = node.data.params
    const split = splitRecording(p.events, p.speed)
    const axes = recordingFlow(split.nodes)
    if (axes.length > 16 || split.nodes.some(action => ['down','up'].includes(action.params.action))) {
      warnings.push({node_id:node.id,message:'这段录制保留为原始回放，避免改变键鼠时序。'})
      return node
    }
    warnings.push(...split.warnings.map(message => ({node_id:node.id,message})))
    copies.push({id:node.id,starts:new Map(split.nodes.map(n => [n.id,Number(n.params.timeline.start_ms || 0)]))})
    return {...node, data:{...node.data,nodeType:'group',params:{
      name:node.data.label,execution:'parallel',primary_track:axes[0]?.id || 'main',duration_ms:split.duration,
      repeat:p.repeat,variables:[],edges:[],
      nodes:axes.map((axis,i) => ({id:axis.id,type:'step',position:{x:80+i*260,y:80},
        data:{nodeType:'group',label:axis.params.name,once:false,params:{...axis.params,nodes:axis.params.nodes.map((a,j) =>
          ({id:a.id,type:'step',position:{x:80+j*250,y:80},data:{nodeType:a.type,label:a.type,once:false,
            params:mergeWithDefaults(a.type as NodeType,a.params)}}))}}})),
    }}}
  })
  if (!copies.length) return {flow,warnings}
  const flattened = flattenGraph(prepared,flow.edges)
  for (const {id,starts} of copies) {
    const fork = flattened.nodes.find(n => n.id === id)
    if (!fork) continue
    fork.data.params.timing = 'unified'
    const startTimes:Record<string,number> = {}
    for (const b of regionBranches(flattened.nodes,flattened.edges,fork)) for (const n of b.nodes) {
      const pieces = String(n.id).split('__')
      const key = pieces[pieces.length - 1]
      if (starts.has(key)) startTimes[n.id] = starts.get(key)!
    }
    layoutRecording(flattened.nodes,flattened.edges,id,startTimes)
  }
  return {flow:{...flow,nodes:flattened.nodes,edges:flattened.edges},warnings}
}
