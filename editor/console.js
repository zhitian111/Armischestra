import {escapeText as esc} from "./deployment.js";
import {rowsFor, detectionList, detail, outlines, mapBase, plot, replayAt, showScore} from "./vision-view.js";

const $ = id => document.getElementById(id);
const titles = {
  status:"读取状态", preview:"相机取景", scan:"识别纸卡", register:"自动标定 XY",
  preflight:"路线预检", arrange:"仅摆位", perform:"固定坐标演出", full:"摆位并演出",
};
const labels = {running:"执行中",stopping:"正在停止",cancelled:"任务已中止",failed:"未完成",done:"已完成"};
const needsLens = new Set(["preview","scan","register","arrange","full"]);
const needsMap = new Set(["preflight","arrange","perform","full"]);
const busy = job=>["running","stopping"].includes(job.state);
const fields = [
  ["控制器与手机"],
  ["host","控制器 IPv4","text"],["camera_source","视频流地址或 USB 编号","text","stream"],
  ["user_index","User 编号"],["tool_index","Tool 编号"],["speed_l_percent","接触速度 %"],
  ["transit_speed_l_percent","高位平移速度 %"],["arm.high_z_mm","高位 Z · mm"],["arm.low_z_mm","低位 Z · mm"],
  ["吸放与叠层"],
  ["arm.stack_card_thickness_mm","单张厚度 · mm"],["arm.grip_seconds","吸取等待 · 秒"],
  ["arm.release_seconds","释放等待 · 秒"],["arm.blow_seconds","短吹 · 秒（≤ 0.04）"],
  ["auto_xy.tag_height_at_low_mm","低位 49 码高度 · mm"],["auto_xy.sample_span_mm","标定边长 · mm"],
];
export function parsePairs(text){
  return text.trim()?text.trim().split(/\r?\n/).map((s,i)=>{
    const nums=s.trim().split(/[，,\s]+/).map(Number);
    if(nums.length!==4||!nums.every(Number.isFinite))throw Error("第 "+(i+1)+" 行需填写四个数");
    return {board_mm:nums.slice(0,2),arm_mm:nums.slice(2)};
  }):[];
}

async function request(endpoint, data, previous="",resume=false){
  const headers={"X-Armischestra":"console","X-Image-Id":previous};
  if(resume)headers["X-Resume-Project"]="1";
  const options={headers,cache:"no-store"};
  if(data){
    headers["Content-Type"]="application/json";
    Object.assign(options,{method:"POST",body:JSON.stringify(data)});
  }
  const res=await fetch("/api/console/"+endpoint,options);
  if(!res.headers.get("content-type")?.includes("application/json"))
    throw Error("控制服务未响应，请检查是否启动了新版编辑器");
  const result=await res.json();
  if(!res.ok)throw Error(result.error||"控制请求未完成");
  return result;
}

