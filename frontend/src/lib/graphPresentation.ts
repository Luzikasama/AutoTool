/** 画布收纳与录制布局只改变显示数据，执行图保持平面结构。 */
import {kind,params,regionBranches} from './flatFlow'

type CanvasPoint = {x: number; y: number}
export type CanvasRect = CanvasPoint & {width: number; height: number}

type LayoutNode = Pick<CanvasRect, 'width' | 'height'> & {id: string; ports: string[]}
type LayoutEdge = {source: string; target: string; sourceHandle?: string | null}

/** 为整个新增片段找空位，已有节点仍使用原来的坐标。 */
export function findFreeCanvasPosition(
  anchor: CanvasPoint,
  size: Pick<CanvasRect, 'width' | 'height'>,
  occupied: CanvasRect[],
  viewport?: CanvasRect,
): CanvasPoint {
  const gap = 24
  const {width, height} = size
  const blockers = occupied.map(rect => ({
    left: Math.floor(rect.x - gap),
    right: Math.ceil(rect.x + rect.width + gap),
    top: Math.floor(rect.y - gap),
    bottom: Math.ceil(rect.y + rect.height + gap),
  }))
  const overlapsX = (x: number, rect: typeof blockers[number]) => x < rect.right && x + width > rect.left
  const overlapsY = (y: number, rect: typeof blockers[number]) => y < rect.bottom && y + height > rect.top
  const start = {x: Math.round(anchor.x), y: Math.round(anchor.y)}

  if (viewport) {
    const minX = Math.ceil(viewport.x), maxX = Math.floor(viewport.x + viewport.width - width)
    const minY = Math.ceil(viewport.y), maxY = Math.floor(viewport.y + viewport.height - height)
    if (minX <= maxX && minY <= maxY) {
      start.x = Math.max(minX, Math.min(maxX, start.x))
      start.y = Math.max(minY, Math.min(maxY, start.y))
      const nearby = blockers.filter(rect => rect.right > minX && rect.left < maxX + width
        && rect.bottom > minY && rect.top < maxY + height).sort((a, b) => a.left - b.left)
      // 在鼠标附近及障碍物上下边缘检查可用位置，包含靠左和靠右的空位。
      const rows = new Set([start.y, minY, maxY])
      for (const rect of nearby) {
        rows.add(rect.top - height)
        rows.add(rect.bottom)
      }
      let best: CanvasPoint | undefined
      let distance = Infinity
      for (const y of [...rows].filter(y => y >= minY && y <= maxY)
        .sort((a, b) => Math.abs(a - start.y) - Math.abs(b - start.y))) {
        const verticalDistance = (y - start.y) ** 2
        if (verticalDistance > distance) break
        const row = nearby.filter(rect => overlapsY(y, rect))
        const right = row.reduce((x, rect) => overlapsX(x, rect) ? rect.right : x, start.x)
        const left = row.reduceRight((x, rect) => overlapsX(x, rect) ? rect.left - width : x, start.x)
        for (const x of [right, left]) {
          const score = verticalDistance + (x - start.x) ** 2
          if (x >= minX && x <= maxX && score < distance) {
            best = {x, y}
            distance = score
          }
        }
      }
      if (best) return best
    }
  }
  // 可视区放不下时沿当前列下放，直到整个矩形与已有卡片错开。
  const y = blockers.filter(rect => overlapsX(start.x, rect)).sort((a, b) => a.top - b.top)
    .reduce((top, rect) => overlapsY(top, rect) ? rect.bottom : top, start.y)
  return {x: start.x, y}
}

