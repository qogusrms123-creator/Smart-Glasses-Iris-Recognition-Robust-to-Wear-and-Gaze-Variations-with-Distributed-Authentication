'use strict';
const $=id=>document.getElementById(id), canvas=$('view'), ctx=canvas.getContext('2d');
let ready=false, paused=false, shooting=false, dragging=false, current=null, bitmap=null;
let roi=[0,0,768,1024], dragStart=null, flight=null, generation=0, demo=false, lastFrameTime=0;
const status=(text,error=false)=>{$('status').textContent=text;$('status').className=error?'error':'';};
async function api(path,body={}){
  const response=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const value=await response.json();if(!response.ok)throw Error(value.error||'요청 실패');return value;
}
function controls(){
  $('shot').disabled=!ready||!current||shooting||dragging;
  $('pause').disabled=!ready||shooting;$('full').disabled=!current||shooting;
  $('pause').textContent=paused?'미리보기 재개':'미리보기 정지';
  $('mode').textContent=shooting?'AI 분석 중':!ready?'연결 대기':paused?'화면 고정':'LIVE PREVIEW';
  $('liveDot').className=ready&&!paused&&!shooting?'on':'';
  $('shot').innerHTML=shooting?'분석 중…':'<span>◉</span> SHOT';
  $('roiLabel').textContent=`영역 ${roi[2]} × ${roi[3]} · (${roi[0]}, ${roi[1]})`;
}
function draw(){
  ctx.clearRect(0,0,768,1024);if(!bitmap)return;ctx.drawImage(bitmap,0,0,768,1024);
  const [x,y,w,h]=roi;
  if(w!==768||h!==1024){ctx.fillStyle='#0007';ctx.fillRect(0,0,768,y);ctx.fillRect(0,y+h,768,1024-y-h);ctx.fillRect(0,y,x,h);ctx.fillRect(x+w,y,768-x-w,h);}
  ctx.strokeStyle='#ffc76b';ctx.lineWidth=2;ctx.setLineDash([7,5]);ctx.strokeRect(x+1,y+1,w-2,h-2);ctx.setLineDash([]);
  if(w!==768||h!==1024){ctx.fillStyle='#ffc76b';ctx.font='12px sans-serif';ctx.fillText('SEARCH AREA',x+8,Math.max(16,y-8));}
  const matches=current&&current.search_roi&&current.search_roi.every((v,i)=>v===roi[i]);
  const d=!dragging&&matches&&current.detection;
  if(d&&d.detected){
    ctx.strokeStyle='#00ff78';ctx.lineWidth=3;ctx.beginPath();ctx.ellipse(d.cx,d.cy,d.rx,d.ry,d.angle,0,2*Math.PI);ctx.stroke();
    ctx.strokeStyle='#ffc76b';ctx.lineWidth=2;ctx.beginPath();ctx.arc(d.cx,d.cy,d.pupil_radius,0,2*Math.PI);ctx.stroke();
  }
}
async function preview(){
  if(flight||!ready||paused||shooting||dragging)return;
  const expected=generation;
  flight=(async()=>{
    try{
      const frame=await api('/api/preview',{roi:roi.slice()});
      const image=new Image();image.src='data:image/jpeg;base64,'+frame.jpeg;await image.decode();
      if(expected!==generation||paused||shooting||dragging)return;
      current=frame;bitmap=image;$('placeholder').hidden=true;draw();
      const now=performance.now();if(lastFrameTime)$('fps').textContent=`${(1000/(now-lastFrameTime)).toFixed(1)} FPS · 768 × 1024`;lastFrameTime=now;
      controls();
    }catch(error){if(expected!==generation)return;ready=false;controls();$('led').className='';$('connection').textContent='연결 확인 필요';status(error.message,true);}
  })();
  try{await flight;}finally{flight=null;}
}
setInterval(preview,50);
async function refreshStatus(){
  const s=await (await fetch('/api/status')).json();demo=s.demo;$('demo').hidden=!demo;
  $('connect').disabled=s.connecting;ready=s.ready;$('led').className=ready?'on':'';
  $('connection').textContent=s.connecting?'보드 시작 중':ready?`${s.port} 연결됨`:'보드 연결 안 됨';
  const test=s.board_selftest||{};
  if(s.error)status(s.error,true);
  else if(ready&&(test.status==='warn'||test.status==='fail'))status(`보드 자체 점검(${test.status}): 홍채 펼치기 결과가 기준값과 다릅니다. USB 로그의 CROP SELF TEST를 확인하세요.`,true);
  else if(ready)status(demo?'화면 테스트 모드입니다. SHOT 결과는 예시입니다.':'미리보기에서 한쪽 눈을 드래그하고 SHOT을 누르세요. 홍채 검출과 펼치기는 보드가 합니다.');
  $('guideLabel').textContent=s.preview_guide===false?'보드 홍채 펼치기 · 고정 (PC 안내선 없음)':'보드 홍채 펼치기 · 고정';
  controls();return s;
}
async function reconnect(){
  generation++;ready=false;current=null;controls();$('connect').disabled=true;status('보드를 재시작하고 카메라를 연결합니다…');
  try{if(flight)await flight;await api('/api/connect');await refreshStatus();paused=false;controls();}
  catch(error){status(error.message,true);$('connect').disabled=false;}
}
$('connect').onclick=reconnect;
$('pause').onclick=()=>{paused=!paused;generation++;lastFrameTime=0;controls();};
$('full').onclick=()=>{generation++;roi=[0,0,768,1024];draw();controls();};
function point(e){const b=canvas.getBoundingClientRect();return [Math.round(Math.max(0,Math.min(768,(e.clientX-b.left)*768/b.width))),Math.round(Math.max(0,Math.min(1024,(e.clientY-b.top)*1024/b.height)))];}
canvas.onpointerdown=e=>{if(!current||shooting)return;e.preventDefault();dragStart=point(e);dragging=true;generation++;canvas.setPointerCapture(e.pointerId);draw();controls();};
canvas.onpointermove=e=>{if(!dragging)return;const p=point(e);roi=[Math.min(dragStart[0],p[0]),Math.min(dragStart[1],p[1]),Math.abs(p[0]-dragStart[0]),Math.abs(p[1]-dragStart[1])];draw();controls();};
function endDrag(){if(!dragging)return;dragging=false;if(roi[2]<24||roi[3]<24)roi=[0,0,768,1024];draw();controls();}
canvas.onpointerup=endDrag;canvas.onpointercancel=endDrag;
$('shot').onclick=async()=>{
  if(!current||shooting)return;
  const selected={session:current.session,id:current.id,roi:roi.slice()};
  shooting=true;paused=true;generation++;controls();status('보드가 새 프레임에서 홍채를 찾아 펼친 뒤 벡터를 추출합니다…');
  try{
    if(flight)await flight;
    const result=await api('/api/shot',selected);
    const still=new Image();still.src='data:image/jpeg;base64,'+result.capture_jpeg;await still.decode();
    bitmap=still;current={detection:result.crop_detection,search_roi:selected.roi};draw();current=null;$('fps').textContent='SHOT · 768 × 1024';
    $('resultEmpty').hidden=true;$('result').hidden=false;
    $('inputImage').src='data:image/png;base64,'+result.input_png;
    $('modelInputNote').textContent=`펼친 홍채 ${result.rubber_sheet_width} × ${result.rubber_sheet_height} → ${result.input_width} × ${result.input_height}`;
    $('cropResult').hidden=!result.rubber_png;
    for(const [id,field] of [['rubberImage','rubber_png'],['maskImage','valid_mask_png'],['irisCutout','iris_cutout_png']]){
      if(result[field])$(id).src='data:image/png;base64,'+result[field];else $(id).removeAttribute('src');
    }
    for(const [id,field] of [['boundaryDownload','boundary_download'],['rubberDownload','rubber_download'],['maskDownload','mask_download'],['cutoutDownload','cutout_download']]){
      $(id).hidden=!result[field];if(result[field])$(id).href=result[field];else $(id).removeAttribute('href');
    }
    $('resultBadge').textContent=result.demo?'UI 테스트 결과':'추론 완료';
    $('resultFrame').textContent=`FRAME #${result.id}`;
    $('latency').textContent=result.demo?'DEMO':(result.inference_us/1000).toFixed(3)+' ms';
    $('vector').value='IRIS_FP32='+JSON.stringify(result.embedding);
    const ms=v=>(v/1000).toFixed(0);
    const check=result.host_sheet_check||{};
    $('boardTimes').textContent=result.demo?'화면 테스트: PC 기준 구현이 보드 역할을 대신했습니다.':`보드 처리 · 디코드 ${ms(result.decode_us)} / 검출 ${ms(result.detect_us)} / 펼치기 ${ms(result.unwrap_us)} / 전처리 ${ms(result.preprocess_us)} / 추론 ${ms(result.inference_us)} ms · 유효 화소 ${result.valid_pixels} · PC 교차 확인 평균 차이 ${check.mean_abs_diff??'—'}`;
    $('saved').textContent=`보드 홍채 펼치기 · 촬영·전송 ${ms(result.capture_transfer_us)} ms · 보드 왕복 ${ms(result.board_round_trip_us)} ms · 저장 위치: ${result.saved_dir}`;
    $('download').href=result.download;$('imageDownload').href=result.image_download;$('originalDownload').href=result.original_download;
    $('hint').textContent='촬영 완료 · 미리보기를 재개하면 다시 촬영할 수 있습니다';
    if(check.consistent===false)status('저장했습니다. 다만 보드가 펼친 영상과 PC 재계산 결과의 차이가 큽니다. 경계 확인 PNG와 Rubber Sheet를 검수하세요.',true);
    else status(result.demo?'UI 테스트가 완료됐습니다. 벡터는 예시이며 실제 AI 추론 결과가 아닙니다.':'촬영 원본과 보드 결과를 저장했습니다. 홍채 경계와 Rubber Sheet를 확인하세요.');
  }catch(error){try{await refreshStatus();}catch{}status(error.message,true);}
  finally{shooting=false;controls();}
};
$('copy').onclick=async()=>{try{await navigator.clipboard.writeText($('vector').value);status('특징 벡터를 복사했습니다.');}catch{ $('vector').select();status('벡터를 선택했습니다. Ctrl+C로 복사하세요.');}};
(async()=>{try{let s=await refreshStatus();while(s.connecting){await new Promise(r=>setTimeout(r,600));s=await refreshStatus();}}catch(error){status(error.message,true);}})();