export function setupConsole(getProject, pauseEditor) {
  let project,rows,settings,job={id:0,state:"idle"},open=false,live=false,waiting=false;
  let selected=null,photo=true,source={},record=null,demo=null,clock=0,playing=false;
  let pending="",lastTick=0,raf=0,timer=0,epoch=0,imageId="",polling=false,ignored=0;
  const panel=$("console"),overlay=$("overlay");
  const error=message=>{
    $("consoleError").textContent=message||"";
    $("consoleError").hidden=!message;
  };
  const show=(id,value)=>{$(id).hidden=!value};
  const press=(id,value)=>$(id).setAttribute("aria-pressed",String(value));
  const actButtons=[...panel.querySelectorAll("[data-action]")];

  function buttons(){
    const active=live&&busy(job),locked=waiting||active;
    panel.dataset.live=live;
    panel.dataset.running=active;
    press("offlineMode",!live);press("liveMode",live);
    show("toolsOffline",!live);show("toolsLive",live);show("liveCommands",live);
    show("playback",!!demo);
    $("offlineMode").disabled=locked;
    $("liveMode").disabled=locked||!settings;
    $("controlToggle").disabled=active||(live&&waiting);
    $("settings").disabled=locked;
    $("loadPhoto").disabled=waiting||settings?.photo===false;
    $("simulate").disabled=waiting;
    $("stopJob").disabled=!active||job.state==="stopping";
    $("stopJob").textContent=job.state==="stopping"?"正在停止…":job.action==="preview"&&active?"■ 停止取景":"■ 停止任务";
    $("deployment").disabled=active;
    if(!live){
      $("connection").textContent=waiting?"正在处理本机数据…":"仅用本机数据 · 不连接设备";
      return;
    }
    const {device,hardware}=settings.config,arm=hardware.arm;
    const calibrated=!!arm.pairs?.length;
    const ready=hardware.auto_xy?.sample_span_mm&&hardware.auto_xy?.tag_height_at_low_mm;
    const compatible=!settings.config.board_mm||settings.config.board_mm.every((n,i)=>n===project.stage.size_mm[i]);
    const canUseMap=calibrated&&compatible;
    const notes=[];
    if(!settings.sdk)notes.push("未找到 Dobot SDK");
    if(!settings.lens)notes.push("未找到镜头档案");
    notes.push(canUseMap?"已设置 "+arm.pairs.length+" 个 XY 点":calibrated?"棋盘尺寸已变，需重新标定":"尚无实测 XY 映射");
    if(!canUseMap&&!ready)notes.push("在「设备与标定」填写 49 码高度和采样边长，或录入实测点");
    notes.push(project.show.reset_after_show?"演后自动归位":"本剧本未启用演后归位");
    notes.push("软件停止不能代替实体急停");
    $("liveHint").textContent=notes.join(" · ");
    $("connection").textContent=[device.host||"未设置地址",job.action?titles[job.action]+" · "+labels[job.state]:"未连接",settings.saved?"本机配置":"待核对草稿"].join("  /  ");
    for(const btn of actButtons){
      const a=btn.dataset.action;
      const reason=needsLens.has(a)&&!settings.lens?"缺少镜头档案":
        !["preview","scan"].includes(a)&&!settings.sdk?"未找到 SDK":
        needsMap.has(a)&&!canUseMap?"请先标定 XY":a==="register"&&!ready?"请填写 49 码高度和标定边长":"";
      btn.disabled=locked||!!reason;
      btn.title=reason;
    }
    const values=["User "+device.user_index+" / Tool "+device.tool_index,"接触 "+device.speed_l_percent+"% · 平移 "+(device.transit_speed_l_percent??device.speed_l_percent)+"%"];
    if(job.mode)values.push("RobotMode "+job.mode+(job.mode==="5"?" · 启动时空闲":""));
    if(job.pose)values.push("XYZR  "+job.pose.map(v=>v.toFixed(2)).join("   "));
    if(job.pump)values.push("最近指令 · "+({release:"释放",suck:"吸气",blow:"短吹"})[job.pump]);
    $("telemetry").innerHTML=values.map(v=>"<span>"+esc(v)+"</span>").join("");
  }

  function draw(rebuild=true){
    const img=source.image, tags=img?.tags??{}, cards=source.cards??{};
    const model=!!(demo||source.predicted);
    const isPhoto=photo&&!!img;
    const row=rows.find(r=>r.id===selected);
    press("showPhoto",isPhoto);press("showMap",!isPhoto);
    $("showPhoto").disabled=!img||!!demo;
    $("showMap").disabled=!Object.keys(cards).length;
    show("frame",isPhoto);
    const reference=live&&!isPhoto&&!Object.keys(cards).length;
    show("emptyView",!live&&!isPhoto&&!Object.keys(cards).length);
    show("stageCue",!isPhoto&&model);
    if(model){
      const f=demo?source.frame:job;
      const caption=demo?(f.held?"正在搬运 · "+f.held:"离线模拟"):
        [job.phase,job.progress?.join(" / "),job.actor].filter(Boolean).join(" · ");
      $("stageCue").innerHTML="<b>"+esc(caption)+"</b>"+esc(f.cue||"准备开场");
    }
    $("emptyView").textContent=waiting?"正在处理…":live?"点击「相机取景」检查画面，或「识别纸卡」获取棋盘坐标":"点击「模拟全流程」播放当前工程";
    const [w,h]=project.stage.size_mm;
    if(isPhoto){
      if($("frame").getAttribute("src")!==img.url)$("frame").src=img.url;
      overlay.setAttribute("viewBox","0 0 "+img.size.join(" "));
      overlay.innerHTML=outlines(img,rows,selected);
    } else if(reference||Object.keys(cards).length){
      if(rebuild||!$("plot")){
        overlay.setAttribute("viewBox",[-13,-17,w+26,h+34].join(" "));
        overlay.innerHTML=mapBase(project.stage,rows);
      }
      $("plot").innerHTML=plot(project.stage,rows,cards,selected,source.arm);
    } else overlay.replaceChildren();
    $("viewLabel").textContent=isPhoto?(live?"最近取景 · "+(img.at||""):"实拍原图 · "+img.size.join(" × ")):
      demo?demo.label:source.predicted?"剧本推算 · 非视觉追踪":reference?"开场目标 · 未定位":live?"本次多帧复核":record?"历史多帧定位":"离线演示";
    const n=rows.filter(r=>isPhoto?tags[r.id]:cards[r.id]).length;
    $("foundCount").textContent=(isPhoto?"读到 ":model?"展示 ":"定位 ")+n+" / "+rows.length;
    show("anchorStrip",!!img&&isPhoto);
    const score=model&&!isPhoto?showScore(project.stage,cards):"";
    show("showScore",!!score);
    $("showScore").innerHTML=score;
    $("anchorStrip").innerHTML="画面角码 "+[45,46,47,48,49].map(id=>
      `<span class="${tags[id]?"seen":id<49?"lost":""}">${id===49?"机头 ":""}${id}</span>`).join("");
    $("listLabel").innerHTML="<span>编号 / 纸卡</span>"+(isPhoto?"<span>单帧识别</span><span>状态</span>":
      "<span>吸点 XY · mm</span><span>"+(model?"朝向":"需转动")+"</span>");
    const list=$("detections");
    const html=detectionList(rows,cards,tags,selected,isPhoto,model);
    if(list._latest!==html){list.innerHTML=html;list._latest=html}
    $("cardDetail").innerHTML=detail(row,cards,tags,isPhoto,model);
    const keys=isPhoto?[["#299974","纸卡码"],["#5993c1","角码"],["#dba335","选中"]]:
      [["#70917c","虚线开场位"],["#dba335","摆位范围"],["#e36d41","越界"]];
    $("legend").innerHTML=keys.map(([color,name])=>`<span style="--swatch:${color}">${name}</span>`).join("");
    const missing=[45,46,47,48].filter(id=>!tags[id]);
    $("visualHint").textContent=isPhoto?(missing.length?"缺少角码 "+missing.join("、")+"，本帧不能换算棋盘位置":"亮边为码的上沿，点击编号查看详情"):
      demo?"模拟位置 · "+(demo.result?"8 张采用实拍角度，4 张采用示例角度":"按当前工程的开场坐标排练"):
      source.predicted?"白色十字为最近一次机头反馈，纸卡按完成的动作更新":
      reference?"先点击「相机取景」检查角码，再停止取景并识别纸卡":
      live?"定位基于停稳取景，点击纸卡查看开场目标":"历史中位数 · 非同一帧，不能用于实机控制";
  }

  function log(phase,cue,lines=[]){
    $("jobPhase").textContent=phase;
    $("cueLive").textContent=cue;
    $("jobLog").textContent=lines.join("\n");
    $("jobLog").scrollTop=$("jobLog").scrollHeight;
  }
  function viewRecord(){
    stopDemo();
    source=record||{};photo=true;selected=null;
    const c=record?.counts;
    log("离线 · 仅供展示",record?.notice||(c?"留存照片与角点记录分别展示。切换到「棋盘坐标」查看多帧定位。":"现场设备未连接"),
      c?["共 "+c.frames+" 帧角点记录，"+c.anchors+" 帧四角齐全，"+c.solved+" 帧通过投影检查。","10 号原位置靠近历史低位无解区。请按金色范围重新散放。"]:[]);
    buttons();draw();
  }
  async function loadArchive(){
    if(record||settings?.photo===false){viewRecord();return}
    const token=epoch;
    waiting=true;error("");buttons();draw();
    try{
      const res=await request("archive",{project});
      if(token===epoch)record=res;
    }catch(e){if(token===epoch)error(e.message)}
    finally{if(token===epoch){waiting=false;viewRecord()}}
  }

  function stopDemo(){
    cancelAnimationFrame(raf);playing=false;demo=null;clock=0;
    $("chapters").replaceChildren();
  }
  function updateDemo(){
    const end=demo.events.at(-1).time_s;
    const result=replayAt(demo.events,rows,clock);
    source=result;
    if(clock>=end)playing=false;
    $("demoPlay").textContent=playing?"暂停":clock>=end?"重播":"继续";
    $("demoSeek").value=end?clock/end*10000:0;
    $("demoTime").textContent=clock.toFixed(1)+" / "+end.toFixed(1)+" s";
    const f=result.frame;
    log("虚拟时间 · "+(f.held?"吸持 "+f.held:"空载"),f.cue||"准备开场",
        [f.detail+"  ·  "+(f.height==="low"?"低位":"高位")+"  ·  "+(f.pump==="suck"?"吸气":f.pump==="blow"?"短吹":"释放")]);
    draw(false);
  }
  function tick(now){
    if(!playing||!demo)return;
    if(now-lastTick>=40){
      clock=Math.min(demo.events.at(-1).time_s,clock+(now-lastTick)*Number($("demoSpeed").value)/1000);
      lastTick=now;updateDemo();
    }
    if(playing)raf=requestAnimationFrame(tick);
  }
  function play(){
    if(!demo)return;
    cancelAnimationFrame(raf);
    if(clock>=demo.events.at(-1).time_s)clock=0;
    playing=!playing;lastTick=performance.now();updateDemo();
    if(playing)raf=requestAnimationFrame(tick);
  }
  function seek(t){
    cancelAnimationFrame(raf);
    playing=false;clock=t;updateDemo();
  }
  async function simulate(){
    const token=epoch;
    stopDemo();waiting=true;buttons();error("");
    try{
      const result=await request("simulate",{project});
      if(token!==epoch)return;
      demo=result;photo=false;selected=null;source={};overlay.replaceChildren();
      const frames=demo.events;
      const chapters=[[demo.result?"散放":"开始",frames[0]],
        ["开场",demo.result&&frames.find(f=>f.action==="cue"&&!f.detail.startsWith("摆放「"))],
        ["四层弃血",frames.find(f=>Object.values(f.stack_height_mm||{}).filter(h=>h>0).length>=3&&!f.held)],
        ["自动归位",frames.find(f=>f.action==="cue"&&f.detail.includes("纸卡自动归位"))],
        ["结束",frames.at(-1)]];
      for(const [title,frame] of chapters){
        if(!frame)continue;
        const btn=document.createElement("button");
        btn.textContent=title;btn.onclick=()=>seek(frame.time_s);
        $("chapters").append(btn);
      }
      play();
    }catch(e){if(token===epoch){viewRecord();error(e.message)}}
    finally{if(token===epoch){waiting=false;buttons()}}
  }
  $("demoPlay").onclick=play;
  $("demoSeek").oninput=e=>seek(e.target.valueAsNumber/10000*demo.events.at(-1).time_s);
  $("simulate").onclick=simulate;
  $("loadPhoto").onclick=()=>{error("");loadArchive()};
  $("showPhoto").onclick=()=>{photo=true;draw()};
  $("showMap").onclick=()=>{photo=false;draw()};
  $("detections").onclick=overlay.onclick=e=>{
    const el=e.target.closest("[data-id]");
    if(!el)return;
    const id=Number(el.dataset.id);
    selected=selected===id?null:id;draw(false);
    if(e.currentTarget===overlay)$("detections").querySelector("[aria-pressed=true]")?.scrollIntoView({block:"nearest"});
  };

  function showSettings(){
    const {device:d,hardware:h}=settings.config;
    const valve=v=>v?(v.bank==="controller"?"DO":"Tool DO")+v.index+"，电平 "+v.active_level+" 有效":"未设置";
    $("filesReady").textContent=(settings.saved?"控制台本机配置":"请核对初始配置")+" · "+(settings.sdk?"SDK 已就绪":"未找到 SDK")+" · "+(settings.lens?"已载入镜头档案":"无镜头档案")+" · 吸气 "+valve(d.suction)+" · 吹气 "+valve(d.blow);
    $("configFields").innerHTML=fields.map(([key,label,type,css])=>{
      if(!label)return '<div class="config-line">'+esc(key)+'</div>';
      const [group,name]=key.split(".");
      const value=name?h[group]?.[name]:d[key];
      return `<label class="${css||""}">${label}<input id="field-${key}" type="${type||"number"}"
        ${type?"":'step="any"'} value="${esc(value??"")}" ${key.startsWith("auto_xy.")||key==="camera_source"?"":"required"} /></label>`;
    }).join("");
    const pairs=h.arm.pairs||[];
    $("pairs").value=pairs.map(p=>[...p.board_mm,...p.arm_mm].join(" ")).join("\n");
    $("pairSummary").textContent="手动实测 XY · 当前 "+pairs.length+" 组";
    $("pairEditor").open=false;
    $("configError").textContent="";
    $("configBox").showModal();
  }
  $("settings").onclick=showSettings;
  $("configClose").onclick=()=>$("configBox").close();
  $("configForm").onsubmit=async e=>{
    e.preventDefault();
    const config=structuredClone(settings.config);
    const {device:d,hardware:h}=config;
    h.auto_xy??={};
    try{
      for(const [key,label,type] of fields){
        if(!label)continue;
        const input=$("field-"+key),[group,name]=key.split(".");
        let v=input.value.trim();
        if(!v)v=null;
        else if(!type||key==="camera_source"&&/^\d+$/.test(v))v=Number(v);
        if(name)h[group][name]=v;
        else d[key]=v;
      }
      const pairs=parsePairs($("pairs").value);
      const old=settings.config;
      if(pairs.length&&JSON.stringify(pairs)===JSON.stringify(old.hardware.arm.pairs)&&
        (["host","user_index","tool_index"].some(k=>old.device[k]!==d[k])||
        (old.board_mm&&old.board_mm.some((v,i)=>v!==project.stage.size_mm[i])))){
        throw Error("设备、坐标系或棋盘已改变，请清空原映射后重新标定");
      }
      h.arm.pairs=pairs;
      config.board_mm=pairs.length?project.stage.size_mm:null;
      settings=await request("settings",{revision:settings.revision,config});
      $("configBox").close();error("");
      source={};imageId="";selected=null;photo=true;
      ignored=job.id;
      job={id:job.id,state:"idle",logs:[]};
      log("已保存","配置已更新，请重新识别或读取控制器状态。");
      draw();buttons();
    }catch(err){$("configError").textContent=err.message}
  };
  function confirmAction(action){
    pending=action;
    const {device:d,hardware:h}=settings.config,a=h.arm,reg=action==="register",check=action==="preflight";
    $("confirmTitle").textContent=titles[action]+" · 实机";
    $("confirmSummary").textContent=project.show.title+"\n"+d.host+"  ·  User "+d.user_index+"  /  Tool "+d.tool_index+
      "\n高低位 Z  "+a.high_z_mm+" / "+a.low_z_mm+" mm · 速度 "+d.speed_l_percent+"% / "+(d.transit_speed_l_percent??d.speed_l_percent)+"%\n"+
      (reg?"机头码高度 "+h.auto_xy.tag_height_at_low_mm+" mm · 采样边长 "+h.auto_xy.sample_span_mm+" mm":
      "XY 映射 "+a.pairs?.length+" 组 · 纸厚 "+a.stack_card_thickness_mm+" mm · 短吹 "+(a.blow_seconds*1000)+" ms");
    const note={
      register:"会让空载吸盘在高位沿用户坐标 +X、+Y 的正方形采样。复核成功后替换本机 XY 映射。",
      preflight:"连接控制器，设置 User 和 Tool，检查固定演出及归位路线。不会发送移动、标定或气阀指令。",
      arrange:"将重新取景，逐张吸取、转正并复核。完成摆位后停靠。",
      perform:"不读取相机。请先按开场图摆正全部纸卡并清空弃血区。",
      full:"会重新识别并搬动纸卡。全部复核通过后直接按剧本坐标演出。",
    };
    $("confirmNote").textContent=note[action]+(["full","perform"].includes(action)?
      (project.show.reset_after_show?" 正常结束后自动归位。":" 当前剧本未启用自动归位。"):"");
    $("readyLabel").textContent=check?"已确认控制器空闲，可切换到所选坐标系。":
      "我已核对标定与初始朝向，吸盘空载并停在设定高位，气阀已关，工作区已清空，现场急停可用。";
    $("ready").checked=false;$("approve").disabled=true;
    $("confirmBox").showModal();
  }
  $("ready").onchange=()=>{$("approve").disabled=!$("ready").checked};
  $("decline").onclick=()=>$("confirmBox").close();
  $("confirmForm").onsubmit=e=>{
    e.preventDefault();
    if(!$("ready").checked)return;
    $("confirmBox").close();start(pending,pending);
  };
  for(const btn of actButtons)btn.onclick=()=>{
    const a=btn.dataset.action;
    if(["preview","scan","status"].includes(a))start(a);
    else confirmAction(a);
  };

  function accept(next){
    if(!live||next.id<job.id)return;
    const changed=next.id!==job.id;
    if(ignored&&next.id===ignored&&!busy(next)){
      job.id=next.id;
      return;
    }
    if(!changed&&job.state==="stopping"&&next.state==="running")return;
    if(!changed&&!busy(job)&&busy(next))return;
    if(!changed&&next.state===job.state&&!busy(next))return;
    if(changed){
      source={};imageId="";photo=true;selected=null;
      if(busy(next))for(const id of ["confirmBox","configBox","dialog"])$(id).close();
    }
    const firstLanding=next.predicted&&!source.predicted;
    job=next;
    source.arm=next.cup;
    if(next.image){source.image=next.image;imageId=next.id+"-"+next.image_id}
    if(next.predicted){
      source.predicted=true;
      source.cards=Object.fromEntries(Object.entries(next.predicted).map(([id,xy])=>[id,{xy,angle:0,level:next.layers?.[id]??0}]));
      if(firstLanding)photo=false;
    }else if(next.cards){
      if(!Object.keys(source.cards||{}).length&&Object.keys(next.cards).length)photo=false;
      source.cards=next.cards;
    }
    if(!Object.keys(source.cards||{}).length)photo=true;
    if(next.actor&&next.actor!==source.lastActor){
      source.lastActor=next.actor;
      selected=rows.find(r=>r.name===next.actor)?.id??null;
    }
    let note=next.cue||next.logs.at(-1)?.[1]||"正在处理任务…";
    if(next.state==="idle")note="先核对设备与标定，再选择取景或读取状态。";
    if(next.state==="cancelled")note=["preview","scan","status"].includes(next.action)?"已结束任务。":"已中止后续动作，请现场确认机械臂、气阀和纸卡状态，吸盘可能仍在吸气。";
    if(next.state==="stopping")note="正在请求停止。若运动异常，请立即使用实体急停。";
    if(next.state==="done"&&["perform","full"].includes(next.action))note="整场动作已完成"+(next.progress?" · "+next.progress.join("/"):"");
    if(next.plan?.length)note+="。摆位顺序  "+next.plan.map(s=>"ID "+s.id).join(" → ");
    const phase=[next.state==="done"?"完成":next.phase||titles[next.action],next.progress?.join("/")].filter(Boolean).join(" · ");
    log(phase,note,next.logs.map(([at,line])=>at+"   "+line));
    error(next.error);
    buttons();draw(false);
    if(next.plan&&next.state==="done"&&!photo)$("visualHint").textContent=note;
    if(next.action==="register"&&next.state==="done")refreshSettings();
  }
  async function refreshSettings(){
    try{settings=await request("settings");buttons()}catch(e){error(e.message)}
  }
  async function poll(){
    if(!open||!live||polling)return;
    const token=epoch;
    polling=true;
    try{
      const next=await request("state",undefined,imageId);
      if(token===epoch&&!waiting)accept(next);
    }catch(e){if(token===epoch)error("控制台通信中断，请现场确认设备状态。"+e.message)}
    finally{polling=false}
  }
  async function start(action,confirmed){
    if(busy(job)||waiting)return;
    waiting=true;error("");buttons();
    try{
      const res=await request("start",{action,confirmed,project,last:job.id,revision:settings.revision});
      accept(res);
    }catch(e){error(e.message);await refreshSettings()}
    finally{waiting=false;buttons()}
  }
  $("stopJob").onclick=async()=>{
    $("stopJob").disabled=true;
    try{accept(await request("stop",{id:job.id}))}
    catch(e){error("停止请求未确认，请检查现场并使用实体急停。"+e.message)}
    finally{buttons()}
  };
  function changeMode(on,next){
    if(waiting||live&&busy(job))return;
    ++epoch;live=on;stopDemo();error("");clearInterval(timer);
    source={};imageId="";selected=null;photo=true;buttons();
    if(live){
      job={id:job.id,state:"idle",logs:[]};
      if(next)accept(next);
      else {draw();log("实机","读取本机任务状态…");poll()}
      timer=setInterval(poll,400);
    }else loadArchive();
  }
  $("liveMode").onclick=()=>{if(!live)changeMode(true)};
  $("offlineMode").onclick=()=>{if(live)changeMode(false)};
  function focusStage(on){
    panel.classList.toggle("focused",on);press("focusStage",on);
    $("focusStage").textContent=on?"退出演示视图":"演示视图";
    window.scrollTo(0,0);
  }
  $("focusStage").onclick=()=>focusStage(!panel.classList.contains("focused"));
  window.addEventListener("keydown",e=>{
    if(e.key==="Escape"&&open&&panel.classList.contains("focused")&&!document.querySelector("dialog[open]"))focusStage(false);
  });
  function switchView(on){
    open=on;++epoch;clearInterval(timer);
    stopDemo();waiting=false;
    $("controlToggle").querySelector("span").textContent=open?"返回编排":"演出控制台";
    show("console",open);
    document.querySelector(".top nav").inert=open;
    $("titleEdit").disabled=open;
    if(!open){live=false;focusStage(false);$("deployment").disabled=false;$("title").textContent=getProject().show.title;return}
    pauseEditor();
    project=structuredClone(getProject());rows=rowsFor(project.stage);
    record=null;source={};settings=null;job={id:0,state:"idle",logs:[]};
    live=false;waiting=true;error("");buttons();draw();
    const token=epoch;
    Promise.all([request("settings"),request("state",undefined,"",true)]).then(([config,next])=>{
      if(token!==epoch)return;
      settings=config;waiting=false;
      if(next.project){
        project=next.project;rows=rowsFor(project.stage);
        $("title").textContent=project.show.title;
      }
      if(!busy(next)){ignored=next.id;job.id=next.id}
      changeMode(busy(next),next);
    }).catch(e=>{if(token===epoch){waiting=false;buttons();error(e.message)}});
  }
  $("controlToggle").onclick=()=>{
    switchView(!open);
    history.replaceState(null,"",open?"#control":location.pathname+location.search);
  };
  window.addEventListener("beforeunload",event=>{
    if(live&&busy(job)){event.preventDefault();event.returnValue=""}
  });
  if(location.hash==="#control")switchView(true);
}
