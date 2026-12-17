import {escapeText} from "./deployment.js";
import {healthAt} from "./health.js";

const degrees = a => ((a+180)%360+360)%360-180;
const xy = p => p.map(x=>Number(x.toFixed(1))).join(", ");
const turn = a => (a>0?"+":"")+Number(a.toFixed(1))+"°";

export function rowsFor(stage) {
  return Object.entries(stage.actors).map(([name,card])=>({
    name, card, id:card.marker_id,
    blood:stage.health_bars?.some(b=>b.tokens.includes(name)),
  })).sort((a,b)=>a.id-b.id);
}

export function showScore(stage,cards) {
  const bars=(stage.health_bars||[]).map(bar=>{
    const hp=healthAt(bar,name=>cards[stage.actors[name]?.marker_id]?.xy);
    const dots=bar.tokens.map((_,i)=>'<i class="'+(i<hp?"full":"")+'"></i>').join("");
    return `<div class="hp-meter"><b>${escapeText(bar.actor)}</b><span>${dots}</span><strong>${hp}/${bar.tokens.length}</strong></div>`;
  });
  if(stage.discard_stack_mm){
    const [x,y]=stage.discard_stack_mm;
    const ids=(stage.health_bars||[]).flatMap(bar=>bar.tokens).map(n=>stage.actors[n].marker_id)
      .filter(id=>cards[id]&&cards[id].level!==1000&&Math.hypot(cards[id].xy[0]-x,cards[id].xy[1]-y)<=1)
      .sort((a,b)=>(cards[a].level??0)-(cards[b].level??0));
    bars.push(`<small>弃血区 · ${ids.length} 层 ${ids.length?"　底 → 顶　"+ids.join(" → "):""}</small>`);
  }
  return bars.join("");
}

export function detectionList(rows, cards, tags, selected, photo, model) {
  return rows.map(({id,name})=>{
    const p=cards[id], found=photo?!!tags[id]:!!p;
    const warning=!photo && p?.inside===false;
    const value=photo ? (found?"已读码":"未读到") : (p?xy(p.xy):"未定位");
    const extra=photo ? (found?"✓":"—") : p?turn(degrees(-p.angle)):"—";
    return `<button class="detection ${found?(warning?"warn":""):"dim"}" data-id="${id}"
        aria-pressed="${selected===id}" title="${escapeText(name)}">
      <b><i>${String(id).padStart(2,"0")}</i>${escapeText(name)}</b><span>${value}</span>
      <span>${model&&p?turn(degrees(p.angle)):extra}</span></button>`;
  }).join("");
}

export function detail(row, cards, tags, photo, model) {
  if(!row)return "选择纸卡，查看识别位置和目标位置";
  const {id,name,card}=row, p=cards[id];
  const title=`<strong>${escapeText(name)} · ${id}</strong>开场 (${xy(card.start_mm)}) mm<br>`;
  if(photo){
    const quad=tags[id];
    if(!quad)return title+"当前画面未读到此码，请检查白边、反光和遮挡。";
    const px=[0,1].map(i=>Math.round(quad.reduce((v,a)=>v+a[i],0)/4));
    return title+"码中心 ("+px.join(", ")+") px · 亮边指向纸卡上沿";
  }
  if(!p)return title+"暂无可靠坐标，虚线框表示开场目标。";
  const [x,y]=p.xy, [tx,ty]=card.start_mm;
  return title+(p.inside===false?"吸点越界 · ":"")+(model?"当前":"测得")+" "+turn(degrees(p.angle))
    +" · 距开场 "+Math.hypot(tx-x,ty-y).toFixed(1)+" mm · 转正 "+turn(degrees(-p.angle));
}

