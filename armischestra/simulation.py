"""A shared, deterministic tabletop for the arm, camera and rehearsal clock."""

import json
import math
from pathlib import Path

from .motion import Point
from .show import HealthBar
from .vision import MarkerMissing


class Simulation:
    """Board XY is measured in mm from the bottom left, at each card's pickup point."""

    def __init__(self, width_mm, height_mm, actors: dict[str, Point], health_bars: tuple[HealthBar, ...] = (),
                 *, angles=None, park=None):
        if not all(math.isfinite(n) and n > 0 for n in (width_mm, height_mm)):
            raise ValueError("舞台宽、高必须是正数")
        self.width_mm = width_mm
        self.height_mm = height_mm
        self.actors = dict(actors)
        self.health_bars = health_bars
        for point in self.actors.values():
            self._check_point(point)
        self.position = park or Point(0, 0)
        self.angles = dict(angles or {})
        self.wrist = 0.0
        self.level = "high"
        self.offset_mm = 0
        self.elevations = dict.fromkeys(self.actors, 0)
        self.held = None
        self.pump_mode = "release"
        self.time_s = 0.0
        self.events = []
        self.caption = ""
        self._record("start", "排练开始")

    def _check_point(self, point):
        if not (0 <= point.x <= self.width_mm and 0 <= point.y <= self.height_mm):
            raise ValueError(f"坐标超出棋盘范围 {point}")

    def _record(self, action, detail):
        self.events.append({
            "action": action, "detail": detail, "time_s": self.time_s,
            "arm": [self.position.x, self.position.y], "height": self.level,
            "pump": self.pump_mode, "held": self.held, "cue": self.caption,
            "actors": {name: [p.x, p.y] for name, p in self.actors.items()},
            "stack_height_mm": dict(self.elevations),
            "angles": dict(self.angles), "wrist": self.wrist,
            "health": {bar.actor: bar.remaining(self.actors) for bar in self.health_bars},
        })

    def locate(self, actor, *, height_mm=0):
        if actor not in self.actors:
            raise LookupError(f"相机未找到角色 {actor!r}")
        point = self.actors[actor]
        if any(p == point and self.elevations[name] > height_mm for name, p in self.actors.items()):
            raise MarkerMissing(f"「{actor}」的标记被上一层血块挡住")
        self._record("locate", actor)
        return point

    def move_xy(self, x, y):
        target = Point(x, y)
        self._check_point(target)
        if self.level != "high":
            raise RuntimeError("横移前需要先升高吸盘")
        dx, dy = x - self.position.x, y - self.position.y
        if self.held is not None:
            card = self.actors[self.held]
            destination = Point(card.x + dx, card.y + dy)
            self._check_point(destination)
            self.actors[self.held] = destination
        self.time_s += math.hypot(dx, dy) / 100.0
        self.position = target
        self._record("move_xy", f"({x:g}, {y:g}) mm")

    def rotate(self, target):
        """Rotate the paper around the actual suction point, including an off-centre pick."""
        if self.level != "high":
            raise RuntimeError("转腕前需抬至高位")
        delta = target - self.wrist
        if self.held:
            card = self.actors[self.held]
            dx, dy = card.x - self.position.x, card.y - self.position.y
            c, s = math.cos(math.radians(delta)), math.sin(math.radians(delta))
            self.actors[self.held] = Point(self.position.x + c*dx - s*dy, self.position.y + s*dx + c*dy)
            self.angles[self.held] = self.angles.get(self.held, 0) + delta
        self.time_s += abs(delta) / 90
        self.wrist = target
        self._record("rotate", f"{delta:+.1f}°")

    def push_xy(self, x, y, *, object_at: Point):
        if self.level != "low" or self.held is not None or self.pump_mode != "release":
            raise RuntimeError("纸片推移需要低位、气泵释放且吸盘空载")
        target = Point(x, y)
        self._check_point(target)
        actors = [name for name, p in self.actors.items()
                  if math.hypot(p.x - object_at.x, p.y - object_at.y) <= 1]
        if len(actors) != 1:
            raise RuntimeError(f"推移起点有 {len(actors)} 个可定位物件，应为 1 个")
        actor = actors[0]
        dx, dy = x-self.position.x, y-self.position.y
        card = self.actors[actor]
        destination = Point(card.x+dx, card.y+dy)
        self._check_point(destination)
        self.actors[actor] = destination
        self.position = target
        self.time_s += math.hypot(dx, dy) / 100.0
        self._record("move_xy", f"低位推「{actor}」至 ({x:g}, {y:g}) mm")

    def set_height(self, level, *, offset_mm=0):
        if level not in ("high", "low"):
            raise ValueError(f"未知高度 {level!r}")
        if self.level != level:
            self.time_s += 0.25
        self.level = level
        self.offset_mm = offset_mm
        self._record("set_height", level)

    def pump(self, mode):
        if mode not in ("suck", "release", "blow"):
            raise ValueError(f"未知气泵指令 {mode!r}")
        if mode == "suck" and self.held is None:
            if self.level != "low":
                raise RuntimeError("吸取前需要先降低吸盘")
            candidates = [
                name for name, p in self.actors.items()
                if math.hypot(p.x - self.position.x, p.y - self.position.y) <= 1.0
                and math.isclose(self.elevations[name], self.offset_mm)
            ]
            if len(candidates) != 1:
                raise RuntimeError(f"吸盘接触范围内有 {len(candidates)} 个吸取点，应为 1 个")
            self.held = candidates[0]
        elif mode in ("release", "blow") and self.held is not None:
            if self.level != "low":
                raise RuntimeError("释放角色前需要先降低吸盘")
            self.elevations[self.held] = self.offset_mm
            self.held = None
        self.pump_mode = mode
        self._record("pump", mode)

    def wait(self, seconds):
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError("等待时间必须是非负有限数")
        self.time_s += seconds
        self._record("wait", f"{seconds:g} s")

    def cue(self, text):
        self.caption = text
        self._record("cue", text)

    def write_replay(self, path, cell_mm=25, title="棋盘小剧场", labels=None, cards=None, reserves=None,
                     *, review=None):
        """Write a standalone browser player, with linearly interpolated XY moves."""
        if not math.isfinite(cell_mm) or cell_mm <= 0:
            raise ValueError("格距必须是有限正数")
        bars = [{"name": b.name, "actor": b.actor, "tokens": b.tokens,
                 "origin_mm": [b.origin.x, b.origin.y], "size_mm": [b.size.x, b.size.y]}
                for b in self.health_bars]
        data = {"health_bars": bars, "title": title, "width": self.width_mm, "height": self.height_mm,
                "cell": cell_mm, "labels": labels or {}, "frames": self.events, "cards": cards or {},
                "reserves": reserves or [], "review": review}
        payload = json.dumps(data, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
        Path(path).write_text(_PLAYER.replace("/*REPLAY*/", payload), encoding="utf-8")


_PLAYER = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>棋盘小剧场</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#162521;color:#f3eece;font:16px/1.5 system-ui,sans-serif}
main{max-width:900px;margin:auto;padding:clamp(12px,3vw,32px)}h1{font:600 clamp(22px,4vw,32px)/1.2 Georgia,serif;margin:0 0 14px}
canvas{width:100%;height:auto;display:block;background:#233c32;border-radius:8px}
#health{display:flex;gap:.65em 1.8em;flex-wrap:wrap;font-weight:600;color:#ffdecd}
#health:not(:empty){margin-top:12px}
#cue{min-height:2em;margin:12px 0 4px;font-size:1.2em}footer{display:flex;align-items:center;gap:12px}
button{border:0;background:#f0c86c;color:#25271f;border-radius:4px;padding:6px 15px;font:inherit}
input{flex:1;min-width:25px;accent-color:#f0c86c}output{font-variant-numeric:tabular-nums}
button,select,summary{cursor:pointer}button:hover,select:hover{filter:brightness(1.18)}
select,nav button{background:#28443b;color:#fbf6db;border:1px solid #537065;border-radius:6px;padding:6px 9px;font:inherit}
nav{display:flex;gap:7px;flex-wrap:wrap;margin:14px 0}nav button.current{color:#fed478;border-color:#fed478}
section{padding:14px 0;border-top:1px solid #496357;margin-top:16px;font-size:15px;color:#e6e8db}
section p{margin:6px 0 12px}details{margin:12px 0}summary,#mode{color:#f0c86c;font-weight:600}
details img{display:block;width:100%;margin-top:10px}details{overflow:auto}
table{width:100%;font-size:14px;font-variant-numeric:tabular-nums;border-collapse:collapse;white-space:nowrap}
td,th{border-bottom:1px solid #39554a;text-align:left;padding:6px 9px}
#mode{font-size:14px;letter-spacing:.12em;margin-bottom:8px}
#state{margin-left:auto;color:#c7dace;font-weight:400}#health{font-size:15px}
@media(max-width:600px){footer{flex-wrap:wrap;gap:8px}footer output{font-size:13px}#state{margin-left:0}#cue{font-size:16px}}
</style><main><div id="mode" hidden>离线模拟　/　实拍角点与示例散放</div><h1></h1><nav hidden></nav><canvas aria-label="机械臂与演员在棋盘上的位置"></canvas>
<div id="health" aria-label="双方剩余血量"></div><p id="cue"></p><footer><button id="play">播放</button><input type="range" aria-label="回放进度" id="seek" min="0" max="10000" step="1" value="0"><select id="speed" aria-label="播放速度"><option value="1">1×</option><option value="2">2×</option><option value="4">4×</option><option value="8">8×</option><option value="16">16×</option></select><output></output></footer>
<section id="review" hidden><p id="result"></p><p id="limits"></p>
<details><summary>查看现场原图和识别结果</summary><img id="photo" alt="原始手机照片"><p id="source"></p></details>
<details><summary>逐卡核对实拍数据和示例角度</summary><p>位置从棋盘左下角量起，单位为毫米。P95 为各帧吸点与中位位置的距离分位数。缺少样本的纸卡借用其他码的抖动和漏检记录。</p>
<table><thead><tr><th>编号 / 纸卡</th><th>有效帧</th><th>实拍 XY</th><th>P95</th><th>模拟起点</th><th>起始角度</th><th>误差来源</th></tr></thead><tbody id="cards"></tbody></table></details>
<details><summary>查看 24 组随机散放测试</summary><p id="scatter"></p>
<table><thead><tr><th>种子</th><th>理想定位</th><th>实拍误差</th><th>误差测试详情</th></tr></thead><tbody id="seeds"></tbody></table></details>
<details><summary>查看全部起始帧测试</summary><p id="windows"></p>
<table><thead><tr><th>片段</th><th>起始帧</th><th>吸放次数</th><th>结果</th><th>说明</th></tr></thead><tbody id="runs"></tbody></table></details></section>
</main><script type="application/json" id="data">/*REPLAY*/</script><script>
"use strict";
const data=JSON.parse(document.querySelector("#data").textContent);
const frames=data.frames, end=frames[frames.length-1].time_s;
const canvas=document.querySelector("canvas"), ctx=canvas.getContext("2d");
const button=document.querySelector("#play"), seek=document.querySelector("#seek");
const review=data.review,speed=document.querySelector("#speed"),chapters=[];
const state=document.createElement("span");state.id="state";
document.title=document.querySelector("h1").textContent=data.title;
const pad=44, scale=Math.min(760/data.width,480/data.height);
const w=data.width*scale,h=data.height*scale;
canvas.width=Math.ceil(w)+pad*2;canvas.height=Math.ceil(h)+pad*2;
seek.disabled=end===0;
let t=0,running=false,last=0;
const color=["#f7c566","#f09387","#77d8d2","#cbc0ef"];
const artwork=new Map();
for(const [id,card] of Object.entries(data.cards)){
  if(!card.image)continue;
  const img=new Image();artwork.set(id,img);img.onload=()=>draw();img.src=card.image;
}
const healthTokens=new Set(data.health_bars.flatMap(bar=>bar.tokens));
const scoreLabels=data.health_bars.map(()=>{
  const label=document.createElement("span");document.querySelector("#health").append(label);return label;
});
if(review){
  const q=id=>document.getElementById(id);
  const row=(table,values)=>{
    const tr=document.createElement("tr");
    for(const value of values){const td=document.createElement("td");td.textContent=value;tr.append(td)}
    q(table).append(tr);
  };
  const r=review.replay,c=review.frames,o=review.outcomes,b=review.windows;
  q("health").append(state);speed.value="4";q("mode").hidden=q("review").hidden=false;
  q("result").textContent="第 "+r.session+" 段 · 从第 "+r.start+" 帧开始模拟。摆位 "+r.setup_moves+" 次，演出 "+r.show_moves+" 次，归位 "+r.reset_moves+" 次。扣除每边 2 mm 裁切余量后，最小间隙 "+r.min_gap_mm+" mm。归位最大偏差 "+r.final_mm+" mm / "+r.final_deg+"°。";
  q("limits").textContent="金色虚线框限制散放吸点。正面朝上，纸边分开，右上方给吸盘留空。示例使用模拟位置和虚拟时间。实机低位可达性、吸放与叠纸稳定性仍需现场验证。";
  q("limits").textContent+=" 手动摆到开场位时，另一次无相机模拟完成了 "+review.manual_opening.transfers+" 次吸放和最终停靠。";
  q("photo").src=review.photo;
  q("source").textContent="原图识别到 "+review.photo_ids.join("、")+"。"+review.photo_status+"。另有 "+c.frames+" 帧角点记录，其中 "+c.anchors+" 帧四角齐全，"+c.solved+" 帧通过投影检查，"+c.tool_with_anchors+" 帧同时读到四角和机头码。多帧估算的 10 号历史位置距最近的低位无解点约 "+review.boundary.distance_mm+" mm，已排除在散放范围外。";
  const pv=review.simulated_projection;
  q("source").textContent+=" 使用 "+pv.views+" 个实拍视角投影 12 张模拟纸卡，角点取整再反算，95% 的吸点偏差不超过 "+pv.p95_mm+" mm，95% 的角度偏差不超过 "+pv.p95_deg+"°。此项仅检查坐标计算。";
  q("scatter").textContent="随机位置与角度，正面朝上，互不重叠。同一批布局中，理想定位完成 "+review.scatter_done.ideal+" 组，叠加第一段实拍偏差和漏检后完成 "+review.scatter_done.recorded+" 组。吸取模拟使用 1 mm 半径。各组共用同一段数据。";
  const describe=v=>v.status==="completed"?"完成":v.status==="end_of_recording"?"记录用尽":"未完成";
  for(const v of review.scatter_cases)row("seeds",[v.seed,describe(v.ideal),describe(v.recorded),
    v.recorded.reason||("归位误差 "+v.recorded.final_mm+" mm / "+v.recorded.final_deg+"°")]);
  for(const [id,v] of Object.entries(review.cards)){
    row("cards",[id+" "+v.name,v.samples,v.x==null?"—":v.x+", "+v.y,v.p95_mm??"—",v.simulated_xy.join(", "),v.initial_angle+"° · "+(v.measured_angle?"实拍":"模拟"),"ID "+v.noise_from_id]);
  }
  q("windows").textContent="在 "+b.windows+" 个 36 帧窗口中，对同一组常见码做对比。同时识别通过 "+b.same_frame+" 段，分卡复核通过 "+b.per_card+" 段。全程测试有 "+(o.completed||0)+" 组完成、"+(o.stopped||0)+" 组拦截、"+(o.end_of_recording||0)+" 组录像数据用尽。起始帧从 0 计数，测试片段彼此有重叠，不能据此估算实机成功率。";
  for(const v of review.trials)row("runs",[v.session,v.start,v.transfers,
    {completed:"完成",stopped:"拦截",simulation_failed:"模拟失败",end_of_recording:"记录用尽"}[v.status],
    v.status==="completed"?"归位误差 "+v.final_mm+" mm / "+v.final_deg+"°":v.status==="end_of_recording"?"剩余帧数不足":v.reason]);
  const nav=document.querySelector("nav");nav.hidden=false;
  function chapter(label,frame){
    if(!frame)return;
    const target=frame.time_s, el=document.createElement("button");
    el.textContent=label;el.onclick=()=>{
      if(running)button.click();
      t=target;button.textContent=t>=end?"重播":"播放";draw();
    };
    nav.append(el);chapters.push({el,target});
  }
  chapter("散放与转正",frames[0]);
  chapter("开场",frames.find(f=>f.action==="cue"&&!f.detail.startsWith("摆放「")));
  chapter("四层弃血",frames.find(f=>Math.max(...Object.values(f.stack_height_mm))>=1.5&&!f.held));
  chapter("自动归位",frames.find(f=>f.action==="cue"&&f.detail.includes("纸卡自动归位")));
  chapter("最终位置",frames[frames.length-1]);
}
function dot(x,y,r,fill){ctx.beginPath();ctx.arc(x,y,r,0,Math.PI*2);ctx.fillStyle=fill;ctx.fill()}
function draw(){
  let i=0;while(i+1<frames.length && frames[i+1].time_s<=t)i++;
  const f=frames[i],n=frames[i+1];
  const s=n && ["move_xy","rotate"].includes(n.action)?(t-f.time_s)/(n.time_s-f.time_s):0;
  const mix=(a,b)=>[a[0]+(b[0]-a[0])*s,a[1]+(b[1]-a[1])*s];
  const xy=([x,y])=>[pad+x*scale,pad+h-y*scale];
  const actorPosition=id=>mix(f.actors[id],n?n.actors[id]:f.actors[id]);
  ctx.clearRect(0,0,canvas.width,canvas.height);ctx.fillStyle="#3e5747";ctx.fillRect(pad,pad,w,h);
  const cell=data.cell*scale;
  // Draw individual cells only while they are large enough to resolve on this canvas.
  if(cell>=3){
    for(let row=0;row*cell<h;row++){
      for(let col=row%2;col*cell<w;col+=2){
        const ch=Math.min(cell,h-row*cell);
        ctx.fillStyle="#50674f";ctx.fillRect(pad+col*cell,pad+h-row*cell-ch,Math.min(cell,w-col*cell),ch);
      }
    }
  }
  if(review){
    const [[x0,y0],[x1,y1]]=review.bounds,[left,top]=xy([x0,y1]);
    ctx.save();ctx.strokeStyle="#efc465";ctx.setLineDash([7,5]);ctx.lineWidth=1.5;
    ctx.strokeRect(left,top,(x1-x0)*scale,(y1-y0)*scale);ctx.restore();
    chapters.forEach(({el,target},idx)=>el.classList.toggle("current",t>=target&&(!chapters[idx+1]||t<chapters[idx+1].target)));
    const pile=Object.keys(f.stack_height_mm).filter(id=>id!==f.held&&f.stack_height_mm[id]>0).length;
    state.textContent=(f.held?"吸持 "+f.held:f.pump==="blow"?"短吹":"空载")+" · "+(f.height==="high"?"高位":"低位")+(pile?" · 弃血 "+(pile+1)+" 层":"");
  }
  for(const zone of data.reserves){
    const [x,y]=zone.origin_mm,[zw,zh]=zone.size_mm;
    const left=pad+x*scale, top=pad+h-(y+zh)*scale;
    ctx.save();ctx.setLineDash([5,4]);ctx.strokeStyle="#e4c67a";ctx.strokeRect(left,top,zw*scale,zh*scale);
    ctx.font="12px sans-serif";ctx.textAlign="left";ctx.fillStyle="#f8e4a6";ctx.fillText(zone.name,left+4,top+14);ctx.restore();
  }
  data.health_bars.forEach((bar,index)=>{
    const [x,y]=bar.origin_mm,[width,height]=bar.size_mm;
    const [left,top]=xy([x,y+height]);
    ctx.strokeStyle="#f3bab5";ctx.lineWidth=2;ctx.strokeRect(left,top,width*scale,height*scale);
    const hp=bar.tokens.filter(id=>{
      const [px,py]=actorPosition(id);return px>=x&&px<=x+width&&py>=y&&py<=y+height;
    }).length;
    scoreLabels[index].textContent=bar.actor+" "+hp+" / "+bar.tokens.length+(hp===0?"（血量耗尽）":"");
  });
  ctx.font="14px sans-serif";ctx.fillStyle="#d7dfcc";ctx.textAlign="center";
  ctx.fillText("0",pad,pad+h+22);ctx.fillText(data.width+" mm  X",pad+w-15,pad+h+22);
  ctx.fillText("Y  "+data.height+" mm",pad+10,pad-12);
  let k=0;
  const layer=id=>id===f.held?Infinity:(f.stack_height_mm?.[id]??0);
  for(const id of Object.keys(f.actors).sort((a,b)=>layer(a)-layer(b))){
    const [x,y]=xy(actorPosition(id));
    const art=artwork.get(id),card=data.cards[id];
    const a=f.angles?.[id]??0,b=n?.angles?.[id]??a;
    ctx.save();ctx.translate(x,y);ctx.rotate(-(a+(b-a)*s)*Math.PI/180);
    if(review && card){
      const [cw,ch]=card.print_size_mm;
      ctx.fillStyle=healthTokens.has(id)?"#ca4133":"#fff9e9";
      ctx.fillRect(-cw*scale/2,-ch*scale/2,cw*scale,ch*scale);
    }
    if(art && art.naturalWidth){
      const [width,height]=card.print_size_mm;
      const [mx,my]=card.marker_offset_mm??[0,0];
      const [dx,dy]=card.pickup_offset_mm;
      const factor=scale*Math.min(width/art.naturalWidth,height/art.naturalHeight);
      const aw=art.naturalWidth*factor,ah=art.naturalHeight*factor;
      ctx.drawImage(art,-(dx+mx)*scale-aw/2,(dy+my)*scale-ah/2,aw,ah);
    }else if(healthTokens.has(id)){
      const [width,height]=card?.print_size_mm??[16,16];
      ctx.fillStyle="#e8423a";ctx.fillRect(-width*scale/2,-height*scale/2,width*scale,height*scale);
    }else if(!review){dot(0,0,12,color[k++%color.length])}
    if(review && card){
      const [dx,dy]=card.pickup_offset_mm,short=Math.min(...card.print_size_mm);
      const u=(healthTokens.has(id)?Math.min(12,short*.48):Math.min(18,short*.75))*scale/6;
      ctx.translate(-dx*scale,dy*scale);ctx.fillStyle="#fff";ctx.fillRect(-4*u,-4*u,8*u,8*u);
      ctx.fillStyle="#111";
      review.markers[card.marker_id].forEach((row,j)=>row.forEach((bit,i)=>{
        if(!bit)ctx.fillRect((i-3)*u,(j-3)*u,u+.15,u+.15);
      }));
    }
    ctx.restore();
    if(review){
      const ly=y-Math.min(...card.print_size_mm)*scale/2-3;
      ctx.font="bold 13px sans-serif";ctx.textAlign="center";ctx.fillStyle="#fff6dc";
      ctx.strokeStyle="#12291e";ctx.lineWidth=3;
      ctx.strokeText(card.marker_id,x,ly);ctx.fillText(card.marker_id,x,ly);
      continue;
    }
    if(healthTokens.has(id))continue;
    ctx.font="bold 15px sans-serif";ctx.lineWidth=4;ctx.strokeStyle="#203629";ctx.textAlign="center";
    const label=data.labels[id]??id;
    const lx=Math.max(30,Math.min(canvas.width-30,x)),ly=y+((y-pad<25)?29:-18);
    ctx.strokeText(label,lx,ly);ctx.fillStyle="#fff6dc";ctx.fillText(label,lx,ly);
  }
  const [x,y]=xy(mix(f.arm,n?n.arm:f.arm)),radius=f.height==="high"?18:12;
  ctx.strokeStyle="#fff8db";ctx.lineWidth=2;ctx.beginPath();ctx.arc(x,y,radius,0,Math.PI*2);ctx.stroke();
  ctx.beginPath();ctx.moveTo(x-5,y);ctx.lineTo(x+5,y);ctx.moveTo(x,y-5);ctx.lineTo(x,y+5);ctx.stroke();
  document.querySelector("#cue").textContent=f.cue||(review?"12 张纸卡 · 正面朝上，位置和方向可不同":"排练就绪");
  document.querySelector("output").textContent=t.toFixed(1)+" / "+end.toFixed(1)+" s";
  seek.value=end?Math.round(t/end*10000):0;seek.setAttribute("aria-valuetext",t.toFixed(1)+" 秒");
}
function tick(now){
  if(!running)return;
  t=Math.min(end,t+(now-last)*Number(speed.value)/1000);last=now;draw();
  if(t>=end){running=false;button.textContent="重播"}else{raf=requestAnimationFrame(tick)}
}
let raf=0;
button.onclick=()=>{
  if(running){running=false;cancelAnimationFrame(raf);button.textContent="播放";return}
  if(t>=end)t=0;running=true;button.textContent="暂停";last=performance.now();raf=requestAnimationFrame(tick);
};
seek.oninput=()=>{
  t=Number(seek.value)/10000*end;last=performance.now();
  if(!running)button.textContent=t===end?"重播":"播放";draw();
};
draw();
</script></html>"""
