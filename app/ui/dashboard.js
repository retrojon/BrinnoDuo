'use strict';

const $ = id => document.getElementById(id);
const pages = {home: 'Camera overview', knocks: 'Knock gallery', sd: 'SD card'};
const box = $('lightbox');
const prettyDay = new Intl.DateTimeFormat('en-US', {month:'short', day:'numeric', year:'numeric', timeZone:'UTC'});
const zoneDay = new Intl.DateTimeFormat('en-US', {month:'short', day:'numeric', year:'numeric'});
const zoneTime = new Intl.DateTimeFormat('en-GB', {timeStyle:'medium'});
const dayLabel = id => prettyDay.format(Date.UTC(+id.slice(0,4), +id.slice(4,6)-1, +id.slice(6,8)));
const shotTime = id => id.slice(9,15).match(/../g).join(':');
const stamp = id => `${dayLabel(id)} · ${shotTime(id)}`;
const image = id => `/images/${id}.jpg`;
const count = (n, type) => `${n.toLocaleString()} ${type}${n === 1 ? '' : 's'}`;
let state, page, indexVersion, galleryVersion, offset = 0, disconnected = false;
let album = [], visibleKnocks = 0, days = new Map(), local = new Set();
let activeShot, sequence, pending, submitting = false;
let streaming = false, liveDeadline, startedAt, liveTimer, posterId;

function text(id, value) {
  if ($(id).textContent !== value) $(id).textContent = value;
}
function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
  const use = document.createElementNS(svg.namespaceURI, 'use');
  use.setAttribute('href', '#'+name);
  svg.setAttribute('aria-hidden','true');
  svg.append(use);
  return svg;
}
function node(tag, label, css) {
  const item = document.createElement(tag);
  if (label) item.textContent = label;
  if (css) item.className = css;
  return item;
}
async function api(path, post=false) {
  const control = new AbortController();
  const timer = setTimeout(()=>control.abort(), path==="index" ? 60000 : 5000);
  try {
    const response = await fetch('/api/'+path, {
      method: post ? 'POST' : 'GET', signal:control.signal, cache:'no-store',
      headers: post ? {'X-Brinno-Action':'1'} : {}
    });
    const result = await response.json();
    if (!response.ok) throw Error(result.error || 'Request failed.');
    return result;
  } finally { clearTimeout(timer); }
}
function message(id, value, error=false) {
  text(id, value);
  $(id).hidden = !value;
  $(id).classList.toggle('error',error);
}
function updateClock() {
  if (!state) return;
  const now = Date.now()+offset;
  text('today',zoneDay.format(now));
  text('clockText',zoneTime.format(now));
  const age = Math.max(0,Math.floor(now/1000-state.lastSeen));
  const online = !disconnected && state.lastSeen && age < 30;
  text('online',disconnected ? 'Disconnected' : online ? 'Online' : state.lastSeen ? 'Offline' : 'Waiting');
  $('online').classList.toggle('connected',!!online);
  text('contact',!state.lastSeen ? 'No report' : age < 2 ? 'Just now' :
    age < 60 ? `${age} sec ago` : age < 3600 ? `${Math.floor(age/60)} min ago` :
    zoneDay.format(state.lastSeen*1000)+' '+zoneTime.format(state.lastSeen*1000));
  const busy = state.busy || !!pending || submitting;
  $('toggle').disabled = !streaming && (!online || busy || !!state.viewers);
  $('refresh').disabled = !online || busy || streaming || !!state.viewers;
  const blocked = state.galleryFull || state.storageLow;
  text('capture',blocked ? 'Storage limit' : state.viewers || streaming ? 'Paused for live view' : online ? 'Automatic' : 'Waiting');
  $('capture').classList.toggle('on',!blocked && !state.viewers && !streaming && !!online);
  if (!streaming) {
    text('viewNote', busy ? 'SD transfer in progress' : state.viewers ?
      `In use · ${state.remaining}s left` : `Auto-stop after ${state.limit} seconds`);
    const label = state.viewers ? 'Viewer in use' : 'Start live view';
    if ($('toggle').textContent!==label) $('toggle').replaceChildren(icon('play'),label);
  }
}