export function outlines(image, rows, selected) {
  const ids=new Set(rows.map(r=>r.id));
  const [width,height]=image.size, u=width/1000;
  const labels=[];
  return Object.entries(image.tags).map(([key,q])=>{
    const id=Number(key), active=id===selected;
    const color=active?"#ffdb69":id===49?"#edaffa":id>=45?"#8accff":ids.has(id)?"#66ffcc":"#fff";
    const [x,y]=[0,1].map(i=>q.reduce((v,a)=>v+a[i],0)/4);
    const a=(q[0][0]+q[1][0])/2, b=(q[0][1]+q[1][1])/2;
    const len=Math.hypot(a-x,b-y)||1;
    const radius=Math.max(...q.map(([px,py])=>Math.hypot(px-x,py-y)));
    let lx,ly;
    for(let attempt=0;attempt<20;attempt++){
      const theta=-Math.PI/2+attempt*Math.PI*.61;
      const r=radius+(17+Math.floor(attempt/7)*18)*u;
      lx=Math.max(u*19,Math.min(width-u*19,x+Math.cos(theta)*r));
      ly=Math.max(u*14,Math.min(height-u*14,y+Math.sin(theta)*r));
      if(labels.every(p=>Math.abs(lx-p[0])>42*u||Math.abs(ly-p[1])>25*u))break;
    }
    labels.push([lx,ly]);
    return `<g ${ids.has(id)?'data-id="'+id+'"':""} fill="${color}" stroke-linejoin="round">
      <path d="M${x} ${y}L${lx} ${ly}" stroke="#132920" stroke-width="${3*u}"/>
      <path d="M${x} ${y}L${lx} ${ly}" stroke="${color}" stroke-width="${1.5*u}"/>
      <polygon points="${q.map(p=>p.join(",")).join(" ")}" stroke="#10271f" stroke-width="${5*u}" fill-opacity=".08"/>
      <polygon points="${q.map(p=>p.join(",")).join(" ")}" stroke="${color}" stroke-width="${(active?4:2)*u}" fill-opacity="${active?.45:.13}"/>
      <path d="M${q[0].join(" ")}L${q[1].join(" ")}" stroke="${color}" stroke-width="${5*u}"/>
      <circle cx="${a+5*u*(a-x)/len}" cy="${b+5*u*(b-y)/len}" r="${3*u}"/>
      <rect x="${lx-16*u}" y="${ly-11*u}" width="${32*u}" height="${22*u}" rx="${5*u}" stroke="#10271f" stroke-width="${1.6*u}"/>
      <text x="${lx}" y="${ly+5*u}" font-family="monospace" font-weight="bold" font-size="${15*u}" text-anchor="middle" fill="#13281f">${key}</text>
    </g>`;
  }).join("");
}

export function mapBase(stage, rows) {
  const [w,h]=stage.size_mm,c=stage.cell_mm;
  const defs=rows.map(({id,card})=>{
    const [cw,ch]=card.print_size_mm;
    return card.image?.startsWith("data:image/png;base64,")?
      `<image id="cardArt${id}" href="${escapeText(card.image)}" x="${-cw/2}" y="${-ch/2}" width="${cw}" height="${ch}"/>`:"";
  }).join("");
  const bounds=stage.setup_bounds_mm;
  const limit=bounds?`<rect x="${bounds[0][0]}" y="${h-bounds[1][1]}" width="${bounds[1][0]-bounds[0][0]}" height="${bounds[1][1]-bounds[0][1]}" fill="none" stroke="#ebbf70" stroke-dasharray="4 2"/>`:"";
  const slots=rows.map(({card,id})=>{
    const [x,y]=card.start_mm, [dx,dy]=card.pickup_offset_mm,[mx,my]=card.marker_offset_mm??[0,0], [cw,ch]=card.print_size_mm;
    return `<g transform="translate(${x-dx-mx} ${h-y+dy+my})">
      <rect x="${-cw/2}" y="${-ch/2}" width="${cw}" height="${ch}" fill="#12271f" fill-opacity=".18" stroke="#c4d4bc" stroke-width=".8" stroke-dasharray="2 2"/>
      <text fill="#d0decb" font-size="9" text-anchor="middle" y="3">${id}</text></g>`;
  }).join("");
  return `<defs>${defs}<pattern id="liveGrid" width="${2*c}" height="${2*c}" patternUnits="userSpaceOnUse" patternTransform="translate(0 ${h}) scale(1 -1)"><rect width="${2*c}" height="${2*c}" fill="#385548"/><path fill="#415f4c" d="M0 0h${c}v${c}H0zM${c} ${c}h${c}v${c}h-${c}z"/></pattern></defs>
    <rect width="${w}" height="${h}" fill="url(#liveGrid)" stroke="#94a88c"/>
    <g fill="#c1d4c6" font-size="8"><text x="-3" y="${h+11}">0</text><text x="${w}" y="${h+11}" text-anchor="end">X · ${w} mm</text><text x="${w}" y="-5" text-anchor="end">Y · ${h} mm</text></g>
    ${limit}${slots}<g id="plot"></g>`;
}

