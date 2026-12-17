import assert from "node:assert/strict";
import {test} from "node:test";
import {deploymentGuide} from "../editor/deployment.js";
import {marker, printPages} from "../editor/print.js";

const makeBundle = () => ({
  stage:{size_mm:[300,200],cell_mm:25,actors:{Kit:{marker_id:0,print_size_mm:[75,50],pickup_offset_mm:[15,-3],image:null}}},
  show:{title:"A & B"}
});

test("A4 board sheets carry adjacent measured bounds; A3 landscape keeps the whole stage",()=>{
  const bundle = makeBundle();
  const a4 = printPages(bundle, {paper:"A4",orientation:"portrait",content:"board"});
  assert.deepEqual(a4.map(p=>p.filename),["board-r1-c1.svg","board-r1-c2.svg"]);
  assert.match(a4[0].svg,/width="210mm" height="297mm"/);
  assert.match(a4[0].svg,/X 0–150 mm/);
  assert.match(a4[1].svg,/X 150–300 mm/);
  const a3 = printPages(bundle,{paper:"A3",orientation:"landscape",content:"all"});
  assert.deepEqual(a3.map(p=>p.filename),["board-r1-c1.svg","actors-1.svg"]);
  assert.match(a3[0].svg,/width="420mm" height="297mm"/);
  assert.match(a3[0].svg,/A &amp; B/);
});

test("the placement overlay preserves the board scale without printing the squares",()=>{
  const bundle = makeBundle();
  Object.assign(bundle.stage.actors.Kit, {kind:"actor",start_mm:[50,25]});
  const [page] = printPages(bundle,{paper:"A3",orientation:"landscape",content:"overlay"});
  assert.equal(page.filename,"overlay-r1-c1.svg");
  assert.match(page.svg,/viewBox="0 0 300 200"/);
  assert.match(page.svg,/translate\(50 175\).*ID 0/);
  assert.match(page.svg,/50 mm 校尺/);
  assert.doesNotMatch(page.svg,/id="checks"|width="100%" height="100%" fill="white"/);
});

test("the setup guide distinguishes card pickup points from sticker centers and outer tags",()=>{
  const bundle = makeBundle();
  Object.assign(bundle.stage.actors.Kit, {kind:"actor",start_mm:[50,25]});
  bundle.stage.actors.Token = {kind:"prop",marker_id:8,start_mm:[70,160],
    print_size_mm:[32,32],pickup_offset_mm:[-3,3]};
  bundle.stage.health_bars = [{name:"血槽",actor:"Kit",tokens:["Token"],origin_mm:[50,140],size_mm:[40,40]}];
  const guide = deploymentGuide(bundle, marker);
  assert.match(guide,/<td>\(50, 25\)<\/td><td>\(35, 28\)<\/td>/);
  assert.ok(guide.includes(marker(0,35,172,50)));
  assert.ok(guide.includes(marker(8,73,43,32,true)));
  assert.match(guide,/ID 45 · 左下外侧，方片中心 \(-12, 12\)/);
  assert.match(guide,/ID 47 · 右上外侧，方片中心 \(312, 188\)/);
  assert.ok(guide.includes(marker(49,12,12,24)));
  assert.match(guide,/ID 49 水平固定在吸盘正上方/);
  assert.match(guide,/高位转正/);
  assert.match(guide,/三帧一致/);
  bundle.stage.card_margin_mm = 2;
  assert.match(deploymentGuide(bundle, marker),/每边预留 2 mm/);
});

test("the setup guide marks the bounded pickup zone without changing the print",()=>{
  const bundle = makeBundle();
  Object.assign(bundle.stage.actors.Kit,{kind:"actor",start_mm:[50,25]});
  Object.assign(bundle.stage,{setup_bounds_mm:[[20,20],[280,145]],park_mm:[260,145]});
  const guide=deploymentGuide(bundle,marker);
  assert.match(guide,/x="20" y="55" width="260" height="125" fill="none"/);
  assert.match(guide,/停靠点 \(260, 145\)/);
  assert.match(guide,/互不重叠/);
});

test("the overlay draws one stack marker for a shared discard site",()=>{
  const bundle = makeBundle();
  Object.assign(bundle.stage.actors.Kit, {kind:"actor",start_mm:[50,25]});
  bundle.stage.actors.One = {kind:"prop",marker_id:1,start_mm:[150,150]};
  bundle.stage.actors.Two = {kind:"prop",marker_id:2,start_mm:[180,150]};
  bundle.stage.health_bars = [{name:"血槽",actor:"Kit",tokens:["One","Two"],origin_mm:[140,140],size_mm:[60,35]}];
  bundle.show.steps = ["One","Two"].map(actor=>({op:"move",actor,to_mm:[230,150]}));
  const [page] = printPages(bundle,{paper:"A3",orientation:"landscape",content:"overlay"});
  assert.equal((page.svg.match(/叠 ×2/g) || []).length,1);
});