function savedFrame() {
  if (streaming) return;
  $('mode').className = '';
  $('mode').replaceChildren(icon(posterId ? 'photo' : 'video'),posterId ? 'Saved image' : 'Standby');
  $('poster').hidden = $('savePoster').hidden = !posterId;
  $('placeholder').hidden = !!posterId;
  text('frameLabel',posterId ? 'Latest knock' : '');
  text('frameTime',posterId ? stamp(posterId) : '');
  if (posterId) {
    $('poster').src = image(posterId);
    $('savePoster').href = image(posterId);
    $('savePoster').download = posterId+'.jpg';
  }
}
function stopLive(reason='') {
  if (!streaming) return;
  streaming = false;
  clearInterval(liveTimer);
  // Drop the MJPEG resource even in browsers that retain a hidden <img>.
  $('stream').removeAttribute('src');
  $('stream').hidden = $('connecting').hidden = true;
  $('toggle').classList.remove('active');
  savedFrame();
  updateClock();
  if (reason) message('notice',reason);
}
function startLive() {
  message('notice','');
  streaming = true;
  $('mode').className = 'live';
  text('mode','Connecting');
  $('toggle').classList.add('active');
  $('toggle').replaceChildren(icon('stop'),'Stop live view');
  $('poster').hidden = $('savePoster').hidden = $('placeholder').hidden = true;
  $('stream').hidden = $('connecting').hidden = false;
  text('frameLabel','');
  text('frameTime','');
  startedAt = Date.now();
  updateClock();
  liveDeadline = startedAt + 1000*(state.remaining || state.limit);
  $('stream').src = '/live.mjpg?t='+startedAt;
  const update = () => {
    const seconds = Math.ceil((liveDeadline-Date.now())/1000);
    if (seconds <= 0) return stopLive();
    text('viewNote',`Auto-stop in ${seconds}s`);
    if ($('stream').naturalWidth) {
      $('connecting').hidden = true;
      text('mode','Live');
      text('frameLabel','Local time');
      text('frameTime',zoneTime.format(Date.now()+offset));
    }
  };
  update();
  liveTimer = setInterval(update, 300);
}
$('toggle').onclick = () => streaming ? stopLive() : startLive();
$('stream').onerror = () => stopLive('Live view closed. Check camera status and try again.');
$('poster').onerror = () => {
  $('poster').hidden = $('savePoster').hidden = true;
  $('placeholder').hidden = false;
};
$('expandBtn').onclick = async () => {
  const v = $('viewer');
  if (document.fullscreenElement) return document.exitFullscreen();
  if (v.classList.contains('expanded')) return v.classList.remove('expanded');
  try { await v.requestFullscreen(); } catch { v.classList.add('expanded'); }
};
window.addEventListener('pagehide',()=>stopLive());
document.addEventListener('visibilitychange',()=>{ if(document.hidden) stopLive(); });

function thumb(id, group, compact) {
  const btn = node('button','',compact ? 'event' : 'shot panel');
  const img = node('img');
  img.alt = '';
  img.loading = 'lazy';
  img.src = image(id);
  const info = node('span',shotTime(id));
  info.append(node('small',dayLabel(id)));
  btn.append(img);
  if (compact) btn.append(info);
  else {
    const line = node('span','','row');
    line.append(info,icon('expand'));
    btn.append(line);
  }
  btn.onclick = () => showShot(id,group);
  return btn;
}
function recent(ids) {
  posterId = ids[0];
  savedFrame();
  $('recent').replaceChildren(...ids.map(id=>thumb(id,ids,true)));
  if (!ids.length) $('recent').append(node('p','Knock photos will appear here when saved.'));
}
function renderAlbum(more=false) {
  const ids = album.filter(id=>id.startsWith($('galleryDay').value));
  text('galleryNote',`${count(ids.length,'saved knock')} · By camera time, newest first`);
  if (!more) {
    $('photos').replaceChildren();
    visibleKnocks = 0;
  }
  const batch = ids.slice(visibleKnocks,visibleKnocks+24);
  $('photos').append(...batch.map(id=>thumb(id,ids,false)));
  visibleKnocks += batch.length;
  $('more').hidden = visibleKnocks >= ids.length;
  if (!ids.length) $('photos').append(node('p','No knock photos saved yet.','blank panel'));
}
function selectOptions(select, values, labels) {
  const old = select.value;
  select.replaceChildren(...values.map((id,i)=>new Option(labels[i],id)));
  if (values.includes(old)) select.value = old;
}
async function loadAlbum() {
  const version = state.galleryVersion;
  album = (await api('knocks')).sort().reverse();
  galleryVersion = version;
  const dates = [...new Set(album.map(id=>id.slice(0,8)))];
  selectOptions($('galleryDay'),['',...dates],['All dates',...dates.map(dayLabel)]);
  renderAlbum();
}
$('galleryDay').onchange = () => renderAlbum();
$('more').onclick = () => renderAlbum(true);