export function plot(stage, rows, cards, selected, arm) {
  const h=stage.size_mm[1];
  const drawn=rows.filter(r=>cards[r.id]).sort((a,b)=>(cards[a.id].level||0)-(cards[b.id].level||0));
  const shapes=drawn.map(({id,card,blood})=>{
    const {xy:[x,y],angle,inside}=cards[id];
    const [dx,dy]=card.pickup_offset_mm,[mx,my]=card.marker_offset_mm??[0,0],[w,ch]=card.print_size_mm;
    const active=selected===id;
    const border=inside===false?"#ff8455":active?"#ffd464":"#80ebc1";
    return `<g data-id="${id}" transform="translate(${x} ${h-y})">
      <g transform="rotate(${-angle}) translate(${-dx-mx} ${dy+my})">
        <rect width="${w}" height="${ch}" x="${-w/2}" y="${-ch/2}" fill="${blood?"#bc4237":"#fcf9e9"}" stroke="${border}" stroke-width="${active?2.3:1}"/>
        ${card.image?`<use href="#cardArt${id}"/>`:""}
        <path transform="translate(0 ${-ch/2})" d="M-5 1L0 -5L5 1Z" fill="${border}" stroke="#172d24" stroke-width=".5"/>
      </g>
      <circle r="7" fill="#142b25" stroke="${border}" stroke-width="1.2"/>
      <text y="2.6" fill="${border}" font-weight="bold" font-size="7.5" text-anchor="middle">${id}</text></g>`;
  }).join("");
  const goal=rows.find(r=>r.id===selected)?.card.start_mm, pos=cards[selected]?.xy;
  const line=goal&&pos?`<g stroke="#ffdb69" stroke-width="1.5" pointer-events="none">
    <path d="M${pos[0]} ${h-pos[1]}L${goal[0]} ${h-goal[1]}" stroke-dasharray="4 2"/>
    <circle cx="${goal[0]}" cy="${h-goal[1]}" r="5" fill="none"/></g>`:"";
  const cup=arm?`<g transform="translate(${arm[0]} ${h-arm[1]})" stroke="#fff" stroke-width="1.4" fill="none" pointer-events="none"><circle r="10"/><path d="M-5 0H5M0 -5V5"/></g>`:"";
  return shapes+line+cup;
}

export function replayAt(events, rows, t) {
  let i=0;
  while(i+1<events.length && events[i+1].time_s<=t)i++;
  const f=events[i],n=events[i+1]??f;
  const ratio=n.time_s>t&&["move_xy","rotate"].includes(n.action)?(t-f.time_s)/(n.time_s-f.time_s):0;
  const mix=(a,b)=>a.map((v,k)=>v+ratio*(b[k]-v));
  const cards={};
  for(const {name,id} of rows){
    const a=f.angles?.[name]??0,b=n.angles?.[name]??a;
    cards[id]={xy:mix(f.actors[name],n.actors[name]),angle:a+(b-a)*ratio,
      level:f.held===name?1000:f.stack_height_mm?.[name]??0};
  }
  return {cards,arm:mix(f.arm,n.arm),frame:f};
}
