export type Member = {id:string; messages:number; chars:number; days:number; hours:number[]};
export type Frame = {
  nodes:Member[];
  edges:{source:string;target:string;reply:number;mention:number;turn:number}[];
};
export type Timeline = {names:Record<string,string>; total:Frame; months:string[]; frames:Record<string,Frame>};
export type Point = {x:number;y:number};
export type ScreenNode = Point & {id:string; name:string; r:number};
export type Pair = {
  id:string; source:string; target:string; score:number; replies:number; mentions:number; turns:number;
};
export const involves = (p:Pair,id:string) => p.source===id || p.target===id;
export const other = (p:Pair,id:string) => p.source===id ? p.target : p.source;

export function combine(frame:Frame, turns:boolean) {
  const merged = new Map<string,Pair>();
  for(const e of frame.edges) {
    const [source,target] = [e.source,e.target].sort();
    const id = JSON.stringify([source,target]);
    const p = merged.get(id) || {source,target,id,score:0,replies:0,mentions:0,turns:0};
    p.replies+=e.reply;
    p.mentions+=e.mention;
    if(turns) p.turns+=e.turn;
    p.score=p.replies+p.mentions+p.turns;
    if(p.score) merged.set(id,p);
  }
  return [...merged.values()].sort((a,b)=>b.score-a.score||a.id.localeCompare(b.id));
}

// Keep every member near a deterministic home across months. Springs use absolute
// counts so even a two-person network contracts when interaction increases.
export function layout(frame:Frame, names:Timeline["names"], pairs:Pair[], w:number,h:number, pin:string|null) {
  const weights=new Map<string,number>();
  for(const p of pairs) for(const uid of [p.source,p.target]) weights.set(uid,(weights.get(uid)??0)+p.score);
  const connected = new Set(pin ? pairs.filter(p=>involves(p,pin)).map(p=>other(p,pin)) : []);
  const limit=Math.min(72, Math.max(28,Math.floor(w*h/6200)));
  const rank=(m:Member)=>m.id===pin?3:connected.has(m.id)?2:weights.has(m.id)?1:0;
  const shown=[...frame.nodes].sort((a,b)=>rank(b)-rank(a) ||
    (weights.get(b.id)||0)-(weights.get(a.id)||0) || b.messages-a.messages).slice(0,limit);
  const ids=new Map(Object.keys(names).sort().map((id,i)=>[id,i]));
  const density=Math.min(1,Math.sqrt(w*h/(Math.max(shown.length,1)*14200)));
  const points=shown.sort((a,b)=>a.id.localeCompare(b.id)).map(m=>{
    const i=ids.get(m.id)??0;
    const theta=i*2.39996323;
    const orbit=weights.has(m.id)?.68:.92;
    const x=w/2+Math.cos(theta)*w*.43*orbit, y=h/2+Math.sin(theta)*h*.41*orbit;
    const r=Math.max(12,density*(17+Math.min(7,Math.log1p(m.messages))));
    return {id:m.id,name:names[m.id]||m.id,x,y,r,ax:x,ay:y,dx:0,dy:0};
  });
  const map=new Map(points.map(n=>[n.id,n]));
  const links=pairs.filter(p=>map.has(p.source)&&map.has(p.target)).map(p=>{
    const s=Math.log1p(p.score);
    return {a:map.get(p.source)!,b:map.get(p.target)!,length:56+Math.min(w,h)*.53/(1+s*.85),k:.045+s*.024};
  });
  for(let step=0;step<128;step++){
    const cool=1-step/150;
    for(const n of points) {
      n.dx=(n.ax-n.x)*.032;
      n.dy=(n.ay-n.y)*.032;
    }
    for(const {a,b,length,k} of links){
      const x=b.x-a.x,y=b.y-a.y,d=Math.hypot(x,y)||1;
      const f=(d-length)*k/d;
      a.dx+=x*f;a.dy+=y*f;b.dx-=x*f;b.dy-=y*f;
    }
    for(let i=0;i<points.length;i++)for(let j=0;j<i;j++){
      const a=points[i],b=points[j],x=b.x-a.x,y=b.y-a.y,d=Math.hypot(x,y)||1;
      const gap=a.r+b.r+21*density;
      const f=(Math.min(10,10400/(d*d))*density+Math.max(0,gap-d)*.65)/d;
      a.dx-=x*f;a.dy-=y*f;b.dx+=x*f;b.dy+=y*f;
    }
    for(const n of points){
      const scale=cool*Math.min(1,12/(Math.hypot(n.dx,n.dy)||1));
      const pad=n.r+11;
      n.x=Math.max(pad,Math.min(w-pad,n.x+n.dx*scale));
      n.y=Math.max(pad,Math.min(h-pad,n.y+n.dy*scale));
    }
  }
  return points.map(({id,name,x,y,r})=>({id,name,x,y,r}));
}

