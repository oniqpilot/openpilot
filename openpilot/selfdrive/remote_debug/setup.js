'use strict';
const $ = id => document.getElementById(id);
let csrf = '', challenge = '', approved = false, busy = false;
const labels = { absent:'미설치', downloading:'다운로드 중', verifying:'설치 파일 확인 중', off:'원격 점검 꺼짐', installed:'설치됨', key_required:'인증 키 필요', joining:'연결 중', connected:'원격 점검 켜짐', stopping:'원격 연결 종료 중', failed:'연결을 확인해 주세요', blocked:'안전하게 주차한 뒤 다시 시도해 주세요.', approval_required:'기기 승인 필요' };
async function bootstrap() {
  const result = await fetch('/bootstrap',{cache:'no-store'});
  csrf = (await result.json()).csrf;
  if (!csrf) throw Error('bootstrap');
}
async function call(action, data={}, retry=true) {
  const result = await fetch('/api/remote_debug/'+action, {method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify(data),cache:'no-store'});
  const value = await result.json();
  if (retry && result.status === 403 && value.reason === 'csrf') {
    await bootstrap();
    return call(action, data, false);
  }
  return value;
}
function render(value) {
  if(value.ok === false && ['approval','unauthorized','expired'].includes(value.reason)) approved=false;
  const state = value.state || 'approval_required';
  $('state').textContent = labels[state] || '상태 확인 중';
  $('detail').textContent = state === 'connected' ? '주행 중에는 읽기 전용입니다.' : state === 'absent' ? '검증된 설치 파일을 다운로드합니다.' : '기기 화면에서 연결 상태를 확인할 수 있습니다.';
  $('progress').hidden = !['downloading','verifying'].includes(state);
  $('progress').value = value.progress || 0;
  const seconds = Math.max(0, value.remaining_seconds || 0);
  $('countdown').textContent = seconds ? `남은 시간 ${Math.floor(seconds/60)}분 ${Math.floor(seconds%60)}초` : '';
  const canAct = approved && !value.needs_approval;
  $('approve').hidden = canAct;
  $('install').hidden = !canAct || state !== 'absent';
  $('cancel').hidden = !['downloading','verifying'].includes(state);
  $('key-form').hidden = !canAct || !['off','installed','key_required'].includes(state);
  $('stop').hidden = !approved || !['joining','connected','stopping'].includes(state);
  $('remove').hidden = !canAct || !['off','installed','key_required'].includes(state);
  const errors = {park_required:'안전하게 주차한 뒤 다시 시도해 주세요.', auth_failed:'인증 키를 확인하거나 새 키를 발급해 주세요.',
    network_failed:'인터넷 연결을 확인해 주세요.', download_failed:'인터넷 연결을 확인해 주세요.',
    isolation_unavailable:'원격 점검 시험망 설정을 확인해 주세요.', legacy_active:'기존 Tailscale 연결을 종료한 뒤 다시 승인해 주세요.',
    cleanup_failed:'기기에서 원격 점검 연결 종료를 확인해 주세요.', integrity_failed:'설치 파일을 확인할 수 없습니다. 다시 설치해 주세요.',
    insufficient_space:'설치 공간이 부족합니다.'};
  $('error').textContent = errors[value.reason] || '';
  $('diagnosis').hidden = true;
  $('diagnosis-code').hidden = true;
  $('diagnosis-code').textContent = '';
  if (state === 'connected' && value.diagnosis_url) {
    try {const url = new URL(value.diagnosis_url); if(url.protocol === 'https:' && !url.username && !url.password) {$('diagnosis').href=url.href; $('diagnosis').hidden=false;}} catch {}
    if (!$('diagnosis').hidden && value.diagnosis_code) {
      $('diagnosis-code').textContent = '진단 코드 ' + value.diagnosis_code;
      $('diagnosis-code').hidden = false;
    }
  }
}
async function operation(name) {
  if (busy) return;
  busy = true;
  try {const value = await call(name); if(value.ok) render(value); else $('error').textContent='요청을 확인해 주세요. 기기에서 다시 승인할 수 있습니다.';} catch {$('error').textContent='연결을 확인해 주세요.';} finally {busy=false;}
}
$('approve').onclick=async()=>{
  try {const value=await call('challenge'); if(!value.ok) throw Error(); challenge=value.challenge; $('state').textContent='기기에서 승인해 주세요'; $('detail').textContent=`기기 화면의 확인 코드 ${value.code}를 확인하고 승인하세요.`; $('approve').disabled=true;} catch {$('error').textContent='잠시 후 다시 시도해 주세요.';}
};
for (const name of ['install','cancel','stop','remove']) $(name).onclick=()=>operation(name);
$('key-form').onsubmit=async event=>{
  event.preventDefault(); const input=$('key'); let key=input.value; input.value='';
  try {render(await call('connect',{key}));} catch {$('error').textContent='인터넷 연결이나 인증 키를 확인해 주세요.';} finally {key='';}
};
window.addEventListener('pagehide',()=>{$('key').value=''; $('diagnosis-code').textContent=''; challenge='';});
async function poll(){
  try {
    if(challenge){
      const value=await call('claim',{challenge});
      if(value.ok || value.reason !== 'approval_required'){
        approved=!!value.ok; challenge=''; $('approve').disabled=false;
        if (!approved) render(value);
      }
    }
    if(approved) render(await call('status'));
  } catch {$('error').textContent='연결을 확인해 주세요.';}
  setTimeout(poll,1500);
}
bootstrap().then(async ()=>{
  const status=await call('status');
  approved=!!status.ok;
  if(approved) render(status);
  poll();
}).catch(()=>{$('error').textContent='설정 페이지를 다시 열어 주세요.';});