function renderDay() {
  const day = $('day').value;
  const all = days.get(day) || [];
  const query = $('searchTime').value.replace(/[:\s]/g,'').toUpperCase();
  const ids = all.filter(name=>name.slice(9).includes(query));
  const bursts = new Map();
  for (const name of ids) {
    const group = name.slice(9,15);
    if (!bursts.has(group)) bursts.set(group,[]);
    bursts.get(group).push(name);
  }
  for (const btn of $('folders').children) {
    if (btn.dataset.day === day) btn.setAttribute('aria-current','true');
    else btn.removeAttribute('aria-current');
  }
  text('chosenDay',day ? `${dayLabel(day)} · ${count(ids.length,'photo')}` : 'Photos');
  const rows = document.createDocumentFragment();
  for (const group of bursts.values()) {
    const row = node('div','','burst');
    const buttons = node('div','','frames');
    row.append(node('strong',shotTime(group[0])),buttons);
    for (const name of group.reverse()) {
      const btn = node('button',name.slice(-1),local.has(name) ? 'stored' : '');
      btn.title = `${local.has(name) ? 'Open' : 'Fetch'} ${name}.jpg`;
      btn.setAttribute('aria-label',btn.title);
      btn.onclick = () => showShot(name,group);
      buttons.append(btn);
    }
    rows.append(row);
  }
  if (!ids.length) rows.append(node('p',day ? 'No photos match this time.' :
    'No saved index. Refresh the index to read the SD card.','blank'));
  $('bursts').replaceChildren(rows);
}
async function loadIndex() {
  const version = state.indexVersion;
  const data = await api('index');
  indexVersion = version;
  local = new Set(data.local);
  days = new Map();
  for (const id of data.snaps.sort().reverse()) {
    const date = id.slice(0,8);
    if (!days.has(date)) days.set(date,[]);
    days.get(date).push(id);
  }
  const dates = [...days.keys()];
  selectOptions($('day'),dates,dates.map(d=>`${dayLabel(d)} (${days.get(d).length})`));
  $('folders').replaceChildren(...dates.map(d=>{
    const btn = node('button');
    btn.dataset.day = d;
    btn.append(icon('folder'),dayLabel(d),node('small',String(days.get(d).length)));
    btn.onclick = () => {
      $('day').value=d;
      $('day').onchange();
    };
    return btn;
  }));
  renderDay();
}
$('searchTime').oninput = renderDay;
$('day').onchange = () => { $('searchTime').value='';renderDay(); };

function displayImage(id) {
  if (id !== activeShot || !box.open) return;
  const img = $('fullPhoto');
  text('imageNote','Opening photo…');
  img.onload = () => {
    if (activeShot !== id) return;
    img.hidden = $('downloadBtn').hidden = false;
    text('imageNote','');
    $('downloadBtn').href = image(id);
    $('downloadBtn').download = id+'.jpg';
  };
  img.onerror = () => text('imageNote','Could not open the saved photo.');
  img.src = image(id);
}
function showShot(id, group) {
  activeShot = id;
  sequence = group;
  text('shotTime',`${stamp(id)} · ${id.slice(-1)}`);
  $('fullPhoto').hidden = $('downloadBtn').hidden = true;
  $('fullPhoto').removeAttribute('src');
  $('prev').disabled = group.indexOf(id) === 0;
  $('next').disabled = group.indexOf(id) === group.length-1;
  if (!box.open) box.showModal();
  if (page !== 'sd' || local.has(id)) return displayImage(id);
  if (!$('online').classList.contains('connected')) {
    text('imageNote','The camera is offline. Only saved photos are available.');
    return;
  }
  if (pending || submitting || state.busy || state.viewers) {
    text('imageNote','Camera unavailable. Finish the current request or live view, then try again.');
    return;
  }
  submit(id);
}
function step(delta) {
  if (pending || submitting) return;
  const id = sequence[sequence.indexOf(activeShot)+delta];
  if (id) showShot(id,sequence);
}
$('prev').onclick = ()=>step(-1);
$('next').onclick = ()=>step(1);
$('closeBtn').onclick = ()=>box.close();
box.onclose = ()=>{ activeShot = null; };
document.addEventListener('keydown',event=>{
  if (event.key==='Escape') $('viewer').classList.remove('expanded');
  if (!box.open) return;
  if (event.key==='ArrowLeft') step(-1);
  if (event.key==='ArrowRight') step(1);
});
function progress(msg,error=false) {
  message('task',msg,error);
  if (box.open && activeShot && !local.has(activeShot)) text('imageNote',msg);
}
async function submit(id='') {
  if (submitting || pending) return;
  submitting = true;
  updateClock();
  progress('Waiting for the next camera check-in…');
  try {
    pending = await api(id ? 'fetch/'+id : 'refresh',true);
    if (pending.phase === 'done') finishRequest(pending);
  } catch (err) {
    progress(err.message || 'Could not reach the camera server.',true);
  } finally { submitting = false;updateClock();poll(); }
}
function finishRequest(op) {
  const id = pending.snap;
  pending = null;
  if (op.phase !== 'done') {
    progress(op.phase==='timeout' ? 'No camera check-in. Try again when the camera is online.' :
      'Transfer incomplete. Try again.',true);
  } else if (id) {
    local.add(id);
    progress(`Saved ${id}.jpg locally.`);
    renderDay();
    displayImage(id);
  } else {
    progress('SD index updated.');
    indexVersion = null;
  }
}
$('refresh').onclick = ()=>submit();

