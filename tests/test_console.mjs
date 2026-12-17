import assert from "node:assert/strict";
import {test} from "node:test";
import {parsePairs} from "../editor/console.js";
import {rowsFor,detectionList,detail,outlines,mapBase,plot,replayAt,showScore} from "../editor/vision-view.js";

const stage={size_mm:[380,296],cell_mm:20,setup_bounds_mm:[[48,28],[332,190]],
  actors:{"纸卡<1>":{marker_id:10,print_size_mm:[32,32],pickup_offset_mm:[0,0],start_mm:[130,188]}}};
const rows=rowsFor(stage);
const cards={10:{xy:[173.58,197.88],angle:-53.19,inside:false}};

test("photo frames do not borrow tags or angles from historical poses",()=>{
  assert.match(detectionList(rows,cards,{},10,true,false),/未读到/);
  assert.doesNotMatch(detail(rows[0],cards,{},true,false),/53/);
  const list=detectionList(rows,cards,{},10,false,false);
  assert.match(list,/warn/);
  assert.match(list,/\+53.2°/);
  assert.match(list,/纸卡&lt;1&gt;/);
  assert.match(detail(rows[0],cards,{},false,false),/吸点越界/);
});

test("photo polygons preserve pixel corners and board overlay flips Y once",()=>{
  const tags={10:[[80,50],[90,50],[90,60],[80,60]]};
  assert.match(outlines({size:[1920,1080],tags},rows,10),/points="80,50 90,50 90,60 80,60"/);
  assert.match(mapBase(stage,rows),/x="48" y="106" width="284" height="162"/);
  assert.match(plot(stage,rows,{10:{xy:[130,188],angle:-90}},null,[50,60]),/translate\(130 108\).*\s+.*rotate\(90\)/);
});

test("demo animates card rotation, not just pickup XY",()=>{
  const frame={actors:{"纸卡<1>":[130,188]},time_s:0,arm:[130,188],angles:{"纸卡<1>":-90}};
  const events=[frame,{...frame,time_s:1,angles:{"纸卡<1>":0},action:"rotate"}];
  assert.equal(replayAt(events,rows,.5).cards[10].angle,-45);
  assert.equal(replayAt(events,rows,1).cards[10].angle,0);
});

test("manual pair entry accepts Chinese separators and rejects partial rows",()=>{
  assert.deepEqual(parsePairs("1，2 3 4\n5 6 -7 8"),[
    {board_mm:[1,2],arm_mm:[3,4]}, {board_mm:[5,6],arm_mm:[-7,8]}]);
  assert.throws(()=>parsePairs("1 2 3 4\n1 2 3"),/2 行/);
  assert.deepEqual(parsePairs(""),[]);
});

test("show HUD renders measured stack order and excludes cards still held",()=>{
  const tokens=["一","二","三","四"];
  const board={...stage,discard_stack_mm:[290,188],
    actors:Object.fromEntries(tokens.map((n,i)=>[n,{marker_id:[12,9,11,10][i]}])),
    health_bars:[{actor:"演员",tokens,origin_mm:[0,0],size_mm:[50,50]}]};
  const placed=Object.fromEntries([12,9,11,10].map((id,level)=>[id,{xy:[290,188],level}]));
  assert.match(showScore(board,placed),/12 → 9 → 11 → 10/);
  placed[10].level=1000;
  assert.match(showScore(board,placed),/3 层/);
});