/** 给各条流程分配列和行，按原有的连线计算汇合点的位置。 */
export function arrangeCanvasGraph(nodes: LayoutNode[], edges: LayoutEdge[]): Map<string, CanvasPoint> {
  const byId = new Map(nodes.map(node => [node.id, node]))
  const incoming = new Map(nodes.map(node => [node.id, new Set<string>()]))
  const outgoing = new Map(nodes.map(node => [node.id, new Set<string>()]))
  const portOrder = (edge: LayoutEdge) => {
    const index = byId.get(edge.source)?.ports.indexOf(edge.sourceHandle || '')
    return index !== undefined && index >= 0 ? index : Number.MAX_SAFE_INTEGER
  }
  for (const edge of [...edges].sort((a, b) => portOrder(a) - portOrder(b))) {
    const targets = outgoing.get(edge.source)
    const sources = incoming.get(edge.target)
    if (targets && sources && edge.source !== edge.target) {
      targets.add(edge.target)
      sources.add(edge.source)
    }
  }

  const positions = new Map<string, CanvasPoint>()
  const unvisited = new Set(byId.keys())
  let sectionTop = 80
  for (const first of unvisited) {
    const component = [first]
    unvisited.delete(first)
    for (let i = 0; i < component.length; i++) {
      const id = component[i]
      for (const neighbor of [...outgoing.get(id)!, ...incoming.get(id)!]) {
        if (unvisited.delete(neighbor)) component.push(neighbor)
      }
    }

    const remaining = new Set(component)
    const degree = new Map(component.map(id => [id, incoming.get(id)!.size]))
    const queue = component.filter(id => !degree.get(id))
    const depth = new Map<string, number>()
    const columns: string[][] = []
    let cursor = 0
    while (remaining.size) {
      // 循环回边可能令整组都没有入度为零的节点，此时先排一个入口。
      if (cursor === queue.length) queue.push(remaining.values().next().value!)
      const id = queue[cursor++]
      if (!remaining.delete(id)) continue
      const column = depth.get(id) || 0
      ;(columns[column] ??= []).push(id)
      for (const next of outgoing.get(id)!) {
        if (!remaining.has(next)) continue
        depth.set(next, Math.max(depth.get(next) || 0, column + 1))
        degree.set(next, degree.get(next)! - 1)
        if (!degree.get(next)) queue.push(next)
      }
    }

    let x = 80
    let sectionBottom = sectionTop
    for (const column of columns) {
      const rows = column.map(id => {
        const parentRows = [...incoming.get(id)!].flatMap(parent => {
          const position = positions.get(parent)
          return position ? [position.y] : []
        })
        return {node: byId.get(id)!, preferredY: parentRows.length ? Math.min(...parentRows) : sectionTop}
      }).sort((a, b) => a.preferredY - b.preferredY)
      let nextY = sectionTop
      let width = 0
      for (const {node, preferredY} of rows) {
        const y = Math.max(nextY, preferredY)
        positions.set(node.id, {x, y})
        sectionBottom = Math.max(sectionBottom, y + node.height)
        nextY = y + node.height + 48
        width = Math.max(width, node.width)
      }
      x += width + 92
    }
    sectionTop = sectionBottom + 96
  }
  return positions
}

export function mergeCard(nodes:any[],edges:any[],selection:string[]) {
  const ids=new Set(selection)
  for(const id of [...ids]) {
    const n=nodes.find(n=>n.id===id);if(!n)continue
    for(const member of n.data?.foldMembers || [])ids.add(member)
    const fork=kind(n)==='join'?nodes.find(f=>params(f).join_id===id):n
    if(fork&&['parallel','scope'].includes(kind(fork))){ids.add(fork.id);ids.add(params(fork).join_id);regionBranches(nodes,edges,fork).forEach((b:any)=>b.ids.forEach((id:string)=>ids.add(id)))}
  }
  const selected=nodes.filter(n=>ids.has(n.id))
  if(selected.length<2)throw new Error('请选择两个以上节点，或选择一个完整并行区域')
  const entries=new Set(edges.filter(e=>!ids.has(e.source)&&ids.has(e.target)).map(e=>e.target))
  const exits=edges.filter(e=>ids.has(e.source)&&!ids.has(e.target))
  if(entries.size>1||exits.length>1)throw new Error('请合并入口与后续连接完整的区域，保留外部逻辑分支')
  const head=selected.find(n=>entries.has(n.id)) || selected.find(n=>!edges.some(e=>e.target===n.id&&ids.has(e.source))) || selected.find(n=>kind(n)==='loop')
  if(!head)throw new Error('请选择包含明确入口的完整区域')
  const seen=new Set<string>(),pending=[head.id]
  while(pending.length){const id=pending.pop()!;if(seen.has(id))continue;seen.add(id);pending.push(...edges.filter(e=>e.source===id&&ids.has(e.target)).map(e=>e.target))}
  if(selected.some(n=>!seen.has(n.id)&&!(kind(n)==='join'&&ids.has(params(n).fork_id))))throw new Error('请先连接选中的节点，再合并为卡片')
  for(const n of selected)delete n.data.foldMembers
  head.data.foldMembers=selected.filter(n=>n!==head).map(n=>n.id)
  head.data.foldLabel ||= params(head).name || '合并卡片'
  return head.id
}