function switchPage() {
  page = location.hash.slice(1);
  if (!Object.hasOwn(pages,page)) page='home';
  if (page!=='home') stopLive();
  if (box.open) box.close();
  text('heading',pages[page]);
  document.title = 'Brinno · '+pages[page];
  for (const id in pages) $(id).hidden = page!==id;
  for (const link of document.querySelectorAll('nav a')) {
    if (link.hash === '#'+page) link.setAttribute('aria-current','page');
    else link.removeAttribute('aria-current');
  }
  if (page==='sd') indexVersion=null;
  window.scrollTo(0,0);
  poll();
}
function fill(data,requested) {
  if (!state || state.galleryVersion!==data.galleryVersion) {
    recent(data.recent);
    indexVersion = null;
  }
  state = data;
  if (data.preview) message('notice','Preview mode · Camera UDP is off. Saved photos are available.');
  else if (data.storageLow) message('notice','Storage reserve reached. New downloads and knock saves are paused.');
  text('footerStatus',`OpenWrt · ${data.storageMB} MiB disk free · ${Math.floor(data.heapFree/1024)} KiB heap free`);
  offset = data.now*1000-Date.now();
  $('tgRow').hidden = !data.telegram;
  text('telegram', data.telegram || '');
  text('camera',data.camera);
  const power = $('power');
  if (power.dataset.value!==data.power) {
    power.dataset.value=data.power;
    power.replaceChildren(data.power==='USB' ? 'USB power' : data.power==='?' ? 'Unknown' : data.power);
    if (data.power.endsWith('%')) {
      const meter=node('meter');
      meter.max=100;
      meter.value=parseInt(data.power,10);
      meter.setAttribute('aria-hidden','true');
      power.prepend(meter);
    }
    power.classList.toggle('low',parseInt(data.power,10)<=20);
    power.title = data.power==='USB' ? 'No percentage reported on USB power' : 'Last camera power report';
  }
  text('total',data.photos.toLocaleString());
  text('days',String(data.days));
  const updated = data.indexed ? `Indexed ${zoneDay.format(data.indexed*1000)} · ${zoneTime.format(data.indexed*1000)}` : 'Index not loaded';
  text('lastIndex',updated);
  text('sdNote',`${count(data.photos,'photo')} · ${updated}`);
  if (pending && requested===pending.id) {
    const op=[data.operation,...(data.previous || [])].find(item=>item?.id===requested);
    if (op) {
      if (op.phase==='reading') progress(op.snap ? 'Receiving photo…' : 'Reading SD directory…');
      else if (op.phase!=='waiting') finishRequest(op);
    } else if (!data.busy) {
      finishRequest({phase:'failed'});
    }
  }
  if (streaming) {
    if (data.viewers) liveDeadline=Math.min(liveDeadline,Date.now()+data.remaining*1000);
    else if (Date.now()-startedAt>5000) stopLive('The stream ended. Start live view to reconnect.');
  }
  updateClock();
}
let polling=false, timer;
async function poll() {
  if (polling) return;
  clearTimeout(timer);
  polling=true;
  try {
    const requested=pending?.id;
    const data=await api('state');
    if (disconnected) message('notice','');
    disconnected=false;
    fill(data,requested);
    if (page==='sd' && indexVersion!==data.indexVersion) await loadIndex();
    if (page==='knocks' && galleryVersion!==data.galleryVersion) await loadAlbum();
  } catch {
    disconnected=true;
    updateClock();
    text('online','Disconnected');
    message('notice','Camera server unavailable. Showing the last update. Retrying…');
  } finally {
    polling=false;
    timer=setTimeout(poll,pending ? 900 : 3000);
  }
}
window.addEventListener('hashchange',switchPage);
setInterval(updateClock,1000);
switchPage();
