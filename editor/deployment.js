import { inHealthBar } from "./health.js";

export function escapeText(value) {
  return String(value).replace(/[&<>"']/g, char => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[char]);
}

// The numbered tip touches the physical board boundary on each outer sheet.
export function boardCorners([w, h]) {
  return [
    {id: 1, name: "左下", x: 0, y: 0},
    {id: 2, name: "右下", x: w, y: 0},
    {id: 3, name: "右上", x: w, y: h},
    {id: 4, name: "左上", x: 0, y: h},
  ];
}

export function calibrationTabs(size) {
  return boardCorners(size).map(({id,name,x,y}) => ({
    id: 44+id, name, x: x ? x+12 : -12, y: y ? y-12 : 12,
  }));
}

export function discardPositions({stage, show}) {
  const owners = new Map((stage.health_bars || []).flatMap(bar =>
    bar.tokens.map(token => [token,bar])));
  const previous = new Map([...owners.keys()].map(name => [name,stage.actors[name].start_mm]));
  const drops = [];
  for (const step of show.steps || []) {
    if (step.op !== "move" || !owners.has(step.actor)) continue;
    const bar = owners.get(step.actor);
    if (inHealthBar(bar,previous.get(step.actor)) && !inHealthBar(bar,step.to_mm)) {
      drops.push({name:step.actor,id:stage.actors[step.actor].marker_id,point:step.to_mm});
    }
    previous.set(step.actor,step.to_mm);
  }
  return drops;
}

export function discardSites(drops) {
  const sites = new Map();
  for (const {id, point} of drops) {
    const key = point.join(",");
    if (!sites.has(key)) sites.set(key, {point, ids:[]});
    sites.get(key).ids.push(id);
  }
  return [...sites.values()];
}

const coord = ([x,y]) => `(${Number(x.toFixed(2))}, ${Number(y.toFixed(2))})`;

export function deploymentGuide(bundle, marker) {
  const {stage} = bundle;
  const [w,h] = stage.size_mm;
  const cell = stage.cell_mm;
  const tabs = calibrationTabs(stage.size_mm);
  const healthTokens = new Set((stage.health_bars || []).flatMap(bar => bar.tokens));
  const cards = Object.entries(stage.actors)
    .sort((a,b) => a[1].marker_id-b[1].marker_id)
    .map(([name,a]) => {
      const [x,y] = a.start_mm, [dx,dy] = a.pickup_offset_mm;
      const [mx,my] = a.marker_offset_mm || [0,0];
      return {name, id:a.marker_id, pickup:[x,y], tag:[x-dx,y-dy],
              center:[x-dx-mx,y-dy-my], size:a.print_size_mm};
    });
  const drops = discardPositions(bundle);
  const regions = [...(stage.reserves || []), ...(stage.health_bars || [])];
  const bounds = stage.setup_bounds_mm;
  const scatter = bounds ? `<rect x="${bounds[0][0]}" y="${h-bounds[1][1]}" width="${bounds[1][0]-bounds[0][0]}" height="${bounds[1][1]-bounds[0][1]}" fill="none" stroke="#bb7617" stroke-dasharray="4 2" stroke-width="1.2"/>` : "";
  const layout = regions.map(({name,origin_mm:[x,y],size_mm:[rw,rh]}) =>
    `<rect x="${x}" y="${h-y-rh}" width="${rw}" height="${rh}" class="setup-zone"><title>${escapeText(name)}</title></rect>`).join("");
  const pieces = cards.map(({name,id,pickup:[x,y],tag:[tx,ty],center:[cx,cy],size:[cw,ch]}) =>
    `<g><title>ID ${id} ${escapeText(name)} · 贴纸中心 ${coord([tx,ty])} mm · 吸取点 ${coord([x,y])} mm</title>
      <rect x="${cx-cw/2}" y="${h-cy-ch/2}" width="${cw}" height="${ch}" class="setup-card"/>
      <path d="M${x-3} ${h-y}h6 M${x} ${h-y-3}v6" class="setup-cross"/>
      <text x="${cx}" y="${ty >= cy ? h-cy+ch/2-2 : h-cy-ch/2+8}" font-size="8" text-anchor="middle">${id}</text>
      ${marker(id,tx,h-ty,Math.min(cw,ch),healthTokens.has(name))}
    </g>`).join("");
  const dropDots = discardSites(drops).map(({ids,point:[x,y]}) =>
    `<g class="setup-drop"><circle cx="${x}" cy="${h-y}" r="3"/>
      <text x="${x}" y="${h-y-5}" text-anchor="middle">${ids.length > 1 ? "叠 ×"+ids.length : ids[0]}</text></g>`).join("");
  const diagram = tabs.map(({id,x,y}) => {
    const left = x < 0;
    const py = h-y;
    return `<rect x="${x-12}" y="${py-12}" width="24" height="24" fill="white" stroke="#738373" stroke-width=".6"/>
      ${marker(id,x,py,24)}
      <text x="${x+(left?-16:16)}" y="${py+4}" text-anchor="${left?"end":"start"}">${id}</text>`;
  }).join("");
  return `<div class="deployment">
    <p>面对棋盘，以左下角为 (0, 0)。X 向右，Y 向上。白框内的黑白码按贴纸的落位和朝向绘制。金色十字表示吸取点，红空圈表示弃血落位。</p>
    <svg viewBox="-49 -16 ${w+98} ${h+44}" role="img" aria-label="纸卡定位贴纸和棋盘外侧标定码的俯视摆位">
      <defs><pattern id="deployment-grid" width="${cell*2}" height="${cell*2}" patternTransform="translate(0 ${h}) scale(1 -1)" patternUnits="userSpaceOnUse"><path d="M0 0h${cell}v${cell}H0z M${cell} ${cell}h${cell}v${cell}h-${cell}z" fill="#e5eae0"/></pattern></defs>
      <rect width="${w}" height="${h}" fill="url(#deployment-grid)" stroke="#455d4a"/>
      ${layout}${scatter}${pieces}${dropDots}${diagram}
      <text x="1" y="${h+15}">(0, 0)</text><text x="${w}" y="${h+15}" text-anchor="end">X → ${w} mm</text>
      <text x="2" y="-5">Y ↑ ${h} mm</text>
    </svg>
    <h3>开场纸卡</h3>
    <p>纸卡正面朝上，印品上沿朝 +Y。分开印的定位贴纸按表中中心落位，贴在纸卡上，印品朝向与纸卡一致。</p>
    <p>自动摆位时，纸卡正面朝上、互不重叠，可斜放或倒转。纸边之间留出裁切余量，中间留一块周转空位。吸盘在高位转正，逐张复核后按固定坐标演出。</p>
    ${bounds ? `<p>金色虚线框限定散放吸点，从 ${coord(bounds[0])} 到 ${coord(bounds[1])} mm。请避开吸盘停靠点 ${coord(stage.park_mm)} mm，保留四个角码的白边。框内各点仍需实机预检。</p>` : ""}
    <p>当前每边预留 ${Number(stage.card_margin_mm ?? 0)} mm。可在棋盘设置中修改，纸卡印刷尺寸保持不变。</p>
    <div class="setup-table"><table><caption>棋盘坐标（mm）</caption>
      <thead><tr><th>ID</th><th>纸卡</th><th>吸取点 XY</th><th>贴纸中心 XY</th></tr></thead>
      <tbody>${cards.map(c => `<tr><td>${c.id}</td><td>${escapeText(c.name)}</td><td>${coord(c.pickup)}</td><td>${coord(c.tag)}</td></tr>`).join("")}</tbody>
    </table></div>
    ${drops.length ? `<h3>弃血顺序</h3><p>${drops.map(d=>`ID ${d.id} ${coord(d.point)}`).join(" → ")} mm。开场留空。叠放时后放的血块在上层。</p>` : ""}
    ${bundle.show.reset_after_show ? "<p>演出结束后自动归位，叠放的血块从最上面逐张取回。</p>" : ""}
    <h3>标定码 45–49</h3>
    <p>用现有棋盘。标定码按 100% 打印，核对 50 mm 校尺，沿裁切线保留 24 mm 方片。45、48 紧贴左边外侧，46、47 紧贴右边外侧。上面两片与上边齐平，下面两片与下边齐平。四码的上沿朝 +Y，码面与纸卡共面。</p>
    <ul>${tabs.map(t => `<li>ID ${t.id} · ${t.name}外侧，方片中心 ${coord([t.x,t.y])} mm</li>`).join("")}</ul>
    <div class="setup-tool-tag">
      <svg viewBox="0 0 24 24" role="img" aria-label="吸盘标定码 ID 49">${marker(49,12,12,24)}</svg>
      <p>ID 49 水平固定在吸盘正上方，码面朝上，中心对准吸盘轴线。量出吸盘处于贴纸低位时，49 码面比棋盘码面高多少毫米。</p>
    </div>
    <p>使用镜头档案时允许手机轻微抖动。让四角码和纸卡保持入镜，关闭自动切镜头和可变裁剪，保持棋盘与底座相对固定。自动标定时还须看见吸盘码。每次静止观察时逐帧校正视角，每张卡的位置和角度均需三帧一致。</p></div>`;
}