/** 卡片的外部出口对应内部尾节点，不向隐藏的分叉入口追加非法连线。 */
export function cardConnection(nodes:any[],edges:any[],connection:any){
  const head=nodes.find(n=>n.id===connection.source)
  if(!head?.data?.foldMembers?.length)return connection
  const ids=new Set([head.id,...head.data.foldMembers])
  if(ids.has(connection.target))throw new Error('不能把卡片连接回自身内部')
  const outgoing=edges.filter(e=>ids.has(e.source)&&!ids.has(e.target))
  if(outgoing.length===1)return {...connection,source:outgoing[0].source,sourceHandle:outgoing[0].sourceHandle || null}
  const tails=nodes.filter(n=>ids.has(n.id)&&kind(n)!=='terminate'&&(!edges.some(e=>e.source===n.id)||(kind(n)==='loop'&&!edges.some(e=>e.source===n.id&&e.sourceHandle==='next'))))
  if(tails.length!==1)throw new Error('请先展开卡片，明确需要连接的后续出口')
  return {...connection,source:tails[0].id,sourceHandle:kind(tails[0])==='loop'?'next':null}
}

/** 分叉位于最左，主副轴逐行排列，相同起点同列；列宽保证卡片不重叠。 */
export function layoutRecording(nodes:any[],edges:any[],forkId:string,starts:Record<string,number>) {
  const fork=nodes.find(n=>n.id===forkId);if(!fork)return
  const join=nodes.find(n=>n.id===params(fork).join_id),origin=fork.position || {x:80,y:80}
  const branches=regionBranches(nodes,edges,fork)
  const columns=[...new Set(branches.flatMap((b:any)=>b.nodes.map((n:any)=>starts[n.id] || 0)))].sort((a:any,b:any)=>a-b) as number[]
  const primary=params(fork).primary_track || branches[0]?.id
  branches.sort((a:any,b:any)=>Number(b.id===primary)-Number(a.id===primary))
  branches.forEach((b:any,row:number)=>{
    let last=-1
    for(const n of [...b.nodes].sort((a,b)=>(starts[a.id] || 0)-(starts[b.id] || 0))) {
      const column=Math.max(last+1,columns.indexOf(starts[n.id] || 0));last=column
      n.position={x:origin.x+290+column*270,y:origin.y+row*150}
      delete n.data.simplePosition
    }
  })
  if(join)join.position={x:Math.max(origin.x+580,...branches.flatMap((b:any)=>b.nodes.map((n:any)=>n.position.x+290))),y:origin.y}
  const members=new Set(branches.flatMap((b:any)=>[...b.ids]));members.add(forkId);if(join)members.add(join.id)
  if(join){const tail=edges.find(e=>e.source===join.id),next=nodes.find(n=>n.id===tail?.target);if(next&&!members.has(next.id)){const dx=Math.max(0,join.position.x+280-next.position.x);const pending=[next.id],seen=new Set<string>();while(pending.length){const id=pending.pop()!;if(members.has(id)||seen.has(id))continue;seen.add(id);const n=nodes.find(n=>n.id===id);if(n)n.position={...n.position,x:n.position.x+dx};pending.push(...edges.filter(e=>e.source===id).map(e=>e.target))}}}
}