test("cards get additional pages instead of shrinking; invalid physical sizes report the actor",()=>{
  const bundle = makeBundle(), actors = bundle.stage.actors;
  for (let i=0; i<5; ++i)
    actors["大卡"+i] = {marker_id:i+1,print_size_mm:[150,110],pickup_offset_mm:[0,0],image:null};
  assert.equal(printPages(bundle, {content:"actors"}).length,3);
  actors.Kit.print_size_mm=[300,200];
  assert.throws(()=>printPages(bundle,{content:"actors"}), /Kit.*放不下/);
  actors.Kit.print_size_mm=[60,40]; actors.Kit.pickup_offset_mm=[35,0];
  assert.throws(()=>printPages(bundle,{content:"actors"}), /Kit.*吸取点/);
});

test("offsets use card-centered XY in millimetres for both direct print and cut-out labels",()=>{
  const bundle = makeBundle(), card = bundle.stage.actors.Kit;
  card.marker_offset_mm = [-8,10];
  // At this card's top-left (12,20), the tag center is (41.5,35); black frame starts 9 mm earlier.
  const [direct] = printPages(bundle,{content:"actors"});
  assert.match(direct.svg,/translate\(32.5 26\) scale\(3\)/);
  const [art, tags] = printPages(bundle,{content:"actors",separateMarkers:true});
  assert.doesNotMatch(art.svg,/crispEdges/);
  assert.deepEqual([art.filename,tags.filename],["actors-1.svg","markers-1.svg"]);
  assert.match(tags.svg,/图心 → 标记  \(-8, 10\) mm/);
  assert.match(tags.svg,/标记 → 吸点  \(15, -3\) mm/);
  card.marker_offset_mm = [26,0];
  assert.throws(()=>printPages(bundle), /标记或白边/);
  card.marker_offset_mm = [20,0]; card.pickup_offset_mm = [18,0];
  assert.throws(()=>printPages(bundle), /吸取点超出/);
});


test("A5 and A2 retain ISO dimensions in both orientations",()=>{
  for (const [paper,width,height] of [["A5",148,210],["A2",420,594]]) {
    for (const landscape of [false,true]) {
      const pages = printPages(makeBundle(), {paper, orientation:landscape?"landscape":"portrait", content:"board"});
      const expected = landscape ? [height,width] : [width,height];
      for (const p of pages) assert.deepEqual([p.width,p.height],expected);
      assert.equal(paper==="A5" ? pages.length>1 : pages.length===1,true);
    }
  }
});

test("reserve overlays cross paper seams and prop markers identify measured preset positions",()=>{
  const bundle=makeBundle(), stage=bundle.stage;
  stage.reserves=[{name:"火焰 & 刀光",origin_mm:[130,10],size_mm:[60,30]}];
  stage.actors.Kit.kind="prop";stage.actors.Kit.start_mm=[160,20];
  const [left,right,cards]=printPages(bundle,{paper:"A4",orientation:"portrait"});
  assert.match(left.svg,/x="130" y="160" width="60" height="30"/);
  assert.match(right.svg,/x="-20" y="160" width="60" height="30"/);
  assert.match(right.svg,/火焰 &amp; 刀光/);
  assert.match(right.svg,/translate\(10 180\)/);
  assert.doesNotMatch(left.svg,/>ID 0<\/text>/);
  assert.match(cards.svg,/道具 · Kit · ID 0/);
  assert.match(cards.svg,/预置吸点 160, 20 mm/);
});

test("physical HP areas keep the board unfilled; marked red cards retain a visible border",()=>{
  const b=makeBundle(); b.stage.actors.Hunter={...b.stage.actors.Kit,marker_id:3};
  b.stage.actors.heart={kind:"prop",start_mm:[145,25],print_size_mm:[24,24],marker_id:23,image:null,pickup_offset_mm:[0,0]};
  b.stage.health_bars=[{name:"生命格",actor:"Hunter",origin_mm:[130,10],size_mm:[60,30],tokens:["heart"]}];
  const pages=printPages(b,{content:"all"});
  for(const p of pages.filter(p=>p.filename.startsWith('board'))){
    assert.match(p.svg,/生命格 · Hunter · 1 格/);
    assert.match(p.svg,/width="60" height="30" fill="none" stroke="#ae3235"/);
  }
  const art=pages.find(p=>p.filename.startsWith('actors')).svg;
  assert.match(art,/width="24" height="24" fill="#c9433d"/);
  assert.match(art,/Hunter · 血块 23/);
  assert.match(art,/scale\(1\.92\)/);
});