export function placedLabels(nodes: ScreenNode[], width: number, height: number, activeId: string | null, edges: Pair[]) {
  const byId = new Map(nodes.map(node => [node.id, node]));
  const links = edges.map(edge => [byId.get(edge.source)!, byId.get(edge.target)!]);
  const connected = new Set(links.flat());
  const rank = (node: ScreenNode) => node.id === activeId ? 2 : Number(connected.has(node));
  const priority = [...nodes].sort((a, b) => rank(b) - rank(a));
  const labels: { id: string; x: number; y: number; w: number; name: string; text: string }[] = [];
  const measure = document.createElement("canvas").getContext("2d");
  if (measure) measure.font = '12px "Segoe UI", "Microsoft YaHei UI", sans-serif';
  const measureText = (value: string) => measure?.measureText(value).width ?? Array.from(value).length * 12;

  for (const node of priority) {
    const limit = Math.min(width * 0.2, 126);
    const chars = Array.from(node.name);
    let label = node.name;
    while (chars.length > 1 && measureText(label) > limit) {
      chars.pop();
      label = chars.join("") + "…";
    }
    const labelWidth = measureText(label) + 6;
    const gap = node.r + 8;
    const side = node.r + 3;
    const candidates = [
      { x: node.x - labelWidth / 2, y: node.y + gap },
      { x: node.x - labelWidth / 2, y: node.y - gap - 18 },
      { x: node.x + gap, y: node.y - 9 },
      { x: node.x - gap - labelWidth, y: node.y - 9 },
      { x: node.x + side, y: node.y + side },
      { x: node.x - side - labelWidth, y: node.y + side },
      { x: node.x + side, y: node.y - side - 18 },
      { x: node.x - side - labelWidth, y: node.y - side - 18 },
    ];
    const available = candidates.filter(({ x, y }) => {
      if (x < 6 || y < 6 || x + labelWidth > width - 6 || y + 18 > height - 6) return false;
      if (labels.some((placed) =>
        x < placed.x + placed.w + 6 && x + labelWidth + 6 > placed.x &&
        y < placed.y + 22 && y + 22 > placed.y,
      )) return false;
      return !nodes.some((other) =>
        Math.hypot(other.x - Math.max(x, Math.min(other.x, x + labelWidth)),
          other.y - Math.max(y, Math.min(other.y, y + 18))) < other.r + 4,
      );
    });
    // Prefer a clear label even if it has to move to the opposite side.
    // Test each visible line against the label's bounding box using its normal.
    let location: Point | undefined;
    let fewestCrossings = Infinity;
    for (const candidate of available) {
      const { x, y } = candidate;
      let crossings = 0;
      for (const [a, b] of links) {
        if (Math.max(a.x, b.x) < x || Math.min(a.x, b.x) > x + labelWidth ||
            Math.max(a.y, b.y) < y || Math.min(a.y, b.y) > y + 18) continue;
        const dx = b.x - a.x, dy = b.y - a.y;
        const distance = Math.abs(dx * (y + 9 - a.y) - dy * (x + labelWidth / 2 - a.x));
        if (distance <= Math.abs(dx) * 9 + Math.abs(dy) * labelWidth / 2) crossings++;
      }
      if (crossings < fewestCrossings) {
        location = candidate;
        fewestCrossings = crossings;
        if (!crossings) break;
      }
    }
    if (location) labels.push({ ...location, id: node.id, name: node.name, text: label, w: labelWidth });
  }
  return labels;
}
